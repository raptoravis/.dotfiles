"""Platform detection, execution context, environment paths, and structured logging."""

from __future__ import annotations

import ctypes
import os
import platform as py_platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path


_WSL_VER_RE = re.compile(r'\d+\.\d+\.\d+(?:\.\d+)?')


@dataclass(frozen=True)
class PlatformInfo:
    """Normalized runtime platform details."""

    os_name: str  # 'windows' | 'mac' | 'linux'
    arch: str  # 'x64' | 'arm64' | raw machine string
    is_wsl: bool = False
    wsl_release: str = ''
    is_musl: bool = False
    is_admin: bool = False

    @property
    def is_windows(self) -> bool:
        """Return True on Windows host."""
        return self.os_name == 'windows'

    @property
    def is_mac(self) -> bool:
        """Return True on macOS."""
        return self.os_name == 'mac'

    @property
    def is_linux(self) -> bool:
        """Return True on Linux or WSL."""
        return self.os_name == 'linux'

    @property
    def native_platform_tag(self) -> str | None:
        """Return native platform tag used by Claude/OMP installers (e.g. 'linux-x64', 'darwin-arm64')."""
        if self.arch not in {'x64', 'arm64'}:
            return None
        if self.is_mac:
            return f'darwin-{self.arch}'
        if self.is_linux:
            suffix = '-musl' if self.is_musl else ''
            return f'linux-{self.arch}{suffix}'
        if self.is_windows:
            return f'win32-{self.arch}'
        return None


def _detect_arch(os_name: str, env: dict[str, str]) -> str:
    if os_name == 'windows':
        raw = (env.get('PROCESSOR_ARCHITEW6432') or env.get('PROCESSOR_ARCHITECTURE') or py_platform.machine()).upper()
        if raw in {'AMD64', 'X86_64'}:
            return 'x64'
        if raw in {'ARM64', 'AARCH64'}:
            return 'arm64'
        return raw.lower()
    raw = py_platform.machine().lower()
    if os_name == 'mac' and raw in {'x86_64', 'amd64'}:
        try:
            res = subprocess.run(
                ['sysctl', '-in', 'sysctl.proc_translated'],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.stdout.strip() == '1':
                return 'arm64'
        except OSError:
            pass
    if raw in {'x86_64', 'amd64'}:
        return 'x64'
    if raw in {'arm64', 'aarch64'}:
        return 'arm64'
    return raw


def _detect_wsl() -> tuple[bool, str]:
    proc_version = Path('/proc/version')
    try:
        content = proc_version.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False, ''
    if 'microsoft' not in content.lower() and 'wsl' not in content.lower():
        return False, ''
    wsl_exe = shutil.which('wsl.exe')
    if not wsl_exe:
        for pattern in ('/mnt/[a-z]/Windows/System32/wsl.exe', '/mnt/[a-z]/windows/System32/wsl.exe'):
            matches = sorted(Path('/').glob(pattern.lstrip('/')))
            if matches:
                wsl_exe = str(matches[0])
                break
    if not wsl_exe:
        return True, ''
    try:
        res = subprocess.run([wsl_exe, '--version'], capture_output=True, timeout=5, check=False)  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return True, ''
    decoded = res.stdout.decode('utf-16-le', errors='ignore').replace('\x00', '').replace('\r', '')
    if not _WSL_VER_RE.search(decoded):
        decoded = res.stdout.decode('utf-8', errors='ignore').replace('\x00', '').replace('\r', '')
    match = _WSL_VER_RE.search(decoded)
    return True, match.group(0) if match else ''


def _detect_musl() -> bool:
    try:
        res = subprocess.run(['ldd', '--version'], capture_output=True, text=True, timeout=5, check=False)  # noqa: S607
    except (OSError, subprocess.SubprocessError):
        return False
    return 'musl' in f'{res.stdout}\n{res.stderr}'.lower()


def _detect_windows_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return False


def detect_platform(override: str = 'auto', env: dict[str, str] | None = None) -> PlatformInfo:
    """Detect current OS, architecture, WSL, musl, and elevation status."""
    environ = env if env is not None else dict(os.environ)
    if override != 'auto':
        os_name = override
    else:
        sys_name = py_platform.system().lower()
        if sys_name == 'windows':
            os_name = 'windows'
        elif sys_name == 'darwin':
            os_name = 'mac'
        elif sys_name == 'linux':
            os_name = 'linux'
        else:
            raise RuntimeError(f'Unsupported operating system: {py_platform.system()}')
    arch = _detect_arch(os_name, environ)
    is_wsl, wsl_release = _detect_wsl() if os_name == 'linux' else (False, '')
    is_musl = _detect_musl() if os_name == 'linux' else False
    is_admin = (
        _detect_windows_admin() if os_name == 'windows' else (os.geteuid() == 0 if hasattr(os, 'geteuid') else False)
    )
    return PlatformInfo(
        os_name=os_name, arch=arch, is_wsl=is_wsl, wsl_release=wsl_release, is_musl=is_musl, is_admin=is_admin
    )


def _supports_color() -> bool:
    if os.environ.get('NO_COLOR') or os.environ.get('TERM') == 'dumb':
        return False
    return sys.stdout.isatty()


def capture_existing_agent_roots(home: Path, env: dict[str, str]) -> frozenset[Path]:
    """Snapshot which coding-agent config roots already exist before any installers run."""
    candidates = (
        Path(env.get('CLAUDE_CONFIG_DIR') or (home / '.claude')),
        Path(env.get('CODEX_HOME') or (home / '.codex')),
        Path(env.get('GROK_HOME') or (home / '.grok')),
        Path(env.get('XDG_CONFIG_HOME') or (home / '.config')) / 'opencode',
        Path(env.get('PI_CODING_AGENT_DIR') or (home / '.omp' / 'agent')),
        home / '.pi' / 'agent',
        Path(env.get('DSH_HOME') or (home / '.dsh')),
        home / '.gemini',
    )
    return frozenset(p for p in candidates if p.is_dir())


@dataclass
class InstallContext:
    """Shared execution context passed through every installer step."""

    dotfiles_dir: Path
    platform: PlatformInfo
    home: Path = field(default_factory=Path.home)
    env: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    proxy_url: str = 'http://127.0.0.1:7890'
    skip_xcode: bool = False
    set_hostname: str = ''
    use_color: bool = field(default_factory=_supports_color)
    agent_desktop_existing_roots: frozenset[Path] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        """Capture pre-existing agent config roots if not explicitly supplied."""
        if not self.agent_desktop_existing_roots:
            self.agent_desktop_existing_roots = capture_existing_agent_roots(self.home, self.env)

    # --- Logging helpers ---

    def log(self, message: str) -> None:
        """Print an informational step message."""
        prefix = '\033[1;34m==>\033[0m' if self.use_color else '==>'
        print(f'{prefix} {message}', flush=True)

    def warn(self, message: str) -> None:
        """Print a warning message."""
        prefix = '\033[1;33m[warn]\033[0m' if self.use_color else '[warn]'
        print(f'{prefix} {message}', flush=True)

    def err(self, message: str) -> None:
        """Print an error message to stderr."""
        prefix = '\033[1;31m[err]\033[0m' if self.use_color else '[err]'
        print(f'{prefix} {message}', file=sys.stderr, flush=True)

    # --- Path helpers ---

    @property
    def claude_config_dir(self) -> Path:
        """Return Claude Code config directory."""
        return Path(self.env.get('CLAUDE_CONFIG_DIR') or (self.home / '.claude'))

    @property
    def codex_home(self) -> Path:
        """Return Codex home directory."""
        return Path(self.env.get('CODEX_HOME') or (self.home / '.codex'))

    @property
    def grok_home(self) -> Path:
        """Return Grok home directory."""
        return Path(self.env.get('GROK_HOME') or (self.home / '.grok'))

    @property
    def grok_bin_dir(self) -> Path:
        """Return Grok CLI binary directory."""
        return Path(self.env.get('GROK_BIN_DIR') or (self.home / '.grok' / 'bin'))

    @property
    def xdg_config_home(self) -> Path:
        """Return XDG config home."""
        return Path(self.env.get('XDG_CONFIG_HOME') or (self.home / '.config'))

    @property
    def xdg_data_home(self) -> Path:
        """Return XDG data home."""
        return Path(self.env.get('XDG_DATA_HOME') or (self.home / '.local' / 'share'))

    @property
    def omp_agent_dir(self) -> Path:
        """Return OMP agent config directory."""
        return Path(self.env.get('PI_CODING_AGENT_DIR') or (self.home / '.omp' / 'agent'))

    @property
    def default_omp_install_dir(self) -> Path:
        """Return default OMP binary installation directory for the current OS."""
        if self.platform.is_windows:
            local_app_data = Path(self.env.get('LOCALAPPDATA') or (self.home / 'AppData' / 'Local'))
            return local_app_data / 'omp'
        return self.home / '.local' / 'bin'

    @property
    def omp_install_dir(self) -> Path:
        """Return configured OMP binary installation directory."""
        configured = self.env.get('PI_INSTALL_DIR')
        return Path(configured) if configured else self.default_omp_install_dir

    @property
    def dsh_home(self) -> Path:
        """Return DeepSeek Harness home directory."""
        return Path(self.env.get('DSH_HOME') or (self.home / '.dsh'))

    @property
    def local_bin(self) -> Path:
        """Return ~/.local/bin."""
        return self.home / '.local' / 'bin'

    @property
    def cargo_bin(self) -> Path:
        """Return ~/.cargo/bin."""
        return self.home / '.cargo' / 'bin'

    @property
    def zsh_custom_dir(self) -> Path:
        """Return Oh My Zsh installation directory."""
        return Path(self.env.get('ZSH') or (self.home / '.config' / 'zsh' / 'ohmyzsh'))

    @property
    def local_app_data(self) -> Path:
        """Return Windows LOCALAPPDATA directory."""
        return Path(self.env.get('LOCALAPPDATA') or (self.home / 'AppData' / 'Local'))

    @property
    def app_data(self) -> Path:
        """Return Windows APPDATA directory."""
        return Path(self.env.get('APPDATA') or (self.home / 'AppData' / 'Roaming'))
