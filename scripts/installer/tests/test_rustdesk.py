"""RustDesk installation and service setup on native Linux."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.installer import cli, desktop_apps, rustdesk
from scripts.installer.context import InstallContext, PlatformInfo


ENABLE = ['sudo', 'systemctl', 'enable', '--now', 'rustdesk.service']


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallContext:
    """Use the real catalog without invoking package managers or downloading assets."""
    ctx = InstallContext(dotfiles_dir=Path(__file__).resolve().parents[3], platform=PlatformInfo('linux', 'x64'))
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda name, ctx: name in {'sudo', 'apt-get'})
    monkeypatch.setattr(desktop_apps, 'disable_udp', Mock())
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
    desktop_apps.disable_udp.assert_called_once_with()


def test_installed_service_failure(host: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry service activation on reruns and surface errors."""
    monkeypatch.setattr(desktop_apps, '_dpkg_installed', lambda ctx, package: True)
    desktop_apps.run_cmd.return_value.ok = False
    assert desktop_apps.restore_apps(host, dry_run=False, download_only=False, app_ids=['rustdesk']) == 1
    desktop_apps.run_cmd.assert_called_once_with(ENABLE, host, capture=False)
    desktop_apps.disable_udp.assert_not_called()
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
    desktop_apps.disable_udp.assert_not_called()
    desktop_apps.run_cmd.assert_not_called()
    assert desktop_apps._download_verified.call_count == int(cache)


def test_udp_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Request the setting only when installed and needed, independently of Clash."""
    binary, config = tmp_path / 'rustdesk', tmp_path / 'RustDesk2.toml'
    monkeypatch.setattr(rustdesk, '_paths', lambda: (binary, config))
    monkeypatch.setattr(rustdesk, 'sys', SimpleNamespace(platform='linux', stdin=SimpleNamespace(isatty=lambda: True)))
    monkeypatch.setattr(rustdesk.os, 'geteuid', lambda: 1000, raising=False)
    run = Mock(side_effect=lambda *a, **kw: config.write_text("[options]\ndisable-udp = 'Y'\n", encoding='utf-8'))
    monkeypatch.setattr(rustdesk.subprocess, 'run', run)
    rustdesk.disable_udp()
    run.assert_not_called()
    binary.touch()
    config.write_text('[options]\ndisable-udp = "N"\n[other]\ndisable-udp = "Y"\n', encoding='utf-8')
    rustdesk.disable_udp()
    rustdesk.disable_udp()
    run.assert_called_once_with(['/usr/bin/sudo', str(binary), '--option', 'disable-udp', 'Y'], check=True, timeout=120)


def test_udp_unconfirmed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Warn when a successful command did not change the running client's settings."""
    monkeypatch.setattr(rustdesk, '_paths', lambda: (Path(__file__), tmp_path / 'RustDesk2.toml'))
    monkeypatch.setattr(rustdesk.subprocess, 'run', Mock())
    monkeypatch.setattr(rustdesk.time, 'sleep', Mock())
    rustdesk.disable_udp()
    assert 'not confirmed' in capsys.readouterr().err
