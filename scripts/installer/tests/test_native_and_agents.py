"""Tests for native installers, agent workflows, DSH peer rules, and CLI dispatch."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path

import pytest

from scripts.installer import agents, cli, common_steps, native_installers
from scripts.installer.context import InstallContext, PlatformInfo
from scripts.installer.shell import CmdResult


def _make_ctx(tmp_path: Path, *, os_name: str = 'linux', arch: str = 'x64', is_wsl: bool = False) -> InstallContext:
    dotfiles = tmp_path / 'dotfiles'
    (dotfiles / '.dotter').mkdir(parents=True)
    (dotfiles / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')
    home = tmp_path / 'home'
    home.mkdir()
    return InstallContext(
        dotfiles_dir=dotfiles,
        platform=PlatformInfo(os_name=os_name, arch=arch, is_wsl=is_wsl),
        home=home,
        env={'PATH': ''},
        use_color=False,
    )


@pytest.mark.parametrize('probe', [CmdResult(0, 'codex-cli 0.179.0', ''), CmdResult(1, '', 'Permission denied')])
def test_codex_does_not_reinstall_for_unrelated_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe: CmdResult
) -> None:
    """Leave healthy launchers and unrelated errors alone."""
    ctx = _make_ctx(tmp_path)
    monkeypatch.setattr(agents, 'npm_install_if_stale', lambda *_: True)

    def run(argv: list[str], *_: object, **kwargs: object) -> CmdResult:
        assert argv == ['codex', '--version']
        return probe

    monkeypatch.setattr(agents, 'run_cmd', run)
    agents._install_codex(ctx)


@pytest.mark.parametrize('scenario', ['off_path', 'missing_shim', 'missing_binary', 'unknown'])
def test_windows_codex_missing_from_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    """Use the actual npm prefix for later steps and only repair confirmed missing files."""
    ctx = _make_ctx(tmp_path, os_name='windows')
    prefix = tmp_path / 'npm prefix'
    root = prefix / 'node_modules'
    package = root / '@openai' / 'codex'
    package.mkdir(parents=True)
    launcher = prefix / 'codex.cmd'
    if scenario != 'unknown':
        (package / 'package.json').write_text('{"name":"@openai/codex","version":"0.178.0"}', encoding='utf-8')
    if scenario != 'missing_shim':
        launcher.touch()

    commands = []

    def run(argv: list[str], *_: object, **kwargs: object) -> CmdResult:
        commands.append(argv)
        if argv == ['npm', 'root', '-g']:
            return CmdResult(0, str(root))
        if argv == ['npm', 'install', '-g', '--include=optional', '@openai/codex@0.178.0']:
            launcher.touch()
            return CmdResult(0)
        assert argv == ['codex', '--version']
        assert ctx.env['PATH'] == str(prefix)
        assert launcher.is_file()
        if scenario == 'missing_binary' and commands.count(argv) == 1:
            return CmdResult(1, '', 'Missing optional dependency @openai/codex-win32-x64')
        return CmdResult(0, 'codex-cli 0.178.0')

    monkeypatch.setattr(agents, 'npm_install_if_stale', lambda *_: True)
    monkeypatch.setattr(agents, 'cmd_exists', lambda *_: False)
    monkeypatch.setattr(agents, 'run_cmd', run)
    agents._install_codex(ctx)
    assert [cmd[1] for cmd in commands] == {
        'off_path': ['root', '--version'],
        'missing_shim': ['root', 'install', '--version'],
        'missing_binary': ['root', '--version', 'install', '--version'],
        'unknown': ['root'],
    }[scenario]
    assert ctx.env['PATH'] == ('' if scenario == 'unknown' else str(prefix))
    assert ('[warn]' in capsys.readouterr().out) == (scenario == 'unknown')


@pytest.mark.parametrize('outcome', ['success', 'unknown', 'npm_failure', 'still_missing'])
def test_codex_repairs_missing_platform_dependency_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], outcome: str
) -> None:
    """Pin repairs to the verified installed version and check the launcher again."""
    ctx = _make_ctx(tmp_path)
    root = tmp_path / 'node_modules'
    package = root / '@openai' / 'codex'
    package.mkdir(parents=True)
    if outcome != 'unknown':
        (package / 'package.json').write_text('{"name":"@openai/codex","version":"0.179.0"}', encoding='utf-8')
    missing = CmdResult(1, '', 'Error: Missing optional dependency @openai/codex-linux-x64. Reinstall Codex')
    probe = ['codex', '--version']
    expected = [(probe, missing), (['npm', 'root', '-g'], CmdResult(0, str(root), ''))]
    if outcome != 'unknown':
        install = ['npm', 'install', '-g', '--include=optional', '@openai/codex@0.179.0']
        expected.append((install, CmdResult(1, '', 'offline') if outcome == 'npm_failure' else CmdResult(0, '', '')))
        if outcome != 'npm_failure':
            expected.append((probe, missing if outcome == 'still_missing' else CmdResult(0, 'codex-cli 0.179.0', '')))

    def run(argv: list[str], *_: object, **kwargs: object) -> CmdResult:
        command, result = expected.pop(0)
        assert argv == command
        return result

    monkeypatch.setattr(agents, 'npm_install_if_stale', lambda *_: True)
    monkeypatch.setattr(agents, 'run_cmd', run)
    agents._install_codex(ctx)
    assert not expected
    output = capsys.readouterr().out
    assert ('Codex CLI repaired' in output) == (outcome == 'success')
    assert ('[warn]' in output) == (outcome != 'success')


def test_codex_inventory_timeout_preserves_plugins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Skip plugin mutations and explain the failure when the Codex inventory hangs."""
    ctx = _make_ctx(tmp_path)
    calls = []
    monkeypatch.setattr(agents, 'cmd_exists', lambda *_a, **_k: True)

    def fail_inventory(argv: list[str], *_a: object, **kwargs: object) -> CmdResult:
        calls.append((argv, kwargs.get('timeout')))
        return CmdResult(124, '', 'Command timed out after 30s')

    monkeypatch.setattr(agents, 'run_cmd', fail_inventory)
    agents._install_codex_yunxing(ctx, tmp_path / 'yunxing', True)

    assert calls == [(['codex', 'plugin', 'list', '--marketplace', 'yunxing', '--json'], 30)]
    output = capsys.readouterr().out
    assert 'Checking yunxing Codex plugin inventory' in output
    assert 'Command timed out after 30s' in output
    assert 'skipping plugin changes' in output


@pytest.mark.parametrize('installed_version', ['2.1.0', '2.0.0', None])
def test_codex_scoped_inventory_still_installs_and_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], installed_version: str | None
) -> None:
    """Use the local marketplace inventory without bypassing missing or outdated plugin installation."""
    ctx = _make_ctx(tmp_path)
    source = tmp_path / 'yunxing'
    manifest = source / '.codex-plugin' / 'plugin.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({'name': 'yunxing', 'version': '2.1.0'}), encoding='utf-8')
    rows = [] if installed_version is None else [
        {'name': 'yunxing', 'marketplaceName': 'yunxing', 'version': installed_version, 'enabled': True}
    ]
    calls = []
    refresh_states = []
    monkeypatch.setattr(agents, 'cmd_exists', lambda *_a, **_k: True)

    def run_local(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        calls.append(argv)
        if argv == ['codex', 'plugin', 'list', '--marketplace', 'yunxing', '--json']:
            return CmdResult(0, json.dumps({'installed': rows, 'available': []}))
        assert argv == ['codex', 'plugin', 'add', 'yunxing@yunxing']
        return CmdResult(0)

    def refresh(_ctx: InstallContext, state: str) -> bool:
        refresh_states.append(state)
        return True

    monkeypatch.setattr(agents, 'run_cmd', run_local)
    monkeypatch.setattr(agents, '_refresh_codex_marketplace', refresh)
    agents._install_codex_yunxing(ctx, source, True)

    if installed_version == '2.1.0':
        assert len(calls) == 1
        assert refresh_states == []
        assert 'yunxing Codex plugin already current' in capsys.readouterr().out
    else:
        assert refresh_states == ['missing' if installed_version is None else 'stale']
        assert calls[-1] == ['codex', 'plugin', 'add', 'yunxing@yunxing']


@pytest.mark.parametrize('valid', [True, False])
def test_claude_windows_bootstrap_verifies_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, valid: bool
) -> None:
    """Use the shared downloader and execute only a verified official bootstrap binary."""
    ctx = _make_ctx(tmp_path, os_name='windows')
    payload = b'official-bootstrap'
    commands = []
    monkeypatch.setattr(native_installers, 'http_get_text', lambda *a, **k: '2.1.5')
    monkeypatch.setattr(native_installers, 'http_get_json', lambda *a, **k: {
        'platforms': {'win32-x64': {
            'binary': 'claude.exe', 'size': len(payload), 'checksum': hashlib.sha256(payload).hexdigest(),
        }},
    })

    def download(url: str, dest: Path, **kwargs: object) -> Path:
        assert url == 'https://downloads.claude.ai/claude-code-releases/2.1.5/win32-x64/claude.exe'
        assert kwargs['env'] is ctx.env
        dest.write_bytes(payload if valid else b'corrupted-binary')
        return dest

    monkeypatch.setattr(native_installers, 'http_download', download)
    monkeypatch.setattr(native_installers, 'run_cmd', lambda argv, *a, **k: commands.append(argv) or CmdResult(0))
    assert native_installers._install_claude_windows(ctx, '2.1.4') is valid
    if valid:
        assert commands[0][1:] == ['install', '2.1.4']
        assert not Path(commands[0][0]).exists()
    else:
        assert commands == []


def test_grok_tries_mirror_after_invalid_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An HTML/error response must not prevent trying the official storage mirror."""
    ctx = _make_ctx(tmp_path)
    responses = iter(['<html>unavailable</html>', '1.0.98'])
    monkeypatch.setattr(native_installers, 'http_get_text', lambda *a, **k: next(responses))
    assert native_installers._resolve_grok_target(ctx, 'stable') == '1.0.98'


def test_go_tool_installer_semver_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify install_go_tool skips when current/newer/invalid and installs when older or missing."""
    ctx = _make_ctx(tmp_path, os_name='linux')
    gobin = tmp_path / 'gobin'
    gobin.mkdir()
    tool_bin = gobin / 'lazygit'
    tool_bin.write_text('bin', encoding='utf-8')

    installs: list[list[str]] = []
    state = {'local': 'v1.2.3', 'remote': 'v1.2.3'}

    def fake_run(argv: list[str], *_args: object, **_kwargs: object) -> CmdResult:
        if argv[:3] == ['go', 'env', 'GOBIN']:
            return CmdResult(0, str(gobin))
        if argv[:3] == ['go', 'version', '-m']:
            if state['local'] == 'fail':
                return CmdResult(1)
            return CmdResult(0, f'\tmod\tgithub.com/jesseduffield/lazygit\t{state["local"]}\n')
        if argv[:3] == ['go', 'list', '-m']:
            if state['remote'] == 'fail':
                return CmdResult(1)
            return CmdResult(0, state['remote'])
        if argv[:2] == ['go', 'install']:
            installs.append(argv)
            return CmdResult(0)
        return CmdResult(1)

    monkeypatch.setattr(native_installers, 'cmd_exists', lambda name, *_a, **_k: name == 'go')
    monkeypatch.setattr(native_installers, 'run_cmd', fake_run)

    for local_v, remote_v in (
        ('v1.2.3', 'v1.2.3'),
        ('v2.0.0', 'v1.2.3'),
        ('v1.2.3', 'v1.2.3-rc.1'),
        ('v1.2.3-rc.10', 'v1.2.3-rc.2'),
        ('fail', 'v2.0.0'),
        ('v1.0.0', 'fail'),
        ('v1.0.0', 'v2.0.0-rc.01'),
    ):
        state['local'], state['remote'] = local_v, remote_v
        assert native_installers.install_go_tool(ctx, 'github.com/jesseduffield/lazygit', 'lazygit') is True
    assert installs == []

    # Upgrade when prerelease < release
    state['local'], state['remote'] = 'v1.2.3-rc.1', 'v1.2.3'
    assert native_installers.install_go_tool(ctx, 'github.com/jesseduffield/lazygit', 'lazygit') is True
    assert installs == [['go', 'install', 'github.com/jesseduffield/lazygit@v1.2.3']]

    # Missing binary installs
    tool_bin.unlink()
    state['remote'] = 'v2.0.0'
    assert native_installers.install_go_tool(ctx, 'github.com/jesseduffield/lazygit', 'lazygit') is True
    assert installs[-1] == ['go', 'install', 'github.com/jesseduffield/lazygit@v2.0.0']


def test_grok_native_channel_fallback_and_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Grok native installer supports GCS fallback, version pinning, and skips current installs."""
    ctx = _make_ctx(tmp_path, os_name='linux')
    grok_bin = ctx.grok_bin_dir / 'grok'
    grok_bin.parent.mkdir(parents=True)
    grok_bin.write_text('bin', encoding='utf-8')

    fetched_urls: list[str] = []
    installer_calls: list[list[str]] = []

    def fake_get_text(url: str, **_kwargs: object) -> str:
        fetched_urls.append(url)
        if url.startswith('https://x.ai/'):
            raise OSError('primary unavailable')
        return '1.0.98'

    monkeypatch.setattr(native_installers, 'http_get_text', fake_get_text)
    monkeypatch.setattr(native_installers, 'run_cmd', lambda argv, *_a, **_k: CmdResult(0, 'grok 1.0.98 (abc)'))
    monkeypatch.setattr(
        native_installers, '_run_sh_url', lambda _ctx, url, args, **_k: installer_calls.append([url, *args]) or True
    )

    assert native_installers.install_grok_native(ctx) is True
    assert len(fetched_urls) == 2
    assert installer_calls == []

    # Pinned version skips metadata fetch and installs when outdated
    fetched_urls.clear()
    ctx.env['GROK_VERSION'] = '1.0.99'
    assert native_installers.install_grok_native(ctx) is True
    assert fetched_urls == []
    assert installer_calls == [['https://x.ai/cli/install.sh', '1.0.99']]


def test_opencode_windows_staging_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify OpenCode Windows standalone installer validates redirect URL, archive exe, and version."""
    ctx = _make_ctx(tmp_path, os_name='windows', arch='x64')

    # Reject unexpected redirect URL
    monkeypatch.setattr(native_installers, 'http_head_final_url', lambda *_a, **_k: 'https://example.com/bad.zip')
    assert native_installers.install_opencode_windows(ctx) is False

    # Valid redirect + zip download
    monkeypatch.setattr(
        native_installers,
        'http_head_final_url',
        lambda *_a, **_k: 'https://opencode.ai/files/bin/2.4.3/opencode-windows-x64.zip',
    )

    def fake_download(_url: str, dest: Path, **_kwargs: object) -> Path:
        with zipfile.ZipFile(dest, 'w') as zf:
            zf.writestr('bin/opencode.exe', b'binary')
        return dest

    monkeypatch.setattr(native_installers, 'http_download', fake_download)
    monkeypatch.setattr(native_installers, 'cmd_exists', lambda *_a, **_k: False)
    monkeypatch.setattr(native_installers, 'run_cmd', lambda argv, *_a, **_k: CmdResult(0, 'opencode v2.4.3'))

    assert native_installers.install_opencode_windows(ctx) is True
    assert (ctx.local_bin / 'opencode.exe').is_file()


def test_claude_helpers_settings_and_dsh_peer_rules(tmp_path: Path) -> None:
    """Verify Claude helpers/settings deployment and DSH pnpm-workspace.yaml peer rules."""
    ctx = _make_ctx(tmp_path, os_name='mac')
    claude_src = ctx.dotfiles_dir / 'common' / 'claude'
    claude_src.mkdir(parents=True)
    (claude_src / 'statusline.mjs').write_text('// statusline', encoding='utf-8')
    (claude_src / 'claude-hud-usage-refresh.mjs').write_text('// refresh', encoding='utf-8')
    (claude_src / 'claude-hud-config.json').write_text('{}', encoding='utf-8')

    agents.deploy_claude_helpers_and_settings(ctx)
    settings = json.loads((ctx.claude_config_dir / 'settings.json').read_text(encoding='utf-8'))
    assert settings['permissions']['defaultMode'] == 'bypassPermissions'
    assert 'statusline.mjs' in settings['statusLine']['command']

    # DSH peer rules with react major detection
    ws_dir = ctx.dsh_home / 'profiles' / 'web'
    (ws_dir / 'node_modules' / 'react').mkdir(parents=True)
    (ws_dir / 'node_modules' / 'react' / 'package.json').write_text('{"version":"19.1.0"}', encoding='utf-8')
    ws_file = ws_dir / 'pnpm-workspace.yaml'
    ws_file.write_text('packages:\n  - .\n', encoding='utf-8')

    agents.ensure_dsh_profile_peer_rules(ctx, 'web')
    first = ws_file.read_text(encoding='utf-8')
    assert 'peerDependencyRules:' in first
    assert "'dsh-working-activity>react': '^19'" in first
    # Idempotent on second call
    agents.ensure_dsh_profile_peer_rules(ctx, 'web')
    assert ws_file.read_text(encoding='utf-8') == first


def test_dsh_tui_launcher_sync_exact_version_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify TUI launcher sync distinguishes 0.2.1 from 0.2.10."""
    ctx = _make_ctx(tmp_path, os_name='linux')
    tui_dir = ctx.dsh_home / 'profiles' / 'dsh-tui'
    tui_dir.mkdir(parents=True)
    (tui_dir / 'package.json').write_text('{}', encoding='utf-8')

    adds: list[list[str]] = []
    installed_ver = {'v': '0.2.10'}

    def fake_run(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        if argv[:3] == ['npm', 'list', '-g']:
            return CmdResult(0, '`-- @deepseek-harness-tui/dsh-tui@0.2.1\n')
        if argv[:4] == ['dsh', 'plugin', '--profile', 'dsh-tui'] and argv[4] == 'list':
            inv = [
                {
                    'name': 'dsh-tui',
                    'path': '/p',
                    'dependencies': {'@deepseek-harness-tui/dsh-tui': {'version': installed_ver['v']}},
                }
            ]
            return CmdResult(0, json.dumps(inv))
        if argv[4] == 'add':
            adds.append(argv)
            return CmdResult(0)
        return CmdResult(0)

    monkeypatch.setattr(agents, 'run_cmd', fake_run)

    agents.sync_dsh_tui_launcher(ctx)
    assert adds == [['dsh', 'plugin', '--profile', 'dsh-tui', 'add', '@deepseek-harness-tui/dsh-tui@0.2.1']]

    adds.clear()
    installed_ver['v'] = '0.2.1'
    agents.sync_dsh_tui_launcher(ctx)
    assert adds == []


def test_dsh_tui_launcher_sync_surfaces_rejection_over_prior_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report the exact rejection reason and allow-version hint when dsh rejects the TUI sync."""
    ctx = _make_ctx(tmp_path, os_name='mac')
    tui_dir = ctx.dsh_home / 'profiles' / 'dsh-tui'
    tui_dir.mkdir(parents=True)
    (tui_dir / 'package.json').write_text('{}', encoding='utf-8')

    def fake_run(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        if argv[:3] == ['npm', 'list', '-g']:
            return CmdResult(0, '`-- @deepseek-harness-tui/dsh-tui@0.21.3\n')
        if argv[:4] == ['dsh', 'plugin', '--profile', 'dsh-tui'] and argv[4] == 'list':
            inv = [
                {
                    'name': 'dsh-tui',
                    'path': '/p',
                    'dependencies': {'@deepseek-harness-tui/dsh-tui': {'version': '0.20.2'}},
                }
            ]
            return CmdResult(0, json.dumps(inv))
        stderr = (
            'dsh: warning: Plugin @deepseek-harness-tui/dsh-tui@0.20.2 is incompatible with dsh 0.3.0-rc.4: '
            'requirements {"a":"1"}\n'
            'dsh: installation rejected: Plugin @deepseek-harness-tui/dsh-tui@0.21.3 is incompatible with '
            'dsh 0.3.0-rc.4: requirements {"a":"2"}\n'
            'dsh: to accept the risk, run: dsh plugin --profile dsh-tui allow-version '
            '@deepseek-harness-tui/dsh-tui@0.21.3 --dsh-version 0.3.0-rc.4 --accept-risk\n'
        )
        return CmdResult(1, stderr=stderr)

    monkeypatch.setattr(agents, 'run_cmd', fake_run)
    agents.sync_dsh_tui_launcher(ctx)
    captured = capsys.readouterr()
    assert 'Plugin @deepseek-harness-tui/dsh-tui@0.21.3 is incompatible with dsh 0.3.0-rc.4' in captured.out
    assert '0.20.2' not in captured.out
    assert 'allow-version @deepseek-harness-tui/dsh-tui@0.21.3 --dsh-version 0.3.0-rc.4 --accept-risk' in captured.out


@pytest.mark.parametrize('os_name', ['windows', 'mac', 'linux'])
def test_cua_install_and_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, os_name: str) -> None:
    """Install both commands once and reconnect on every run to discover new agents."""
    ctx = _make_ctx(tmp_path, os_name=os_name)
    windows = ctx.platform.is_windows
    bin_dir = ctx.local_app_data / 'Programs' / 'Cua' / 'cua-driver' / 'bin' if windows else ctx.local_bin
    installed = {'npm'}
    checks = []

    def install_driver(_ctx: InstallContext, url: str, flags: list[str], *args: str) -> bool:
        assert not bin_dir.exists()
        assert url == 'https://cua.ai/driver/install.' + ('ps1' if windows else 'sh')
        assert flags == (['-NoAutoStart', '-NoConnect', '-NoTest'] if windows else ['--no-connect', '--no-test'])
        bin_dir.mkdir(parents=True)
        installed.add('cua-driver')
        return True

    def install_cli(_ctx: InstallContext, pkg: str) -> bool:
        assert pkg == '@trycua/cua'
        assert 'cua' not in installed
        installed.add('cua')
        return True

    def run(argv: list[str], *_a: object, **_kw: object) -> CmdResult:
        assert argv[0] in installed
        assert str(bin_dir) in ctx.env['PATH']
        checks.append(argv)
        if argv[1] == 'connect':
            return CmdResult(0, '{"ok":true,"agents":[{"name":"Codex","status":"already_connected"}]}')
        return CmdResult(0, f'{argv[0]} 1.0.0')

    monkeypatch.setattr(native_installers, '_run_ps1_url' if windows else '_run_sh_url', install_driver)
    monkeypatch.setattr(agents, 'npm_install_if_missing', install_cli)
    for module in (agents, native_installers):
        monkeypatch.setattr(module, 'cmd_exists', lambda cmd, *_a, **_kw: cmd in installed)
        monkeypatch.setattr(module, 'run_cmd', run)
    assert agents.install_cua(ctx)
    assert agents.install_cua(ctx)
    assert checks == [['cua-driver', '--version'], ['cua-driver', 'connect', '--json'], ['cua', '--version']] * 2


def test_cua_connect_windows_npm_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prefer the native Codex executable for connect without changing the installer's PATH."""
    ctx = _make_ctx(tmp_path, os_name='windows')
    ctx.env['PATH'] = str(tmp_path)
    package = tmp_path / 'node_modules' / '@openai' / 'codex'
    vendor = package / 'node_modules' / '@openai' / 'codex-win32-x64' / 'vendor'
    bin_dir = vendor / 'x86_64-pc-windows-msvc' / 'bin'
    bin_dir.mkdir(parents=True)
    (bin_dir / 'codex.exe').touch()
    monkeypatch.setattr(agents, 'which', lambda *_: str(tmp_path / 'codex.CMD'))

    def connect(*_a: object, **kwargs: object) -> CmdResult:
        assert kwargs['env'] == {'PATH': f'{bin_dir};{tmp_path}'}
        return CmdResult(0, '{"ok":true,"agents":[{"name":"Codex","status":"connected"}]}')

    monkeypatch.setattr(agents, 'run_cmd', connect)
    assert agents._connect_cua_driver(ctx)
    assert ctx.env['PATH'] == str(tmp_path)


@pytest.mark.parametrize('failed', ['install', 'cua-driver', 'cua', 'connect', 'partial', None])
def test_cua_only_exit_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed: str | None) -> None:
    """Propagate installation, version and per-agent failures without running the rest of bootstrap."""
    ctx = _make_ctx(tmp_path)
    monkeypatch.setattr(cli, '_run_platform_mode', lambda *_: pytest.fail('Unexpected bootstrap'))
    monkeypatch.setattr(native_installers, '_run_sh_url', lambda *_: False)

    def run(argv: list[str], *_a: object, **_kw: object) -> CmdResult:
        if argv[1] != 'connect':
            return CmdResult(int(argv[0] == failed))
        assert failed not in {'install', 'cua-driver'}
        if failed == 'partial':
            return CmdResult(0, '{"ok":true,"agents":[{"name":"Codex","status":"failed","detail":"error 193"}]}')
        if failed == 'connect':
            return CmdResult(1, '', 'connect failed')
        return CmdResult(0, '{"ok":true,"agents":[{"name":"Cursor","status":"not_installed"}]}')

    for module in (agents, native_installers):
        monkeypatch.setattr(module, 'cmd_exists', lambda *a, **kw: failed != 'install' or a[0] != 'cua-driver')
        monkeypatch.setattr(module, 'run_cmd', run)
    args = ['--cua-only', '--platform', 'linux', '--proxy-url', '']
    assert cli.main(args, repo_root=ctx.dotfiles_dir) == int(failed is not None)


def test_cli_dispatch_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify install.py CLI dispatches --uninstallagents and --ai-clis-only cleanly."""
    dotfiles = tmp_path / 'repo'
    (dotfiles / '.dotter').mkdir(parents=True)
    (dotfiles / '.dotter' / 'global.toml').write_text('[common.files]\n', encoding='utf-8')

    called: list[str] = []
    monkeypatch.setattr(cli, 'uninstall_agents', lambda _ctx: called.append('uninstall'))
    monkeypatch.setattr(cli, 'install_ai_clis_only', lambda _ctx: called.append('ai-clis-only'))

    assert cli.main(['--uninstallagents', '--platform', 'linux'], repo_root=dotfiles) == 0
    assert (
        cli.main(['--ai-clis-only', '--platform', 'windows', '--dotfiles-dir', str(dotfiles)], repo_root=dotfiles) == 0
    )
    assert called == ['uninstall', 'ai-clis-only']

    # Invalid dotfiles dir fails cleanly with exit code 1
    assert cli.main(['--dotfiles-dir', str(tmp_path / 'missing')], repo_root=dotfiles) == 1


@pytest.mark.parametrize(
    ('os_name', 'is_wsl', 'expected_installs'),
    [
        ('mac', False, [['uv', 'tool', 'install', 'ruff'], ['uv', 'tool', 'install', 'netwatch-scan']]),
        ('linux', False, [['uv', 'tool', 'install', 'ruff'], ['uv', 'tool', 'install', 'netwatch-scan']]),
        ('linux', True, [['uv', 'tool', 'install', 'ruff'], ['uv', 'tool', 'install', 'netwatch-scan']]),
        ('windows', False, [['uv', 'tool', 'install', 'ruff']]),
    ],
)
def test_install_uv_and_tools_installs_netwatch_on_unix_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    os_name: str,
    is_wsl: bool,
    expected_installs: list[list[str]],
) -> None:
    """Verify netwatch-scan is installed via uv on macOS/Linux/WSL, skipped on Windows, and idempotent."""
    ctx = _make_ctx(tmp_path, os_name=os_name, is_wsl=is_wsl)
    (ctx.dotfiles_dir / 'uv-tools.txt').write_text('# tools\nruff\n', encoding='utf-8')

    installs: list[list[str]] = []
    installed_output = {'stdout': ''}

    def fake_run(argv: list[str], *_args: object, **_kwargs: object) -> CmdResult:
        if argv == ['uv', 'tool', 'list']:
            return CmdResult(0, installed_output['stdout'])
        if argv[:3] == ['uv', 'tool', 'install']:
            installs.append(argv)
            return CmdResult(0)
        return CmdResult(1)

    monkeypatch.setattr(common_steps, 'cmd_exists', lambda name, *_a, **_k: name == 'uv')
    monkeypatch.setattr(common_steps, 'run_cmd', fake_run)

    common_steps.install_uv_and_tools(ctx)
    assert installs == expected_installs

    # Idempotent rerun skips already-installed tools (including netwatch-scan)
    installs.clear()
    installed_output['stdout'] = 'ruff v0.15.0\n- ruff\nnetwatch-scan v0.1.0\n- netwatch\n'
    common_steps.install_uv_and_tools(ctx)
    assert installs == []


def test_omp_delta_update_avoids_full_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify outdated OMP installs try `omp update` delta patch before downloading the full binary."""
    ctx = _make_ctx(tmp_path, os_name='windows', arch='x64')
    exe = ctx.omp_install_dir / 'omp.exe'
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'old-omp')

    payload_sha = hashlib.sha256(b'new-omp').hexdigest()
    monkeypatch.setattr(
        native_installers,
        'http_get_json',
        lambda *_a, **_k: {
            'build': {'version': '19.6.1'},
            'file': {'name': 'omp-windows-x64.exe', 'sha256': payload_sha},
            'download': 'https://dl.stencil.so/builds/omp/19.6.1/omp-windows-x64.exe',
        },
    )

    state = {'ver': '19.6.0'}
    calls: list[list[str]] = []

    def fake_run(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        calls.append(argv)
        if argv[1:] == ['--version']:
            return CmdResult(0, f'omp/{state["ver"]}\n')
        if argv[1:] == ['update']:
            state['ver'] = '19.6.1'
            return CmdResult(0)
        return CmdResult(1)

    monkeypatch.setattr(native_installers, 'run_cmd', fake_run)
    monkeypatch.setattr(
        native_installers, 'http_download_parallel', lambda *_a, **_k: pytest.fail('Unexpected full download')
    )
    monkeypatch.setattr(native_installers, '_run_ps1_url', lambda *_a, **_k: pytest.fail('Unexpected ps1 fallback'))

    assert native_installers.install_omp_native(ctx) is True
    assert [str(exe), 'update'] in calls


def test_omp_delta_update_retries_transient_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify transient `omp update` failures (e.g. ECONNRESET) retry before falling back to full download."""
    ctx = _make_ctx(tmp_path, os_name='windows', arch='x64')
    exe = ctx.omp_install_dir / 'omp.exe'
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'old-omp')

    payload_sha = hashlib.sha256(b'new-omp').hexdigest()
    monkeypatch.setattr(
        native_installers,
        'http_get_json',
        lambda *_a, **_k: {
            'build': {'version': '19.8.12'},
            'file': {'name': 'omp-windows-x64.exe', 'sha256': payload_sha},
            'download': 'https://dl.stencil.so/builds/omp/19.8.12/omp-windows-x64.exe',
        },
    )
    monkeypatch.setattr(native_installers.time, 'sleep', lambda _s: None)

    state = {'ver': '19.8.11', 'update_attempts': 0}

    def fake_run(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        if argv[1:] == ['--version']:
            return CmdResult(0, f'omp/{state["ver"]}\n')
        if argv[1:] == ['update']:
            state['update_attempts'] += 1
            if state['update_attempts'] == 1:
                return CmdResult(1)
            state['ver'] = '19.8.12'
            return CmdResult(0)
        return CmdResult(1)

    monkeypatch.setattr(native_installers, 'run_cmd', fake_run)
    monkeypatch.setattr(
        native_installers, 'http_download_parallel', lambda *_a, **_k: pytest.fail('Unexpected full download')
    )
    monkeypatch.setattr(native_installers, '_run_ps1_url', lambda *_a, **_k: pytest.fail('Unexpected ps1 fallback'))

    assert native_installers.install_omp_native(ctx) is True
    assert state['update_attempts'] == 2


def test_omp_delta_update_skips_retries_when_exit_zero_unupdated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a clean exit-0 `omp update` that leaves version unchanged falls back immediately without retries."""
    ctx = _make_ctx(tmp_path, os_name='windows', arch='x64')
    exe = ctx.omp_install_dir / 'omp.exe'
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'old-omp')

    update_attempts = {'count': 0}

    def fake_run(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        if argv[1:] == ['--version']:
            return CmdResult(0, 'omp/19.8.11\n')
        if argv[1:] == ['update']:
            update_attempts['count'] += 1
            return CmdResult(0)
        return CmdResult(1)

    monkeypatch.setattr(native_installers, 'run_cmd', fake_run)
    monkeypatch.setattr(native_installers.time, 'sleep', lambda _s: pytest.fail('Unexpected retry backoff'))

    assert native_installers._try_omp_delta_update(ctx, exe, '19.8.11', '19.8.12') is False
    assert update_attempts['count'] == 1


def test_omp_fresh_install_uses_github_mirror_and_verifies_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify OMP fresh install tries GitHub Release first via parallel download and falls back on mismatch."""
    ctx = _make_ctx(tmp_path, os_name='windows', arch='x64')
    good_payload = b'verified-omp-binary-bytes'
    good_sha = hashlib.sha256(good_payload).hexdigest()

    monkeypatch.setattr(
        native_installers,
        'http_get_json',
        lambda *_a, **_k: {
            'build': {'version': '19.6.1'},
            'file': {'name': 'omp-windows-x64.exe', 'sha256': good_sha},
            'download': 'https://dl.stencil.so/builds/omp/19.6.1/omp-windows-x64.exe',
        },
    )
    monkeypatch.setattr(
        native_installers, '_fetch_verified_omp_manifest', lambda *_a, **_k: (good_sha, len(good_payload))
    )

    tried_urls: list[str] = []

    def fake_parallel(url: str, dest: Path, **_kwargs: object) -> Path:
        tried_urls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # First candidate (GitHub Release) returns corrupted bytes -> must reject and fall back to stencil.so.
        dest.write_bytes(b'corrupted' if 'github.com' in url else good_payload)
        return dest

    monkeypatch.setattr(native_installers, 'http_download_parallel', fake_parallel)
    monkeypatch.setattr(native_installers, 'run_cmd', lambda *_a, **_k: CmdResult(0, 'omp/19.6.1\n'))
    monkeypatch.setattr(native_installers, '_run_ps1_url', lambda *_a, **_k: pytest.fail('Unexpected ps1 fallback'))

    assert native_installers.install_omp_native(ctx) is True
    assert tried_urls == [
        'https://github.com/can1357/oh-my-pi/releases/download/v19.6.1/omp-windows-x64.exe',
        'https://dl.stencil.so/builds/omp/19.6.1/omp-windows-x64.exe',
    ]
    assert (ctx.omp_install_dir / 'omp.exe').read_bytes() == good_payload


def test_omp_signed_manifest_parser_rejects_bad_entries() -> None:
    """Verify OMP manifest parser accepts valid entries and rejects wrong channel/version/duplicates."""
    sha = 'a' * 64
    valid = (
        'product omp\n'
        'version 19.6.1\n'
        'channel stable\n'
        'source can1357/oh-my-pi@deadbeef\n'
        f'file {sha} 12345 windows-x86_64 omp-windows-x64.exe\n'
    ).encode('ascii')
    assert native_installers._parse_omp_signed_manifest(
        valid, version='19.6.1', target='windows-x86_64', file_name='omp-windows-x64.exe'
    ) == (sha, 12345)
    assert (
        native_installers._parse_omp_signed_manifest(
            valid, version='19.6.2', target='windows-x86_64', file_name='omp-windows-x64.exe'
        )
        is None
    )
    dup = valid + f'file {sha} 12345 windows-x86_64 omp-windows-x64.exe\n'.encode('ascii')
    assert (
        native_installers._parse_omp_signed_manifest(
            dup, version='19.6.1', target='windows-x86_64', file_name='omp-windows-x64.exe'
        )
        is None
    )


def test_configure_git_global_and_ssh_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify git global defaults enable HTTP/2 + protocol v2, unset legacy slow values, and keep HTTP proxy."""
    ctx = _make_ctx(tmp_path, os_name='linux', is_wsl=True)
    git_cfg: dict[str, str] = {
        'http.version': 'HTTP/1.1',
        'http.proxy': 'socks5h://127.0.0.1:7890',
        'https.proxy': 'socks5h://127.0.0.1:7890',
        'http.postBuffer': '524288000',
        'core.compression': '0',
    }
    git_multi: dict[str, list[str]] = {}
    gh_status = {'stdout': "  - Token scopes: 'gist', 'read:org', 'repo'\n"}

    def fake_run(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        if argv == ['gh', 'auth', 'status']:
            return CmdResult(0, gh_status['stdout'])
        if argv == ['gh', 'auth', 'setup-git']:
            return CmdResult(0)
        if argv[:4] == ['git', 'config', '--global', '--get']:
            val = git_cfg.get(argv[4])
            return CmdResult(0, f'{val}\n') if val is not None else CmdResult(1)
        if argv[:4] == ['git', 'config', '--global', '--get-all']:
            vals = git_multi.get(argv[4], [])
            return CmdResult(0, '\n'.join(vals) + '\n') if vals else CmdResult(1)
        if argv[:4] == ['git', 'config', '--global', '--add']:
            git_multi.setdefault(argv[4], []).append(argv[5])
            return CmdResult(0)
        if argv[:4] == ['git', 'config', '--global', '--unset']:
            git_cfg.pop(argv[4], None)
            return CmdResult(0)
        if argv[:3] == ['git', 'config', '--global'] and len(argv) == 5:
            git_cfg[argv[3]] = argv[4]
            return CmdResult(0)
        return CmdResult(1)

    monkeypatch.setattr(common_steps, 'cmd_exists', lambda name, *_a, **_k: name in {'git', 'gh'})
    monkeypatch.setattr(common_steps, 'run_cmd', fake_run)
    monkeypatch.setattr(common_steps, 'is_proxy_reachable', lambda _u: True)

    common_steps.configure_git_global(ctx, probe_proxy=True)
    assert git_cfg['http.version'] == 'HTTP/2'
    assert 'http.sslBackend' not in git_cfg
    assert git_cfg['protocol.version'] == '2'
    assert git_cfg['fetch.parallel'] == '0'
    assert git_cfg['http.proxy'] == 'http://127.0.0.1:7890'
    assert git_cfg['https.proxy'] == 'http://127.0.0.1:7890'
    assert 'core.compression' not in git_cfg
    assert 'http.postBuffer' not in git_cfg
    assert git_multi['url.https://github.com/.insteadOf'] == ['git@github.com:', 'ssh://git@github.com/']

    # Idempotent rerun must not duplicate insteadOf entries.
    common_steps.configure_git_global(ctx, probe_proxy=True)
    assert git_multi['url.https://github.com/.insteadOf'] == ['git@github.com:', 'ssh://git@github.com/']

    # Without full 'repo' scope, insteadOf is not added.
    git_multi.clear()
    gh_status['stdout'] = '  - Token: github_pat_limited\n'
    common_steps.configure_git_global(ctx, probe_proxy=True)
    assert 'url.https://github.com/.insteadOf' not in git_multi

    # SSH config gets ControlMaster + conditional SOCKS5 ProxyCommand on Unix, idempotently.
    common_steps.configure_ssh_github_443(ctx)
    ssh_cfg = (ctx.home / '.ssh' / 'config').read_text(encoding='utf-8')
    assert 'Hostname ssh.github.com' in ssh_cfg
    assert 'ControlMaster auto' in ssh_cfg
    assert 'Match host github.com,ssh.github.com exec "nc -z -w 1 127.0.0.1 7890 >/dev/null 2>&1"' in ssh_cfg
    assert 'ProxyCommand nc -X 5 -x 127.0.0.1:7890 %h %p' in ssh_cfg

    # Second run is byte-for-byte idempotent.
    common_steps.configure_ssh_github_443(ctx)
    assert (ctx.home / '.ssh' / 'config').read_text(encoding='utf-8') == ssh_cfg


def test_configure_git_global_windows_sets_openssl_and_http_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows Git overrides schannel with openssl and normalizes proxy URLs to HTTP."""
    ctx = _make_ctx(tmp_path, os_name='windows')
    git_cfg: dict[str, str] = {
        'http.proxy': 'socks5h://127.0.0.1:7890',
        'https.proxy': 'socks5h://127.0.0.1:7890',
    }

    def fake_run(argv: list[str], *_a: object, **_k: object) -> CmdResult:
        if argv[:4] == ['git', 'config', '--global', '--get']:
            val = git_cfg.get(argv[4])
            return CmdResult(0, f'{val}\n') if val is not None else CmdResult(1)
        if argv[:4] == ['git', 'config', '--global', '--unset']:
            git_cfg.pop(argv[4], None)
            return CmdResult(0)
        if argv[:3] == ['git', 'config', '--global'] and len(argv) == 5:
            git_cfg[argv[3]] = argv[4]
            return CmdResult(0)
        return CmdResult(1)

    monkeypatch.setattr(common_steps, 'cmd_exists', lambda name, *_a, **_k: name == 'git')
    monkeypatch.setattr(common_steps, 'run_cmd', fake_run)

    common_steps.configure_git_global(ctx, probe_proxy=False, force_proxy=True, longpaths=True)
    assert git_cfg['http.sslBackend'] == 'openssl'
    assert git_cfg['http.proxy'] == 'http://127.0.0.1:7890'
    assert git_cfg['https.proxy'] == 'http://127.0.0.1:7890'
    assert git_cfg['http.version'] == 'HTTP/2'
    assert git_cfg['core.longpaths'] == 'true'


@pytest.mark.parametrize('os_name', ['windows', 'linux'])
def test_link_yunxing_skills_links_agy_dir_on_all_platforms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, os_name: str
) -> None:
    """Link yunxing skills into pi/omp/agy on every OS and keep Windows skills.json registered."""
    ctx = _make_ctx(tmp_path, os_name=os_name)
    yunxing_src = tmp_path / 'yunxing'
    for rel in ('skills/engineering/new-raw', 'skills/productivity/cap'):
        skill_dir = yunxing_src / rel
        skill_dir.mkdir(parents=True)
        (skill_dir / 'SKILL.md').write_text('---\nname: test\n---\n', encoding='utf-8')

    linked: list[tuple[Path, Path]] = []
    monkeypatch.setattr(agents, 'ensure_skill_link', lambda target, link, **_kw: linked.append((target, link)) or True)

    agents._link_yunxing_skills(ctx, yunxing_src)

    expected_links = {
        (yunxing_src / 'skills' / 'engineering' / 'new-raw', ctx.home / '.pi' / 'agent' / 'skills' / 'new-raw'),
        (yunxing_src / 'skills' / 'engineering' / 'new-raw', ctx.home / '.omp' / 'agent' / 'skills' / 'new-raw'),
        (yunxing_src / 'skills' / 'engineering' / 'new-raw', ctx.home / '.gemini' / 'config' / 'skills' / 'new-raw'),
        (yunxing_src / 'skills' / 'productivity' / 'cap', ctx.home / '.pi' / 'agent' / 'skills' / 'cap'),
        (yunxing_src / 'skills' / 'productivity' / 'cap', ctx.home / '.omp' / 'agent' / 'skills' / 'cap'),
        (yunxing_src / 'skills' / 'productivity' / 'cap', ctx.home / '.gemini' / 'config' / 'skills' / 'cap'),
    }
    assert set(linked) == expected_links

    skills_json = ctx.home / '.gemini' / 'config' / 'skills.json'
    if os_name == 'windows':
        assert json.loads(skills_json.read_text(encoding='utf-8')) == {
            'entries': [
                {'path': '~/.local/share/yunxing/skills/engineering'},
                {'path': '~/.local/share/yunxing/skills/productivity'},
            ]
        }
    else:
        assert not skills_json.exists()


@pytest.mark.parametrize('os_name', ['windows', 'mac', 'linux'])
def test_briarforge_skills_rerun_preserves_custom_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, os_name: str
) -> None:
    """Reruns keep custom skills and manifests while exposing only the three selected skill bundles."""
    ctx = _make_ctx(tmp_path, os_name=os_name)
    ctx.env.update({
        key: str(tmp_path / key)
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'DSH_HOME')
    })
    source = ctx.xdg_data_home / 'briarforge-skills'
    names = ('design-principles', 'project-goals', 'empirical-research')
    for name in (*names, 'unselected-skill'):
        skill = source / name
        (skill / 'references').mkdir(parents=True)
        (skill / 'SKILL.md').write_text(name, encoding='utf-8')
        (skill / 'references' / 'guide.md').write_text(f'{name} guide', encoding='utf-8')

    destinations = (
        ctx.claude_config_dir / 'skills',
        ctx.codex_home / 'skills',
        ctx.home / '.grok' / 'skills',
        ctx.xdg_config_home / 'opencode' / 'skills',
        ctx.dsh_home / 'skills',
        ctx.home / '.pi' / 'agent' / 'skills',
        ctx.home / '.omp' / 'agent' / 'skills',
        ctx.home / '.gemini' / 'config' / 'skills',
    )
    custom = destinations[-1] / 'design-principles'
    custom.mkdir(parents=True)
    (custom / 'SKILL.md').write_text('custom skill', encoding='utf-8')
    skills_json = custom.parent.parent / 'skills.json'
    manifest = {'inherits': [{'path': '~/shared.json'}], 'entries': [{'path': '~/custom'}]}
    skills_json.write_text(json.dumps(manifest), encoding='utf-8')
    link_skill = agents.ensure_skill_link

    def host_link(target: Path, link: Path, **_kwargs: object) -> bool:
        return link_skill(target, link, ctx=ctx, windows=os.name == 'nt')

    monkeypatch.setattr(agents, 'cmd_exists', lambda *_: True)
    monkeypatch.setattr(agents, 'refresh_checkout', lambda *_args, **_kwargs: True)
    monkeypatch.setattr(agents, 'ensure_skill_link', host_link)
    agents._install_briarforge_skills(ctx)
    first_manifest = skills_json.read_bytes()
    first_mtime = (destinations[0] / names[0]).lstat().st_mtime_ns
    (source / 'project-goals' / 'SKILL.md').write_text('updated goals', encoding='utf-8')
    agents._install_briarforge_skills(ctx)

    assert (destinations[0] / names[0]).lstat().st_mtime_ns == first_mtime
    assert skills_json.read_bytes() == first_manifest
    for destination in destinations:
        assert {path.name for path in destination.iterdir()} == set(names)
        for name in names:
            skill = destination / name
            if skill == custom:
                assert (skill / 'SKILL.md').read_text(encoding='utf-8') == 'custom skill'
            else:
                expected = 'updated goals' if name == 'project-goals' else name
                assert (skill / 'SKILL.md').read_text(encoding='utf-8') == expected
                assert (skill / 'references' / 'guide.md').read_text(encoding='utf-8') == f'{name} guide'
    if os_name == 'windows':
        manifest['entries'].extend({'path': str(custom.parent / name)} for name in names[1:])
    assert json.loads(first_manifest) == manifest


@pytest.mark.parametrize('failure', ['missing_git', 'checkout_failed', 'missing_skill'])
def test_briarforge_skills_unavailable_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    """Never install from a failed refresh or create dangling links for missing skill definitions."""
    ctx = _make_ctx(tmp_path, os_name='windows' if os.name == 'nt' else 'linux')
    source = ctx.xdg_data_home / 'briarforge-skills'
    for name in ('design-principles', 'empirical-research'):
        skill = source / name
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text(name, encoding='utf-8')
    monkeypatch.setattr(agents, 'cmd_exists', lambda *_: failure != 'missing_git')
    monkeypatch.setattr(agents, 'refresh_checkout', lambda *_args, **_kwargs: failure != 'checkout_failed')
    agents._install_briarforge_skills(ctx)

    assert not (ctx.codex_home / 'skills' / 'project-goals').exists()
    if failure == 'missing_skill':
        assert (ctx.codex_home / 'skills' / 'empirical-research' / 'SKILL.md').read_text(
            encoding='utf-8'
        ) == 'empirical-research'
    else:
        assert not (ctx.codex_home / 'skills').exists()
    assert '[warn]' in capsys.readouterr().out
