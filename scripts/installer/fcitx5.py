"""Configure the default Fcitx 5 group without replacing unrelated user settings."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

from .context import InstallContext
from .shell import cmd_exists, run_cmd


def _sections(text: str) -> dict[str, str]:
    # Keep the original section bodies, including comments and localized keys.
    parts = re.split(r'(?m)^\[([^\n\]]+)\][ \t]*\n?', text)
    sections = {'': parts[0]}
    for name, body in zip(parts[1::2], parts[2::2], strict=True):
        if name in sections:
            raise ValueError(f'Duplicate Fcitx 5 section [{name}]')
        sections[name] = body
    return sections


def _get(body: str, key: str) -> str:
    match = re.search(rf'(?m)^{re.escape(key)}[ \t]*=(.*)$', body)
    return match[1].strip() if match else ''


def _set(body: str, key: str, value: str) -> str:
    line = f'{key}={value}'
    updated, count = re.subn(rf'(?m)^{re.escape(key)}[ \t]*=.*$', line, body)
    return updated if count else f'{line}\n{body}'


def _set_default_group(profile: dict[str, str]) -> None:
    groups = [key for key in profile if re.fullmatch(r'Groups/\d+', key)]
    if not groups:
        profile['Groups/0'] = 'Name=Default\nDefault Layout=us\n'
        profile['GroupOrder'] = '0=Default\n'
        groups = ['Groups/0']
    first = _get(profile.get('GroupOrder', ''), '0')
    group = next((key for key in groups if _get(profile[key], 'Name') == first), groups[0])
    profile[group] = _set(profile[group], 'DefaultIM', 'wetype-im')
    prefix = f'{group}/Items/'
    items = {
        int(key[len(prefix) :]): _get(body, 'Name')
        for key, body in profile.items()
        if key.startswith(prefix) and key[len(prefix) :].isdigit()
    }
    if not items:
        layout = _get(profile[group], 'Default Layout') or 'us'
        profile[prefix + '0'] = f'Name=keyboard-{layout}\nLayout=\n'
    if 'wetype-im' not in items.values():
        profile[prefix + str(max(items, default=0) + 1)] = 'Name=wetype-im\nLayout=\n'


def _save(path: Path, original: str, sections: dict[str, str]) -> bool:
    text = sections['']
    for key, body in sections.items():
        if key:
            if text and not text.endswith('\n'):
                text += '\n'
            text += f'[{key}]\n{body}'
    if text == original:
        return False
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=target.parent, encoding='utf-8', delete=False) as tmp:
        tmp.write(text)
    Path(tmp.name).replace(target)
    return True


def configure_wetype(ctx: InstallContext) -> None:
    """Enable WeType by default for new input contexts and retain the keyboard toggle."""
    root = Path(ctx.env.get('FCITX_CONFIG_HOME') or ctx.xdg_config_home / 'fcitx5')
    profile, config = root / 'profile', root / 'config'
    old_profile = profile.read_text(encoding='utf-8') if profile.exists() else ''
    old_config = config.read_text(encoding='utf-8') if config.exists() else ''
    groups, settings = _sections(old_profile), _sections(old_config)
    _set_default_group(groups)
    settings['Behavior'] = _set(settings.get('Behavior', ''), 'ActiveByDefault', 'True')
    changed = _save(profile, old_profile, groups)
    changed |= _save(config, old_config, settings)
    if changed:
        if cmd_exists('fcitx5-remote', ctx):
            run_cmd(['fcitx5-remote', '-r'], ctx, timeout=5)
        ctx.log('WeType is the Fcitx 5 default. Restart Fcitx 5 or sign in again if needed.')


def _write_login_file(path: Path, text: str) -> bool:
    """Keep the original login file for recovery, including custom im-config scripts."""
    if path.is_symlink():
        raise RuntimeError(f'Refusing to replace linked login configuration: {path}')
    original = path.read_text(encoding='utf-8') if path.exists() else ''
    if original == text:
        return False
    if original:
        backup = path.with_name(path.name + '.before-fcitx5')
        if not backup.exists():
            shutil.copy2(path, backup)
    return _save(path, original, {'': text})


def _select_framework(ctx: InstallContext, *, local: bool) -> bool:
    # The user-local Mint bundle has XIM and an IBus bridge, but no system toolkit modules.
    gtk, qt = ('xim', 'ibus') if local else ('fcitx', 'fcitx')
    variables = f'XMODIFIERS=@im=fcitx\nGTK_IM_MODULE={gtk}\nQT_IM_MODULE={qt}\n'
    if not cmd_exists('im-config', ctx):
        changed = _write_login_file(ctx.xdg_config_home / 'environment.d/90-fcitx5.conf', variables)
        profile = ctx.home / '.xprofile'
        original = profile.read_text(encoding='utf-8') if profile.exists() else ''
        block = '# dotfiles: Fcitx 5\n' + ''.join(f'export {line}\n' for line in variables.splitlines())
        if block not in original:
            changed |= _write_login_file(profile, original + ('\n' if original else '') + block)
        return changed

    path = ctx.home / '.xinputrc'
    if local:
        return _write_login_file(
            path,
            '# dotfiles: user-local Fcitx 5\n'
            'if [ "$IM_CONFIG_PHASE" = 1 ]; then\n'
            f'{variables}'
            'elif [ "$IM_CONFIG_PHASE" = 2 ]; then\n'
            '    "$HOME/.local/bin/fcitx5" -d >/dev/null 2>&1\n'
            'fi\n',
        )
    if path.exists() and 'run_im fcitx5' in path.read_text(encoding='utf-8').splitlines():
        return False
    if path.is_symlink():
        raise RuntimeError(f'Cannot change linked im-config file: {path}')
    if not run_cmd(['im-config', '-n', 'fcitx5'], ctx, env={'HOME': str(ctx.home)}).ok:
        # im-config refuses to replace manually maintained profiles.
        if not path.is_file():
            raise RuntimeError('im-config could not select Fcitx 5')
        return _write_login_file(path, 'run_im fcitx5\n')
    return True


def configure_fcitx_login(ctx: InstallContext) -> None:
    """Select the user framework and cover desktops that do not run im-launch."""
    if not ctx.platform.is_linux or ctx.platform.is_wsl:
        return
    if os.geteuid() == 0:
        raise RuntimeError('Configure Fcitx 5 as the desktop user, not root')
    local = (ctx.local_bin / 'fcitx5').is_file() and (ctx.home / '.local/opt/wetype-fcitx5').is_dir()
    changed = _select_framework(ctx, local=local)
    # im-launch can already have started the daemon before XDG autostart runs.
    command = 'fcitx5-remote -q >/dev/null 2>&1 || exec fcitx5 -d'
    if local:
        command = r'PATH=\\$HOME/.local/bin:\\$PATH; ' + command
    desktop = (
        '[Desktop Entry]\nType=Application\nName=Fcitx 5\n'
        f'Exec=sh -c "{command}"\n'
        'X-GNOME-Autostart-enabled=true\n'
    )
    changed |= _write_login_file(ctx.xdg_config_home / 'autostart/org.fcitx.Fcitx5.desktop', desktop)
    if changed:
        ctx.log('Fcitx 5 will start as the default input method framework at your next login.')
