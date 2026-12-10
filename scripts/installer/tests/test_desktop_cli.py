"""Tests for explicit initialization gating of Windows desktop app installation."""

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

    def bootstrap(ctx: InstallContext) -> int:
        calls.append('bootstrap')
        return 0

    def restore(ctx: InstallContext, *, dry_run: bool, download_only: bool, app_ids: list[str]) -> int:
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
        ([], ['bootstrap']),
        (['--init'], ['bootstrap', 'desktop']),
        (['--init', '--desktop-apps-only'], ['desktop']),
        (['--desktop-apps-only', '--dry-run'], ['preview']),
        (['--desktop-apps-only', '--download-only'], ['download']),
        (['--scan-desktop-apps'], ['scan']),
    ],
)
def test_desktop_install_requires_explicit_init(
    desktop_cli: tuple[Path, list[str]], argv: list[str], expected: list[str]
) -> None:
    """Only --init installs desktops; preview, download, and scan remain independent."""
    root, calls = desktop_cli
    assert cli.main(argv, repo_root=root) == 0
    assert calls == expected


@pytest.mark.parametrize(
    'argv',
    [
        ['--desktop-apps-only'],
        ['--desktop-apps-only', '--app', 'orca'],
        ['--init', '--ai-clis-only'],
        ['--init', '--uninstallagents'],
        ['--init', '--scan-desktop-apps'],
        ['--init', '--dry-run'],
    ],
)
def test_invalid_init_modes_have_no_side_effects(desktop_cli: tuple[Path, list[str]], argv: list[str]) -> None:
    """Reject missing initialization consent or conflicting flags before any setup runs."""
    root, calls = desktop_cli
    with pytest.raises(SystemExit, match='2'):
        cli.main(argv, repo_root=root)
    assert calls == []


def test_failed_bootstrap_does_not_start_desktop_install(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop initialization before desktop restoration if the platform setup fails."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'run_windows_install', lambda ctx: 3)
    assert cli.main(['--init'], repo_root=root) == 3
    assert calls == []


def test_desktop_failure_is_returned_from_init(
    desktop_cli: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed desktop restore makes the overall initialization fail visibly."""
    root, calls = desktop_cli
    monkeypatch.setattr(cli, 'restore_apps', lambda ctx, **kwargs: 1)
    assert cli.main(['--init'], repo_root=root) == 1
    assert calls == ['bootstrap']
