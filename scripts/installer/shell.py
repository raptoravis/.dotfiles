"""Subprocess execution, PATH manipulation, HTTP downloads, proxy probing, and hashing."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .context import InstallContext


@dataclass(frozen=True)
class CmdResult:
    """Result of an executed external command."""

    returncode: int
    stdout: str = ''
    stderr: str = ''

    @property
    def ok(self) -> bool:
        """Return True when the process exited with status 0."""
        return self.returncode == 0


def _path_key(env: dict[str, str]) -> str:
    for key in env:
        if key.upper() == 'PATH':
            return key
    return 'PATH'


def get_env_path(env: dict[str, str]) -> str:
    """Return the PATH string from an environment mapping (case-insensitive on Windows)."""
    return env.get(_path_key(env), '')


def set_env_path(env: dict[str, str], value: str) -> None:
    """Set PATH in an environment mapping and mirror it into os.environ when relevant."""
    key = _path_key(env)
    env[key] = value
    if key != 'PATH' and 'PATH' in env:
        env['PATH'] = value


def normalize_path_entry(entry: str, *, windows: bool = False) -> str:
    """Trim whitespace, expand env vars, and strip trailing path separators."""
    if not entry:
        return ''
    expanded = os.path.expandvars(entry.strip())
    return expanded.rstrip('\\/') if windows else expanded.rstrip('/')


def move_path_entry_to_front(path_value: str, entry: str, *, windows: bool = False) -> str:
    """Move or prepend a directory to the front of a PATH string without duplicates."""
    sep = ';' if windows else ':'
    target_norm = normalize_path_entry(entry, windows=windows)
    if not target_norm:
        return path_value
    parts = [p for p in path_value.split(sep) if p.strip()]
    kept = [
        p
        for p in parts
        if (
            normalize_path_entry(p, windows=windows).lower() != target_norm.lower()
            if windows
            else normalize_path_entry(p, windows=windows) != target_norm
        )
    ]
    return sep.join([entry, *kept])


def prepend_path(ctx: InstallContext, directory: Path, *, require_exists: bool = False) -> None:
    """Prepend a directory to ctx.env PATH (and os.environ PATH)."""
    if require_exists and not directory.is_dir():
        return
    current = get_env_path(ctx.env)
    updated = move_path_entry_to_front(current, str(directory), windows=ctx.platform.is_windows)
    set_env_path(ctx.env, updated)


def which(cmd: str, ctx: InstallContext | None = None, *, local_only: bool = False) -> str | None:
    """Locate an executable on PATH, optionally excluding WSL Windows-interop paths (/mnt/*, //*)."""
    path_str = get_env_path(ctx.env) if ctx is not None else os.environ.get('PATH', '')
    found = shutil.which(cmd, path=path_str)
    if not found:
        return None
    if local_only and ctx is not None and ctx.platform.is_wsl and (found.startswith(('/mnt/', '//'))):
        return None
    return found


def cmd_exists(cmd: str, ctx: InstallContext | None = None, *, local_only: bool = False) -> bool:
    """Return True if an executable exists on PATH."""
    return which(cmd, ctx, local_only=local_only) is not None


def preferred_powershell(ctx: InstallContext | None = None) -> str:
    """Return ``pwsh`` when PowerShell 7+ is on PATH, falling back to Windows PowerShell 5.1.

    PowerShell 7 uses .NET ``HttpClient`` (honoring ``HTTP_PROXY``/``HTTPS_PROXY`` and TLS 1.3),
    avoiding Windows PowerShell 5.1 ``Invoke-WebRequest`` proxy/TLS EOF failures on large downloads.
    """
    return 'pwsh' if cmd_exists('pwsh', ctx) else 'powershell'


_POWERSHELL_EXES = frozenset({'powershell', 'powershell.exe', 'pwsh', 'pwsh.exe'})


def _sanitize_powershell_env(
    argv: list[str] | str, run_env: dict[str, str], explicit_env: dict[str, str] | None
) -> None:
    """Drop inherited PSModulePath when spawning Windows PowerShell or pwsh.

    When Python is launched from PowerShell 7 (``pwsh``), ``os.environ`` carries PowerShell 7's
    ``PSModulePath`` (containing .NET Core binary modules such as ``PackageManagement`` ahead of
    Windows PowerShell's modules). Inheriting that value into ``powershell.exe`` breaks Windows
    PowerShell 5.1 module auto-loading (e.g. ``Get-PackageProvider`` fails with
    ``CommandNotFoundException``). Unsetting ``PSModulePath`` lets each PowerShell edition build
    its own native module path unless the caller explicitly sets it via ``env``.
    """
    if not isinstance(argv, list) or not argv:
        return
    exe_name = argv[0].replace('\\', '/').rsplit('/', 1)[-1].lower()
    if exe_name not in _POWERSHELL_EXES:
        return
    if explicit_env and any(k.upper() == 'PSMODULEPATH' for k in explicit_env):
        return
    for key in [k for k in run_env if k.upper() == 'PSMODULEPATH']:
        del run_env[key]


def _resolve_windows_argv(argv: list[str], env: dict[str, str]) -> list[str]:
    if not argv:
        return argv
    exe = argv[0]
    resolved = exe if Path(exe).is_absolute() else (shutil.which(exe, path=get_env_path(env)) or exe)
    if resolved.lower().endswith(('.cmd', '.bat')):
        return ['cmd.exe', '/c', resolved, *argv[1:]]
    return [resolved, *argv[1:]]


def run_cmd(
    argv: list[str],
    ctx: InstallContext | None = None,
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    capture: bool = True,
    input_text: str | None = None,
    timeout: int | None = None,
    shell: bool = False,
) -> CmdResult:
    """Execute a subprocess safely and return a CmdResult without raising on non-zero exit."""
    run_env = dict(ctx.env if ctx is not None else os.environ)
    if env:
        run_env.update(env)
    effective_argv: list[str] | str = argv
    if not shell and os.name == 'nt':
        effective_argv = _resolve_windows_argv(argv, run_env)
    elif shell:
        effective_argv = argv[0] if len(argv) == 1 else ' '.join(argv)
    if not shell:
        _sanitize_powershell_env(effective_argv, run_env, env)
    try:
        completed = subprocess.run(  # noqa: S603
            effective_argv,
            cwd=str(cwd) if cwd is not None else None,
            env=run_env,
            capture_output=capture,
            text=True,
            encoding='utf-8',
            errors='replace',
            input=input_text,
            timeout=timeout,
            shell=shell,
            check=False,
        )
        return CmdResult(completed.returncode, completed.stdout or '', completed.stderr or '')
    except (OSError, subprocess.SubprocessError) as exc:
        return CmdResult(127, '', str(exc))


def is_proxy_reachable(proxy_url: str, timeout: float = 1.0) -> bool:
    """Return True if the host:port in proxy_url accepts a TCP connection."""
    if not proxy_url:
        return False
    parsed = urlparse(proxy_url if '://' in proxy_url else f'http://{proxy_url}')
    host = parsed.hostname or '127.0.0.1'
    port = parsed.port or 7890
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _build_url_opener(env: dict[str, str] | None = None) -> urllib.request.OpenerDirector:
    proxies: dict[str, str] = {}
    source = env if env is not None else os.environ
    for scheme in ('http', 'https'):
        val = source.get(f'{scheme}_proxy') or source.get(f'{scheme.upper()}_PROXY')
        if val:
            proxies[scheme] = val
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))


def _should_retry_http_error(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code == 429
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError))


def http_get_bytes(
    url: str,
    *,
    timeout: int = 30,
    headers: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
    retries: int = 3,
) -> bytes:
    """Fetch raw bytes from an HTTP(S) URL with retry on transient network/TLS errors."""
    req_headers = {'User-Agent': 'dotfiles-installer'}
    if headers:
        req_headers.update(headers)
    opener = _build_url_opener(env)
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, headers=req_headers)  # noqa: S310
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt >= attempts or not _should_retry_http_error(exc):
                raise
            time.sleep(float(attempt))
    raise AssertionError('unreachable')


def http_get_text(
    url: str, *, timeout: int = 30, headers: dict[str, str] | None = None, env: dict[str, str] | None = None
) -> str:
    """Fetch UTF-8 text from an HTTP(S) URL."""
    return http_get_bytes(url, timeout=timeout, headers=headers, env=env).decode('utf-8-sig')


def http_get_json(
    url: str, *, timeout: int = 30, headers: dict[str, str] | None = None, env: dict[str, str] | None = None
) -> Any:
    """Fetch and parse JSON from an HTTP(S) URL."""
    return json.loads(http_get_text(url, timeout=timeout, headers=headers, env=env))


def http_download(
    url: str,
    dest: Path,
    *,
    timeout: int = 120,
    headers: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
    retries: int = 3,
) -> Path:
    """Download an HTTP(S) URL directly to a destination file with retry on transient errors."""
    req_headers = {'User-Agent': 'dotfiles-installer'}
    if headers:
        req_headers.update(headers)
    dest.parent.mkdir(parents=True, exist_ok=True)
    opener = _build_url_opener(env)
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, headers=req_headers)  # noqa: S310
        try:
            with opener.open(req, timeout=timeout) as resp, dest.open('wb') as out:
                shutil.copyfileobj(resp, out)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt >= attempts or not _should_retry_http_error(exc):
                raise
            time.sleep(float(attempt))
        else:
            return dest
    raise AssertionError('unreachable')


def http_head_final_url(
    url: str,
    *,
    timeout: int = 30,
    headers: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
    retries: int = 3,
) -> str:
    """Issue a HEAD request and return the final redirected URL with retry on transient errors."""
    req_headers = {'User-Agent': 'dotfiles-installer'}
    if headers:
        req_headers.update(headers)
    opener = _build_url_opener(env)
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, headers=req_headers, method='HEAD')  # noqa: S310
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.geturl()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt >= attempts or not _should_retry_http_error(exc):
                raise
            time.sleep(float(attempt))
    raise AssertionError('unreachable')


def sha256_file(path: Path) -> str:
    """Compute uppercase hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest().upper()


def sha512_base64_file(path: Path) -> str:
    """Compute base64-encoded SHA-512 of a file (matching electron-builder update feeds)."""
    digest = hashlib.sha512()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(65536), b''):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode('ascii')
