"""CLI argument parsing and platform dispatch for the unified dotfiles installer."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .agents import install_ai_clis_only, uninstall_agents
from .context import InstallContext, detect_platform
from .platform_linux import run_linux_install
from .platform_mac import run_mac_install
from .platform_windows import run_windows_install


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='install.py',
        description='Unified cross-platform dotfiles & AI coding-agent bootstrap (Windows / macOS / Linux / WSL2).',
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
        help='Install/update AI coding CLIs only (entry point used by `cargo make install-ai-clis`).',
    )
    parser.add_argument(
        '--dotfiles-dir',
        default='',
        help='Path to dotfiles repository checkout (defaults to DOTFILES_DIR env var or repo root).',
    )
    parser.add_argument(
        '--proxy-url', default=None, help='Proxy URL (default: http://127.0.0.1:7890; pass "" to disable).'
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


def main(argv: list[str] | None = None, *, repo_root: Path | None = None) -> int:
    """Run the unified dotfiles installer CLI."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    env = dict(os.environ)

    plat = detect_platform(override=args.platform, env=env)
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

    proxy_url = 'http://127.0.0.1:7890' if args.proxy_url is None else args.proxy_url
    skip_xcode = args.skip_xcode or env.get('SKIP_XCODE') == '1'
    set_hostname = args.hostname or env.get('SET_HOSTNAME', '')

    ctx = InstallContext(
        dotfiles_dir=dotfiles_dir,
        platform=plat,
        env=env,
        proxy_url=proxy_url,
        skip_xcode=skip_xcode,
        set_hostname=set_hostname,
    )

    if args.uninstall_agents:
        uninstall_agents(ctx)
        return 0

    if args.ai_clis_only:
        install_ai_clis_only(ctx)
        return 0

    if plat.is_windows:
        return run_windows_install(ctx)
    if plat.is_mac:
        return run_mac_install(ctx)
    return run_linux_install(ctx)
