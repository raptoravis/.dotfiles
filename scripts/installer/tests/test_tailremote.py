"""TailRemote Linux package installation and CLI routing."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.installer import cli, platform_linux as linux
from scripts.installer.context import InstallContext, PlatformInfo


ENABLE_SERVICE = ['systemctl', '--user', 'enable', '--now', 'tailremote-host.service']


@pytest.fixture
def arch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallContext:
    """Simulate an x86_64 Hyprland host without running package commands."""
    monkeypatch.setattr(linux, 'cmd_exists', lambda name, ctx: name in {'pacman', 'Hyprland'})
    results = [SimpleNamespace(ok=ok) for ok in (False, True, True)]
    monkeypatch.setattr(linux, 'run_cmd', Mock(side_effect=results))
    monkeypatch.setattr(linux, 'http_download', Mock(side_effect=lambda url, path, **kw: path.write_bytes(b'abc')))
    digest = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    monkeypatch.setattr(linux, 'http_get_text', Mock(return_value=f'{digest}  tailremote-x86_64.pkg.tar.zst\n'))
    return InstallContext(dotfiles_dir=tmp_path, platform=PlatformInfo('linux', 'x64'))


def test_tailremote_only(arch: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bypass APT and install the verified package."""
    monkeypatch.setattr(cli, 'detect_platform', lambda **kw: arch.platform)
    monkeypatch.setattr(cli, 'run_linux_install', Mock(side_effect=AssertionError))
    assert cli.main(['--tailremote-only', '--proxy-url', '']) == 0
    query, install, enable = linux.run_cmd.call_args_list
    assert enable.args[0] == ENABLE_SERVICE
    assert query.args[0] == ['pacman', '-Q', 'tailremote']
    assert install.args[0][:3] == ['sudo', 'pacman', '-U']
    assert Path(install.args[0][-1]).name == 'tailremote-x86_64.pkg.tar.zst'


def test_already_installed(arch: InstallContext) -> None:
    """Skip downloads when pacman already knows the package."""
    linux.run_cmd.side_effect = [SimpleNamespace(ok=True), SimpleNamespace(ok=True)]
    assert linux.install_tailremote(arch)
    linux.run_cmd.assert_called_with(ENABLE_SERVICE, arch, capture=False)
    linux.http_get_text.assert_not_called()


def test_service_failure(arch: InstallContext) -> None:
    """Report failure when the user service cannot start."""
    linux.run_cmd.side_effect = [SimpleNamespace(ok=True), SimpleNamespace(ok=False)]
    assert not linux.install_tailremote(arch)
    linux.run_cmd.assert_called_with(ENABLE_SERVICE, arch, capture=False)


def test_package_failure(arch: InstallContext) -> None:
    """Skip service setup if pacman fails."""
    linux.run_cmd.side_effect = [SimpleNamespace(ok=False), SimpleNamespace(ok=False)]
    assert not linux.install_tailremote(arch)
    assert linux.run_cmd.call_count == 2


def test_bad_checksum(arch: InstallContext) -> None:
    """Reject modified packages before sudo."""
    linux.http_get_text.return_value = '0' * 64 + '  tailremote-x86_64.pkg.tar.zst'
    assert not linux.install_tailremote(arch)
    linux.run_cmd.assert_called_once()


@pytest.mark.parametrize('platform', [PlatformInfo('linux', 'arm64'), PlatformInfo('linux', 'x64', is_wsl=True)])
def test_unsupported_host(arch: InstallContext, platform: PlatformInfo) -> None:
    """Avoid package and network operations on unsupported systems."""
    arch.platform = platform
    assert not linux.install_tailremote(arch)
    linux.run_cmd.assert_not_called()
    linux.http_get_text.assert_not_called()
