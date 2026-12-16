"""Tests for filesystem checkout/link helpers, skills.json registration, and agent instructions."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts.installer.filesystem import ensure_skill_link, refresh_checkout, register_agy_skill_entries
from scripts.installer.instructions import POLICIES, install_instructions, instruction_files
from scripts.installer.shell import CmdResult


def test_refresh_checkout_preserves_local_edits_and_collisions(tmp_path: Path) -> None:
    """Verify refresh_checkout clones once, preserves failed pulls, and preserves non-git dirs."""
    calls: list[list[str]] = []

    def fake_git(args: list[str]) -> CmdResult:
        calls.append(args)
        if args[0] == 'clone':
            dest = Path(args[-1])
            (dest / '.git').mkdir(parents=True)
            return CmdResult(0)
        return CmdResult(1, '', 'offline')

    existing = tmp_path / 'existing'
    (existing / '.git').mkdir(parents=True)
    (existing / 'local-edit').write_text('marker', encoding='utf-8')
    assert refresh_checkout('https://example.invalid/repo.git', existing, git_runner=fake_git) is False
    assert (existing / 'local-edit').read_text(encoding='utf-8') == 'marker'

    ordinary = tmp_path / 'ordinary'
    ordinary.mkdir()
    (ordinary / 'marker').write_text('keep', encoding='utf-8')
    assert refresh_checkout('https://example.invalid/repo.git', ordinary, git_runner=fake_git) is False
    assert (ordinary / 'marker').read_text(encoding='utf-8') == 'keep'

    fresh = tmp_path / 'fresh'
    assert refresh_checkout('https://example.invalid/repo.git', fresh, git_runner=fake_git) is True
    assert refresh_checkout('https://example.invalid/repo.git', fresh, git_runner=fake_git) is False
    assert sum(1 for c in calls if c[0] == 'clone') == 1


def test_ensure_skill_link_idempotent_and_preserves_collisions(tmp_path: Path) -> None:
    """Verify skill linking works on the current OS, replaces wrong links, and preserves ordinary collisions."""
    target = tmp_path / 'target'
    old = tmp_path / 'old'
    target.mkdir()
    old.mkdir()
    (old / 'keep').write_text('ok', encoding='utf-8')

    link = tmp_path / 'link'
    assert ensure_skill_link(target, link) is True
    mtime = link.lstat().st_mtime_ns
    assert ensure_skill_link(target, link) is True
    assert link.lstat().st_mtime_ns == mtime

    # Wrong link gets replaced without touching old target directory
    wrong = tmp_path / 'wrong'
    assert ensure_skill_link(old, wrong) is True
    assert ensure_skill_link(target, wrong) is True
    assert (old / 'keep').read_text(encoding='utf-8') == 'ok'

    # Ordinary directory & file collisions preserved
    ordinary_dir = tmp_path / 'ordinary_dir'
    ordinary_dir.mkdir()
    (ordinary_dir / 'marker').write_text('keep', encoding='utf-8')
    assert ensure_skill_link(target, ordinary_dir) is False
    assert (ordinary_dir / 'marker').read_text(encoding='utf-8') == 'keep'

    ordinary_file = tmp_path / 'ordinary_file'
    ordinary_file.write_text('keep', encoding='utf-8')
    assert ensure_skill_link(target, ordinary_file) is False
    assert ordinary_file.read_text(encoding='utf-8') == 'keep'


def test_register_agy_skill_entries(tmp_path: Path) -> None:
    """Verify skills.json creation, idempotency, inherits preservation, and corrupt JSON rejection."""
    cfg = tmp_path / 'skills.json'
    assert register_agy_skill_entries(['~/.local/share/yunxing/skills/productivity'], cfg) is True
    mtime = cfg.stat().st_mtime_ns
    assert register_agy_skill_entries(['~/.local/share/yunxing/skills/productivity'], cfg) is True
    assert cfg.stat().st_mtime_ns == mtime

    cfg.write_text(
        json.dumps({'inherits': [{'path': '~/shared.json'}], 'entries': [{'path': '~/custom'}]}), encoding='utf-8'
    )
    assert register_agy_skill_entries(['~/custom', '~/.local/share/yunxing/skills/engineering'], cfg) is True
    merged = json.loads(cfg.read_text(encoding='utf-8'))
    assert merged['inherits'] == [{'path': '~/shared.json'}]
    assert merged['entries'] == [{'path': '~/custom'}, {'path': '~/.local/share/yunxing/skills/engineering'}]

    cfg.write_text('not-json', encoding='utf-8')
    assert register_agy_skill_entries(['~/another'], cfg) is False
    assert cfg.read_text(encoding='utf-8') == 'not-json'


def test_instruction_files_and_idempotency(tmp_path: Path) -> None:
    """Verify global agent instruction path resolution, OMP precedence, CRLF preservation, and idempotency."""
    defaults = instruction_files(tmp_path, {})
    rel = [str(p.relative_to(tmp_path)).replace('\\', '/') for p in defaults]
    assert rel == [
        '.codex/AGENTS.md',
        '.claude/CLAUDE.md',
        '.dsh/AGENTS.md',
        '.agents/AGENTS.md',
        '.grok/AGENTS.md',
        '.config/opencode/AGENTS.md',
        '.omp/agent/AGENTS.md',
    ]

    # OMP_PROFILE precedence: empty string overrides PI_PROFILE
    env_empty = {'PI_CONFIG_DIR': '.custom-omp', 'OMP_PROFILE': '', 'PI_PROFILE': 'legacy'}
    assert instruction_files(tmp_path, env_empty)[-1] == tmp_path / '.custom-omp' / 'agent' / 'AGENTS.md'

    env_legacy = {'PI_CONFIG_DIR': '.custom-omp', 'PI_PROFILE': 'legacy'}
    assert (
        instruction_files(tmp_path, env_legacy)[-1]
        == tmp_path / '.custom-omp' / 'profiles' / 'legacy' / 'agent' / 'AGENTS.md'
    )

    with pytest.raises(ValueError, match='Invalid OMP profile'):
        instruction_files(tmp_path, {'OMP_PROFILE': '../outside'})
    with pytest.raises(ValueError, match='Invalid OMP profile'):
        instruction_files(tmp_path, {'OMP_PROFILE': 'con'})

    # Existing file with BOM + CRLF + no trailing newline
    target = tmp_path / 'custom codex' / 'CLAUDE.md'
    target.parent.mkdir(parents=True)
    original = '\ufeff# Existing instructions\r\nKeep this content.'
    target.write_bytes(original.encode('utf-8'))

    install_instructions([target])
    first = target.read_bytes().decode('utf-8')
    assert first.startswith(f'{original}\n\n')
    assert first.count('当用户要求使用真实浏览器时，优先使用 `ego-browser`。') == 1  # noqa: RUF001
    for policy in POLICIES:
        assert policy in first

    # Second run is byte-for-byte idempotent, even when file uses CRLF
    crlf_bytes = first.replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-8')
    target.write_bytes(crlf_bytes)
    install_instructions([target])
    assert target.read_bytes() == crlf_bytes

    # Dangling symlink cleaned on POSIX (skip on Windows if unprivileged)
    dangling = tmp_path / 'dangling.md'
    try:
        dangling.symlink_to(tmp_path / 'removed' / 'AGENTS.md')
    except OSError:
        if os.name == 'nt':
            return
        raise
    install_instructions([dangling])
    assert not dangling.is_symlink()
    assert not (tmp_path / 'removed').exists()
    assert POLICIES[1] in dangling.read_text(encoding='utf-8')
