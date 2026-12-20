"""RustDesk installation and service setup on native Linux."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.installer import cli, desktop_apps
from scripts.installer.context import InstallContext, PlatformInfo


ENABLE = ['sudo', 'systemctl', 'enable', '--now', 'rustdesk.service']


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallContext:
    """Use the real catalog without invoking package managers or downloading assets."""
    ctx = InstallContext(dotfiles_dir=Path(__file__).resolve().parents[3], platform=PlatformInfo('linux', 'x64'))
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda name, ctx: name in {'sudo', 'apt-get'})
    monkeypatch.setattr(desktop_apps, 'run_cmd', Mock(return_value=SimpleNamespace(ok=True)))
    download = Mock(side_effect=lambda ctx, app, release, cache: tmp_path / release['asset'])
    monkeypatch.setattr(desktop_apps, '_download_verified', download)
    return ctx


@pytest.mark.parametrize(('manager', 'extension'), [('apt-get', '.deb'), ('pacman', '.pkg.tar.zst')])
def test_rustdesk_only(host: InstallContext, monkeypatch: pytest.MonkeyPatch, manager: str, extension: str) -> None:
    """Select a native package and start the system service after installation."""
    monkeypatch.setattr(cli, 'detect_platform', lambda **kw: host.platform)
    monkeypatch.setattr(cli, 'run_linux_install', Mock(side_effect=AssertionError))
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda name, ctx: name in {'sudo', manager})
    assert cli.main(['--rustdesk-only', '--proxy-url', ''], repo_root=host.dotfiles_dir) == 0
    install, enable = desktop_apps.run_cmd.call_args_list
    assert install.args[0][:2] == ['sudo', manager]
    assert install.args[0][-1].endswith(extension)
    assert enable.args[0] == ENABLE


def test_installed_service_failure(host: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry service activation on reruns and surface errors."""
    monkeypatch.setattr(desktop_apps, '_dpkg_installed', lambda ctx, package: True)
    desktop_apps.run_cmd.return_value.ok = False
    assert desktop_apps.restore_apps(host, dry_run=False, download_only=False, app_ids=['rustdesk']) == 1
    desktop_apps.run_cmd.assert_called_once_with(ENABLE, host, capture=False)
    desktop_apps._download_verified.assert_not_called()


def test_package_failure(host: InstallContext) -> None:
    """Do not start a service after a failed package install."""
    desktop_apps.run_cmd.return_value = SimpleNamespace(ok=False, returncode=100)
    assert desktop_apps.restore_apps(host, dry_run=False, download_only=False, app_ids=['rustdesk']) == 1
    desktop_apps.run_cmd.assert_called_once()


@pytest.mark.parametrize(('dry', 'cache', 'wsl'), [(True, False, False), (False, True, False), (False, False, True)])
def test_no_system_changes(host: InstallContext, dry: bool, cache: bool, wsl: bool) -> None:
    """Preview, caching and WSL never install packages or enable services."""
    host.platform = PlatformInfo('linux', 'x64', is_wsl=wsl)
    assert desktop_apps.restore_apps(host, dry_run=dry, download_only=cache, app_ids=['rustdesk']) == int(wsl)
    desktop_apps.run_cmd.assert_not_called()
    assert desktop_apps._download_verified.call_count == int(cache)
