"""Subprocess execution, PATH manipulation, HTTP downloads, proxy probing, and hashing."""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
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


def _communicate_windows_timed(
    proc: subprocess.Popen[str], *, input_text: str | None, timeout: int, argv: list[str]
) -> CmdResult:
    """Bound execution and pipe draining, including descendants of Windows CLI wrappers."""
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=timeout)
        return CmdResult(proc.returncode, stdout or '', stderr or '')
    except subprocess.TimeoutExpired:
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(  # noqa: S603
                [shutil.which('taskkill.exe') or 'taskkill.exe', '/PID', str(proc.pid), '/T', '/F'],
                capture_output=True,
                timeout=5,
                check=False,
            )
        if proc.poll() is None:
            proc.kill()
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout, stderr = '', ''
        return CmdResult(124, stdout or '', f'{stderr or ""}\nCommand timed out after {timeout}s: {argv}')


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
    if ctx and ctx.platform.is_windows and argv[0] == 'scoop' and not ctx.proxy_explicit:
        _refresh_scoop_proxy(ctx, run_env)
    effective_argv: list[str] | str = argv
    if not shell and os.name == 'nt':
        effective_argv = _resolve_windows_argv(argv, run_env)
    elif shell:
        effective_argv = argv[0] if len(argv) == 1 else ' '.join(argv)
    if not shell:
        _sanitize_powershell_env(effective_argv, run_env, env)
    try:
        if os.name == 'nt' and timeout is not None:
            # subprocess.run kills only cmd.exe on timeout, then can wait forever
            # for npm/CLI descendants that still hold its captured output pipes.
            proc = subprocess.Popen(  # noqa: S603
                effective_argv,
                cwd=str(cwd) if cwd is not None else None,
                env=run_env,
                stdin=subprocess.PIPE if input_text is not None else None,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
                text=True,
                encoding='utf-8',
                errors='replace',
                shell=shell,
            )
            return _communicate_windows_timed(proc, input_text=input_text, timeout=timeout, argv=argv)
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


_PROXY_ENV_NAMES = (
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'ALL_PROXY',
    'GLOBAL_AGENT_HTTP_PROXY',
    'GLOBAL_AGENT_HTTPS_PROXY',
)
_PROXY_CLEANUP_NAMES = (*_PROXY_ENV_NAMES, 'NODE_USE_ENV_PROXY')
_NO_PROXY_ENV_NAMES = ('NO_PROXY', 'GLOBAL_AGENT_NO_PROXY')
_HTTP_RETRYABLE_EXCEPTIONS = (
    urllib.error.URLError,
    TimeoutError,
    ConnectionError,
    ssl.SSLError,
    http.client.HTTPException,
)


def _env_get_ci(source: dict[str, str], name: str) -> str:
    """Read an environment variable preferring exact/lowercase/uppercase then case-insensitive match."""
    lower = name.lower()
    upper = name.upper()
    if source.get(lower):
        return source[lower]
    if source.get(upper):
        return source[upper]
    for key, val in source.items():
        if key.upper() == upper and val:
            return val
    return ''


def _env_delete_ci(env: dict[str, str], names: tuple[str, ...]) -> None:
    targets = {n.upper() for n in names}
    for key in [k for k in env if k.upper() in targets]:
        del env[key]


def environment_proxy(env: dict[str, str]) -> str:
    """Return the proxy already selected by the caller, in bootstrap priority order."""
    return _env_get_ci(env, 'https_proxy') or _env_get_ci(env, 'http_proxy') or _env_get_ci(env, 'all_proxy')


def apt_get_command(ctx: InstallContext) -> list[str]:
    """Override persistent APT proxies for this invocation only when direct access was selected."""
    if ctx.proxy_explicit and not ctx.proxy_url:
        return ['apt-get', '-o', 'Acquire::http::Proxy=DIRECT', '-o', 'Acquire::https::Proxy=DIRECT']
    return ['apt-get']


def _apply_proxy_vars(env: dict[str, str], proxy_url: str, *, is_windows: bool) -> None:
    _env_delete_ci(env, (*_PROXY_CLEANUP_NAMES, *_NO_PROXY_ENV_NAMES))
    for name in _PROXY_ENV_NAMES:
        env[name] = proxy_url
    env['NODE_USE_ENV_PROXY'] = '1'
    env['NO_PROXY'] = 'localhost,127.0.0.1'
    env['GLOBAL_AGENT_NO_PROXY'] = 'localhost,127.0.0.1'
    if not is_windows:
        for name in ('http_proxy', 'https_proxy', 'all_proxy'):
            env[name] = proxy_url
        env['no_proxy'] = 'localhost,127.0.0.1'


def configure_session_proxy_env(
    env: dict[str, str], proxy_url: str, *, explicit: bool = False, is_windows: bool = False
) -> bool:
    """Populate or sanitize proxy environment variables for the current installer session.

    Returns True when an active proxy is configured in ``env`` after normalization.
    """
    if explicit:
        if not proxy_url:
            _env_delete_ci(env, (*_PROXY_CLEANUP_NAMES, *_NO_PROXY_ENV_NAMES))
            env['NO_PROXY'] = '*'
            if not is_windows:
                env['no_proxy'] = '*'
            return False
        _apply_proxy_vars(env, proxy_url, is_windows=is_windows)
        return True

    existing = environment_proxy(env)
    if existing and existing != proxy_url:
        # Preserve per-protocol endpoints while enabling Node/global-agent consumers too.
        env.setdefault('NODE_USE_ENV_PROXY', '1')
        env.setdefault('GLOBAL_AGENT_HTTP_PROXY', _env_get_ci(env, 'http_proxy') or existing)
        env.setdefault('GLOBAL_AGENT_HTTPS_PROXY', existing)
        return True

    if proxy_url and is_proxy_reachable(proxy_url):
        _apply_proxy_vars(env, proxy_url, is_windows=is_windows)
        return True

    if proxy_url:
        removed = False
        proxy_targets = {n.upper() for n in _PROXY_ENV_NAMES}
        for key in [k for k in env if k.upper() in proxy_targets and env[k] == proxy_url]:
            del env[key]
            removed = True
        if removed:
            _env_delete_ci(env, ('NODE_USE_ENV_PROXY',))
    return False


def _refresh_scoop_proxy(ctx: InstallContext, env: dict[str, str]) -> None:
    """Recheck the auto-detected proxy on each Scoop invocation during long Windows installs."""
    proxy = ctx.proxy_url
    if not proxy or any(_env_get_ci(env, name) not in ('', proxy) for name in _PROXY_ENV_NAMES):
        return
    if configure_session_proxy_env(env, proxy, is_windows=True):
        return
    # Git can still inherit the same dead endpoint from ~/.gitconfig. Limit the
    # exception to GitHub in this child, without changing the user's Git settings.
    git_proxy = run_cmd(['git', 'config', '--get-urlmatch', 'http.proxy', 'https://github.com/'], ctx)
    if git_proxy.ok and git_proxy.stdout.strip().rstrip('/') == proxy.rstrip('/'):
        exclusions = _env_get_ci(env, 'NO_PROXY')
        _env_delete_ci(env, ('NO_PROXY',))
        env['NO_PROXY'] = ','.join(filter(None, (exclusions, 'github.com')))
        ctx.warn('Local proxy unavailable, trying GitHub directly for this Scoop command')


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


def is_socks5_proxy(proxy_url: str, timeout: float = 1.0) -> bool:
    """Return True if the proxy at proxy_url completes a no-auth SOCKS5 greeting (e.g. Clash mixed-port)."""
    if not proxy_url:
        return False
    parsed = urlparse(proxy_url if '://' in proxy_url else f'http://{proxy_url}')
    host = parsed.hostname or '127.0.0.1'
    port = parsed.port or 7890
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b'\x05\x01\x00')
            return sock.recv(2) == b'\x05\x00'
    except OSError:
        return False


def _build_url_opener(env: dict[str, str] | None = None) -> urllib.request.OpenerDirector:
    source = env if env is not None else dict(os.environ)
    if _env_get_ci(source, 'no_proxy').strip() == '*':
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proxies: dict[str, str] = {}
    for scheme in ('http', 'https'):
        val = _env_get_ci(source, f'{scheme}_proxy')
        if val:
            proxies[scheme] = val
    # Pass None (not {}) when env has no proxy vars so urllib falls back to OS system proxy settings.
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies or None))


def _should_retry_http_error(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code == 429
    if isinstance(exc, ssl.SSLCertVerificationError):
        return False
    if isinstance(exc, urllib.error.URLError):
        return not isinstance(exc.reason, ssl.SSLCertVerificationError)
    return isinstance(
        exc,
        (TimeoutError, ConnectionError, ssl.SSLError, http.client.IncompleteRead, http.client.RemoteDisconnected),
    )


def _curl_proxy_args(source: dict[str, str], url: str) -> list[str]:
    if _env_get_ci(source, 'no_proxy') == '*':
        return ['--noproxy', '*']
    scheme = urlparse(url).scheme
    proxy = _env_get_ci(source, f'{scheme}_proxy') or urllib.request.getproxies().get(scheme, '')
    args = ['--proxy', proxy] if proxy else []
    if no_proxy := _env_get_ci(source, 'no_proxy'):
        args += ['--noproxy', no_proxy]
    return args


def _curl_http(
    url: str,
    *,
    timeout: int,
    headers: dict[str, str],
    env: dict[str, str] | None,
    original_error: BaseException,
    dest: Path | None = None,
    head: bool = False,
) -> bytes:
    """Use an independent TLS stack after retryable transport failures, retaining certificate checks."""
    source = dict(env if env is not None else os.environ)
    curl = shutil.which('curl.exe' if os.name == 'nt' else 'curl', path=get_env_path(source))
    if not curl or isinstance(original_error, urllib.error.HTTPError) or not _should_retry_http_error(original_error):
        raise original_error
    argv = [curl, '--disable', '--fail', '--silent', '--show-error', '--location', '--max-time', str(timeout)]
    argv += _curl_proxy_args(source, url)
    for name, value in headers.items():
        argv += ['--header', f'{name}: {value}']
    if head:
        argv += ['--head', '--output', os.devnull, '--write-out', '%{url_effective}']
    elif dest is not None:
        argv += ['--output', str(dest)]
    argv += ['--url', url]
    try:
        result = subprocess.run(  # noqa: S603
            argv, env=source, capture_output=True, timeout=timeout + 5, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f'HTTP transport failed: {original_error}; curl fallback failed: {exc}') from exc
    if result.returncode:
        detail = result.stderr.decode('utf-8', errors='replace').strip()
        raise OSError(f'HTTP transport failed: {original_error}; curl fallback failed ({result.returncode}): {detail}')
    return result.stdout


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
        except _HTTP_RETRYABLE_EXCEPTIONS as exc:
            if not _should_retry_http_error(exc):
                raise
            if attempt >= attempts:
                return _curl_http(url, timeout=timeout, headers=req_headers, env=env, original_error=exc)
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
        except _HTTP_RETRYABLE_EXCEPTIONS as exc:
            if not _should_retry_http_error(exc):
                raise
            if attempt >= attempts:
                _curl_http(url, timeout=timeout, headers=req_headers, env=env, original_error=exc, dest=dest)
                return dest
            time.sleep(float(attempt))
        else:
            return dest
    raise AssertionError('unreachable')


_PARALLEL_MIN_SIZE = 4 * 1024 * 1024
_PARALLEL_CHUNK_SIZE = 4 * 1024 * 1024
_PARALLEL_READ_BLOCK = 262_144
_PARALLEL_CHUNK_TIMEOUT = 30
_REDIRECT_EXPIRED_STATUSES = frozenset({401, 403, 404, 410})


def _probe_range_download(
    opener: urllib.request.OpenerDirector,
    url: str,
    req_headers: dict[str, str],
    timeout: int,
    min_size: int,
) -> tuple[str, int] | None:
    req = urllib.request.Request(url, headers=req_headers, method='HEAD')  # noqa: S310
    try:
        with opener.open(req, timeout=min(timeout, 30)) as resp:
            accept_ranges = (resp.headers.get('Accept-Ranges') or '').lower()
            raw_len = (resp.headers.get('Content-Length') or '').strip()
            if accept_ranges != 'bytes' or not raw_len.isdigit():
                return None
            total = int(raw_len)
            if total < min_size:
                return None
            return resp.geturl(), total
    except _HTTP_RETRYABLE_EXCEPTIONS:
        return None


class _DownloadProgress:
    def __init__(self, total: int, *, enabled: bool) -> None:
        self._total = total
        self._enabled = enabled
        self._done = 0
        self._start = time.monotonic()
        self._last_print = 0.0
        self._last_bucket = -1
        self._isatty = sys.stdout.isatty()
        self._printed_tty = False

    def add(self, delta: int) -> None:
        self._done = max(0, self._done + delta)
        if not self._enabled:
            return
        now = time.monotonic()
        if self._isatty:
            if self._done < self._total and now - self._last_print < 0.4:
                return
            self._last_print = now
            self._printed_tty = True
            print(f'\r{self._line(now)}', end='', flush=True)
            return
        bucket = int(self._done * 10 // self._total) if self._total else 10
        if bucket > self._last_bucket:
            self._last_bucket = bucket
            print(self._line(now), flush=True)

    def finish(self) -> None:
        if self._enabled and self._printed_tty:
            print(f'\r{self._line(time.monotonic())}', flush=True)

    def _line(self, now: float) -> str:
        elapsed = max(now - self._start, 0.001)
        mb = 1024 * 1024
        pct = min(100, int(self._done * 100 // self._total)) if self._total else 100
        speed = (self._done / mb) / elapsed
        return f'  {self._done / mb:.1f} / {self._total / mb:.1f} MB ({pct:3d}%) - {speed:.2f} MB/s'


def _should_retry_range_chunk_error(exc: BaseException, *, using_redirect: bool) -> bool:
    if _should_retry_http_error(exc):
        return True
    return (
        using_redirect
        and isinstance(exc, urllib.error.HTTPError)
        and exc.code in _REDIRECT_EXPIRED_STATUSES
    )


def _stream_range_response(
    resp: Any,
    start: int,
    expected: int,
    *,
    out: BinaryIO,
    write_lock: threading.Lock,
    progress: _DownloadProgress,
    written_out: list[int],
    cancel_event: threading.Event,
) -> None:
    status = getattr(resp, 'status', None)
    if status is None and hasattr(resp, 'getcode'):
        status = resp.getcode()
    if status != 206:
        raise OSError(f'Range request returned HTTP {status} instead of 206')
    offset = start
    while not cancel_event.is_set() and (block := resp.read(_PARALLEL_READ_BLOCK)):
        with write_lock:
            out.seek(offset)
            out.write(block)
            progress.add(len(block))
        offset += len(block)
        written_out[0] += len(block)
    if not cancel_event.is_set() and written_out[0] != expected:
        raise http.client.IncompleteRead(b'', expected - written_out[0])


def _download_range_chunk(
    opener: urllib.request.OpenerDirector,
    primary_url: str,
    fallback_url: str,
    start: int,
    end: int,
    *,
    out: BinaryIO,
    write_lock: threading.Lock,
    progress: _DownloadProgress,
    req_headers: dict[str, str],
    timeout: int,
    retries: int,
    cancel_event: threading.Event,
) -> None:
    expected = end - start + 1
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        if cancel_event.is_set():
            return
        target_url = primary_url if attempt == 1 else fallback_url
        req = urllib.request.Request(target_url, headers={**req_headers, 'Range': f'bytes={start}-{end}'})  # noqa: S310
        written_out = [0]
        try:
            with opener.open(req, timeout=timeout) as resp:
                _stream_range_response(
                    resp,
                    start,
                    expected,
                    out=out,
                    write_lock=write_lock,
                    progress=progress,
                    written_out=written_out,
                    cancel_event=cancel_event,
                )
        except _HTTP_RETRYABLE_EXCEPTIONS as exc:
            if written_out[0]:
                with write_lock:
                    progress.add(-written_out[0])
            if cancel_event.is_set():
                return
            if not _should_retry_range_chunk_error(exc, using_redirect=target_url != fallback_url) or attempt >= attempts:
                raise
            cancel_event.wait(float(attempt))
        else:
            return


def http_download_parallel(
    url: str,
    dest: Path,
    *,
    timeout: int = 120,
    headers: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
    retries: int = 3,
    connections: int = 8,
    chunk_size: int = _PARALLEL_CHUNK_SIZE,
    min_size: int = _PARALLEL_MIN_SIZE,
    show_progress: bool = True,
) -> Path:
    """Download a large HTTP(S) file using parallel Range requests, falling back to single-stream download."""
    if connections <= 1:
        return http_download(url, dest, timeout=timeout, headers=headers, env=env, retries=retries)

    req_headers = {'User-Agent': 'dotfiles-installer'}
    if headers:
        req_headers.update(headers)
    opener = _build_url_opener(env)
    probed = _probe_range_download(opener, url, req_headers, timeout, min_size)
    if probed is None:
        return http_download(url, dest, timeout=timeout, headers=headers, env=env, retries=retries)

    final_url, total = probed
    step = max(chunk_size, 262_144)
    ranges = [(pos, min(pos + step - 1, total - 1)) for pos in range(0, total, step)]
    workers = min(connections, len(ranges))
    chunk_timeout = min(timeout, _PARALLEL_CHUNK_TIMEOUT)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_lock = threading.Lock()
    cancel_event = threading.Event()
    progress = _DownloadProgress(total, enabled=show_progress)

    try:
        with dest.open('wb') as init_f:
            init_f.truncate(total)
        with dest.open('r+b') as out:
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
            try:
                futures = [
                    pool.submit(
                        _download_range_chunk,
                        opener,
                        final_url,
                        url,
                        start,
                        end,
                        out=out,
                        write_lock=write_lock,
                        progress=progress,
                        req_headers=req_headers,
                        timeout=chunk_timeout,
                        retries=retries,
                        cancel_event=cancel_event,
                    )
                    for start, end in ranges
                ]
                for fut in concurrent.futures.as_completed(futures):
                    fut.result()
            except Exception:
                cancel_event.set()
                raise
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        progress.finish()
    except Exception as exc:
        dest.unlink(missing_ok=True)
        if isinstance(exc, ssl.SSLCertVerificationError) or (
            isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ssl.SSLCertVerificationError)
        ):
            raise
        return http_download(url, dest, timeout=timeout, headers=headers, env=env, retries=retries)
    return dest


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
        except _HTTP_RETRYABLE_EXCEPTIONS as exc:
            if not _should_retry_http_error(exc):
                raise
            if attempt >= attempts:
                return _curl_http(
                    url, timeout=timeout, headers=req_headers, env=env, original_error=exc, head=True
                ).decode('utf-8').strip()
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
