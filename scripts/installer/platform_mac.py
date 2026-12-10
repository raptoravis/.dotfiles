"""macOS bootstrap orchestrator."""

from __future__ import annotations

import os
import re
import shutil
import socket
import tempfile
import urllib.error
from pathlib import Path

from .agents import install_all_agent_ecosystem, mirror_ego_browser_skill
from .common_steps import (
    configure_git_global,
    configure_ssh_github_443,
    deploy_dotter,
    ensure_zshenv_zdotdir,
    install_cargo_tools,
    install_oh_my_zsh,
    install_rust_toolchain,
    install_uv_and_tools,
    run_mise_install,
)
from .context import InstallContext
from .semver import semver_lt
from .shell import cmd_exists, http_download, http_get_text, prepend_path, run_cmd, sha512_base64_file, which


_MAC_CARGO_TOOLS: list[tuple[str, str]] = [
    ('dotter', 'dotter'),
    ('cargo-update', 'cargo-install-update'),
    ('vivid', 'vivid'),
    ('bottom', 'btm'),
    ('bat', 'bat'),
    ('mise', 'mise'),
    ('abtop', 'abtop'),
]
_EXTRA_BREW_TOOLS: tuple[tuple[str, str], ...] = (
    ('jq', 'jq'),
    ('vhs', 'vhs'),
    ('silicon', 'silicon'),
    ('ffmpeg', 'ffmpeg'),
    ('ast-grep', 'sg'),
)


def _ensure_xcode_clt(ctx: InstallContext) -> bool:
    if ctx.skip_xcode:
        return True
    if run_cmd(['xcode-select', '-p'], ctx).ok:
        ctx.log('Xcode Command Line Tools present.')
        return True

    ctx.log('Installing Xcode Command Line Tools')
    sentinel = Path('/tmp/.com.apple.dt.CommandLineTools.installondemand.in-progress')  # noqa: S108
    try:
        sentinel.touch()
    except OSError as exc:
        ctx.warn(f'Xcode CLT setup error: {exc}')
        return False
    sw_res = run_cmd(['softwareupdate', '-l'], ctx)
    labels = [
        cleaned
        for line in sw_res.stdout.splitlines()
        if 'Command Line Tools' in line and ('* Label: ' in line or '* ' in line)
        for cleaned in (re.sub(r'^.*Label:\s*', '', line).lstrip('* ').strip(),)
        if cleaned
    ]
    if labels:
        run_cmd(['sudo', 'softwareupdate', '-i', sorted(labels)[-1], '--verbose'], ctx, capture=False)
        sentinel.unlink(missing_ok=True)
        return True
    ctx.warn('softwareupdate had no CLT label; falling back to GUI installer')
    run_cmd(['xcode-select', '--install'], ctx)
    ctx.warn('Finish the GUI installer, then re-run this script.')
    return False


def _ensure_homebrew(ctx: InstallContext) -> None:
    if not cmd_exists('brew', ctx):
        ctx.log('Installing Homebrew')
        try:
            script = http_get_text(
                'https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh', timeout=60, env=ctx.env
            )
            run_cmd(['/bin/bash', '-c', script], ctx, env={'NONINTERACTIVE': '1'}, capture=False)
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'Homebrew install failed: {exc}')

    for brew_bin in (Path('/opt/homebrew/bin/brew'), Path('/usr/local/bin/brew')):
        if brew_bin.is_file():
            prepend_path(ctx, brew_bin.parent)
            prepend_path(ctx, brew_bin.parent.parent / 'sbin', require_exists=True)
            break

    if cmd_exists('brew', ctx):
        ver = run_cmd(['brew', '--version'], ctx).stdout.splitlines()
        if ver:
            ctx.log(f'Homebrew: {ver[0]}')


def _install_brew_casks_and_extras(ctx: InstallContext) -> None:
    ctx.log('Installing/upgrading WezTerm terminal (optional)')
    if cmd_exists('wezterm', ctx):
        res = run_cmd(['brew', 'upgrade', '--cask', 'wezterm', '--no-quarantine', '--greedy-latest'], ctx)
        ctx.log('  wezterm upgraded' if res.ok else '  wezterm already up to date')
    elif not run_cmd(['brew', 'install', '--cask', 'wezterm', '--no-quarantine'], ctx).ok:
        ctx.warn('  wezterm cask install failed (check Brewfile)')

    ctx.log('Installing/upgrading VS Code')
    if cmd_exists('code', ctx):
        res = run_cmd(['brew', 'upgrade', '--cask', 'visual-studio-code', '--no-quarantine'], ctx)
        ctx.log('  VS Code upgraded' if res.ok else '  VS Code already up to date')
    elif not run_cmd(['brew', 'install', '--cask', 'visual-studio-code', '--no-quarantine'], ctx).ok:
        ctx.warn('  VS Code cask install failed (check Brewfile)')

    if not cmd_exists('starship', ctx):
        ctx.log('Installing starship prompt')
        run_cmd(['brew', 'install', 'starship'], ctx, capture=False)

    ctx.log('Installing CLI tools (jq, vhs, silicon, ffmpeg, ast-grep)')
    for pkg, bin_name in _EXTRA_BREW_TOOLS:
        if cmd_exists(bin_name, ctx):
            ctx.log(f'  {pkg} already installed')
        elif not run_cmd(['brew', 'install', pkg], ctx).ok:
            ctx.warn(f'  {pkg} brew install failed')


def _start_tailscale_mac(ctx: InstallContext) -> None:
    if not cmd_exists('tailscale', ctx):
        ctx.warn('tailscale not on PATH — ensure Brewfile installed it')
        return
    ctx.log('Starting Tailscale daemon')
    if not run_cmd(['brew', 'services', 'start', 'tailscale'], ctx).ok:
        ctx.warn('  tailscaled start failed')
    if run_cmd(['tailscale', 'status'], ctx).ok:
        ctx.log('  Tailscale already up')
        return
    ctx.log('  Logging in to Tailscale — complete browser auth when prompted')
    if not run_cmd(['tailscale', 'up'], ctx, capture=False).ok:
        ctx.warn('  tailscale up failed (run it manually)')


def _install_brew_packages(ctx: InstallContext) -> None:
    if not cmd_exists('brew', ctx):
        ctx.warn('brew not on PATH — skipping Homebrew packages')
        return

    brewfile = ctx.dotfiles_dir / 'Brewfile'
    if brewfile.is_file():
        for line in brewfile.read_text(encoding='utf-8').splitlines():
            match = re.match(r'^\s*tap\s+"([^"]+)"', line)
            if match and not run_cmd(['brew', 'tap', match.group(1)], ctx).ok:
                ctx.warn(f'  failed to tap {match.group(1)}')
        ctx.log('Installing Brewfile packages')
        if not run_cmd(
            ['brew', 'bundle', f'--file={brewfile}'], ctx, env={'HOMEBREW_NO_AUTO_UPDATE': '1'}, capture=False
        ).ok:
            ctx.warn('brew bundle reported errors (inspect output above)')
    else:
        ctx.warn(f'Brewfile not found at {brewfile} — skipping')

    _install_brew_casks_and_extras(ctx)
    _start_tailscale_mac(ctx)


def _read_mac_app_version(ctx: InstallContext, app_path: Path) -> str:
    plist = app_path / 'Contents' / 'Info.plist'
    if not plist.is_file():
        return ''
    res = run_cmd(['/usr/libexec/PlistBuddy', '-c', 'Print :CFBundleShortVersionString', str(plist)], ctx)
    return res.stdout.strip() if res.ok else ''


def _fetch_dsh_mac_feed(ctx: InstallContext) -> tuple[str, str, str] | None:
    arch = ctx.platform.arch
    if arch not in {'arm64', 'x64'}:
        ctx.warn(f'  DeepSeek Harness Desktop unsupported architecture: {arch}')
        return None
    try:
        feed = http_get_text(
            f'https://download.deepseek.com/dsh-desk/feeds/mac-{arch}/nightly-mac.yml', timeout=30, env=ctx.env
        )
    except (OSError, urllib.error.URLError):
        ctx.warn('  DeepSeek Harness Desktop update feed unavailable')
        return None
    ver_m = re.search(r'(?m)^version:\s*([^\r\n]+)', feed)
    url_m = re.search(r'(?m)^path:\s*>-\r?\n[ \t]+([^\r\n]+)', feed)
    sha_m = re.search(r'(?m)^sha512:\s*>-\r?\n[ \t]+([A-Za-z0-9+/=]+)', feed)
    version = ver_m.group(1).strip() if ver_m else ''
    url = url_m.group(1).strip() if url_m else ''
    checksum = sha_m.group(1).strip() if sha_m else ''
    prefix = f'https://download.deepseek.com/dsh-desk/bin/mac-{arch}/'
    if not (url.startswith(prefix) and url.endswith('.zip')) or not version or not checksum:
        ctx.warn('  DeepSeek Harness Desktop update feed has an unexpected format')
        return None
    return version, url, checksum


def _swap_mac_app_bundle(ctx: InstallContext, source_app: Path, app_path: Path, version: str) -> None:
    pid = os.getpid()
    stage = Path(f'/Applications/.DeepSeek Harness.new.{pid}.app')
    backup = Path(f'/Applications/.DeepSeek Harness.backup.{pid}.app')
    if stage.exists() or backup.exists() or app_path.is_symlink():
        ctx.warn('  Desktop install path cannot be replaced safely')
        return
    if not run_cmd(['sudo', 'ditto', str(source_app), str(stage)], ctx).ok:
        run_cmd(['sudo', 'rm', '-rf', str(stage)], ctx)
        ctx.warn('  DeepSeek Harness Desktop copy failed')
        return
    had_existing = app_path.is_dir()
    if had_existing and not run_cmd(['sudo', 'mv', str(app_path), str(backup)], ctx).ok:
        run_cmd(['sudo', 'rm', '-rf', str(stage)], ctx)
        ctx.warn('  DeepSeek Harness Desktop backup failed')
        return
    if run_cmd(['sudo', 'mv', str(stage), str(app_path)], ctx).ok:
        if had_existing:
            run_cmd(['sudo', 'rm', '-rf', str(backup)], ctx)
        ctx.log(f'  DeepSeek Harness Desktop {version} installed')
        if not (ctx.dsh_home / 'profiles' / 'desktop' / 'package.json').is_file():
            ctx.log('  Launch Desktop once to initialize its profile, then re-run for its plugin bundles and skills')
        return
    ctx.warn('  DeepSeek Harness Desktop replacement failed; restoring previous app')
    if had_existing and not run_cmd(['sudo', 'mv', str(backup), str(app_path)], ctx).ok:
        ctx.warn(f'  Previous app remains at {backup}; restore it manually')
    run_cmd(['sudo', 'rm', '-rf', str(stage)], ctx)


def _upgrade_dsh_desktop_mac_cask(ctx: InstallContext, installed: str, version: str, app_path: Path) -> bool:
    if not (cmd_exists('brew', ctx) and run_cmd(['brew', 'list', '--cask', 'deepseek-harness'], ctx).ok):
        return False
    cmd = (
        ['brew', 'upgrade', '--cask', 'deepseek-harness', '--greedy-latest']
        if installed
        else ['brew', 'reinstall', '--cask', 'deepseek-harness']
    )
    if run_cmd(cmd, ctx, capture=False).ok:
        after = _read_mac_app_version(ctx, app_path)
        if after != version:
            ctx.warn(f'  Homebrew cask is behind the official Desktop feed ({after} vs {version})')
    else:
        ctx.warn('  DeepSeek Harness Desktop cask upgrade failed')
    return True


def _install_dsh_desktop_mac(ctx: InstallContext) -> None:
    feed_info = _fetch_dsh_mac_feed(ctx)
    if feed_info is None:
        return
    version, url, checksum = feed_info
    app_path = Path('/Applications/DeepSeek Harness.app')
    installed = _read_mac_app_version(ctx, app_path)
    if installed and not semver_lt(installed, version):
        ctx.log(f'  DeepSeek Harness Desktop @ {installed} is up to date')
        return
    if run_cmd(['pgrep', '-f', '/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness'], ctx).ok:
        ctx.warn('  Quit DeepSeek Harness Desktop before installing/updating, then re-run this script')
        return
    if _upgrade_dsh_desktop_mac_cask(ctx, installed, version, app_path):
        return

    ctx.log(f'Downloading DeepSeek Harness Desktop {version} ({ctx.platform.arch})')
    tmp_dir = Path(tempfile.mkdtemp(prefix='dsh-desktop-'))
    try:
        zip_path = tmp_dir / 'deepseek-harness.zip'
        http_download(url, zip_path, timeout=300, env=ctx.env)
        if sha512_base64_file(zip_path) != checksum:
            ctx.warn('  DeepSeek Harness Desktop SHA-512 does not match the official update feed')
            return
        extracted = tmp_dir / 'extracted'
        if not run_cmd(['ditto', '-x', '-k', str(zip_path), str(extracted)], ctx).ok:
            ctx.warn('  DeepSeek Harness Desktop extraction failed')
            return
        source_app = extracted / 'DeepSeek Harness.app'
        if not source_app.is_dir() or _read_mac_app_version(ctx, source_app) != version:
            ctx.warn('  Official archive does not contain the expected DeepSeek Harness.app version')
            return
        _swap_mac_app_bundle(ctx, source_app, app_path, version)
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  DeepSeek Harness Desktop download failed: {exc}')
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _find_mac_desktop_dsh_command(ctx: InstallContext) -> str | None:
    for app_root in (Path('/Applications/DeepSeek Harness.app'), ctx.home / 'Applications' / 'DeepSeek Harness.app'):
        candidate = app_root / 'Contents' / 'Resources' / 'runtime' / 'cli' / 'bin' / 'dsh'
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _install_ego_lite_mac(ctx: InstallContext) -> None:
    ctx.log('Installing/checking ego lite')
    if not cmd_exists('ego-browser', ctx):
        tmp_script = Path(tempfile.gettempdir()) / f'ego-lite-install-{os.getpid()}.sh'
        try:
            http_download(
                'https://raw.githubusercontent.com/citrolabs/ego-lite/main/skills/ego-browser/scripts/install.sh',
                tmp_script,
                timeout=60,
                env=ctx.env,
            )
            if not run_cmd(['sh', str(tmp_script)], ctx, capture=False).ok:
                ctx.warn('  ego lite installation failed')
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  ego lite installer download failed: {exc}')
        finally:
            tmp_script.unlink(missing_ok=True)

    if cmd_exists('ego-browser', ctx):
        if run_cmd(['ego-browser', 'nodejs', '-e', "console.log('ego-browser ready')"], ctx).ok:
            if not run_cmd(['ego-browser', 'skill'], ctx).ok:
                ctx.warn('  ego-browser skill failed; update ego lite from https://lite.ego.app/')
        else:
            ctx.warn('  ego-browser runtime check failed')
    else:
        ctx.warn('  Finish ego lite onboarding, then open a new terminal (ensure ~/.local/bin is on PATH).')
        ctx.log(
            'Then run: command -v ego-browser; ego-browser nodejs -e "console.log(\'ego-browser ready\')"; ego-browser skill'
        )

    mirror_ego_browser_skill(ctx)


def run_mac_install(ctx: InstallContext) -> int:
    """Execute the full macOS bootstrap workflow."""
    if not _ensure_xcode_clt(ctx):
        return 1
    _ensure_homebrew(ctx)
    _install_brew_packages(ctx)

    install_rust_toolchain(ctx)
    install_cargo_tools(ctx, _MAC_CARGO_TOOLS)
    if cmd_exists('coreutils', ctx):
        ctx.log('  coreutils already installed')
    elif cmd_exists('cargo', ctx):
        ctx.log('Installing coreutils')
        if not run_cmd(['cargo', 'install', 'coreutils'], ctx).ok:
            ctx.warn('  failed: coreutils')

    install_oh_my_zsh(ctx)
    install_uv_and_tools(ctx)

    _install_dsh_desktop_mac(ctx)
    desktop_cmd = _find_mac_desktop_dsh_command(ctx)
    install_all_agent_ecosystem(ctx, desktop_dsh_command=desktop_cmd)

    run_mise_install(ctx)

    hostname = socket.gethostname()
    machine_toml = ctx.dotfiles_dir / '.dotter' / f'{hostname}.toml'
    if not machine_toml.is_file():
        ctx.log(f'Creating dotter machine config: .dotter/{hostname}.toml')
        machine_toml.write_text('packages = [ "common", "mac" ]\n', encoding='utf-8')

    ensure_zshenv_zdotdir(ctx)
    configure_git_global(ctx, probe_proxy=True)
    configure_ssh_github_443(ctx)
    deploy_dotter(ctx, fatal=False)

    zsh_bin = which('zsh', ctx) or '/bin/zsh'
    if ctx.env.get('SHELL', '') != zsh_bin:
        ctx.log(f'Default shell is {ctx.env.get("SHELL", "")} — to switch, run: chsh -s {zsh_bin}')

    _install_ego_lite_mac(ctx)
    ctx.log('Done. Open a new terminal to pick up the environment.')
    print('\n' + '=' * 60, flush=True)
    return 0
