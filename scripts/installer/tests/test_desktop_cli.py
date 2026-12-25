"""Tests for platform defaults and explicit desktop app restoration."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.installer import cli
from scripts.installer.context import InstallContext, PlatformInfo


@pytest.fixture
def desktop_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    """Isolate CLI dispatch from all actual setup, downloads, and installation."""
    (tmp_path / '.dotter').mkdir()
    (tmp_path / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')
    calls = []
    monkeypatch.setattr(cli, 'os', SimpleNamespace(name='nt', environ={}))
    monkeypatch.setattr(cli, 'detect_platform', lambda **kwargs: PlatformInfo(os_name='windows', arch='x64'))
    monkeypatch.setattr(cli, 'configure_session_proxy_env', lambda *args, **kwargs: False)

    def bootstrap(ctx: InstallContext) -> int:
        calls.append('bootstrap')
        return 0

    def restore(ctx: InstallContext, *, dry_run: bool, download_only: bool, app_ids: list[str]) -> int:
        if app_ids:
            assert not dry_run
            assert not download_only
            calls.extend(app_ids)
        else:
            calls.append('preview' if dry_run else 'download' if download_only else 'desktop')
        return 0

    def scan(ctx: InstallContext) -> int:
        calls.append('scan')
        return 0

    monkeypatch.setattr(cli, 'run_windows_install', bootstrap)
    monkeypatch.setattr(cli, 'restore_apps', restore)
    monkeypatch.setattr(cli, 'scan_apps', scan)
    return tmp_path, calls


@pytest.mark.parametrize(
    ('argv', 'expected'),
    [
        ([], ['bootstrap', 'desktop']),
        (['--no-init'], ['bootstrap']),
        (['--rustdesk-only'], ['rustdesk']),
        (['--desktop-apps-only'], ['desktop']),
        (['--desktop-apps-only', '--app', 'orca'], ['orca']),
        (['--desktop-apps-only', '--dry-run'], ['preview']),
        (['--desktop-apps-only', '--download-only'], ['download']),
        (['--scan-desktop-apps'], ['scan']),
    ],
)
def test_windows_desktop_modes(
    desktop_cli: tuple[Path, list[str]], argv: list[str], expected: list[str]
) -> None:
    """Run full desktop restoration by default and skip it with --no-init."""
    root, calls = desktop_cli
    assert cli.main(argv, repo_root=root) == 0
    assert calls == expected


@pytest.mark.parametrize(
    'argv',
    [
        ['--init'],
        ['--no-init', '--ai-clis-only'],
        ['--no-init', '--uninstallagents'],
        ['--no-init', '--scan-desktop-apps'],
        ['--no-init', '--desktop-apps-only'],
        ['--no-init', '--dry-run'],
        ['--dry-run'],
        ['--app', 'orca'],
        ['--rustdesk-only', '--no-init'],
        ['--cua-only', '--no-init'],
        ['--cua-only', '--uninstallagents'],
        ['--cua-only', '--ai-clis-only'],
        ['--cua-only', '--desktop-apps-only', '--dry-run'],
    ],
)
def test_invalid_init_modes_have_no_side_effects(desktop_cli: tuple[Path, list[str]], argv: list[str]) -> None:
    """Reject removed --init and conflicting flags before any setup runs."""
    root, calls = desktop_cli
    with pytest.raises(SystemExit, match='2'):
        cli.main(argv, repo_root=root)
    assert calls == []


@pytest.mark.parametrize('argv', [[], ['--no-init']])
def test_failed_bootstrap_does_not_start_desktop_install(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    """Stop initialization before desktop restoration if the platform setup fails."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'run_windows_install', lambda ctx: 3)
    assert cli.main(argv, repo_root=root) == 3
    assert calls == []


def test_desktop_failure_is_returned_from_bootstrap(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed desktop restore makes the overall initialization fail visibly."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'restore_apps', lambda ctx, **kwargs: 1)
    assert cli.main([], repo_root=root) == 1
    assert calls == ['bootstrap']


def test_no_init_skips_desktop_restore_even_if_it_would_fail(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """--no-init returns bootstrap status without invoking desktop app restoration."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'restore_apps', lambda ctx, **kwargs: 1)
    assert cli.main(['--no-init'], repo_root=root) == 0
    assert calls == ['bootstrap']


@pytest.mark.parametrize(
    'platform',
    [
        PlatformInfo('mac', 'x64'),
        PlatformInfo('mac', 'arm64'),
        PlatformInfo('linux', 'arm64'),
        PlatformInfo('linux', 'x64', is_wsl=True),
    ],
)
@pytest.mark.parametrize(
    ('argv', 'expected'),
    [
        ([], ['bootstrap', 'desktop']),
        (['--no-init'], ['bootstrap']),
        (['--rustdesk-only'], ['rustdesk']),
        (['--desktop-apps-only'], ['desktop']),
        (['--desktop-apps-only', '--app', 'antigravity'], ['antigravity']),
        (['--desktop-apps-only', '--dry-run'], ['preview']),
        (['--desktop-apps-only', '--download-only'], ['download']),
    ],
)
def test_mac_and_linux_support_init_desktop_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: PlatformInfo,
    argv: list[str],
    expected: list[str],
) -> None:
    """Restore the full desktop catalog by default on macOS and Linux, and skip it with --no-init."""
    (tmp_path / '.dotter').mkdir()
    (tmp_path / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')
    calls: list[str] = []
    monkeypatch.setattr(cli, 'os', SimpleNamespace(name='posix', environ={}))
    monkeypatch.setattr(cli, 'detect_platform', lambda **kwargs: platform)
    monkeypatch.setattr(cli, 'configure_session_proxy_env', lambda *args, **kwargs: False)
    monkeypatch.setattr(cli, 'run_mac_install', lambda ctx: (calls.append('bootstrap'), 0)[1])
    monkeypatch.setattr(cli, 'run_linux_install', lambda ctx: (calls.append('bootstrap'), 0)[1])

    def restore(ctx: InstallContext, *, dry_run: bool, download_only: bool, app_ids: list[str]) -> int:
        if app_ids:
            assert not dry_run
            assert not download_only
            calls.extend(app_ids)
        else:
            calls.append('preview' if dry_run else 'download' if download_only else 'desktop')
        return 0

    monkeypatch.setattr(cli, 'restore_apps', restore)
    assert cli.main(argv, repo_root=tmp_path) == 0
    assert calls == expected


def test_windows_platform_override_rejected_on_posix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject default Windows desktop restoration when overriding platform on POSIX."""
    (tmp_path / '.dotter').mkdir()
    (tmp_path / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'os', SimpleNamespace(name='posix', environ={}))
    with pytest.raises(SystemExit, match='2'):
        cli.main(['--platform', 'windows'], repo_root=tmp_path)


def test_windows_platform_override_with_no_init_skips_desktop_restore_on_posix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Allow --platform windows --no-init on POSIX since desktop restoration is skipped."""
    (tmp_path / '.dotter').mkdir()
    (tmp_path / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')
    calls: list[str] = []
    monkeypatch.setattr(cli, 'os', SimpleNamespace(name='posix', environ={}))
    monkeypatch.setattr(cli, 'configure_session_proxy_env', lambda *args, **kwargs: False)
    monkeypatch.setattr(cli, 'run_windows_install', lambda ctx: (calls.append('bootstrap'), 0)[1])
    monkeypatch.setattr(cli, 'restore_apps', lambda ctx, **kwargs: (calls.append('desktop'), 0)[1])
    assert cli.main(['--platform', 'windows', '--no-init'], repo_root=tmp_path) == 0
    assert calls == ['bootstrap']


@pytest.mark.parametrize('os_name', ['mac', 'linux'])
def test_scan_desktop_apps_remains_windows_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, os_name: str
) -> None:
    """Keep Windows registry scanning restricted to native Windows."""
    (tmp_path / '.dotter').mkdir()
    (tmp_path / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'os', SimpleNamespace(name='posix', environ={}))
    monkeypatch.setattr(cli, 'detect_platform', lambda **kwargs: PlatformInfo(os_name=os_name, arch='x64'))
    with pytest.raises(SystemExit, match='2'):
        cli.main(['--scan-desktop-apps'], repo_root=tmp_path)


@pytest.mark.parametrize(
    ('argv', 'exit_code', 'expected'),
    [
        (['--proxy-url', ''], 1, [[]]),
        (['--proxy-url', ''], 127, [[]]),
        (['--proxy-url', ''], 100, []),
        (['--no-init', '--proxy-url', ''], 1, []),
        (['--no-init', '--proxy-url', ''], 127, []),
        (['--no-init', '--proxy-url', ''], 100, []),
    ],
)
def test_linux_init_after_base_package_failure(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], exit_code: int, expected: list[list[str]]
) -> None:
    """Continue user desktop installations only on denied sudo when --no-init is not set."""
    from scripts.installer import platform_linux
    from scripts.installer.shell import CmdResult

    calls = []
    monkeypatch.setattr(cli, 'detect_platform', lambda **kwargs: PlatformInfo('linux', 'x64'))
    monkeypatch.setattr(platform_linux, 'run_cmd', lambda *args, **kwargs: CmdResult(exit_code))
    monkeypatch.setattr(cli, 'run_linux_install', lambda ctx: int(not platform_linux._install_apt_base_packages(ctx)))
    monkeypatch.setattr(cli, 'restore_apps', lambda ctx, **kwargs: calls.append(kwargs['app_ids']))
    assert cli.main(argv) == 1
    assert calls == expected
