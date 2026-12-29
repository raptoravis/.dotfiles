"""RustDesk installation and service setup on native Linux."""

import subprocess
import sys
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
    run.assert_called_once_with(
        ['/usr/bin/sudo', '-H', str(binary), '--option', 'disable-udp', 'Y'], check=True, timeout=120, env=None
    )


def test_root_subprocess_env_overrides_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """Direct root execution must still target root's HOME instead of the invoking user's HOME."""
    monkeypatch.setattr(rustdesk, 'sys', SimpleNamespace(platform='darwin', stderr=sys.stderr))
    monkeypatch.setattr(rustdesk.os, 'geteuid', lambda: 0, raising=False)
    monkeypatch.setenv('HOME', '/Users/jonli')
    monkeypatch.setenv('XDG_CONFIG_HOME', '/Users/jonli/.config')
    monkeypatch.setitem(sys.modules, 'pwd', SimpleNamespace(getpwuid=lambda uid: SimpleNamespace(pw_dir='/var/root')))
    env = rustdesk._subprocess_env()
    assert env is not None
    assert env['HOME'] == '/var/root'
    assert 'XDG_CONFIG_HOME' not in env


def test_macos_noninteractive_sudo_uses_root_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pass -H to sudo in non-interactive mode so macOS sudo does not keep user HOME."""
    binary = Path('/Applications/RustDesk.app/Contents/MacOS/RustDesk')
    monkeypatch.setattr(
        rustdesk,
        'sys',
        SimpleNamespace(platform='darwin', stdin=SimpleNamespace(isatty=lambda: False), stderr=sys.stderr),
    )
    monkeypatch.setattr(rustdesk.os, 'geteuid', lambda: 501, raising=False)
    monkeypatch.delenv('DISPLAY', raising=False)
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    assert rustdesk._command(binary) == ['/usr/bin/sudo', '-n', '-H', str(binary), '--option', 'disable-udp', 'Y']


def test_permission_denied_prints_chown_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Suggest restoring ownership when RustDesk2.toml is unreadable on Unix."""
    binary = tmp_path / 'RustDesk'
    config_dir = tmp_path / 'com.carriez.RustDesk'
    config = config_dir / 'RustDesk2.toml'
    binary.touch()
    monkeypatch.setattr(rustdesk, '_paths', lambda: (binary, config))
    monkeypatch.setattr(rustdesk, 'sys', SimpleNamespace(platform='darwin', stderr=sys.stderr))
    monkeypatch.setattr(
        rustdesk, '_disabled', Mock(side_effect=PermissionError(13, 'Permission denied', str(config)))
    )
    repair = Mock(return_value=False)
    monkeypatch.setattr(rustdesk, '_repair_ownership', repair)
    run = Mock()
    monkeypatch.setattr(rustdesk.subprocess, 'run', run)
    rustdesk.disable_udp()
    repair.assert_called_once_with(config)
    run.assert_not_called()
    err = capsys.readouterr().err
    assert 'Permission denied' in err
    assert 'sudo chown -R "$(id -un):$(id -gn)"' in err
    assert str(config_dir) in err


def test_permission_denied_repairs_root_owned_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Automatically chown a root-owned RustDesk config directory and confirm the option."""
    binary = tmp_path / 'RustDesk'
    config_dir = tmp_path / 'com.carriez.RustDesk'
    config = config_dir / 'RustDesk2.toml'
    binary.touch()
    config_dir.mkdir()
    config.write_text("[options]\ndisable-udp = 'Y'\n", encoding='utf-8')
    monkeypatch.setattr(rustdesk, '_paths', lambda: (binary, config))
    monkeypatch.setattr(
        rustdesk,
        'sys',
        SimpleNamespace(platform='darwin', stdin=SimpleNamespace(isatty=lambda: True), stderr=sys.stderr),
    )
    monkeypatch.setattr(rustdesk.os, 'geteuid', lambda: 501, raising=False)
    monkeypatch.setattr(rustdesk.os, 'getuid', lambda: 501, raising=False)
    monkeypatch.setattr(rustdesk.os, 'getgid', lambda: 20, raising=False)
    monkeypatch.setattr(rustdesk.shutil, 'which', lambda name: '/usr/sbin/chown')
    monkeypatch.setattr(rustdesk, '_is_root_owned', lambda path: path == config)
    disabled = Mock(side_effect=[PermissionError(13, 'Permission denied', str(config)), True])
    monkeypatch.setattr(rustdesk, '_disabled', disabled)
    run = Mock()
    monkeypatch.setattr(rustdesk.subprocess, 'run', run)
    rustdesk.disable_udp()
    run.assert_called_once_with(
        ['/usr/bin/sudo', '/usr/sbin/chown', '-R', '-h', '501:20', str(config_dir)],
        check=True,
        timeout=120,
        stderr=None,
    )
    captured = capsys.readouterr()
    assert 'disable-udp=Y confirmed' in captured.out
    assert captured.err == ''


def test_permission_denied_repair_failure_prints_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fall back to the manual chown hint when non-interactive repair fails."""
    binary = tmp_path / 'RustDesk'
    config_dir = tmp_path / 'com.carriez.RustDesk'
    config = config_dir / 'RustDesk2.toml'
    binary.touch()
    monkeypatch.setattr(rustdesk, '_paths', lambda: (binary, config))
    monkeypatch.setattr(
        rustdesk,
        'sys',
        SimpleNamespace(platform='darwin', stdin=SimpleNamespace(isatty=lambda: False), stderr=sys.stderr),
    )
    monkeypatch.setattr(rustdesk.os, 'geteuid', lambda: 501, raising=False)
    monkeypatch.setattr(rustdesk.os, 'getuid', lambda: 501, raising=False)
    monkeypatch.setattr(rustdesk.os, 'getgid', lambda: 20, raising=False)
    monkeypatch.delenv('DISPLAY', raising=False)
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    monkeypatch.setattr(rustdesk.shutil, 'which', lambda name: '/usr/sbin/chown')
    monkeypatch.setattr(rustdesk, '_is_root_owned', lambda path: path == config)
    monkeypatch.setattr(
        rustdesk, '_disabled', Mock(side_effect=PermissionError(13, 'Permission denied', str(config)))
    )
    run = Mock(side_effect=subprocess.CalledProcessError(1, ['sudo']))
    monkeypatch.setattr(rustdesk.subprocess, 'run', run)
    rustdesk.disable_udp()
    run.assert_called_once_with(
        ['/usr/bin/sudo', '-n', '/usr/sbin/chown', '-R', '-h', '501:20', str(config_dir)],
        check=True,
        timeout=120,
        stderr=subprocess.DEVNULL,
    )
    err = capsys.readouterr().err
    assert 'Permission denied' in err
    assert 'sudo chown -R "$(id -un):$(id -gn)"' in err
    assert str(config_dir) in err


def test_udp_unconfirmed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Warn when a successful command did not change the running client's settings."""
    monkeypatch.setattr(rustdesk, '_paths', lambda: (Path(__file__), tmp_path / 'RustDesk2.toml'))
    monkeypatch.setattr(rustdesk.subprocess, 'run', Mock())
    monkeypatch.setattr(rustdesk.time, 'sleep', Mock())
    rustdesk.disable_udp()
    assert 'not confirmed' in capsys.readouterr().err
