"""Tests for session proxy propagation, urllib system-proxy fallback, and mid-stream TLS retries."""

from __future__ import annotations

import http.client
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts.installer import cli, shell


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
    assert custom_env == {'HTTPS_PROXY': 'http://127.0.0.1:10809'}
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
