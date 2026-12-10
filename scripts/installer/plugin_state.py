"""Fail-closed plugin inventory & version state inspection for Claude, Codex, OpenCode, DSH, and Grok."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .context import InstallContext
from .shell import run_cmd


_HEX_SHA_RE = re.compile(r'^[a-f0-9]{40,64}$')
_REMOTE_HEAD_RE = re.compile(r'^[a-f0-9]{40,64}\s+HEAD$')
_YUNXING_GROK_SOURCE = 'https://github.com/raptoravis/yunxing'
_YUNXING_OPENCODE_TARGET = 'github:raptoravis/yunxing#main'

GitTextRunner = Callable[[list[str]], str]


class PluginStateError(RuntimeError):
    """Raised whenever plugin metadata or inventory cannot be verified safely."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PluginStateError(message)


def _is_obj(value: Any) -> bool:
    return isinstance(value, dict)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and len(value.strip()) > 0


def _validate_rows(rows: Any, predicate: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
    _require(isinstance(rows, list) and all(_is_obj(x) and predicate(x) for x in rows), 'Unexpected inventory shape')
    return rows


def _unique(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    _require(len(rows) <= 1, 'Ambiguous installed state')
    return rows[0] if rows else None


def _compare_plugin_version(installed: dict[str, Any] | None, target: Any) -> str:
    _require(_is_nonempty_str(target) and target != 'unknown', 'Unavailable target version')
    if installed is None:
        return 'missing'
    inst_ver = installed.get('version')
    _require(_is_nonempty_str(inst_ver) and inst_ver != 'unknown', 'Unavailable installed version')
    return 'current' if inst_ver == target else 'stale'


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, json.JSONDecodeError) as exc:
        raise PluginStateError(str(exc)) from exc


def marketplace_entry(rows: Any, name: str) -> dict[str, Any] | None:
    """Return the unique marketplace row matching `name`, or None if missing."""
    validated = _validate_rows(rows, lambda x: _is_nonempty_str(x.get('name')))
    return _unique([x for x in validated if x['name'] == name])


def claude_version(rows: Any, name: str) -> str:
    """Resolve the target plugin version from a local Claude marketplace checkout."""
    entry = marketplace_entry(rows, name)
    _require(entry is not None and _is_nonempty_str(entry.get('installLocation')), 'Unavailable marketplace location')
    assert entry is not None
    install_location = Path(entry['installLocation'])
    catalog = _read_json(install_location / '.claude-plugin' / 'marketplace.json')
    _require(_is_obj(catalog), 'Unexpected catalog shape')
    plugins = _validate_rows(catalog.get('plugins'), lambda x: _is_nonempty_str(x.get('name')))
    plugin = _unique([x for x in plugins if x['name'] == name])
    _require(
        plugin is not None and _is_nonempty_str(plugin.get('source')) and str(plugin['source']).startswith('./'),
        'Unsupported catalog source',
    )
    assert plugin is not None
    root = install_location.resolve()
    source = (root / str(plugin['source'])).resolve()
    _require(source == root or str(source).startswith(str(root) + os.sep), 'Catalog source outside marketplace')
    manifest = _read_json(source / '.claude-plugin' / 'plugin.json')
    _require(
        _is_obj(manifest) and manifest.get('name') == name and _is_nonempty_str(manifest.get('version')),
        'Invalid plugin manifest',
    )
    return str(manifest['version'])


def claude_state(rows: Any, name: str, version: str) -> str:
    """Evaluate Claude Code user-scope plugin state ('missing' | 'current' | 'stale')."""
    validated = _validate_rows(rows, lambda x: _is_nonempty_str(x.get('id')) and _is_nonempty_str(x.get('scope')))
    matching = [x for x in validated if x['id'] == f'{name}@{name}']
    installed = _unique([x for x in matching if x['scope'] == 'user'])
    _require(
        installed is not None or not matching,
        f'{name} exists only at non-user scope; preserving scope and skipping user install',
    )
    return _compare_plugin_version(installed, version)


def codex_state(data: Any, manifest_path: Path) -> str:
    """Evaluate Codex yunxing plugin state ('missing' | 'current' | 'stale')."""
    _require(_is_obj(data), 'Unexpected Codex inventory')
    rows = _validate_rows(
        data.get('installed'), lambda x: _is_nonempty_str(x.get('name')) and _is_nonempty_str(x.get('marketplaceName'))
    )
    installed = _unique([x for x in rows if x['name'] == 'yunxing' and x['marketplaceName'] == 'yunxing'])
    manifest = _read_json(manifest_path)
    _require(_is_obj(manifest) and manifest.get('name') == 'yunxing', 'Invalid Codex manifest')
    state = _compare_plugin_version(installed, manifest.get('version'))
    _require(
        not (state == 'stale' and installed is not None and installed.get('enabled') is False),
        'Codex add would enable the disabled plugin; preserving its current install',
    )
    return state


def opencode_state(config_path: Path) -> str:
    """Inspect OpenCode config, remove legacy yunxing entries if valid, and return 'current' or 'missing'."""
    if not config_path.exists():
        return 'missing'
    config = _read_json(config_path)
    _require(
        _is_obj(config)
        and (
            'plugins' not in config
            or (isinstance(config['plugins'], list) and all(_is_nonempty_str(s) for s in config['plugins']))
        ),
        'Unexpected OpenCode config',
    )
    updated = dict(config)
    updated.pop('plugin', None)
    if 'plugins' in updated:
        filtered: list[str] = []
        seen: set[str] = set()
        for spec in updated['plugins']:
            is_stale_yunxing = (spec.startswith('yunxing') or 'raptoravis/yunxing' in spec) and (
                spec != _YUNXING_OPENCODE_TARGET
            )
            if not is_stale_yunxing and spec not in seen:
                seen.add(spec)
                filtered.append(spec)
        updated['plugins'] = filtered
    if updated != config:
        config_path.write_text(json.dumps(updated, indent=2) + '\n', encoding='utf-8')
    plugins = updated.get('plugins') or []
    return 'current' if _YUNXING_OPENCODE_TARGET in plugins else 'missing'


def outdated_state(data: Any, status: int) -> list[str]:
    """Validate `pnpm outdated --format json` output and return outdated package names."""
    _require(
        status in {0, 1}
        and _is_obj(data)
        and all(
            _is_obj(val) and _is_nonempty_str(val.get('current')) and _is_nonempty_str(val.get('latest'))
            for val in data.values()
        ),
        'Invalid pnpm outdated status',
    )
    return list(data.keys())


def dsh_inventory(text: str) -> dict[str, str]:
    """Parse `dsh plugin --profile <p> list --json` output into a {name: version} mapping."""
    try:
        rows = json.loads(text.lstrip('\ufeff'))
    except json.JSONDecodeError as exc:
        raise PluginStateError(str(exc)) from exc
    _require(
        isinstance(rows, list)
        and len(rows) == 1
        and _is_obj(rows[0])
        and _is_nonempty_str(rows[0].get('name'))
        and _is_nonempty_str(rows[0].get('path')),
        'Unrecognized DSH inventory',
    )
    deps = rows[0].get('dependencies', {})
    _require(
        _is_obj(deps)
        and all(
            _is_nonempty_str(name) and _is_obj(val) and _is_nonempty_str(val.get('version'))
            for name, val in deps.items()
        ),
        'Invalid DSH dependencies',
    )
    return {str(name): str(val['version']) for name, val in deps.items()}


def _default_git_text_runner(ctx: InstallContext | None) -> GitTextRunner:
    def _runner(args: list[str]) -> str:
        res = run_cmd(['git', *args], ctx, env={'GIT_TERMINAL_PROMPT': '0'}, timeout=30)
        if not res.ok:
            raise PluginStateError(res.stderr.strip() or f'git {args[0]} failed')
        return res.stdout.strip()

    return _runner


def grok_state(rows: Any, *, ctx: InstallContext | None = None, git_runner: GitTextRunner | None = None) -> str:
    """Evaluate Grok Build yunxing plugin state by comparing local HEAD against upstream HEAD."""

    def _norm_source(row: dict[str, Any]) -> str | None:
        src = row.get('source')
        return re.sub(r'\.git$', '', src) if isinstance(src, str) else None

    validated = _validate_rows(rows, lambda x: _is_nonempty_str(x.get('name')) and _is_nonempty_str(x.get('repo_key')))
    installed = _unique([x for x in validated if x['name'] == 'yunxing' or _norm_source(x) == _YUNXING_GROK_SOURCE])
    if installed is None:
        return 'missing'
    _require(
        installed['name'] == 'yunxing'
        and _norm_source(installed) == _YUNXING_GROK_SOURCE
        and installed.get('status') == 'installed'
        and _is_nonempty_str(installed.get('path')),
        'Unknown Grok source',
    )
    runner = git_runner or _default_git_text_runner(ctx)
    head = runner(['-C', str(installed['path']), 'rev-parse', 'HEAD'])
    remote = runner(['ls-remote', f'{_YUNXING_GROK_SOURCE}.git', 'HEAD'])
    _require(bool(_HEX_SHA_RE.match(head)) and bool(_REMOTE_HEAD_RE.match(remote)), 'Unavailable repository revision')
    return 'current' if head == remote.split()[0] else 'stale'
