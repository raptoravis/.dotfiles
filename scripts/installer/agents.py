"""Cross-platform AI coding agent CLIs, MCP servers, plugins, skills, and uninstaller."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from .context import InstallContext
from .filesystem import ensure_skill_link, refresh_checkout, register_agy_skill_entries
from .instructions import install_all_agent_instructions
from .native_installers import (
    install_agy,
    install_claude_native,
    install_cua_driver,
    install_grok_native,
    install_herdr,
    install_omp_native,
    install_opencode_windows,
)
from .npm_state import installed_state, npm_install_if_missing, npm_install_if_stale, npm_migrate_legacy
from .plugin_state import (
    PluginStateError,
    claude_state,
    claude_version,
    codex_state,
    dsh_inventory,
    grok_state,
    marketplace_entry,
    opencode_state,
    outdated_state,
)
from .shell import cmd_exists, get_env_path, normalize_path_entry, prepend_path, run_cmd, which


GH_MCP_URL = 'https://api.githubcopilot.com/mcp/'

DSH_BUNDLES: tuple[str, ...] = (
    'github:raptoravis/yunxing',
    '@liustack/modlens',
    '@nanmicoder/dsh-agent-teams',
    'github:lcx9451/dsh-engineering-skill-pack',
    'dsh-mnemon',
    'dsh-image-gen',
    'github:icyaaaww/dsh-soul',
    'dsh-cost-meter',
)
DSH_WEB_EXTRA: tuple[str, ...] = ('dshmarket', 'dsh-context')
RETIRED_DSH_BOTS: tuple[str, ...] = ('ds-bot', 'dsh-bot')
BRIARFORGE_SKILLS: tuple[str, ...] = ('design-principles', 'project-goals', 'empirical-research')

_DSH_REJECTION_RE = re.compile(r'installation rejected', re.IGNORECASE)
_DSH_FAILURE_RE = re.compile(
    r'installation rejected|incompatible with dsh|plugin command failed|ERR_PNPM_|error:', re.IGNORECASE
)
_DSH_REQ_STRIP_RE = re.compile(r': requirements \{.*$')
_OPENCODE_MAJOR_RE = re.compile(r'(\d+)\.')
_NPM_LAUNCHER_VER_RE = re.compile(r'@([^@\s]+)$')


# ---------------------------------------------------------------------------
# Entry point for `cargo make install-ai-clis`
# ---------------------------------------------------------------------------


def _repair_codex(ctx: InstallContext, version: str, *, launcher: Path | None = None) -> None:
    """Restore a missing npm launcher or platform binary without upgrading Codex."""
    target = f'@openai/codex@{version}'
    missing = 'codex.cmd' if launcher else 'platform dependency'
    ctx.log(f'Repairing missing Codex {missing} for {target}')
    repair = run_cmd(['npm', 'install', '-g', '--include=optional', target], ctx)
    if not repair.ok:
        ctx.warn(f'Codex CLI repair failed: {repair.stderr.strip()}')
        return
    if launcher:
        if not launcher.is_file():
            ctx.warn(f'Codex CLI launcher still missing after repair: {launcher}')
            return
        prepend_path(ctx, launcher.parent)
    check = run_cmd(['codex', '--version'], ctx, timeout=30)
    if not check.ok:
        ctx.warn(f'Codex CLI still unavailable after repair: {check.stderr.strip()}')
        return
    ctx.log(f'Codex CLI repaired: {check.stdout.strip()}')


def _codex_missing_platform_dependency(ctx: InstallContext) -> bool:
    """Only the npm launcher's explicit missing-binary error warrants a reinstall."""
    probe = run_cmd(['codex', '--version'], ctx, timeout=30)
    if not probe.ok:
        if 'Missing optional dependency @openai/codex-' in probe.stderr:
            return True
        ctx.warn(f'Codex CLI check failed: {probe.stderr.strip()}')
    return False


def _install_codex(ctx: InstallContext) -> None:
    """Check the launcher even when npm preserves the installed version."""
    pkg = '@openai/codex'
    npm_install_if_stale(ctx, pkg, 'Codex CLI')
    off_path = ctx.platform.is_windows and not cmd_exists('codex', ctx)
    if not off_path and not _codex_missing_platform_dependency(ctx):
        return

    root = run_cmd(['npm', 'root', '-g'], ctx, timeout=30)
    version = installed_state(root.stdout.strip(), pkg) if root.ok else 'unknown'
    if version in {'missing', 'unknown'}:
        reason = 'Codex CLI not on PATH' if off_path else 'Codex platform dependency missing'
        ctx.warn(f'{reason}; cannot verify global npm version, skipping repair')
        return

    if off_path:
        # Windows npm puts launchers next to node_modules, including under custom Scoop prefixes.
        launcher = Path(root.stdout.strip()).parent / 'codex.cmd'
        if not launcher.is_file():
            _repair_codex(ctx, version, launcher=launcher)
            return
        prepend_path(ctx, launcher.parent)
        ctx.log(f'Using npm launcher for this install: {launcher}')
        if not _codex_missing_platform_dependency(ctx):
            return
    _repair_codex(ctx, version)


def install_ai_clis_only(ctx: InstallContext) -> None:
    """Install/update AI coding CLIs and shared skills (used by `cargo make install-ai-clis`)."""
    install_claude_native(ctx)
    if ctx.platform.is_windows:
        install_opencode_windows(ctx)
    _install_codex(ctx)
    for pkg in ('@deepseek-ai/dsh', '@deepseek-harness-tui/dsh-tui'):
        npm_install_if_stale(ctx, pkg, pkg)
    if npm_migrate_legacy(ctx, '@mariozechner/pi-coding-agent'):
        npm_install_if_stale(ctx, '@earendil-works/pi-coding-agent', 'Pi', ('--ignore-scripts',))
    if not ctx.platform.is_windows and npm_migrate_legacy(ctx, 'opencode-ai'):
        npm_install_if_stale(ctx, '@opencode/cli', 'OpenCode')
    if npm_migrate_legacy(ctx, '@xai-official/grok'):
        install_grok_native(ctx)
    install_omp_native(ctx)
    install_agy(ctx)
    _install_briarforge_skills(ctx)


# ---------------------------------------------------------------------------
# Full npm CLI & utility suite + standalone pnpm
# ---------------------------------------------------------------------------


def _connect_cua_driver(ctx: InstallContext) -> bool:
    ctx.log('Connecting Cua Driver to installed agents')
    env = {}
    if ctx.platform.is_windows:
        # Cua may pick npm's extensionless POSIX shim before codex.cmd (WinError 193).
        # Prefer the bundled executable only for this child process.
        codex = which('codex', ctx)
        if codex and Path(codex).suffix.lower() == '.cmd':
            package = Path(codex).parent / 'node_modules' / '@openai' / 'codex'
            vendor = package / 'node_modules' / '@openai' / f'codex-win32-{ctx.platform.arch}' / 'vendor'
            exe = next(vendor.glob('*/*/codex.exe'), None)
            if exe and exe.is_file():
                env['PATH'] = f'{exe.parent};{get_env_path(ctx.env)}'

    # A partial connection failure can still return exit code zero.
    result = run_cmd(['cua-driver', 'connect', '--json'], ctx, env=env, timeout=120)
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        ctx.warn(f'cua-driver connect failed: {(result.stderr or result.stdout).strip()}')
        return False
    ok = result.ok and report.get('ok', False)
    for agent in report.get('agents', []):
        status = agent['status']
        message = f"{agent['name']}: {status}"
        if agent.get('detail'):
            message += f" ({agent['detail']})"
        if status == 'failed':
            ctx.warn(message)
            ok = False
        else:
            ctx.log(message)
    return ok


def install_cua(ctx: InstallContext) -> bool:
    """Install Cua and connect the driver to any agents discovered on this run."""
    driver_ok = install_cua_driver(ctx) and _connect_cua_driver(ctx)

    if not cmd_exists('cua', ctx, local_only=True):
        if not cmd_exists('npm', ctx, local_only=True):
            ctx.warn('npm is required to install the Cua CLI (@trycua/cua)')
            return False
        ctx.log('Installing Cua CLI via npm')
        if not npm_install_if_missing(ctx, '@trycua/cua'):
            return False
    version = run_cmd(['cua', '--version'], ctx, timeout=30)
    if not version.ok:
        ctx.warn(f'cua --version failed. Check the npm global bin directory on PATH. {version.stderr.strip()}')
        return False
    ctx.log(version.stdout.strip())
    return driver_ok


def install_npm_clis_and_tools(ctx: InstallContext) -> None:
    """Install utility npm CLIs, AI coding CLIs, and standalone pnpm."""
    if not cmd_exists('npm', ctx):
        ctx.warn('npm not on PATH -- skipping npm-based CLI installs')
        return

    for bin_name, pkg_name, desc in (
        ('hostc', 'hostc', 'hostc (edge tunnel CLI)'),
        ('claude-mem', 'claude-mem', 'claude-mem'),
    ):
        if not cmd_exists(bin_name, ctx):
            ctx.log(f'Installing {desc} via npm')
            npm_install_if_missing(ctx, pkg_name)

    _install_codex(ctx)

    if npm_migrate_legacy(ctx, '@mariozechner/pi-coding-agent'):
        npm_install_if_stale(ctx, '@earendil-works/pi-coding-agent', 'Pi coding agent', ('--ignore-scripts',))

    if not ctx.platform.is_windows and npm_migrate_legacy(ctx, 'opencode-ai'):
        npm_install_if_stale(ctx, '@opencode/cli', 'OpenCode CLI')

    if npm_migrate_legacy(ctx, '@xai-official/grok'):
        install_grok_native(ctx)
        prepend_path(ctx, ctx.grok_bin_dir)
        if not ctx.platform.is_windows:
            prepend_path(ctx, ctx.local_bin)

    npm_install_if_stale(ctx, '@deepseek-ai/dsh', 'DeepSeek Harness CLI')
    npm_install_if_stale(ctx, '@deepseek-harness-tui/dsh-tui', 'DeepSeek Harness TUI')


def install_standalone_pnpm(ctx: InstallContext) -> None:
    """Ensure standalone pnpm executes cleanly (avoiding broken corepack shims)."""
    if not cmd_exists('npm', ctx):
        ctx.warn('npm not on PATH -- skipping pnpm install')
        return
    ver_res = run_cmd(['pnpm', '--version'], ctx) if cmd_exists('pnpm', ctx) else None
    if ver_res and ver_res.ok:
        ctx.log(f'pnpm: {ver_res.stdout.strip()}')
        return
    ctx.log('Installing standalone pnpm via npm')
    npm_install_if_missing(ctx, 'pnpm')


# ---------------------------------------------------------------------------
# Claude helpers & settings.json
# ---------------------------------------------------------------------------


def _copy_claude_helper_files(ctx: InstallContext, claude_dir: Path) -> None:
    src_dir = ctx.dotfiles_dir / 'common' / 'claude'
    if not src_dir.is_dir():
        return
    ctx.log('Deploying Claude Code statusline / claude-hud helpers')
    try:
        hud_dir = claude_dir / 'plugins' / 'claude-hud'
        hud_dir.mkdir(parents=True, exist_ok=True)
        copies = (
            (src_dir / 'statusline.mjs', claude_dir / 'statusline.mjs'),
            (src_dir / 'claude-hud-usage-refresh.mjs', claude_dir / 'claude-hud-usage-refresh.mjs'),
            (src_dir / 'claude-hud-config.json', hud_dir / 'config.json'),
        )
        for src, dst in copies:
            if dst.is_symlink() or dst.exists():
                dst.unlink()
            shutil.copy2(src, dst)
    except OSError as exc:
        ctx.warn(f'  claude helper deploy failed: {exc}')


def deploy_claude_helpers_and_settings(ctx: InstallContext) -> None:
    """Deploy statusline/claude-hud helper files and configure Claude Code settings.json."""
    claude_dir = ctx.claude_config_dir
    _copy_claude_helper_files(ctx, claude_dir)

    settings_path = claude_dir / 'settings.json'
    try:
        raw: dict[str, Any] = {}
        if settings_path.is_file():
            try:
                parsed = json.loads(settings_path.read_text(encoding='utf-8-sig'))
                if isinstance(parsed, dict):
                    raw = parsed
            except json.JSONDecodeError:
                raw = {}
        changed = False
        perms = raw.setdefault('permissions', {})
        if not isinstance(perms, dict):
            perms = {}
            raw['permissions'] = perms
        if perms.get('defaultMode') != 'bypassPermissions':
            perms['defaultMode'] = 'bypassPermissions'
            changed = True

        status_line = raw.get('statusLine')
        if not (isinstance(status_line, dict) and status_line.get('command')):
            script_posix = str(claude_dir / 'statusline.mjs').replace('\\', '/').replace("'", "'\\''")
            raw['statusLine'] = {'type': 'command', 'command': f"node '{script_posix}'"}
            changed = True

        if changed:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(json.dumps(raw, indent=2) + '\n', encoding='utf-8')
    except OSError as exc:
        ctx.warn(f'  failed to configure Claude permissions / HUD statusline: {exc}')


# ---------------------------------------------------------------------------
# MCP server registrations
# ---------------------------------------------------------------------------


def _resolve_github_pat(ctx: InstallContext) -> str:
    pat = ctx.env.get('GITHUB_PERSONAL_ACCESS_TOKEN') or ctx.env.get('GH_TOKEN') or ''
    if pat:
        return pat.strip()
    if cmd_exists('gh', ctx):
        res = run_cmd(['gh', 'auth', 'token'], ctx)
        if res.ok and res.stdout.strip():
            return res.stdout.strip()
    return ''


def _merge_opencode_mcp_json(ctx: InstallContext, file_path: Path, additions: dict[str, Any]) -> None:
    try:
        doc: dict[str, Any] = {}
        if file_path.is_file():
            parsed = json.loads(file_path.read_text(encoding='utf-8-sig'))
            if isinstance(parsed, dict):
                doc = parsed
        mcp = doc.get('mcp')
        if not isinstance(mcp, dict):
            mcp = {}
            doc['mcp'] = mcp
        servers = mcp.get('servers')
        if not isinstance(servers, dict):
            servers = {}
            mcp['servers'] = servers
        changed = False
        for key, val in additions.items():
            if key not in servers:
                servers[key] = val
                changed = True
        if changed:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
    except (OSError, json.JSONDecodeError) as exc:
        ctx.warn(f'  failed to register opencode MCP servers: {exc}')


def _register_github_mcp(ctx: InstallContext, *, has_claude: bool, has_codex: bool, pat: str) -> None:
    if has_claude:
        if run_cmd(['claude', 'mcp', 'get', 'github'], ctx).ok:
            ctx.log('github MCP already registered for Claude Code (user scope)')
        elif pat:
            ctx.log('Registering github MCP for Claude Code (remote HTTP, PAT header)')
            res = run_cmd(
                [
                    'claude',
                    'mcp',
                    'add',
                    '--transport',
                    'http',
                    'github',
                    GH_MCP_URL,
                    '-H',
                    f'Authorization: Bearer {pat}',
                    '-s',
                    'user',
                ],
                ctx,
            )
            if not res.ok:
                ctx.warn('  github MCP registration failed for Claude Code')
        else:
            ctx.warn(
                "  no GitHub PAT found (set GITHUB_PERSONAL_ACCESS_TOKEN or run 'gh auth login') "
                '— skipping github MCP for Claude Code'
            )

    if has_codex:
        ctx.log("Registering github MCP for Codex (remote HTTP; run 'codex mcp login github' to OAuth)")
        if not run_cmd(['codex', 'mcp', 'add', 'github', '--url', GH_MCP_URL], ctx).ok:
            ctx.log("  github MCP already registered for Codex (or see 'codex mcp list')")


def register_mcp_servers(ctx: InstallContext) -> None:
    """Register context7, chrome-devtools, fetch, and github MCP servers for Claude, Codex, and OpenCode."""
    has_claude = cmd_exists('claude', ctx, local_only=True)
    has_codex = cmd_exists('codex', ctx, local_only=True)
    has_opencode = cmd_exists('opencode', ctx, local_only=True)
    win_npx = ['cmd', '/c', 'npx'] if ctx.platform.is_windows else ['npx']

    stdio_specs = (
        ('context7', ['npx', '-y', '@upstash/context7-mcp']),
        ('chrome-devtools', [*win_npx, '-y', 'chrome-devtools-mcp@latest']),
        ('fetch', [*win_npx, '-y', 'mcp-fetch-server']),
    )
    for name, cmd_args in stdio_specs:
        if has_claude:
            ctx.log(f'Registering {name} MCP for Claude Code (idempotent)')
            if not run_cmd(['claude', 'mcp', 'add', name, '-s', 'user', '--', *cmd_args], ctx).ok:
                ctx.log(f"  {name} MCP already registered for Claude Code (or see 'claude mcp list')")
        if has_codex:
            ctx.log(f'Registering {name} MCP for Codex (idempotent)')
            if not run_cmd(['codex', 'mcp', 'add', name, '--', *cmd_args], ctx).ok:
                ctx.log(f"  {name} MCP already registered for Codex (or see 'codex mcp list')")

    pat = _resolve_github_pat(ctx)
    _register_github_mcp(ctx, has_claude=has_claude, has_codex=has_codex, pat=pat)

    if has_opencode:
        ctx.log('Registering github + chrome-devtools + fetch + context7 MCP for opencode')
        gh_entry: dict[str, Any] = {'type': 'remote', 'url': GH_MCP_URL, 'oauth': False}
        if pat:
            gh_entry['headers'] = {'Authorization': f'Bearer {pat}'}
        _merge_opencode_mcp_json(
            ctx,
            ctx.xdg_config_home / 'opencode' / 'opencode.json',
            {
                'github': gh_entry,
                'chrome-devtools': {'type': 'local', 'command': ['npx', '-y', 'chrome-devtools-mcp@latest']},
                'fetch': {
                    'type': 'local',
                    'command': ['npx', '-y', 'mcp-fetch-server'],
                    'timeout': {'startup': 120000},
                },
                'context7': {'type': 'local', 'command': ['npx', '-y', '@upstash/context7-mcp']},
            },
        )


# ---------------------------------------------------------------------------
# Plugins: Claude, Codex, OpenCode, DSH, Grok
# ---------------------------------------------------------------------------


def _inspect_claude_plugin_state(ctx: InstallContext, name: str, repo: str) -> tuple[str, str] | None:
    catalog_res = run_cmd(['claude', 'plugin', 'marketplace', 'list', '--json'], ctx)
    if not catalog_res.ok:
        ctx.warn(f'  Claude catalog query failed; skipping {name}')
        return None
    try:
        rows = json.loads(catalog_res.stdout.lstrip('\ufeff'))
        if (
            marketplace_entry(rows, name) is None
            and not run_cmd(['claude', 'plugin', 'marketplace', 'add', repo], ctx).ok
        ):
            ctx.warn(f'  Claude catalog add failed; skipping {name}')
            return None
        if not run_cmd(['claude', 'plugin', 'marketplace', 'update', name], ctx).ok:
            ctx.warn(f'  Claude catalog refresh failed; skipping {name}')
            return None
        refreshed_res = run_cmd(['claude', 'plugin', 'marketplace', 'list', '--json'], ctx)
        inv_res = run_cmd(['claude', 'plugin', 'list', '--json'], ctx) if refreshed_res.ok else None
        if not refreshed_res.ok or inv_res is None or not inv_res.ok:
            ctx.warn(f'  Claude inventory/catalog failed; skipping {name}')
            return None
        version = claude_version(json.loads(refreshed_res.stdout.lstrip('\ufeff')), name)
        state = claude_state(json.loads(inv_res.stdout.lstrip('\ufeff')), name, version)
    except (json.JSONDecodeError, PluginStateError) as exc:
        ctx.warn(f'  Claude plugin state unknown for {name}: {exc}')
        return None
    return state, version


def install_or_update_claude_plugin(ctx: InstallContext, name: str, repo: str) -> bool:
    """Fail-closed install/update for a user-scope Claude Code marketplace plugin."""
    inspected = _inspect_claude_plugin_state(ctx, name, repo)
    if inspected is None:
        return False
    state, version = inspected
    if state == 'current':
        ctx.log(f'  {name} Claude plugin already current ({version})')
        return True
    action = 'install' if state == 'missing' else 'update'
    ok = run_cmd(['claude', 'plugin', action, f'{name}@{name}', '--scope', 'user'], ctx).ok
    if not ok:
        ctx.warn(f'  Claude plugin {action} {name} failed')
    return ok


def _refresh_codex_marketplace(ctx: InstallContext, state: str) -> bool:
    if not run_cmd(['codex', 'plugin', 'marketplace', 'add', 'raptoravis/yunxing'], ctx).ok:
        ctx.warn('  Codex marketplace add failed; skipping plugin add')
        return False
    if not ctx.platform.is_windows:
        if not run_cmd(['codex', 'plugin', 'marketplace', 'upgrade', 'yunxing'], ctx).ok:
            ctx.warn('  Codex marketplace prerequisite failed; skipping plugin add')
            return False
        return True

    mp_dir = ctx.codex_home / '.tmp' / 'marketplaces' / 'yunxing'
    if not (mp_dir / '.git').exists():
        ctx.warn('  Codex marketplace checkout missing; skipping plugin add')
        return False
    if not run_cmd(['git', '-C', str(mp_dir), 'pull', '--ff-only', '--quiet'], ctx).ok:
        ctx.warn('  Codex marketplace refresh failed; skipping plugin add')
        return False
    if state == 'stale':
        cache_root = (ctx.codex_home / 'plugins' / 'cache').resolve()
        cache_target = (ctx.codex_home / 'plugins' / 'cache' / 'yunxing').resolve()
        if str(cache_target).lower().startswith(str(cache_root).lower() + os.sep) and cache_target.exists():
            shutil.rmtree(cache_target, ignore_errors=True)
    return True


def _install_codex_yunxing(ctx: InstallContext, yunxing_src: Path, yunxing_fresh: bool) -> None:
    if not cmd_exists('codex', ctx):
        return
    inv_res = None
    if yunxing_fresh:
        ctx.log('Checking yunxing Codex plugin inventory (timeout: 30s)')
        # An unfiltered list initializes/fetches the remote OpenAI catalog. Only
        # this local marketplace is needed to decide whether yunxing needs updating.
        inv_res = run_cmd(['codex', 'plugin', 'list', '--marketplace', 'yunxing', '--json'], ctx, timeout=30)
        if not inv_res.ok:
            ctx.warn(f'  Codex plugin inventory failed: {inv_res.stderr.strip()}')
    if not yunxing_fresh or inv_res is None or not inv_res.ok:
        ctx.warn('  Codex inventory or fresh yunxing metadata unavailable; skipping plugin changes')
        return
    try:
        state = codex_state(json.loads(inv_res.stdout.lstrip('\ufeff')), yunxing_src / '.codex-plugin' / 'plugin.json')
    except (json.JSONDecodeError, PluginStateError) as exc:
        ctx.warn(f'  Codex plugin state unknown: {exc}')
        return
    if state == 'current':
        ctx.log('  yunxing Codex plugin already current')
        return
    if _refresh_codex_marketplace(ctx, state) and not run_cmd(['codex', 'plugin', 'add', 'yunxing@yunxing'], ctx).ok:
        ctx.warn('  codex plugin add failed')


def _install_opencode_yunxing(ctx: InstallContext) -> None:
    if not cmd_exists('opencode', ctx, local_only=True):
        ctx.warn('opencode CLI not on PATH -- skipping OpenCode plugin install')
        return
    ver_res = run_cmd(['opencode', '--version'], ctx)
    first_line = ver_res.stdout.splitlines()[0].strip() if ver_res.ok and ver_res.stdout.strip() else ''
    match = _OPENCODE_MAJOR_RE.search(first_line)
    major = int(match.group(1)) if match else 0
    if major < 2:
        ctx.warn(f'OpenCode v2 is required for yunxing; found {first_line or "unknown"}')
        return

    if ctx.platform.is_wsl and not run_cmd(['opencode', 'service', 'set', 'port', '49375'], ctx).ok:
        ctx.warn('  opencode service set port 49375 failed')

    config_path = ctx.xdg_config_home / 'opencode' / 'opencode.json'
    try:
        state = opencode_state(config_path)
    except PluginStateError as exc:
        ctx.warn(f'  OpenCode plugin state unknown: {exc}')
        return
    if state == 'current':
        ctx.log('  yunxing OpenCode branch spec already configured')
        return
    if not run_cmd(['opencode', 'plugin', 'add', 'github:raptoravis/yunxing#main'], ctx).ok:
        ctx.warn('  opencode plugin add failed')


def dsh_plugin_name(spec: str) -> str:
    """Extract canonical plugin package name from a dsh plugin spec."""
    if spec.startswith('github:'):
        return spec.rsplit('/', 1)[-1]
    return spec


def _dsh_failure_reason(output: str) -> str:
    lines = output.splitlines()
    for pattern in (_DSH_REJECTION_RE, _DSH_FAILURE_RE):
        for line in lines:
            if pattern.search(line):
                cleaned = _DSH_REQ_STRIP_RE.sub('', line).strip()
                return cleaned[:220]
    return ''


def _dsh_allow_version_hint(output: str) -> str:
    for line in output.splitlines():
        if 'to accept the risk, run:' in line and 'allow-version' in line:
            return line.strip()
    return ''


def ensure_dsh_profile_peer_rules(ctx: InstallContext, profile: str) -> None:
    """Ensure pnpm-workspace.yaml for a dsh profile ignores expected peer dependency warnings."""
    ws_file = ctx.dsh_home / 'profiles' / profile / 'pnpm-workspace.yaml'
    if not ws_file.is_file():
        return
    try:
        content = ws_file.read_text(encoding='utf-8-sig')
    except OSError:
        return
    if re.search(r'(?m)^peerDependencyRules:', content):
        return

    lines = ['', 'peerDependencyRules:', '  ignoreMissing:', "    - '@deepseek-ai/*'", '    - react', '    - react-dom']
    react_pkg = ctx.dsh_home / 'profiles' / profile / 'node_modules' / 'react' / 'package.json'
    if react_pkg.is_file():
        try:
            react_ver = str(json.loads(react_pkg.read_text(encoding='utf-8-sig')).get('version', ''))
            major_match = re.match(r'^(\d+)\.', react_ver)
            if major_match:
                lines.extend(['  allowedVersions:', f"    'dsh-working-activity>react': '^{major_match.group(1)}'"])
        except (OSError, json.JSONDecodeError):
            pass

    suffix = '\n'.join(lines) + '\n'
    try:
        with ws_file.open('a', encoding='utf-8') as handle:
            handle.write(suffix)
    except OSError as exc:
        ctx.warn(f'  could not update {ws_file}: {exc}')


def _query_dsh_outdated(ctx: InstallContext, profile: str, installed_names: list[str]) -> set[str] | None:
    if not installed_names:
        return set()
    profile_dir = ctx.dsh_home / 'profiles' / profile
    out_res = run_cmd(['pnpm', '--dir', str(profile_dir), 'outdated', *installed_names, '--format', 'json'], ctx)
    try:
        raw_out = json.loads((out_res.stdout or '{}').lstrip('\ufeff') or '{}')
        return set(outdated_state(raw_out, out_res.returncode))
    except (json.JSONDecodeError, PluginStateError) as exc:
        ctx.warn(f'  could not check dsh plugin versions on {profile}; skipping profile ({exc})')
        return None


def dsh_plugins_install_or_update(
    ctx: InstallContext, profile: str, specs: tuple[str, ...] | list[str], *, dsh_command: str = 'dsh'
) -> bool:
    """Install missing or update outdated dsh plugins for a profile (fail-closed)."""
    inv_res = run_cmd([dsh_command, 'plugin', '--profile', profile, 'list', '--json'], ctx)
    if not inv_res.ok:
        ctx.warn(f'  dsh inventory failed on {profile}; skipping profile')
        return False
    try:
        installed = dsh_inventory(inv_res.stdout)
    except PluginStateError as exc:
        ctx.warn(f'  dsh inventory invalid on {profile}: {exc}')
        return False

    installed_names = [dsh_plugin_name(spec) for spec in specs if dsh_plugin_name(spec) in installed]
    outdated = _query_dsh_outdated(ctx, profile, installed_names)
    if outdated is None:
        return False

    changed = False
    for spec in specs:
        name = dsh_plugin_name(spec)
        if name not in installed:
            changed = True
            ctx.log(f'Installing dsh plugin: {spec} (profile: {profile})')
            res = run_cmd([dsh_command, 'plugin', '--profile', profile, 'add', spec], ctx)
            if not res.ok:
                reason = _dsh_failure_reason(f'{res.stdout}\n{res.stderr}')
                ctx.warn(f'  dsh plugin add {spec} failed{f": {reason}" if reason else ""}')
        elif name in outdated:
            changed = True
            ctx.log(f'Updating dsh plugin: {spec} (profile: {profile})')
            res = run_cmd([dsh_command, 'plugin', '--profile', profile, 'update', name, '--latest'], ctx)
            if not res.ok:
                reason = _dsh_failure_reason(f'{res.stdout}\n{res.stderr}')
                ctx.warn(f'  dsh plugin update {name} failed{f": {reason}" if reason else ""}')

    if not changed:
        ctx.log(f'  dsh plugins already current (profile: {profile})')
    return True


def _prune_retired_dsh_bot_shims(profile_dir: Path) -> None:
    bin_dir = profile_dir / 'node_modules' / '.bin'
    if not bin_dir.is_dir():
        return
    for bot in RETIRED_DSH_BOTS:
        for ext in ('', '.cmd', '.ps1'):
            shim = bin_dir / f'{bot}{ext}'
            if shim.exists() or shim.is_symlink():
                shim.unlink(missing_ok=True)


def _remove_retired_bots_for_profile(ctx: InstallContext, profile: str, dsh_command: str) -> None:
    list_res = run_cmd([dsh_command, 'plugin', '--profile', profile, 'list'], ctx)
    if not list_res.ok:
        return
    for bot in RETIRED_DSH_BOTS:
        if f'{bot}@' in list_res.stdout:
            ctx.log(f'Removing retired bot plugin: {bot} (profile: {profile})')
            if not run_cmd([dsh_command, 'plugin', '--profile', profile, 'remove', bot], ctx).ok:
                ctx.warn(f'  bot removal failed: {bot} (profile: {profile})')


def _parse_dsh_tui_launcher_version(stdout: str) -> str:
    for line in stdout.splitlines():
        if '@deepseek-harness-tui/dsh-tui@' in line:
            match = _NPM_LAUNCHER_VER_RE.search(line.strip())
            if match:
                return match.group(1)
    return ''


def sync_dsh_tui_launcher(ctx: InstallContext, *, dsh_command: str = 'dsh') -> None:
    """Sync the dsh-tui profile bundle version to match the global npm launcher version."""
    tui_pkg = ctx.dsh_home / 'profiles' / 'dsh-tui' / 'package.json'
    if not tui_pkg.is_file():
        return
    npm_res = run_cmd(['npm', 'list', '-g', '--depth=0', '@deepseek-harness-tui/dsh-tui'], ctx)
    if not npm_res.ok:
        ctx.warn('  npm launcher inventory failed; skipping dsh TUI sync')
        return
    launcher_ver = _parse_dsh_tui_launcher_version(npm_res.stdout)
    if not launcher_ver:
        return
    inv_res = run_cmd([dsh_command, 'plugin', '--profile', 'dsh-tui', 'list', '--json'], ctx)
    if not inv_res.ok:
        ctx.warn('  dsh-tui inventory failed; skipping TUI sync')
        return
    try:
        installed = dsh_inventory(inv_res.stdout)
    except PluginStateError as exc:
        ctx.warn(f'  dsh-tui inventory invalid; skipping TUI sync: {exc}')
        return
    if installed.get('@deepseek-harness-tui/dsh-tui') == launcher_ver:
        return
    ctx.log(f'Syncing dsh-tui bundle to launcher {launcher_ver}')
    res = run_cmd(
        [dsh_command, 'plugin', '--profile', 'dsh-tui', 'add', f'@deepseek-harness-tui/dsh-tui@{launcher_ver}'], ctx
    )
    if not res.ok:
        combined = f'{res.stdout}\n{res.stderr}'
        reason = _dsh_failure_reason(combined)
        ctx.warn(
            f'  dsh plugin sync @deepseek-harness-tui/dsh-tui@{launcher_ver} failed'
            f'{f": {reason}" if reason else ""}'
        )
        hint = _dsh_allow_version_hint(combined)
        if hint:
            ctx.log(f'  {hint}')


def _cleanup_dsh_cli_retired_plugins(ctx: InstallContext, profiles_root: Path) -> None:
    web_list = run_cmd(['dsh', 'plugin', '--profile', 'web', 'list'], ctx)
    if web_list.ok and 'dsh-browser-use' in web_list.stdout:
        ctx.log('Removing incompatible dsh plugin: dsh-browser-use')
        if not run_cmd(['dsh', 'plugin', '--profile', 'web', 'remove', 'dsh-browser-use'], ctx).ok:
            ctx.warn('  dsh-browser-use removal failed')

    if not profiles_root.is_dir():
        return
    for child in sorted(profiles_root.iterdir()):
        if not child.is_dir():
            continue
        if child.name != 'desktop' and (child / 'package.json').is_file():
            _remove_retired_bots_for_profile(ctx, child.name, 'dsh')
        _prune_retired_dsh_bot_shims(child)


def _manage_cli_dsh_profiles(ctx: InstallContext, profiles_root: Path) -> None:
    seen_profiles: list[str] = []
    if profiles_root.is_dir():
        for child in sorted(profiles_root.iterdir()):
            if not child.is_dir() or child.name == 'desktop' or not (child / 'package.json').is_file():
                continue
            seen_profiles.append(child.name)
            ensure_dsh_profile_peer_rules(ctx, child.name)
            specs = (*DSH_BUNDLES, *DSH_WEB_EXTRA) if child.name == 'web' else DSH_BUNDLES
            dsh_plugins_install_or_update(ctx, child.name, specs)

    if not seen_profiles:
        dsh_plugins_install_or_update(ctx, 'web', (*DSH_BUNDLES, *DSH_WEB_EXTRA))
        ensure_dsh_profile_peer_rules(ctx, 'web')
    if 'dsh-tui' not in seen_profiles:
        dsh_plugins_install_or_update(ctx, 'dsh-tui', DSH_BUNDLES)
        ensure_dsh_profile_peer_rules(ctx, 'dsh-tui')

    _cleanup_dsh_cli_retired_plugins(ctx, profiles_root)
    sync_dsh_tui_launcher(ctx)


def manage_dsh_profiles(ctx: InstallContext, *, desktop_dsh_command: str | None = None) -> None:
    """Manage CLI and optional Desktop DeepSeek Harness profiles, plugins, and shims."""
    profiles_root = ctx.dsh_home / 'profiles'
    if cmd_exists('dsh', ctx, local_only=True):
        _manage_cli_dsh_profiles(ctx, profiles_root)
    else:
        ctx.warn('dsh CLI not on PATH -- skipping dsh plugins (re-run after dsh is installed)')

    desktop_pkg = profiles_root / 'desktop' / 'package.json'
    if desktop_pkg.is_file():
        if desktop_dsh_command:
            ensure_dsh_profile_peer_rules(ctx, 'desktop')
            dsh_plugins_install_or_update(ctx, 'desktop', DSH_BUNDLES, dsh_command=desktop_dsh_command)
            _remove_retired_bots_for_profile(ctx, 'desktop', desktop_dsh_command)
            _prune_retired_dsh_bot_shims(profiles_root / 'desktop')
        elif not ctx.platform.is_linux:
            ctx.warn('  DeepSeek Harness Desktop command not found -- skipping its plugins and skills')
    elif desktop_dsh_command:
        ctx.log(
            'Launch DeepSeek Harness Desktop once to initialize its profile, then re-run for its plugins and skills'
        )


def install_grok_yunxing_plugin(ctx: InstallContext) -> None:
    """Install or update the yunxing plugin for Grok Build CLI."""
    if not cmd_exists('grok', ctx):
        return
    inv_res = run_cmd(['grok', 'plugin', 'list', '--json'], ctx)
    if not inv_res.ok:
        ctx.warn('  Grok inventory failed; skipping plugin changes')
        return
    try:
        state = grok_state(json.loads(inv_res.stdout.lstrip('\ufeff')), ctx=ctx)
    except (json.JSONDecodeError, PluginStateError) as exc:
        ctx.warn(f'  Grok plugin state unknown: {exc}')
        return
    if state == 'current':
        ctx.log('  yunxing Grok plugin already current')
    elif state == 'missing':
        if not run_cmd(['grok', 'plugin', 'install', 'raptoravis/yunxing', '--trust'], ctx).ok:
            ctx.warn('  grok plugin install failed')
    elif state == 'stale' and not run_cmd(['grok', 'plugin', 'update', 'yunxing'], ctx).ok:
        ctx.warn('  grok plugin update failed')


# ---------------------------------------------------------------------------
# Skills: BriarForge, yunxing, herdr, ego-browser
# ---------------------------------------------------------------------------


def _install_briarforge_skills(ctx: InstallContext) -> None:
    """Refresh the shared checkout and link only the selected skills into agent skill directories."""
    if not cmd_exists('git', ctx):
        ctx.warn('git not on PATH -- skipping BriarForge agent skills')
        return
    ctx.log('Installing BriarForge agent skills: ' + ', '.join(BRIARFORGE_SKILLS))
    source = ctx.xdg_data_home / 'briarforge-skills'
    if not refresh_checkout('https://github.com/BriarForge/skills.git', source, ctx=ctx):
        ctx.warn('BriarForge checkout unavailable -- skipping skill links')
        return

    agy_dest = ctx.home / '.gemini' / 'config' / 'skills'
    destinations = (
        ctx.claude_config_dir / 'skills',
        ctx.codex_home / 'skills',
        ctx.home / '.grok' / 'skills',
        ctx.xdg_config_home / 'opencode' / 'skills',
        ctx.dsh_home / 'skills',
        ctx.home / '.pi' / 'agent' / 'skills',
        ctx.home / '.omp' / 'agent' / 'skills',
        agy_dest,
    )
    agy_entries: list[str] = []
    for name in BRIARFORGE_SKILLS:
        skill_dir = source / name
        if not (skill_dir / 'SKILL.md').is_file():
            ctx.warn(f'BriarForge skill missing SKILL.md -- skipping {name}')
            continue
        for destination in destinations:
            link = destination / name
            if ensure_skill_link(skill_dir, link, ctx=ctx) and destination == agy_dest:
                agy_entries.append(str(link))
    if ctx.platform.is_windows and agy_entries:
        register_agy_skill_entries(agy_entries, agy_dest.parent / 'skills.json', ctx=ctx)


def _link_yunxing_skills(ctx: InstallContext, yunxing_src: Path) -> None:
    skills_root = yunxing_src / 'skills'
    if not skills_root.is_dir():
        return
    pi_dest = ctx.home / '.pi' / 'agent' / 'skills'
    omp_dest = ctx.home / '.omp' / 'agent' / 'skills'
    gemini_dest = ctx.home / '.gemini' / 'config' / 'skills'
    pi_dest.mkdir(parents=True, exist_ok=True)
    omp_dest.mkdir(parents=True, exist_ok=True)
    gemini_dest.mkdir(parents=True, exist_ok=True)

    ctx.log('Linking yunxing skills into pi / omp / agy')
    agy_buckets: list[str] = []
    for bucket in ('engineering', 'productivity'):
        bucket_dir = skills_root / bucket
        if not bucket_dir.is_dir():
            continue
        agy_buckets.append(f'~/.local/share/yunxing/skills/{bucket}')
        for skill_md in sorted(bucket_dir.glob('*/SKILL.md')):
            skill_dir = skill_md.parent
            name = skill_dir.name
            ensure_skill_link(skill_dir, pi_dest / name, ctx=ctx)
            ensure_skill_link(skill_dir, omp_dest / name, ctx=ctx)
            ensure_skill_link(skill_dir, gemini_dest / name, ctx=ctx)

    # Keep skills.json entries on Windows alongside ~/.gemini/config/skills junctions so
    # both directory-scanning hosts (e.g. Orca slash picker) and Antigravity manifest
    # discovery stay in sync.
    if ctx.platform.is_windows and agy_buckets:
        register_agy_skill_entries(agy_buckets, ctx.home / '.gemini' / 'config' / 'skills.json', ctx=ctx)


def _install_herdr_skills(ctx: InstallContext) -> None:
    if not cmd_exists('herdr', ctx):
        ctx.warn('herdr CLI not on PATH -- skipping herdr agent skill')
        return
    ctx.log('Installing herdr skill into coding agents (claude/codex/grok/opencode/omp/pi/agy)')
    res = run_cmd(['herdr', '--skill'], ctx)
    if not res.ok or not res.stdout:
        ctx.warn('  herdr --skill failed')
        return
    targets = (
        ctx.home / '.claude' / 'skills' / 'herdr',
        ctx.codex_home / 'skills' / 'herdr',
        ctx.home / '.grok' / 'skills' / 'herdr',
        ctx.home / '.pi' / 'agent' / 'skills' / 'herdr',
        ctx.home / '.gemini' / 'config' / 'skills' / 'herdr',
        ctx.home / '.config' / 'opencode' / 'skills' / 'herdr',
        ctx.home / '.omp' / 'agent' / 'skills' / 'herdr',
    )
    for target_dir in targets:
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            (target_dir / 'SKILL.md').write_text(res.stdout, encoding='utf-8', newline='\n')
        except OSError as exc:
            ctx.warn(f'  herdr --skill write failed ({target_dir}): {exc}')


def mirror_ego_browser_skill(ctx: InstallContext) -> None:
    """Link ~/.claude/skills/ego-browser into dsh, pi, gemini/agy, and omp skill dirs."""
    src_dir = ctx.home / '.claude' / 'skills' / 'ego-browser'
    if not (src_dir / 'SKILL.md').is_file():
        return
    destinations = (
        ctx.dsh_home / 'skills' / 'ego-browser',
        ctx.home / '.pi' / 'agent' / 'skills' / 'ego-browser',
        ctx.home / '.gemini' / 'config' / 'skills' / 'ego-browser',
        ctx.home / '.omp' / 'agent' / 'skills' / 'ego-browser',
    )
    for dest in destinations:
        if dest.exists() and not dest.is_symlink():
            # On Windows, check whether it's an NTFS junction before treating as ordinary collision.
            st = os.lstat(dest)
            reparse = getattr(st, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
            if not reparse:
                if (dest / 'SKILL.md').is_file():
                    ctx.log(f'Using existing ego-browser skill at {dest}')
                else:
                    ctx.warn(f'  preserving existing non-link path at {dest}')
                continue
        ensure_skill_link(src_dir, dest, ctx=ctx)
    ctx.log('Linked ego-browser skill into dsh/dst/desktop/omp')


def install_all_agent_ecosystem(ctx: InstallContext, *, desktop_dsh_command: str | None = None) -> None:
    """Run the full cross-platform AI agent installation, MCP, plugin, and skill pipeline."""
    install_herdr(ctx)
    install_omp_native(ctx)
    install_claude_native(ctx)
    if ctx.platform.is_windows:
        install_opencode_windows(ctx)
    prepend_path(ctx, ctx.local_bin)

    install_npm_clis_and_tools(ctx)
    deploy_claude_helpers_and_settings(ctx)
    register_mcp_servers(ctx)
    install_cua(ctx)
    install_standalone_pnpm(ctx)

    if cmd_exists('claude', ctx):
        install_or_update_claude_plugin(ctx, 'yunxing', 'raptoravis/yunxing')

    yunxing_src = ctx.xdg_data_home / 'yunxing'
    yunxing_fresh = False
    if cmd_exists('git', ctx):
        yunxing_fresh = refresh_checkout('https://github.com/raptoravis/yunxing.git', yunxing_src, ctx=ctx)
    else:
        ctx.warn('git not on PATH -- skipping yunxing checkout (agent skills + Codex version check)')

    _install_codex_yunxing(ctx, yunxing_src, yunxing_fresh)
    _install_opencode_yunxing(ctx)

    if cmd_exists('claude', ctx):
        install_or_update_claude_plugin(ctx, 'claude-hud', 'jarrodwatts/claude-hud')

    ctx.log('Updating global agent instructions')
    install_all_agent_instructions(ctx)

    manage_dsh_profiles(ctx, desktop_dsh_command=desktop_dsh_command)
    install_grok_yunxing_plugin(ctx)
    install_agy(ctx)

    _link_yunxing_skills(ctx, yunxing_src)
    _install_herdr_skills(ctx)
    _install_briarforge_skills(ctx)


# ---------------------------------------------------------------------------
# --uninstallagents
# ---------------------------------------------------------------------------


def _remove_path_force(ctx: InstallContext, path: Path) -> None:
    if not (path.exists() or path.is_symlink()):
        ctx.log(f'  skip (not found): {path}')
        return
    try:
        if path.is_symlink() or path.is_file():
            ctx.log(f'  rm -f {path}')
            path.unlink(missing_ok=True)
        else:
            ctx.log(f'  rm -rf {path}')
            shutil.rmtree(path, ignore_errors=False)
    except OSError as exc:
        ctx.warn(f'  failed to remove {path}: {exc}')


def _collect_agent_uninstall_paths(ctx: InstallContext) -> list[Path]:
    paths: list[Path] = [
        ctx.home / '.claude',
        ctx.home / '.local' / 'share' / 'claude',
        ctx.codex_home,
        ctx.home / '.config' / 'opencode',
        ctx.home / '.grok',
        ctx.dsh_home,
        ctx.home / '.pi',
        ctx.home / '.omp',
        ctx.home / '.agents',
        ctx.home / '.cache' / 'dotfiles' / 'agent-plugins',
        ctx.home / '.cache' / 'opencode',
        ctx.home / '.cache' / 'claude',
        ctx.home / '.cache' / 'codex',
        ctx.home / '.cache' / 'dsh',
    ]
    if not ctx.platform.is_windows:
        return paths
    paths.extend(
        [
            ctx.local_bin / 'claude.exe',
            ctx.local_bin / 'opencode.exe',
            ctx.home / '.claude.json',
            ctx.home / '.claude.json.backup',
            ctx.home / '.local' / 'share' / 'opencode',
            ctx.home / '.local' / 'state' / 'opencode',
            ctx.local_app_data / 'agy' / 'bin',
            ctx.default_omp_install_dir,
            ctx.home / '.herdr',
            ctx.home / '.config' / 'herdr',
            ctx.local_app_data / 'herdr',
            ctx.home / '.agent-browser',
            ctx.home / '.local' / 'share' / 'yunxing',
            ctx.home / '.cache' / 'codex-runtimes',
            ctx.home / '.cache' / 'puppeteer',
            ctx.home / '.cache' / 'chrome-devtools-mcp',
        ]
    )
    if (
        normalize_path_entry(str(ctx.omp_install_dir), windows=True).lower()
        != normalize_path_entry(str(ctx.default_omp_install_dir), windows=True).lower()
    ):
        paths.append(ctx.omp_install_dir / 'omp.exe')
    return paths


def uninstall_agents(ctx: InstallContext) -> None:
    """Uninstall all AI coding agent CLIs and clean their config/cache directories."""
    ctx.log('Uninstalling AI agent CLIs and cleaning config directories')

    if ctx.platform.is_windows:
        _uninstall_windows_agent_extras(ctx)

    npm_pkgs = [
        '@anthropic-ai/claude-code',
        '@openai/codex',
        '@mariozechner/pi-coding-agent',
        '@earendil-works/pi-coding-agent',
        '@opencode/cli',
        'opencode-ai',
        '@xai-official/grok',
        '@deepseek-ai/dsh',
        '@deepseek-harness-tui/dsh-tui',
    ]
    if ctx.platform.is_windows:
        npm_pkgs.extend(['hostc', 'claude-mem', 'agent-browser', 'puppeteer'])

    if cmd_exists('npm', ctx):
        for pkg in npm_pkgs:
            ctx.log(f'  npm uninstall -g {pkg}')
            if not run_cmd(['npm', 'uninstall', '-g', pkg], ctx).ok:
                ctx.warn(f'  {pkg} was not installed globally (or uninstall failed)')
    else:
        ctx.warn('npm not on PATH — skipping npm uninstall step')

    for target in _collect_agent_uninstall_paths(ctx):
        _remove_path_force(ctx, target)

    if not ctx.platform.is_windows:
        for bin_name in ('claude', 'agy', 'grok', 'omp'):
            bin_path = ctx.local_bin / bin_name
            if bin_path.exists() or bin_path.is_symlink():
                ctx.log(f'  rm -f {bin_path}')
                bin_path.unlink(missing_ok=True)

    ctx.log('Agent uninstall complete.')


def _cleanup_windows_bun_omp_shims(ctx: InstallContext) -> None:
    bun_dirs = [ctx.home / '.bun' / 'bin']
    if ctx.env.get('BUN_INSTALL'):
        bun_dirs.append(Path(ctx.env['BUN_INSTALL']) / 'bin')
    for bun_dir in bun_dirs:
        if not bun_dir.is_dir():
            continue
        for fname in ('omp.exe', 'omp.bunx', 'omp.cmd', 'omp.ps1'):
            (bun_dir / fname).unlink(missing_ok=True)


def _uninstall_windows_agent_extras(ctx: InstallContext) -> None:
    """Stop Windows agent processes/services, uninstall DeepSeek Desktop, and scrub User PATH."""
    ctx.log('  stopping running agent processes')
    for proc_name in ('herdr.exe', 'opencode.exe', 'dsh.exe', 'dsh-tui.exe', 'DeepSeek Harness.exe'):
        run_cmd(['taskkill', '/F', '/IM', proc_name], ctx)

    service_name = 'CodexSandboxService.OpenAI.Codex'
    if run_cmd(['sc.exe', 'query', service_name], ctx).ok:
        ctx.log(f'  stop/remove service {service_name}')
        run_cmd(['sc.exe', 'stop', service_name], ctx)
        if not run_cmd(['sc.exe', 'delete', service_name], ctx).ok:
            ctx.warn(f'  could not delete {service_name} (run elevated)')

    ps_uninstall = (
        "$rec = Get-ItemProperty 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*' "
        "-ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq 'DeepSeek Harness' -or "
        "$_.DisplayName -like 'DeepSeek Harness *' } | Select-Object -First 1; "
        'if ($rec -and $rec.UninstallString) { Write-Output $rec.UninstallString }'
    )
    res = run_cmd(['powershell', '-NoProfile', '-Command', ps_uninstall], ctx)
    uninstall_str = res.stdout.strip()
    if res.ok and uninstall_str:
        match = re.match(r'^\s*"([^"]+)"|^\s*(\S+)', uninstall_str)
        exe = (match.group(1) or match.group(2)) if match else ''
        if exe and Path(exe).is_file():
            ctx.log('  uninstalling DeepSeek Harness Desktop')
            run_cmd([exe, '/S', '/currentuser'], ctx)
            time.sleep(2)

    for desktop_dir in (
        ctx.local_app_data / 'Programs' / 'DeepSeek Harness',
        ctx.app_data / 'DeepSeek Harness',
        ctx.local_app_data / 'DeepSeek Harness',
    ):
        if desktop_dir.exists():
            _remove_path_force(ctx, desktop_dir)

    _cleanup_windows_bun_omp_shims(ctx)

    omp_norm = normalize_path_entry(str(ctx.omp_install_dir), windows=True).lower()
    ps_clean_path = (
        "$cur = [Environment]::GetEnvironmentVariable('PATH', 'User'); "
        'if (-not $cur) { exit 0 }; '
        f"$ompNorm = '{omp_norm}'; "
        "$kept = @($cur -split ';' | Where-Object { "
        '$e = $_.Trim(); '
        'if (-not $e) { return $false }; '
        "if ($e -match '\\\\\\.herdr\\\\|\\\\\\.grok\\\\bin') { return $false }; "
        "$n = [Environment]::ExpandEnvironmentVariables($e).TrimEnd('\\','/').ToLowerInvariant(); "
        'return ($n -ne $ompNorm) }); '
        "$next = $kept -join ';'; "
        "if ($next -ne $cur) { [Environment]::SetEnvironmentVariable('PATH', $next, 'User') }"
    )
    ctx.log('  removing agent PATH entries from the user environment')
    run_cmd(['powershell', '-NoProfile', '-Command', ps_clean_path], ctx)
