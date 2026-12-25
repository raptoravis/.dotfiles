"""Apply the RustDesk UDP preference through the installed desktop client."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path


def _paths() -> tuple[Path, Path]:
    home = Path.home()
    if sys.platform == 'win32':
        binary = Path(os.environ['PROGRAMFILES']) / 'RustDesk/RustDesk.exe'
        config = Path(os.environ['APPDATA']) / 'RustDesk/config'
    elif sys.platform == 'darwin':
        binary = Path('/Applications/RustDesk.app/Contents/MacOS/RustDesk')
        config = home / 'Library/Preferences/com.carriez.RustDesk'
    else:
        binary = Path('/usr/bin/rustdesk')
        config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config') / 'rustdesk'
    return binary, config / 'RustDesk2.toml'


def _disabled(config: Path) -> bool:
    # Ubuntu 22.04 ships Python 3.10 without tomllib. Only inspect the generated options table.
    if not config.is_file():
        return False
    in_options = False
    for raw in config.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if line.startswith('['):
            in_options = line == '[options]'
        elif in_options and re.fullmatch(r"""disable-udp\s*=\s*['"]Y['"]""", line):
            return True
    return False


def _command(binary: Path) -> list[str]:
    args = [str(binary), '--option', 'disable-udp', 'Y']
    if sys.platform == 'win32':
        return [
            'powershell.exe',
            '-NoProfile',
            '-NonInteractive',
            '-Command',
            (
                "$ErrorActionPreference = 'Stop'; "
                '$p = Start-Process -FilePath "$env:ProgramFiles\\RustDesk\\RustDesk.exe" '
                "-ArgumentList '--option','disable-udp','Y' -Verb RunAs -Wait -PassThru; exit $p.ExitCode"
            ),
        ]
    if os.geteuid() == 0:
        return args
    # Use sudo -H so RustDesk's root-side config write targets root's home instead of
    # replacing the user's RustDesk2.toml with a root-owned 0600 file (macOS sudo keeps HOME).
    if sys.stdin.isatty():
        return ['/usr/bin/sudo', '-H', *args]
    if (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and Path('/usr/bin/pkexec').is_file():
        return ['/usr/bin/pkexec', '--disable-internal-agent', *args]
    return ['/usr/bin/sudo', '-n', '-H', *args]


def _subprocess_env() -> dict[str, str] | None:
    if sys.platform == 'win32' or os.geteuid() != 0:
        return None
    import pwd

    env = dict(os.environ)
    env['HOME'] = pwd.getpwuid(0).pw_dir
    env.pop('XDG_CONFIG_HOME', None)
    return env


def _report_error(exc: Exception, config: Path) -> None:
    print(f'RustDesk: {exc}', file=sys.stderr)
    if (
        isinstance(exc, PermissionError)
        and sys.platform != 'win32'
        and exc.filename in {str(config), str(config.parent)}
    ):
        print(
            'RustDesk: config may be owned by root from an earlier sudo run. Fix with:\n'
            f'  sudo chown -R "$(id -un):$(id -gn)" {shlex.quote(str(config.parent))}',
            file=sys.stderr,
        )


def disable_udp() -> None:
    """Skip absent clients and already configured hosts, and warn if the service cannot confirm the change."""
    binary, config = _paths()
    try:
        if not binary.is_file() or _disabled(config):
            return
        print('RustDesk: disabling UDP (administrator approval may be required).', flush=True)
        subprocess.run(  # noqa: S603 - fixed installed client and option
            _command(binary), check=True, timeout=120, env=_subprocess_env()
        )
        # RustDesk can exit successfully even if it rejected the option. Allow time for IPC sync.
        for _ in range(20):
            if _disabled(config):
                print('RustDesk: disable-udp=Y confirmed.')
                return
            time.sleep(0.25)
    except (OSError, subprocess.SubprocessError) as exc:
        _report_error(exc, config)
    print('Warning: disable-udp=Y not confirmed. Start RustDesk and retry cargo make deploy.', file=sys.stderr)


if __name__ == '__main__':
    disable_udp()
