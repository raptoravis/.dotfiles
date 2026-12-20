"""Fcitx 5 login selection on native Linux."""

from pathlib import Path

import pytest

from scripts.installer import fcitx5
from scripts.installer.context import InstallContext, PlatformInfo
from scripts.installer.shell import CmdResult


@pytest.fixture
def linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallContext:
    """Keep every login file and external command isolated from the test host."""
    monkeypatch.setattr(fcitx5.os, 'geteuid', lambda: 1000, raising=False)
    monkeypatch.setattr(fcitx5, 'cmd_exists', lambda name, ctx: name == 'im-config')
    return InstallContext(tmp_path, PlatformInfo('linux', 'x64'), home=tmp_path, env={})


def test_login_with_im_config(linux: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the native framework selector once and guard the fallback daemon launch."""
    calls = []

    def select(argv, ctx, *, env):
        calls.append(argv)
        assert env['HOME'] == str(ctx.home)
        (ctx.home / '.xinputrc').write_text('run_im fcitx5\n')
        return CmdResult(0)

    monkeypatch.setattr(fcitx5, 'run_cmd', select)
    fcitx5.configure_fcitx_login(linux)
    fcitx5.configure_fcitx_login(linux)
    assert calls == [['im-config', '-n', 'fcitx5']]
    desktop = linux.xdg_config_home / 'autostart/org.fcitx.Fcitx5.desktop'
    assert 'fcitx5-remote -q >/dev/null 2>&1 || exec fcitx5 -d' in desktop.read_text()


def test_local_mint_wrapper(linux: InstallContext) -> None:
    """The private Mint runtime requires its wrapper and toolkit bridges."""
    linux.local_bin.mkdir(parents=True)
    (linux.local_bin / 'fcitx5').touch()
    (linux.home / '.local/opt/wetype-fcitx5').mkdir(parents=True)
    profile = linux.home / '.xinputrc'
    profile.write_text('run_im ibus\n')
    fcitx5.configure_fcitx_login(linux)
    assert 'GTK_IM_MODULE=xim' in profile.read_text()
    assert '"$HOME/.local/bin/fcitx5" -d' in profile.read_text()
    assert (linux.home / '.xinputrc.before-fcitx5').read_text() == 'run_im ibus\n'


def test_login_without_im_config(linux: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preserve unrelated X11 startup settings and support systemd user environments."""
    monkeypatch.setattr(fcitx5, 'cmd_exists', lambda *args: False)
    profile = linux.home / '.xprofile'
    profile.write_text('export ORIGINAL=yes\n')
    fcitx5.configure_fcitx_login(linux)
    fcitx5.configure_fcitx_login(linux)
    assert profile.read_text().startswith('export ORIGINAL=yes\n')
    assert profile.read_text().count('export XMODIFIERS=@im=fcitx') == 1
    assert 'QT_IM_MODULE=fcitx' in (linux.xdg_config_home / 'environment.d/90-fcitx5.conf').read_text()


def test_wsl_skips_login(linux: InstallContext) -> None:
    """Leave WSL sessions untouched."""
    linux.platform = PlatformInfo('linux', 'x64', is_wsl=True)
    fcitx5.configure_fcitx_login(linux)
    assert not list(linux.home.iterdir())
