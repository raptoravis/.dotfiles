"""Tests for native installers, agent workflows, DSH peer rules, and CLI dispatch."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from scripts.installer import agents, cli, native_installers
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
