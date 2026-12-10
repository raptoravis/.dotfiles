"""Tests for fail-closed plugin state inspection across Claude, Codex, OpenCode, DSH, and Grok."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.installer.plugin_state import (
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


def test_claude_manifests_scopes_and_traversal_guard(tmp_path: Path) -> None:
    """Verify Claude marketplace manifest lookup, scope protection, and path traversal guard."""
    mp = tmp_path / 'yunxing'
    (mp / '.claude-plugin').mkdir(parents=True)
    (mp / '.claude-plugin' / 'marketplace.json').write_text(
        json.dumps({'plugins': [{'name': 'yunxing', 'source': './'}]}), encoding='utf-8'
    )
    (mp / '.claude-plugin' / 'plugin.json').write_text(
        json.dumps({'name': 'yunxing', 'version': '2.0.0'}), encoding='utf-8'
    )
    rows = [{'name': 'yunxing', 'installLocation': str(mp)}]
    assert marketplace_entry(rows, 'yunxing') is not None
    assert claude_version(rows, 'yunxing') == '2.0.0'

    assert (
        claude_state([{'id': 'yunxing@yunxing', 'scope': 'user', 'version': '2.0.0'}], 'yunxing', '2.0.0') == 'current'
    )
    assert claude_state([{'id': 'yunxing@yunxing', 'scope': 'user', 'version': '1.0.0'}], 'yunxing', '2.0.0') == 'stale'
    assert claude_state([], 'yunxing', '2.0.0') == 'missing'

    for non_user in ('project', 'local'):
        with pytest.raises(PluginStateError, match='preserving scope'):
            claude_state([{'id': 'yunxing@yunxing', 'scope': non_user, 'version': '2.0.0'}], 'yunxing', '2.0.0')
        assert (
            claude_state(
                [
                    {'id': 'yunxing@yunxing', 'scope': non_user, 'version': '2.0.0'},
                    {'id': 'yunxing@yunxing', 'scope': 'user', 'version': '1.0.0'},
                ],
                'yunxing',
                '2.0.0',
            )
            == 'stale'
        )

    # Path traversal blocked
    (mp / '.claude-plugin' / 'marketplace.json').write_text(
        json.dumps({'plugins': [{'name': 'yunxing', 'source': './../escape'}]}), encoding='utf-8'
    )
    with pytest.raises(PluginStateError, match='outside marketplace'):
        claude_version(rows, 'yunxing')


def test_codex_state_and_disabled_protection(tmp_path: Path) -> None:
    """Verify Codex state comparison and refusal to re-enable a disabled stale plugin."""
    manifest = tmp_path / 'plugin.json'
    manifest.write_text(json.dumps({'name': 'yunxing', 'version': '2'}), encoding='utf-8')

    assert codex_state({'installed': []}, manifest) == 'missing'
    assert (
        codex_state({'installed': [{'name': 'yunxing', 'marketplaceName': 'yunxing', 'version': '2'}]}, manifest)
        == 'current'
    )
    assert (
        codex_state({'installed': [{'name': 'yunxing', 'marketplaceName': 'yunxing', 'version': '1'}]}, manifest)
        == 'stale'
    )
    assert (
        codex_state(
            {'installed': [{'name': 'yunxing', 'marketplaceName': 'yunxing', 'version': '2', 'enabled': False}]},
            manifest,
        )
        == 'current'
    )
    with pytest.raises(PluginStateError, match='would enable the disabled plugin'):
        codex_state(
            {'installed': [{'name': 'yunxing', 'marketplaceName': 'yunxing', 'version': '1', 'enabled': False}]},
            manifest,
        )


def test_opencode_state_cleanup_and_fail_closed(tmp_path: Path) -> None:
    """Verify OpenCode cleans legacy entries on valid JSON and preserves corrupt files untouched."""
    cfg = tmp_path / 'opencode.json'
    assert opencode_state(cfg) == 'missing'

    cfg.write_text(
        json.dumps({'plugin': ['legacy'], 'plugins': ['other', 'yunxing@1', 'github:raptoravis/yunxing#main']}),
        encoding='utf-8',
    )
    assert opencode_state(cfg) == 'current'
    assert json.loads(cfg.read_text(encoding='utf-8')) == {'plugins': ['other', 'github:raptoravis/yunxing#main']}

    for corrupt in ('bad JSON', '[]', 'null', '{"plugins":{}}'):
        cfg.write_text(corrupt, encoding='utf-8')
        with pytest.raises(PluginStateError):
            opencode_state(cfg)
        assert cfg.read_text(encoding='utf-8') == corrupt


def test_dsh_outdated_and_inventory() -> None:
    """Verify DSH inventory parsing and pnpm outdated exit status validation."""
    assert outdated_state({}, 0) == []
    assert outdated_state({}, 1) == []
    assert outdated_state({'yunxing': {'current': '1', 'latest': '2'}}, 1) == ['yunxing']
    with pytest.raises(PluginStateError):
        outdated_state({}, 2)
    with pytest.raises(PluginStateError):
        outdated_state({'yunxing': {}}, 1)

    assert dsh_inventory('[{"name":"web","path":"/p"}]') == {}
    assert dsh_inventory('[{"name":"web","path":"/p","dependencies":{"yunxing":{"version":"2"}}}]') == {'yunxing': '2'}
    for bad in ('', '{}', '[{"name":"web","path":"/p","dependencies":null}]'):
        with pytest.raises(PluginStateError):
            dsh_inventory(bad)


def test_grok_state_git_revisions() -> None:
    """Verify Grok plugin state compares exact git revisions and rejects unknown sources."""
    sha_a = 'a' * 40
    sha_b = 'b' * 40
    row = {
        'name': 'yunxing',
        'repo_key': 'yunxing-123',
        'status': 'installed',
        'path': '/mock/yunxing',
        'source': 'https://github.com/raptoravis/yunxing.git',
    }
    assert grok_state([]) == 'missing'
    assert grok_state([row], git_runner=lambda args: sha_a if args[0] == '-C' else f'{sha_a}\tHEAD') == 'current'
    assert grok_state([row], git_runner=lambda args: sha_a if args[0] == '-C' else f'{sha_b}\tHEAD') == 'stale'

    bad_row = dict(row, source='https://github.com/other/yunxing')
    with pytest.raises(PluginStateError, match='Unknown Grok source'):
        grok_state([bad_row], git_runner=lambda _args: (_ for _ in ()).throw(AssertionError('should not call git')))
