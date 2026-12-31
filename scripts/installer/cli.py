"""CLI argument parsing and platform dispatch for the unified dotfiles installer."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .agents import install_ai_clis_only, install_cua, uninstall_agents
from .context import LOCAL_PROXY_URLS, InstallContext, detect_platform
from .desktop_apps import restore_apps, scan_apps
from .platform_linux import run_linux_install
from .platform_mac import run_mac_install
from .platform_windows import run_windows_install
from .shell import configure_session_proxy_env, environment_proxy


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='install.py',
        description='Unified cross-platform dotfiles & AI coding-agent bootstrap (Windows / macOS / Linux / WSL2).',
    )
    parser.add_argument(
        '--no-init',
        action='store_true',
        help='Skip restoring catalogued desktop apps after platform bootstrap.',
    )
    parser.add_argument(
        '--uninstallagents',
        '--uninstall-agents',
        dest='uninstall_agents',
        action='store_true',
        help='Uninstall all AI agent CLIs and remove their config/cache directories.',
    )
    parser.add_argument(
        '--ai-clis-only',
        action='store_true',
        help='Install/update AI coding CLIs and shared skills (entry point used by `cargo make install-ai-clis`).',
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        '--cua-only', action='store_true', help='Install Cua and connect cua-driver to installed agents.'
    )
    mode.add_argument(
        '--rustdesk-only', action='store_true', help='Install RustDesk only.'
    )
    mode.add_argument('--scan-desktop-apps', action='store_true', help='Windows: record GitHub desktop apps.')
    mode.add_argument(
        '--desktop-apps-only',
        action='store_true',
        help='Restore catalogued desktop apps only without running platform bootstrap (Windows / macOS / Linux).',
    )
    parser.add_argument(
        '--dry-run', action='store_true', help='Preview --desktop-apps-only without downloading/installing.'
    )
    parser.add_argument(
        '--download-only', action='store_true', help='Cache verified desktop installers without running them.'
    )
    parser.add_argument('--app', action='append', default=[], help='Select a desktop app ID; may be repeated.')
    parser.add_argument(
        '--dotfiles-dir',
        default='',
        help='Path to dotfiles repository checkout (defaults to DOTFILES_DIR env var or repo root).',
    )
    parser.add_argument(
        '--proxy-url', default=None, help='Proxy URL (default: try localhost ports 7890 then 7897; pass "" to disable).'
    )
    parser.add_argument(
        '--skip-xcode', action='store_true', help='macOS only: skip Xcode Command Line Tools installation check.'
    )
    parser.add_argument(
        '--hostname',
        default='',
        help='WSL only: set Linux hostname via hostnamectl (also honors SET_HOSTNAME env var).',
    )
    parser.add_argument(
        '--platform',
        choices=('auto', 'linux', 'mac', 'windows'),
        default='auto',
        help='Override detected platform (defaults to auto).',
    )
    return parser


def resolve_dotfiles_dir(arg_value: str, repo_root: Path, env: dict[str, str]) -> Path:
    """Resolve and validate the dotfiles repository checkout directory."""
    raw = arg_value or env.get('DOTFILES_DIR') or str(repo_root)
    resolved = Path(raw).expanduser().resolve()
    if not (resolved / '.dotter' / 'global.toml').is_file():
        raise RuntimeError(f'DOTFILES_DIR must point to a dotfiles checkout (missing .dotter/global.toml): {resolved}')
    return resolved


def _validate_desktop_args(args: argparse.Namespace, parser: argparse.ArgumentParser, *, is_windows: bool) -> None:
    """Reject ambiguous desktop modes and accidental global dry-run flags."""
    if (args.dry_run or args.download_only or args.app) and not args.desktop_apps_only:
        parser.error('--dry-run, --download-only and --app require --desktop-apps-only')
    if args.rustdesk_only and (args.no_init or args.uninstall_agents or args.ai_clis_only):
        parser.error('--rustdesk-only cannot be combined with --no-init or agent modes')
    if args.cua_only and (args.no_init or args.uninstall_agents or args.ai_clis_only):
        parser.error('--cua-only cannot be combined with --no-init or agent modes')
    if args.no_init and (
        args.uninstall_agents or args.ai_clis_only or args.scan_desktop_apps or args.desktop_apps_only
    ):
        parser.error('--no-init cannot be combined with desktop-only, agent-only or inventory modes')
    if (args.scan_desktop_apps or args.desktop_apps_only) and (args.uninstall_agents or args.ai_clis_only):
        parser.error('Desktop app modes cannot be combined with agent modes')
    if args.scan_desktop_apps and (os.name != 'nt' or not is_windows):
        parser.error('Desktop app inventory scan (--scan-desktop-apps) requires native Windows')
    runs_desktop_restore = args.desktop_apps_only or not (
        args.no_init or args.uninstall_agents or args.ai_clis_only or args.cua_only or args.scan_desktop_apps
    )
    if runs_desktop_restore and is_windows and os.name != 'nt':
        parser.error('Windows desktop app restore requires native Windows')


def _configure_proxy(arg_value: str | None, env: dict[str, str], *, is_windows: bool) -> str:
    """Keep custom inherited proxies session-only, out of Git, APT and user settings."""
    if arg_value is not None:
        candidates = (arg_value,)
    elif environment_proxy(env) not in ('', LOCAL_PROXY_URLS[0]):
        candidates = ('',)
    else:
        candidates = LOCAL_PROXY_URLS
    for url in candidates:
        if configure_session_proxy_env(env, url, explicit=arg_value is not None, is_windows=is_windows):
            return url
    return candidates[0]


def main(argv: list[str] | None = None, *, repo_root: Path | None = None) -> int:
    """Run the unified dotfiles installer CLI."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    env = dict(os.environ)

    plat = detect_platform(override=args.platform, env=env)
    _validate_desktop_args(args, parser, is_windows=plat.is_windows)
    if plat.is_windows:
        # Drop PSModulePath inherited from a parent PowerShell 7 (pwsh) session so neither
        # direct powershell.exe calls nor indirect wrappers (e.g. scoop.cmd -> powershell.exe)
        # load .NET Core PS 7 modules into Windows PowerShell 5.1.
        for key in [k for k in env if k.upper() == 'PSMODULEPATH']:
            del env[key]
    default_root = repo_root if repo_root is not None else Path(__file__).resolve().parents[2]
    dotfiles_dir = Path(args.dotfiles_dir or env.get('DOTFILES_DIR') or str(default_root)).expanduser().resolve()
    if not args.uninstall_agents:
        try:
            dotfiles_dir = resolve_dotfiles_dir(args.dotfiles_dir, default_root, env)
        except RuntimeError as exc:
            print(f'[err] {exc}', file=sys.stderr)
            return 1

    proxy_url = args.proxy_url or ''
    if not (args.uninstall_agents or args.scan_desktop_apps or args.dry_run):
        proxy_url = _configure_proxy(args.proxy_url, env, is_windows=plat.is_windows)
    skip_xcode = args.skip_xcode or env.get('SKIP_XCODE') == '1'
    set_hostname = args.hostname or env.get('SET_HOSTNAME', '')

    ctx = InstallContext(
        dotfiles_dir=dotfiles_dir,
        platform=plat,
        env=env,
        proxy_url=proxy_url,
        proxy_explicit=args.proxy_url is not None,
        skip_xcode=skip_xcode,
        set_hostname=set_hostname,
    )

    if args.cua_only:
        return 0 if install_cua(ctx) else 1

    if args.scan_desktop_apps or args.desktop_apps_only:
        return _run_desktop_mode(ctx, args)

    if args.uninstall_agents:
        uninstall_agents(ctx)
        return 0

    if args.ai_clis_only:
        install_ai_clis_only(ctx)
        return 0

    return _run_platform_mode(ctx, args)


def _run_platform_mode(ctx: InstallContext, args: argparse.Namespace) -> int:
    """Bootstrap the host and restore catalogued desktop apps unless --no-init is set."""
    if args.rustdesk_only:
        return restore_apps(ctx, dry_run=False, download_only=False, app_ids=['rustdesk'])

    if ctx.platform.is_windows:
        result = run_windows_install(ctx)
    elif ctx.platform.is_mac:
        result = run_mac_install(ctx)
    else:
        result = run_linux_install(ctx)
    if args.no_init:
        return result
    if result != 0:
        if ctx.platform.is_linux and ctx.sudo_unavailable:
            ctx.warn('System setup incomplete. Continuing with user-level desktop apps.')
            restore_apps(ctx, dry_run=False, download_only=False, app_ids=[])
        return result
    return restore_apps(ctx, dry_run=False, download_only=False, app_ids=[])


def _run_desktop_mode(ctx: InstallContext, args: argparse.Namespace) -> int:
    """Dispatch inventory or restoration without running the platform bootstrap."""
    if args.scan_desktop_apps:
        return scan_apps(ctx)
    return restore_apps(ctx, dry_run=args.dry_run, download_only=args.download_only, app_ids=args.app)
