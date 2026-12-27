"""Tests for PowerShell environment sanitization and PSGallery module installation."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts.installer import cli, native_installers, platform_windows, shell
from scripts.installer.context import InstallContext, PlatformInfo
from scripts.installer.shell import CmdResult


def _make_win_ctx(tmp_path: Path, *, env: dict[str, str] | None = None) -> InstallContext:
    dotfiles = tmp_path / 'dotfiles'
    (dotfiles / '.dotter').mkdir(parents=True)
    (dotfiles / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')
    home = tmp_path / 'home'
    home.mkdir()
    return InstallContext(
        dotfiles_dir=dotfiles,
        platform=PlatformInfo(os_name='windows', arch='x64', is_wsl=False),
        home=home,
        env=dict(env) if env is not None else {'PATH': ''},
        use_color=False,
    )


def test_scoop_group_warns_on_missing_install_and_failed_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Surface incomplete bootstrap installs even when Scoop returned success."""
    ctx = _make_win_ctx(tmp_path)
    monkeypatch.setattr(platform_windows, 'run_cmd', lambda argv, *a, **kw: CmdResult(int(argv[1] == 'update')))
    platform_windows._install_scoop_group(ctx, 'tools', ('missing', 'existing'), {'existing'})
    output = capsys.readouterr()
    assert 'install did not complete for missing' in output.err + output.out
    assert 'update failed for existing' in output.err + output.out


@pytest.mark.skipif(os.name != 'nt', reason='Windows process-tree timeout regression')
def test_run_cmd_timeout_kills_descendants_holding_output(tmp_path: Path) -> None:
    """A timed command must return and terminate children that inherit its output pipes."""
    pid_file = tmp_path / 'child.pid'
    child_script = tmp_path / 'child.py'
    child_script.write_text('import time\nprint("child started", flush=True)\ntime.sleep(60)\n', encoding='utf-8')
    parent_script = tmp_path / 'parent.py'
    parent_script.write_text(
        'import pathlib, subprocess, sys, time\n'
        f'child = subprocess.Popen([sys.executable, {str(child_script)!r}])\n'
        f'pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n'
        'time.sleep(60)\n',
        encoding='utf-8',
    )
    started = time.monotonic()
    try:
        result = shell.run_cmd([sys.executable, str(parent_script)], timeout=3)
        assert time.monotonic() - started < 12
        assert result.returncode == 124
        assert 'timed out after 3s' in result.stderr
        assert 'child started' in result.stdout
        child_pid = pid_file.read_text()
        inventory = subprocess.run(  # noqa: S603
            [shutil.which('tasklist.exe'), '/FI', f'PID eq {child_pid}', '/FO', 'CSV', '/NH'],
            capture_output=True, text=True, check=False, timeout=5,
        )
        assert f'"{child_pid}"' not in inventory.stdout
    finally:
        if pid_file.exists():
            subprocess.run(  # noqa: S603
                [shutil.which('taskkill.exe'), '/PID', pid_file.read_text(), '/T', '/F'],
                capture_output=True, check=False, timeout=5,
            )


@pytest.mark.skipif(os.name != 'nt', reason='Windows timed subprocess execution')
def test_run_cmd_with_timeout_returns_output_and_accepts_input() -> None:
    """Preserve stdin and captured stdout for successful timed Windows commands."""
    result = shell.run_cmd(
        [sys.executable, '-c', 'print(input().upper())'], input_text='hello\n', timeout=5,
    )
    assert result.ok
    assert result.stdout.strip() == 'HELLO'


def test_run_cmd_strips_inherited_psmodulepath_for_powershell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify run_cmd drops inherited PSModulePath for powershell/pwsh but keeps explicit overrides and non-PS cmds."""
    captured_envs: list[dict[str, str]] = []

    def fake_subprocess_run(_argv: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_envs.append(dict(kwargs['env']))
        return subprocess.CompletedProcess(args=_argv, returncode=0, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', fake_subprocess_run)

    inherited = {
        'PATH': '',
        'PSModulePath': r'C:\Program Files\PowerShell\7\Modules;C:\Program Files\WindowsPowerShell\Modules',
        'KEEP_ME': '1',
    }
    ctx = _make_win_ctx(tmp_path, env=inherited)

    # Inherited PSModulePath is stripped for both powershell and pwsh (bare name or full path).
    for exe in (
        'powershell',
        'pwsh',
        r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
        r'C:\Program Files\PowerShell\7\pwsh.exe',
    ):
        captured_envs.clear()
        res = shell.run_cmd([exe, '-NoProfile', '-Command', 'Write-Output ok'], ctx)
        assert res.ok
        assert not any(k.upper() == 'PSMODULEPATH' for k in captured_envs[0])
        assert captured_envs[0]['KEEP_ME'] == '1'

    # Explicit PSModulePath override via env= is preserved.
    captured_envs.clear()
    res = shell.run_cmd(['powershell', '-NoProfile', '-Command', 'ok'], ctx, env={'PSModulePath': r'C:\Custom\Modules'})
    assert res.ok
    assert captured_envs[0]['PSModulePath'] == r'C:\Custom\Modules'

    # Non-PowerShell commands retain inherited PSModulePath untouched.
    captured_envs.clear()
    res = shell.run_cmd(['git', '--version'], ctx)
    assert res.ok
    assert captured_envs[0]['PSModulePath'] == inherited['PSModulePath']


def test_install_powershell_modules_targets_available_shells(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify PSGallery install runs non-interactively across available PowerShell editions with NuGet bootstrap."""
    ctx = _make_win_ctx(tmp_path)
    calls: list[list[str]] = []

    monkeypatch.setattr(platform_windows, 'cmd_exists', lambda name, *_a, **_k: name in {'powershell', 'pwsh'})
    monkeypatch.setattr(
        platform_windows,
        'run_cmd',
        lambda argv, *_a, **_k: calls.append(list(argv)) or CmdResult(0),
    )

    platform_windows._install_powershell_modules_and_profile(ctx)

    assert [c[0] for c in calls] == ['powershell', 'pwsh']
    for argv in calls:
        assert '-NoProfile' in argv
        assert '-NonInteractive' in argv
        cmd = argv[-1]
        assert 'SecurityProtocolType]::Tls12' in cmd
        assert 'Get-PackageProvider -Name NuGet -ListAvailable' in cmd
        assert '-MinimumVersion 2.8.5.201' in cmd
        assert '-ForceBootstrap' in cmd
        assert '$missing = @(' in cmd


def test_cli_main_strips_inherited_psmodulepath_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify cli.main removes inherited PSModulePath from ctx.env on Windows (covering cmd/scoop wrappers too)."""
    dotfiles = tmp_path / 'dotfiles'
    (dotfiles / '.dotter').mkdir(parents=True)
    (dotfiles / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')

    seen_env: dict[str, str] = {}
    monkeypatch.setenv('PSModulePath', r'C:\Program Files\PowerShell\7\Modules')
    monkeypatch.setattr(cli, 'install_ai_clis_only', lambda ctx: seen_env.update(ctx.env))

    rc = cli.main(['--ai-clis-only', '--platform', 'windows', '--dotfiles-dir', str(dotfiles)], repo_root=dotfiles)
    assert rc == 0
    assert not any(k.upper() == 'PSMODULEPATH' for k in seen_env)


def test_run_ps1_url_prefers_pwsh_with_powershell_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify _run_ps1_url runs downloaded installer scripts via pwsh when available and falls back to powershell."""
    ctx = _make_win_ctx(tmp_path)
    invoked: list[list[str]] = []

    def fake_download(_url: str, dest: Path, **_kwargs: Any) -> Path:
        dest.write_text('Write-Output ok\n', encoding='utf-8')
        return dest

    monkeypatch.setattr(native_installers, 'http_download', fake_download)
    monkeypatch.setattr(
        native_installers,
        'run_cmd',
        lambda argv, *_a, **_k: invoked.append(list(argv)) or CmdResult(0),
    )

    monkeypatch.setattr(shell, 'cmd_exists', lambda name, *_a, **_k: name == 'pwsh')
    assert native_installers._run_ps1_url(ctx, 'https://example.invalid/install.ps1', ['-Binary'], 'omp') is True
    assert invoked[-1][0] == 'pwsh'
    assert invoked[-1][-1] == '-Binary'

    monkeypatch.setattr(shell, 'cmd_exists', lambda *_a, **_k: False)
    assert native_installers._run_ps1_url(ctx, 'https://example.invalid/install.ps1', [], 'omp') is True
    assert invoked[-1][0] == 'powershell'


def test_http_get_bytes_retries_transient_errors_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify HTTP helpers retry transient TLS/network URLErrors and fail immediately on HTTP 404."""
    attempts = {'count': 0}

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            return self._body

    class _FlakyOpener:
        def open(self, _req: Any, timeout: int = 30) -> _FakeResp:
            del timeout
            attempts['count'] += 1
            if attempts['count'] < 3:
                raise urllib.error.URLError('The handshake operation timed out')
            return _FakeResp(b'2.1.341')

    monkeypatch.setattr(shell, '_build_url_opener', lambda _env=None: _FlakyOpener())
    monkeypatch.setattr(shell.time, 'sleep', lambda _s: None)

    assert shell.http_get_bytes('https://example.invalid/latest', retries=3) == b'2.1.341'
    assert attempts['count'] == 3

    # HTTP 404 must not be retried.
    attempts['count'] = 0

    class _NotFoundOpener:
        def open(self, _req: Any, timeout: int = 30) -> _FakeResp:
            del timeout
            attempts['count'] += 1
            raise urllib.error.HTTPError('https://example.invalid/missing', 404, 'Not Found', {}, io.BytesIO(b''))

    monkeypatch.setattr(shell, '_build_url_opener', lambda _env=None: _NotFoundOpener())
    with pytest.raises(urllib.error.HTTPError):
        shell.http_get_bytes('https://example.invalid/missing', retries=3)
    assert attempts['count'] == 1


def _seed_scoop_core(scoop_root: Path, *, with_shim: bool = True) -> Path:
    scoop_ps1 = scoop_root / 'apps' / 'scoop' / 'current' / 'bin' / 'scoop.ps1'
    scoop_ps1.parent.mkdir(parents=True, exist_ok=True)
    scoop_ps1.write_text('# scoop\n', encoding='utf-8')
    if with_shim:
        shim_name = 'scoop.cmd' if os.name == 'nt' else 'scoop'
        shim_path = scoop_root / 'shims' / shim_name
        shim_path.parent.mkdir(parents=True, exist_ok=True)
        shim_path.write_text('@echo off\n', encoding='utf-8')
        if os.name != 'nt':
            shim_path.chmod(0o755)
    return scoop_ps1


def test_ensure_scoop_recovers_existing_install_missing_from_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prepend existing scoop/shims before detection so a stale shell PATH does not rerun get.scoop.sh."""
    ctx = _make_win_ctx(tmp_path, env={'PATH': ''})
    scoop_root = ctx.home / 'scoop'
    _seed_scoop_core(scoop_root, with_shim=True)

    installed_called = False
    updated_paths: list[Path] = []
    cmds: list[list[str]] = []

    def fail_install(_ctx: InstallContext) -> None:
        nonlocal installed_called
        installed_called = True

    monkeypatch.setattr(platform_windows, '_install_scoop', fail_install)
    monkeypatch.setattr(platform_windows, '_update_user_path', lambda _ctx, p, **_k: updated_paths.append(p))
    monkeypatch.setattr(
        platform_windows,
        'run_cmd',
        lambda argv, *_a, **_k: cmds.append(list(argv)) or CmdResult(0, stdout='v0.5.2\n'),
    )
    orig_cmd_exists = platform_windows.cmd_exists
    monkeypatch.setattr(
        platform_windows,
        'cmd_exists',
        lambda name, c=None, **k: True if name == 'git' else orig_cmd_exists(name, c, **k),
    )

    platform_windows._ensure_scoop_and_git(ctx)

    assert installed_called is False
    assert str(scoop_root / 'shims') in ctx.env['PATH'].split(';')
    assert updated_paths == [scoop_root / 'shims']
    assert ['scoop', '--version'] in cmds


def test_ensure_scoop_restores_missing_shim_when_core_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Restore only the scoop shim when scoop.ps1 is intact rather than running get.scoop.sh."""
    ctx = _make_win_ctx(tmp_path, env={'PATH': ''})
    scoop_root = ctx.home / 'scoop'
    scoop_ps1 = _seed_scoop_core(scoop_root, with_shim=False)
    (scoop_root / 'apps' / 'neovim' / 'current').mkdir(parents=True)

    cmds: list[list[str]] = []
    monkeypatch.setattr(platform_windows, '_install_scoop', lambda _ctx: pytest.fail('must not run get.scoop.sh'))
    monkeypatch.setattr(platform_windows, '_update_user_path', lambda *_a, **_k: None)
    monkeypatch.setattr(platform_windows, 'preferred_powershell', lambda _ctx: 'pwsh')
    monkeypatch.setattr(
        platform_windows,
        'run_cmd',
        lambda argv, *_a, **_k: cmds.append(list(argv)) or CmdResult(0),
    )
    orig_cmd_exists = platform_windows.cmd_exists
    monkeypatch.setattr(
        platform_windows,
        'cmd_exists',
        lambda name, c=None, **k: True if name == 'git' else orig_cmd_exists(name, c, **k),
    )

    platform_windows._ensure_scoop_and_git(ctx)

    assert (scoop_root / 'apps' / 'neovim' / 'current').is_dir()
    assert any(c[0] == 'pwsh' and 'shim' in c and str(scoop_ps1) in c for c in cmds)


def test_ensure_scoop_repairs_corrupt_non_empty_dir_preserving_user_apps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repair Scoop core in place when scoop_root contains other installed apps and scoop.ps1 is missing."""
    ctx = _make_win_ctx(tmp_path, env={'PATH': ''})
    scoop_root = ctx.home / 'scoop'
    existing_app = scoop_root / 'apps' / 'neovim' / 'current' / 'nvim.exe'
    existing_app.parent.mkdir(parents=True)
    existing_app.write_text('bin', encoding='utf-8')

    def fake_download(_url: str, dest: Path, **_kwargs: Any) -> Path:
        with zipfile.ZipFile(dest, 'w') as zf:
            zf.writestr('Scoop-master/bin/scoop.ps1', '# restored scoop\n')
        return dest

    cmds: list[list[str]] = []
    monkeypatch.setattr(platform_windows, '_install_scoop', lambda _ctx: pytest.fail('must not run get.scoop.sh'))
    monkeypatch.setattr(platform_windows, 'http_download', fake_download)
    monkeypatch.setattr(platform_windows, '_update_user_path', lambda *_a, **_k: None)
    monkeypatch.setattr(platform_windows, 'preferred_powershell', lambda _ctx: 'pwsh')
    monkeypatch.setattr(
        platform_windows,
        'run_cmd',
        lambda argv, *_a, **_k: cmds.append(list(argv)) or CmdResult(0),
    )
    orig_cmd_exists = platform_windows.cmd_exists
    monkeypatch.setattr(
        platform_windows,
        'cmd_exists',
        lambda name, c=None, **k: True if name == 'git' else orig_cmd_exists(name, c, **k),
    )

    platform_windows._ensure_scoop_and_git(ctx)

    restored_ps1 = scoop_root / 'apps' / 'scoop' / 'current' / 'bin' / 'scoop.ps1'
    assert existing_app.is_file()
    assert restored_ps1.is_file()
    assert any(c[0] == 'pwsh' and 'shim' in c and str(restored_ps1) in c for c in cmds)


def test_ensure_scoop_cleans_partial_dir_without_user_data_before_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clear leftover partial install directories with no user data so get.scoop.sh does not abort."""
    ctx = _make_win_ctx(tmp_path, env={'PATH': ''})
    scoop_root = ctx.home / 'scoop'
    partial_file = scoop_root / 'cache' / 'partial.tmp'
    partial_file.parent.mkdir(parents=True)
    partial_file.write_text('partial', encoding='utf-8')

    install_saw_empty = False

    def fake_install(_ctx: InstallContext) -> None:
        nonlocal install_saw_empty
        install_saw_empty = not platform_windows._dir_is_non_empty(scoop_root)

    monkeypatch.setattr(platform_windows, '_install_scoop', fake_install)
    monkeypatch.setattr(platform_windows, 'run_cmd', lambda *_a, **_k: CmdResult(0))
    orig_cmd_exists = platform_windows.cmd_exists
    monkeypatch.setattr(
        platform_windows,
        'cmd_exists',
        lambda name, c=None, **k: True if name == 'git' else orig_cmd_exists(name, c, **k),
    )

    platform_windows._ensure_scoop_and_git(ctx)

    assert install_saw_empty is True


def test_ensure_scoop_respects_scoop_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Honor custom SCOOP environment variable when detecting an existing Scoop install."""
    custom_root = tmp_path / 'custom-scoop'
    _seed_scoop_core(custom_root, with_shim=True)
    ctx = _make_win_ctx(tmp_path, env={'PATH': '', 'SCOOP': str(custom_root)})

    monkeypatch.setattr(platform_windows, '_install_scoop', lambda _ctx: pytest.fail('must not run get.scoop.sh'))
    monkeypatch.setattr(platform_windows, '_update_user_path', lambda *_a, **_k: None)
    monkeypatch.setattr(platform_windows, 'run_cmd', lambda *_a, **_k: CmdResult(0, stdout='v0.5.2\n'))
    orig_cmd_exists = platform_windows.cmd_exists
    monkeypatch.setattr(
        platform_windows,
        'cmd_exists',
        lambda name, c=None, **k: True if name == 'git' else orig_cmd_exists(name, c, **k),
    )

    platform_windows._ensure_scoop_and_git(ctx)

    assert str(custom_root / 'shims') in ctx.env['PATH'].split(';')

