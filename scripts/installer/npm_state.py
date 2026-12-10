"""Global npm package inspection, safe upgrade policy, and idempotent install/migration helpers."""

from __future__ import annotations

import errno
import json
import re
import stat
from collections.abc import Callable
from pathlib import Path

from .context import InstallContext
from .semver import compare_versions, parse_semver
from .shell import CmdResult, run_cmd


_PKG_NAME_RE = re.compile(r'^(?:@[a-z0-9._-]+/)?[a-z0-9._-]+$')
_FLAG_RE = re.compile(r'^--[a-z-]+$')
_TRANSIENT_NET_RE = re.compile(r'\b(?:ECONNRESET|ETIMEDOUT|EAI_AGAIN)\b')
_UNCONDITIONAL_UPGRADE_PKGS = frozenset({'@deepseek-ai/dsh', '@deepseek-harness-tui/dsh-tui'})

NpmRunner = Callable[[list[str]], CmdResult]


def decide_install(pkg: str, installed: str, latest: str) -> str:
    """Return 'install', 'skip', or 'unknown' based on the repository's safe upgrade policy."""
    latest_ver = parse_semver(latest)
    if latest_ver is None or installed == 'unknown':
        return 'unknown'
    if installed == 'missing':
        return 'install'
    installed_ver = parse_semver(installed)
    cmp_val = compare_versions(installed, latest)
    if installed_ver is None or cmp_val is None:
        return 'unknown'
    if cmp_val >= 0:
        return 'skip'
    if pkg in _UNCONDITIONAL_UPGRADE_PKGS:
        return 'install'
    same_major = installed_ver.major == latest_ver.major
    zero_minor_ok = installed_ver.major != 0 or installed_ver.minor == latest_ver.minor
    if not latest_ver.prerelease and same_major and zero_minor_ok:
        return 'install'
    return 'skip'


def _check_missing_root_ancestors(root: Path) -> str:
    candidate = root
    while True:
        parent = candidate.parent
        if parent == candidate:
            return 'unknown'
        candidate = parent
        try:
            st = candidate.stat()
        except OSError as exc:
            if exc.errno != errno.ENOENT:
                return 'unknown'
            try:
                candidate.lstat()
            except OSError as lstat_exc:
                if lstat_exc.errno != errno.ENOENT:
                    return 'unknown'
            else:
                # lstat succeeded while stat raised ENOENT -> dangling symlink
                return 'unknown'
        else:
            return 'missing' if stat.S_ISDIR(st.st_mode) else 'unknown'


def installed_state(root: str | Path, pkg: str) -> str:
    """Inspect a global npm node_modules root and return version string, 'missing', or 'unknown'."""
    root_path = Path(root)
    if not root_path.is_absolute():
        return 'unknown'
    try:
        st = root_path.stat()
        if not stat.S_ISDIR(st.st_mode):
            return 'unknown'
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return _check_missing_root_ancestors(root_path)
        return 'unknown'

    location = root_path / pkg
    try:
        location.lstat()
    except OSError as exc:
        return 'missing' if exc.errno == errno.ENOENT else 'unknown'

    try:
        manifest = json.loads((location / 'package.json').read_text(encoding='utf-8-sig'))
    except (OSError, json.JSONDecodeError):
        return 'unknown'

    if (
        isinstance(manifest, dict)
        and manifest.get('name') == pkg
        and isinstance(manifest.get('version'), str)
        and parse_semver(manifest['version']) is not None
    ):
        return manifest['version']
    return 'unknown'


def _default_npm_runner(ctx: InstallContext | None) -> NpmRunner:
    def _runner(args: list[str]) -> CmdResult:
        res = run_cmd(['npm', *args], ctx, capture=True)
        if args and args[0] in {'install', 'uninstall'}:
            if res.stdout:
                print(res.stdout, end='', flush=True)
            if res.stderr:
                print(res.stderr, end='', flush=True)
        elif not res.ok and res.stderr:
            print(res.stderr, end='', flush=True)
        return res

    return _runner


def _lookup_latest_version(pkg: str, command: NpmRunner, ctx: InstallContext | None) -> CmdResult:
    remote = command(['view', pkg, 'version'])
    if not remote.ok and _TRANSIENT_NET_RE.search(remote.stderr):
        if ctx is not None:
            ctx.warn(f'Retrying npm version lookup for {pkg} after a network error')
        remote = command(['view', pkg, 'version'])
    return remote


def _npm_install_or_skip(
    pkg: str, installed: str, flags: tuple[str, ...] | list[str], runner: NpmRunner, ctx: InstallContext | None
) -> bool:
    warn = ctx.warn if ctx is not None else (lambda _m: None)
    log = ctx.log if ctx is not None else (lambda _m: None)
    remote = _lookup_latest_version(pkg, runner, ctx)
    latest = remote.stdout.strip()
    decision = decide_install(pkg, installed, latest) if remote.ok else 'unknown'
    if decision == 'unknown':
        warn(f'Cannot determine target for {pkg}; skipping')
        return False
    if decision == 'skip':
        log(f'{pkg} {installed}: preserving current version')
        return True
    return runner(['install', '-g', f'{pkg}@{latest}', *flags]).ok


def npm_run(
    mode: str,
    pkg: str,
    flags: tuple[str, ...] | list[str] = (),
    *,
    ctx: InstallContext | None = None,
    command: NpmRunner | None = None,
) -> bool:
    """Execute 'install', 'migrate', or 'missing-only' for a global npm package."""
    warn = ctx.warn if ctx is not None else (lambda _m: None)
    if mode not in {'install', 'migrate', 'missing-only'}:
        return False
    if not _PKG_NAME_RE.match(pkg) or not all(_FLAG_RE.match(f) for f in flags):
        return False

    runner = command or _default_npm_runner(ctx)
    root_res = runner(['root', '-g'])
    root = root_res.stdout.strip()
    if not root_res.ok or not root or not Path(root).is_absolute():
        warn('Cannot inspect global npm root; preserving packages')
        return False

    installed = installed_state(root, pkg)
    if installed == 'unknown':
        warn(f'Unknown installed state at {Path(root) / pkg}; preserving package')
        return False

    if mode == 'migrate':
        return installed == 'missing' or (
            runner(['uninstall', '-g', pkg]).ok and installed_state(root, pkg) == 'missing'
        )

    if mode == 'missing-only' and installed != 'missing':
        return True

    return _npm_install_or_skip(pkg, installed, flags, runner, ctx)


def npm_install_if_stale(
    ctx: InstallContext, pkg: str, label: str, flags: tuple[str, ...] = (), *, command: NpmRunner | None = None
) -> bool:
    """Install or safely upgrade a global npm CLI, warning on failure."""
    ok = npm_run('install', pkg, flags, ctx=ctx, command=command)
    if not ok:
        ctx.warn(f'  {label} inspection/install skipped or failed')
    return ok


def npm_install_if_missing(
    ctx: InstallContext, pkg: str, flags: tuple[str, ...] = (), *, command: NpmRunner | None = None
) -> bool:
    """Install a global npm package only when absent, without upgrading existing copies."""
    ok = npm_run('missing-only', pkg, flags, ctx=ctx, command=command)
    if not ok:
        ctx.warn(f'  {pkg} inspection/install skipped or failed')
    return ok


def npm_migrate_legacy(ctx: InstallContext, pkg: str, *, command: NpmRunner | None = None) -> bool:
    """Uninstall a retired global npm package before installing its replacement."""
    return npm_run('migrate', pkg, (), ctx=ctx, command=command)
