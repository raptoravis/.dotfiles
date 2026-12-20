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
        ([], ['bootstrap', 'rustdesk']),
        (['--rustdesk-only'], ['rustdesk']),
        (['--init'], ['bootstrap', 'desktop']),
        (['--init', '--desktop-apps-only'], ['desktop']),
        (['--desktop-apps-only', '--dry-run'], ['preview']),
        (['--desktop-apps-only', '--download-only'], ['download']),
        (['--scan-desktop-apps'], ['scan']),
    ],
)
def test_windows_desktop_modes(
    desktop_cli: tuple[Path, list[str]], argv: list[str], expected: list[str]
) -> None:
    """Install RustDesk by default on Windows x64 and reserve the full catalog for --init."""
    root, calls = desktop_cli
    assert cli.main(argv, repo_root=root) == 0
    assert calls == expected


def test_windows_arm64_skips_default_rustdesk(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Windows catalog only provides an x64 RustDesk MSI."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'detect_platform', lambda **kwargs: PlatformInfo('windows', 'arm64'))
    assert cli.main([], repo_root=root) == 0
    assert calls == ['bootstrap']


@pytest.mark.parametrize(
    'argv',
    [
        ['--desktop-apps-only'],
        ['--desktop-apps-only', '--app', 'orca'],
        ['--init', '--ai-clis-only'],
        ['--init', '--uninstallagents'],
        ['--init', '--scan-desktop-apps'],
        ['--init', '--dry-run'],
        ['--cua-only', '--init'],
        ['--cua-only', '--uninstallagents'],
        ['--cua-only', '--ai-clis-only'],
        ['--cua-only', '--desktop-apps-only', '--dry-run'],
    ],
)
def test_invalid_init_modes_have_no_side_effects(desktop_cli: tuple[Path, list[str]], argv: list[str]) -> None:
    """Reject missing initialization consent or conflicting flags before any setup runs."""
    root, calls = desktop_cli
    with pytest.raises(SystemExit, match='2'):
        cli.main(argv, repo_root=root)
    assert calls == []


@pytest.mark.parametrize('argv', [[], ['--init']])
def test_failed_bootstrap_does_not_start_desktop_install(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    """Stop initialization before desktop restoration if the platform setup fails."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'run_windows_install', lambda ctx: 3)
    assert cli.main(argv, repo_root=root) == 3
    assert calls == []


@pytest.mark.parametrize('argv', [[], ['--init']])
def test_desktop_failure_is_returned_from_bootstrap(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    """A failed desktop restore makes the overall initialization fail visibly."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'restore_apps', lambda ctx, **kwargs: 1)
    assert cli.main(argv, repo_root=root) == 1
    assert calls == ['bootstrap']


@pytest.mark.parametrize(
    ('platform', 'defaults'),
    [
        (PlatformInfo('mac', 'x64'), ['rustdesk']),
        (PlatformInfo('mac', 'arm64'), ['rustdesk']),
        (PlatformInfo('linux', 'arm64'), ['wetype', 'rustdesk']),
    ],
)
@pytest.mark.parametrize(
    ('argv', 'expected'),
    [
        ([], None),
        (['--rustdesk-only'], ['rustdesk']),
        (['--init'], ['bootstrap', 'desktop']),
        (['--init', '--desktop-apps-only'], ['desktop']),
        (['--desktop-apps-only', '--dry-run'], ['preview']),
        (['--desktop-apps-only', '--download-only'], ['download']),
    ],
)
def test_mac_and_linux_support_init_desktop_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: PlatformInfo,
    defaults: list[str],
    argv: list[str],
    expected: list[str] | None,
) -> None:
    """Keep platform defaults separate from full catalog and standalone installs."""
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
    assert calls == (['bootstrap', *defaults] if expected is None else expected)


@pytest.mark.parametrize('platform', [PlatformInfo('linux', 'x64', is_wsl=True), PlatformInfo('linux', 'riscv64')])
def test_skip_default_wetype_on_unsupported_linux(monkeypatch: pytest.MonkeyPatch, platform: PlatformInfo) -> None:
    """Avoid requesting an unavailable desktop package during bootstrap."""
    monkeypatch.setattr(cli, 'detect_platform', lambda **kwargs: platform)
    monkeypatch.setattr(cli, 'run_linux_install', lambda ctx: 0)
    monkeypatch.setattr(cli, 'restore_apps', lambda *args, **kwargs: pytest.fail('unexpected desktop install'))
    assert cli.main(['--proxy-url', '']) == 0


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


@pytest.mark.parametrize(('exit_code', 'expected'), [(1, [[]]), (127, [[]]), (100, [])])
def test_linux_init_after_base_package_failure(
    monkeypatch: pytest.MonkeyPatch, exit_code: int, expected: list[list[str]]
) -> None:
    """Continue user installations only on denied sudo and preserve the bootstrap failure."""
    from scripts.installer import platform_linux
    from scripts.installer.shell import CmdResult

    calls = []
    monkeypatch.setattr(cli, 'detect_platform', lambda **kwargs: PlatformInfo('linux', 'x64'))
    monkeypatch.setattr(platform_linux, 'run_cmd', lambda *args, **kwargs: CmdResult(exit_code))
    monkeypatch.setattr(cli, 'run_linux_install', lambda ctx: int(not platform_linux._install_apt_base_packages(ctx)))
    monkeypatch.setattr(cli, 'restore_apps', lambda ctx, **kwargs: calls.append(kwargs['app_ids']))
    assert cli.main(['--init', '--proxy-url', '']) == 1
    assert calls == expected
