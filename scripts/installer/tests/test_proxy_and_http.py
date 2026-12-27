"""Tests for session proxy propagation, urllib system-proxy fallback, and mid-stream TLS retries."""

from __future__ import annotations

import http.client
import http.server
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts.installer import cli, shell
from scripts.installer.context import InstallContext, PlatformInfo


def test_scoop_rechecks_default_proxy_without_changing_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Clash can stop and restart between two Scoop downloads."""
    ctx = InstallContext(tmp_path, PlatformInfo('windows', 'x64'), env={'NO_PROXY': 'localhost'})
    ctx.env.update(HTTPS_PROXY=ctx.proxy_url, ALL_PROXY=ctx.proxy_url)
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda url: False)
    monkeypatch.setattr(shell, 'run_cmd', lambda *a: shell.CmdResult(0, ctx.proxy_url + '\n'))
    child = ctx.env.copy()
    shell._refresh_scoop_proxy(ctx, child)
    assert child == {'NO_PROXY': 'localhost,github.com'}
    assert ctx.env['HTTPS_PROXY'] == ctx.proxy_url
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda url: True)
    shell._refresh_scoop_proxy(ctx, child)
    assert child['HTTPS_PROXY'] == ctx.proxy_url
    assert 'github.com' not in child['NO_PROXY']


def test_scoop_preserves_custom_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not bypass custom environment or Git proxy settings."""
    ctx = InstallContext(tmp_path, PlatformInfo('windows', 'x64'), env={})
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda url: False)
    monkeypatch.setattr(shell, 'run_cmd', lambda *a: shell.CmdResult(0, 'http://custom:8000'))
    child = {'HTTPS_PROXY': 'http://custom:8000'}
    shell._refresh_scoop_proxy(ctx, child)
    assert child == {'HTTPS_PROXY': 'http://custom:8000'}
    child.clear()
    shell._refresh_scoop_proxy(ctx, child)
    assert not child


@pytest.mark.parametrize('mode', ['bytes', 'download', 'head'])
def test_http_falls_back_to_curl_after_tls_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Keep proxies and verification when retry exhaustion switches TLS transports."""
    attempts = []
    commands = []
    env = {'PATH': 'test-path', 'HTTPS_PROXY': 'http://127.0.0.1:9000', 'NO_PROXY': 'localhost'}

    class FailedOpener:
        def open(self, *_args: object, **_kwargs: object) -> Any:
            attempts.append(1)
            raise urllib.error.URLError(ssl.SSLEOFError(8, 'unexpected EOF'))

    def curl(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        commands.append(argv)
        assert kwargs['env'] == env
        assert argv[argv.index('--proxy') + 1] == env['HTTPS_PROXY']
        assert '--insecure' not in argv
        assert '-k' not in argv
        assert argv[1] == '--disable'
        if mode == 'download':
            Path(argv[argv.index('--output') + 1]).write_bytes(b'complete')
        payload = b'https://example.invalid/final' if mode == 'head' else b'complete'
        return subprocess.CompletedProcess(argv, 0, payload, b'')

    monkeypatch.setattr(shell, '_build_url_opener', lambda _env=None: FailedOpener())
    monkeypatch.setattr(shell.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(shell.shutil, 'which', lambda *_a, **_k: '/curl')
    monkeypatch.setattr(shell.subprocess, 'run', curl)
    url = 'https://example.invalid/file'
    if mode == 'bytes':
        assert shell.http_get_bytes(url, env=env, retries=2) == b'complete'
    elif mode == 'download':
        dest = tmp_path / 'binary'
        assert shell.http_download(url, dest, env=env, retries=2).read_bytes() == b'complete'
    else:
        assert shell.http_head_final_url(url, env=env, retries=2) == 'https://example.invalid/final'
        assert '--head' in commands[0]
    assert len(attempts) == 2
    assert len(commands) == 1
    assert shell._curl_proxy_args({'NO_PROXY': '*'}, url) == ['--noproxy', '*']


def test_curl_fallback_failure_preserves_both_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report both transports without bypassing certificate failures or HTTP errors."""
    monkeypatch.setattr(shell.shutil, 'which', lambda *_a, **_k: '/curl')
    monkeypatch.setattr(
        shell.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(a[0], 60, b'', b'certificate failed')
    )
    with pytest.raises(OSError, match=r'unexpected EOF.*curl fallback failed.*certificate failed'):
        shell._curl_http(
            'https://example.invalid', timeout=1, headers={}, env={}, original_error=ssl.SSLEOFError(8, 'unexpected EOF')
        )
    monkeypatch.setattr(shell.subprocess, 'run', lambda *a, **k: pytest.fail('Must not retry certificate errors'))
    with pytest.raises(ssl.SSLCertVerificationError):
        shell._curl_http(
            'https://example.invalid', timeout=1, headers={}, env={},
            original_error=ssl.SSLCertVerificationError(1, 'certificate failed'),
        )


def test_build_url_opener_falls_back_to_system_proxy_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify _build_url_opener falls back to OS system proxy when env is unset and disables on NO_PROXY='*'."""
    monkeypatch.setattr(urllib.request, 'getproxies', lambda: {'http': 'http://127.0.0.1:9000', 'https': 'http://127.0.0.1:9000'})

    def _proxies_of(opener: urllib.request.OpenerDirector) -> dict[str, str]:
        handlers = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
        assert len(handlers) <= 1
        return dict(handlers[0].proxies) if handlers else {}

    assert _proxies_of(shell._build_url_opener({'PATH': ''})) == {
        'http': 'http://127.0.0.1:9000',
        'https': 'http://127.0.0.1:9000',
    }
    assert _proxies_of(
        shell._build_url_opener({'Http_Proxy': 'http://127.0.0.1:7890', 'HTTPS_PROXY': 'http://127.0.0.1:7890'})
    ) == {'http': 'http://127.0.0.1:7890', 'https': 'http://127.0.0.1:7890'}
    assert _proxies_of(shell._build_url_opener({'HTTP_PROXY': 'http://127.0.0.1:7890', 'NO_PROXY': '*'})) == {}


def test_configure_session_proxy_env_default_reachable_and_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify default proxy probing injects vars when reachable and strips stale defaults when unreachable."""
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda _url: True)
    win_env: dict[str, str] = {'PATH': ''}
    assert shell.configure_session_proxy_env(win_env, 'http://127.0.0.1:7890', explicit=False, is_windows=True)
    assert win_env['HTTP_PROXY'] == 'http://127.0.0.1:7890'
    assert win_env['HTTPS_PROXY'] == 'http://127.0.0.1:7890'
    assert win_env['ALL_PROXY'] == 'http://127.0.0.1:7890'
    assert win_env['NO_PROXY'] == 'localhost,127.0.0.1'
    assert win_env['NODE_USE_ENV_PROXY'] == '1'
    assert 'http_proxy' not in win_env

    posix_env: dict[str, str] = {'PATH': ''}
    assert shell.configure_session_proxy_env(posix_env, 'http://127.0.0.1:7890', explicit=False, is_windows=False)
    assert posix_env['HTTP_PROXY'] == 'http://127.0.0.1:7890'
    assert posix_env['http_proxy'] == 'http://127.0.0.1:7890'
    assert posix_env['no_proxy'] == 'localhost,127.0.0.1'

    # Unreachable default proxy removes stale 7890 values without forcing NO_PROXY='*'.
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda _url: False)
    stale_env = {
        'HTTP_PROXY': 'http://127.0.0.1:7890',
        'HTTPS_PROXY': 'http://127.0.0.1:7890',
        'NODE_USE_ENV_PROXY': '1',
    }
    assert not shell.configure_session_proxy_env(stale_env, 'http://127.0.0.1:7890', explicit=False, is_windows=True)
    assert 'HTTP_PROXY' not in stale_env
    assert 'HTTPS_PROXY' not in stale_env
    assert 'NODE_USE_ENV_PROXY' not in stale_env
    assert 'NO_PROXY' not in stale_env


def test_configure_session_proxy_env_preserves_custom_and_honors_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify existing custom shell proxies are preserved unless explicitly overridden or disabled."""
    probed: list[str] = []
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda url: probed.append(url) or False)

    custom_env = {'HTTPS_PROXY': 'http://127.0.0.1:10809'}
    assert shell.configure_session_proxy_env(custom_env, 'http://127.0.0.1:7890', explicit=False, is_windows=True)
    assert custom_env['HTTPS_PROXY'] == 'http://127.0.0.1:10809'
    assert custom_env['NODE_USE_ENV_PROXY'] == '1'
    assert custom_env['GLOBAL_AGENT_HTTP_PROXY'] == 'http://127.0.0.1:10809'
    assert custom_env['GLOBAL_AGENT_HTTPS_PROXY'] == 'http://127.0.0.1:10809'
    assert probed == []

    # Explicit non-empty proxy overrides existing values without probing.
    assert shell.configure_session_proxy_env(custom_env, 'http://127.0.0.1:8888', explicit=True, is_windows=True)
    assert custom_env['HTTP_PROXY'] == 'http://127.0.0.1:8888'
    assert custom_env['HTTPS_PROXY'] == 'http://127.0.0.1:8888'
    assert probed == []

    # Explicit empty proxy disables proxies completely including OS system proxy fallback.
    assert not shell.configure_session_proxy_env(custom_env, '', explicit=True, is_windows=True)
    assert 'HTTP_PROXY' not in custom_env
    assert 'HTTPS_PROXY' not in custom_env
    assert custom_env['NO_PROXY'] == '*'


def test_cli_main_propagates_proxy_before_ai_clis_and_windows_bootstrap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify cli.main populates ctx.env proxy vars before running Windows --ai-clis-only or disabling via ''."""
    dotfiles = tmp_path / 'dotfiles'
    (dotfiles / '.dotter').mkdir(parents=True)
    (dotfiles / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')

    seen_env: dict[str, str] = {}
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda _url: True)
    monkeypatch.setattr(cli, 'install_ai_clis_only', lambda ctx: seen_env.update(ctx.env))

    rc = cli.main(['--ai-clis-only', '--platform', 'windows', '--dotfiles-dir', str(dotfiles)], repo_root=dotfiles)
    assert rc == 0
    assert seen_env['HTTP_PROXY'] == 'http://127.0.0.1:7890'
    assert seen_env['HTTPS_PROXY'] == 'http://127.0.0.1:7890'

    seen_env.clear()
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:7890')
    rc = cli.main(
        ['--ai-clis-only', '--platform', 'windows', '--proxy-url', '', '--dotfiles-dir', str(dotfiles)],
        repo_root=dotfiles,
    )
    assert rc == 0
    assert 'HTTPS_PROXY' not in seen_env
    assert seen_env['NO_PROXY'] == '*'


def test_http_retries_midstream_ssl_eof_and_incomplete_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify http_get_bytes and http_download retry mid-stream SSLEOFError/IncompleteRead but not cert errors."""
    attempts = {'count': 0}

    class _FlakyReadResp:
        def __init__(self, fail_exc: BaseException | None, payload: bytes) -> None:
            self._fail_exc = fail_exc
            self._payload = payload
            self._done = False

        def __enter__(self) -> _FlakyReadResp:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self, _size: int = -1) -> bytes:
            if self._fail_exc is not None:
                raise self._fail_exc
            if self._done:
                return b''
            self._done = True
            return self._payload

    class _FlakyOpener:
        def __init__(self, errors: list[BaseException | None]) -> None:
            self._errors = errors

        def open(self, _req: Any, timeout: int = 30) -> _FlakyReadResp:
            del timeout
            idx = attempts['count']
            attempts['count'] += 1
            return _FlakyReadResp(self._errors[idx], b'ok-payload')

    monkeypatch.setattr(shell.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(
        shell,
        '_build_url_opener',
        lambda _env=None: _FlakyOpener(
            [
                ssl.SSLEOFError(8, 'EOF occurred in violation of protocol'),
                http.client.IncompleteRead(b'part', 10),
                None,
            ]
        ),
    )

    dest = tmp_path / 'out.bin'
    shell.http_download('https://example.invalid/file', dest, retries=3)
    assert attempts['count'] == 3
    assert dest.read_bytes() == b'ok-payload'

    # SSL certificate verification errors must never be retried.
    attempts['count'] = 0

    class _CertFailOpener:
        def open(self, _req: Any, timeout: int = 30) -> Any:
            del timeout
            attempts['count'] += 1
            raise urllib.error.URLError(ssl.SSLCertVerificationError(1, 'certificate verify failed'))

    monkeypatch.setattr(shell, '_build_url_opener', lambda _env=None: _CertFailOpener())
    with pytest.raises(urllib.error.URLError):
        shell.http_get_bytes('https://example.invalid/cert', retries=3)
    assert attempts['count'] == 1


def test_http_download_parallel_reassembles_ranges_and_falls_back(tmp_path: Path) -> None:
    """Verify http_download_parallel downloads concurrent 206 ranges accurately and falls back when unsupported."""
    payload = bytes(range(256)) * 2500  # 640,000 bytes (> 2 x 256 KiB)
    range_hits: list[str] = []

    class _RangeHandler(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            self.send_response(200)
            if self.path == '/range.bin':
                self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()

        def do_GET(self) -> None:
            rng = self.headers.get('Range')
            if self.path == '/range.bin' and rng and rng.startswith('bytes='):
                range_hits.append(rng)
                start_s, end_s = rng.removeprefix('bytes=').split('-', 1)
                start, end = int(start_s), int(end_s)
                chunk = payload[start : end + 1]
                self.send_response(206)
                self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
                self.send_header('Content-Length', str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, _fmt: str, *_args: object) -> None:
            return None

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _RangeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        env = {'NO_PROXY': '*'}

        dest_parallel = tmp_path / 'parallel.bin'
        shell.http_download_parallel(
            f'http://127.0.0.1:{port}/range.bin',
            dest_parallel,
            env=env,
            connections=4,
            chunk_size=262_144,
            min_size=1024,
            show_progress=False,
        )
        assert dest_parallel.read_bytes() == payload
        assert len(range_hits) == 3

        # Endpoint without Accept-Ranges falls back seamlessly to single-stream download.
        dest_fallback = tmp_path / 'single.bin'
        shell.http_download_parallel(
            f'http://127.0.0.1:{port}/norange.bin',
            dest_fallback,
            env=env,
            connections=4,
            chunk_size=262_144,
            min_size=1024,
            show_progress=False,
        )
        assert dest_fallback.read_bytes() == payload
    finally:
        server.shutdown()
        server.server_close()


def test_http_download_parallel_retries_expired_redirect_and_caps_chunk_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify parallel range chunks cap socket timeout and retry fallback URL when a signed redirect returns 403."""
    payload = b'x' * 524_288  # 2 x 256 KiB chunks
    seen_timeouts: list[int] = []
    seen_urls: list[str] = []

    class _RangeResp:
        def __init__(self, data: bytes, *, final_url: str, status: int = 206) -> None:
            self._data = data
            self._pos = 0
            self._final_url = final_url
            self.status = status
            self.headers = {'Accept-Ranges': 'bytes', 'Content-Length': str(len(payload))}

        def __enter__(self) -> _RangeResp:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def geturl(self) -> str:
            return self._final_url

        def read(self, size: int = -1) -> bytes:
            if self._pos >= len(self._data):
                return b''
            chunk = self._data[self._pos :] if size < 0 else self._data[self._pos : self._pos + size]
            self._pos += len(chunk)
            return chunk

    class _RedirectOpener:
        def open(self, req: urllib.request.Request, timeout: int = 30) -> _RangeResp:
            if req.get_method() == 'HEAD':
                return _RangeResp(b'', final_url='https://cdn.example.invalid/signed?exp=1', status=200)
            seen_timeouts.append(timeout)
            seen_urls.append(req.full_url)
            if 'cdn.example.invalid' in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
            rng = req.get_header('Range') or ''
            start_s, end_s = rng.removeprefix('bytes=').split('-', 1)
            return _RangeResp(payload[int(start_s) : int(end_s) + 1], final_url=req.full_url, status=206)

    monkeypatch.setattr(shell, '_build_url_opener', lambda _env=None: _RedirectOpener())

    dest = tmp_path / 'redirected.bin'
    shell.http_download_parallel(
        'https://origin.example.invalid/omp.exe',
        dest,
        timeout=300,
        connections=2,
        chunk_size=262_144,
        min_size=1024,
        show_progress=False,
    )
    assert dest.read_bytes() == payload
    assert all(t == shell._PARALLEL_CHUNK_TIMEOUT for t in seen_timeouts)
    assert any('cdn.example.invalid' in u for u in seen_urls)
    assert any('origin.example.invalid' in u for u in seen_urls)
