"""Tests for global npm package state inspection and safe upgrade policy."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.installer.npm_state import decide_install, installed_state, npm_run
from scripts.installer.shell import CmdResult


def test_decide_install_policy() -> None:
    """Verify safe upgrade policy and DSH unconditional upgrade exception."""
    assert decide_install('@openai/codex', '0.1.0', '0.2.0') == 'skip'
    assert decide_install('@openai/codex', '0.1.0', '0.1.5') == 'install'
    assert decide_install('@openai/codex', '1.0.0', '2.0.0') == 'skip'
    assert decide_install('@openai/codex', '1.0.0', '1.1.0-rc.1') == 'skip'
    assert decide_install('@openai/codex', '1.0.0', '1.2.0') == 'install'
    assert decide_install('@deepseek-ai/dsh', '1.0.0', '2.0.0-rc.1') == 'install'
    assert decide_install('@deepseek-harness-tui/dsh-tui', '0.1.0', '0.2.0') == 'install'
    assert decide_install('@openai/codex', 'missing', '1.0.0') == 'install'
    assert decide_install('@openai/codex', 'unknown', '1.0.0') == 'unknown'


def _seed_npm_fixture(location: Path, pkg: str, scenario: str) -> None:
    if scenario == 'missing':
        return
    version = '2.0.0' if scenario == 'newer' else ('1.0.0-rc.10' if scenario == 'prerelease-newer' else '1.0.0')
    location.mkdir(parents=True, exist_ok=True)
    if scenario == 'partial':
        return
    if scenario == 'invalid':
        (location / 'package.json').write_text('{', encoding='utf-8')
    elif scenario == 'wrong-name':
        (location / 'package.json').write_text('{"name":"other","version":"1.0.0"}', encoding='utf-8')
    else:
        (location / 'package.json').write_text(json.dumps({'name': pkg, 'version': version}), encoding='utf-8')


def _make_fake_npm(root: Path, location: Path, pkg: str, scenario: str, latest: str, trace: list[list[str]]):
    def fake_npm(args: list[str]) -> CmdResult:
        trace.append(args)
        if args[0] == 'root':
            return CmdResult(
                1 if scenario == 'root-failed' else 0, 'relative' if scenario == 'root-invalid' else str(root)
            )
        if args[0] == 'view':
            return CmdResult(1 if scenario == 'remote-failed' else 0, latest)
        if args[0] == 'install':
            assert args == ['install', '-g', f'{pkg}@{latest}', '--ignore-scripts']
            location.mkdir(parents=True, exist_ok=True)
            (location / 'package.json').write_text(json.dumps({'name': pkg, 'version': latest}), encoding='utf-8')
            return CmdResult(0)
        if args[0] == 'uninstall':
            if scenario == 'migration-failed':
                return CmdResult(1)
            for child in sorted(location.rglob('*'), reverse=True):
                child.unlink() if child.is_file() else child.rmdir()
            location.rmdir()
            return CmdResult(0)
        raise AssertionError(f'unexpected npm command: {args}')

    return fake_npm


@pytest.mark.parametrize(
    ('scenario', 'expected_mutations'),
    [
        ('current', 0),
        ('newer', 0),
        ('prerelease-newer', 0),
        ('partial', 0),
        ('invalid', 0),
        ('wrong-name', 0),
        ('remote-failed', 0),
        ('remote-invalid', 0),
        ('root-failed', 0),
        ('root-invalid', 0),
        ('missing', 1),
        ('upgrade', 1),
        ('migration', 1),
        ('migration-failed', 2),
    ],
)
def test_npm_run_two_pass_idempotency(tmp_path: Path, scenario: str, expected_mutations: int) -> None:
    """Verify npm_run preserves unknown installs and performs exact expected mutations across 2 passes."""
    pkg = '@earendil-works/pi-coding-agent'
    root = tmp_path / scenario
    root.mkdir()
    location = root / pkg
    _seed_npm_fixture(location, pkg, scenario)

    marker = root / 'marker'
    marker.write_text('keep', encoding='utf-8')
    latest = {'upgrade': '1.1.0', 'prerelease-newer': '1.0.0-rc.2', 'remote-invalid': 'oops'}.get(scenario, '1.0.0')

    trace: list[list[str]] = []
    fake_npm = _make_fake_npm(root, location, pkg, scenario, latest, trace)
    mode = 'migrate' if scenario.startswith('migration') else 'install'
    for _ in range(2):
        npm_run(mode, pkg, ('--ignore-scripts',), command=fake_npm)

    mutations = [c for c in trace if c[0] in {'install', 'uninstall'}]
    assert len(mutations) == expected_mutations
    assert marker.read_text(encoding='utf-8') == 'keep'
    if scenario in {'partial', 'invalid', 'wrong-name'}:
        assert installed_state(root, pkg) == 'unknown'


def test_missing_only_and_retry_and_fresh_root(tmp_path: Path) -> None:
    """Verify missing-only skips view/install, ECONNRESET retries once, and fresh root works."""
    root = tmp_path / 'existing'
    pkg_dir = root / 'puppeteer'
    pkg_dir.mkdir(parents=True)
    (pkg_dir / 'package.json').write_text('{"name":"puppeteer","version":"1.0.0"}', encoding='utf-8')

    calls: list[list[str]] = []

    def cmd_existing(args: list[str]) -> CmdResult:
        calls.append(args)
        if args[0] == 'root':
            return CmdResult(0, str(root))
        raise AssertionError('unexpected call')

    assert npm_run('missing-only', 'puppeteer', ('--ignore-scripts',), command=cmd_existing) is True
    assert calls == [['root', '-g']]

    (pkg_dir / 'package.json').write_text('{', encoding='utf-8')
    assert npm_run('missing-only', 'puppeteer', (), command=cmd_existing) is False

    # Retry on ECONNRESET
    fresh_root = tmp_path / 'not-created' / 'node_modules'
    assert installed_state(fresh_root, 'example') == 'missing'
    retry_calls: list[list[str]] = []
    responses = iter(
        [
            CmdResult(0, str(fresh_root)),
            CmdResult(1, '', 'npm error code ECONNRESET'),
            CmdResult(0, '1.2.3'),
            CmdResult(0),
        ]
    )

    def cmd_retry(args: list[str]) -> CmdResult:
        retry_calls.append(args)
        return next(responses)

    assert npm_run('install', 'example', (), command=cmd_retry) is True
    assert retry_calls == [
        ['root', '-g'],
        ['view', 'example', 'version'],
        ['view', 'example', 'version'],
        ['install', '-g', 'example@1.2.3'],
    ]

    # File ancestor & relative root -> unknown
    file_marker = tmp_path / 'file'
    file_marker.write_text('marker', encoding='utf-8')
    assert installed_state(file_marker / 'nested', 'example') == 'unknown'
    assert installed_state('relative', 'example') == 'unknown'
