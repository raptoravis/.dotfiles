"""Safe filesystem helpers for skill checkouts, symlinks/junctions, and skills.json registration."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

from .context import InstallContext
from .shell import CmdResult, run_cmd


GitRunner = Callable[[list[str]], CmdResult]


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, 'st_file_attributes', 0)
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
    return bool(file_attrs & reparse_flag)


def _read_link_target(link: Path) -> Path | None:
    try:
        raw = str(link.readlink())
    except OSError:
        return None
    # Strip Windows extended-length prefix if readlink returns \\?\...
    if os.name == 'nt' and raw.startswith('\\\\?\\'):
        raw = raw[4:]
    target = Path(raw)
    if not target.is_absolute():
        target = link.parent / target
    return target


def _same_resolved_path(left: Path, right: Path, *, windows: bool) -> bool:
    left_norm = str(left.resolve()).rstrip('\\/')
    right_norm = str(right.resolve()).rstrip('\\/')
    if windows:
        return left_norm.lower() == right_norm.lower()
    return left_norm == right_norm


def _remove_link_only(link: Path) -> None:
    """Remove only the symlink or NTFS junction entry without deleting target contents."""
    try:
        st = link.lstat()
    except FileNotFoundError:
        return
    if os.name == 'nt' and stat.S_ISDIR(st.st_mode):
        # On Windows, NTFS directory junctions and directory symlinks are removed with rmdir.
        link.rmdir()
        return
    link.unlink()


def _create_link(target: Path, link: Path, *, windows: bool, ctx: InstallContext | None = None) -> bool:
    link.parent.mkdir(parents=True, exist_ok=True)
    if windows:
        res = run_cmd(['cmd.exe', '/c', 'mklink', '/J', str(link), str(target)], ctx)
        return res.ok
    link.symlink_to(target)
    return True


def refresh_checkout(
    url: str,
    destination: Path,
    *,
    branch: str | None = None,
    ctx: InstallContext | None = None,
    git_runner: GitRunner | None = None,
) -> bool:
    """Clone or fast-forward a git checkout while preserving symlinks, collisions, and local edits."""
    warn = ctx.warn if ctx is not None else (lambda msg: print(f'warning: {msg}'))
    runner = git_runner or (lambda args: run_cmd(['git', *args], ctx, env={'GIT_TERMINAL_PROMPT': '0'}))

    if _is_reparse_or_symlink(destination):
        warn(f'preserving checkout link collision: {destination}')
        return False

    if destination.exists():
        git_marker = destination / '.git'
        if not (git_marker.is_dir() or git_marker.is_file()):
            warn(f'preserving non-git checkout collision: {destination}')
            return False
        res = runner(['-C', str(destination), 'pull', '--ff-only', '--quiet'])
        if res.ok:
            return True
        warn(f'refresh failed; preserving checkout: {destination}')
        return False

    clone_args = ['clone', '--depth=1', '--quiet']
    if branch:
        clone_args.extend(['--branch', branch])
    clone_args.extend([url, str(destination)])
    res = runner(clone_args)
    if res.ok:
        return True
    warn(f'clone failed: {destination}')
    return False


def ensure_skill_link(
    target: Path, link: Path, *, ctx: InstallContext | None = None, windows: bool | None = None
) -> bool:
    """Idempotently point `link` at `target` (symlink on Unix, NTFS junction on Windows).

    Returns True if the link is already correct or updated; returns False and preserves
    any non-link collision (ordinary file or directory).
    """
    is_win = windows if windows is not None else (ctx.platform.is_windows if ctx is not None else os.name == 'nt')
    warn = ctx.warn if ctx is not None else (lambda msg: print(f'warning: {msg}'))

    if _is_reparse_or_symlink(link):
        current = _read_link_target(link)
        if current is not None and _same_resolved_path(current, target, windows=is_win):
            return True
        try:
            if not is_win and link.exists() and target.exists() and link.samefile(target):
                return True
        except OSError:
            pass
        try:
            _remove_link_only(link)
        except OSError as exc:
            warn(f'preserving skill destination {link}: {exc}')
            return False
    elif link.exists():
        warn(f'preserving existing skill collision: {link}')
        return False

    try:
        return _create_link(target, link, windows=is_win, ctx=ctx)
    except OSError as exc:
        warn(f'preserving skill destination {link}: {exc}')
        return False


def _load_existing_agy_skills(
    config_path: Path, warn: Callable[[str], None]
) -> tuple[dict[str, object], list[object], set[str]] | None:
    try:
        raw = config_path.read_text(encoding='utf-8-sig')
    except OSError as exc:
        warn(f'preserving skills.json {config_path}: {exc}')
        return None
    if not raw.strip():
        return {}, [], set()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        warn(f'preserving skills.json {config_path}: {exc}')
        return None
    if not isinstance(parsed, dict):
        warn(f'preserving non-object skills.json: {config_path}')
        return None
    doc = {key: value for key, value in parsed.items() if key != 'entries'}
    entries = list(parsed['entries']) if isinstance(parsed.get('entries'), list) else []
    seen = {
        item['path'].rstrip('\\/').lower()
        for item in entries
        if isinstance(item, dict) and isinstance(item.get('path'), str)
    }
    return doc, entries, seen


def register_agy_skill_entries(paths: list[str], config_path: Path, *, ctx: InstallContext | None = None) -> bool:
    """Merge skill directory paths into Antigravity's skills.json without losing existing keys."""
    warn = ctx.warn if ctx is not None else (lambda msg: print(f'warning: {msg}'))
    existed = config_path.is_file()
    if existed:
        loaded = _load_existing_agy_skills(config_path, warn)
        if loaded is None:
            return False
        doc, entries, seen = loaded
    else:
        doc, entries, seen = {}, [], set()

    changed = not existed
    for entry in paths:
        cleaned = entry.rstrip('\\/')
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            entries.append({'path': cleaned})
            changed = True

    if not changed:
        return True

    doc['entries'] = entries
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
    except OSError as exc:
        warn(f'preserving skills.json {config_path}: {exc}')
        return False
    return True
