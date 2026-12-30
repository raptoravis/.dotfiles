"""Run the native bootstrap against an isolated checkout with an inert install.py."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.installer import cli, common_steps, platform_linux, platform_windows, shell
from scripts.installer.context import InstallContext, PlatformInfo


ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def bootstrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Isolate the user home, working directory and install.py entry point."""
    repo = tmp_path / 'new machine'
    (repo / 'scripts/installer').mkdir(parents=True)
    for name in ('bootstrap.cmd', 'bootstrap.sh', 'scripts/installer/bootstrap.ps1', 'scripts/installer/bootstrap.sha256'):
        shutil.copyfile(ROOT / name, repo / name)
    (repo / 'install.py').write_text(
        'import json, os, sys\n'
        'print(json.dumps([sys.argv[1:], os.getenv("HTTPS_PROXY"), os.getenv("NO_PROXY")]))\n'
        'sys.exit(17)\n',
        encoding='utf-8',
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('UV_OFFLINE', '1')
    monkeypatch.setenv('UV_CACHE_DIR', str(tmp_path / 'cache'))
    monkeypatch.setenv('UV_PYTHON_INSTALL_DIR', str(tmp_path / 'python'))
    monkeypatch.setenv('UV_PYTHON_BIN_DIR', str(tmp_path / 'bin'))
    monkeypatch.setenv('PATH', str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('HTTPS_PROXY', 'http://inherited:8123')
    monkeypatch.setenv('https_proxy', 'http://inherited:8123')
    if os.name == 'nt':
        return [str(repo / 'bootstrap.cmd')]
    return [str(shutil.which('bash')), str(repo / 'bootstrap.sh')]


def run_bootstrap(command: list[str], *args: str) -> subprocess.CompletedProcess[str]:
    """Run the host wrapper without leaving an interactive terminal open."""
    return subprocess.run([*command, *args], capture_output=True, text=True, timeout=20, check=False)  # noqa: S603


def test_bootstrap_help_and_conflicts_do_not_need_uv(bootstrap: list[str]) -> None:
    """Handle invalid or informational arguments before touching the network."""
    help_result = run_bootstrap(bootstrap, '--help')
    assert help_result.returncode == 0
    assert '--prepare-only' in help_result.stdout
    assert run_bootstrap(bootstrap, '--clash', '--proxy-url=').returncode != 0
    assert run_bootstrap(bootstrap, '--proxy-url').returncode != 0


@pytest.mark.skipif(not shutil.which('curl'), reason='Local connection test requires curl')
def test_invalid_proxy_stops_before_install(bootstrap: list[str]) -> None:
    """An unavailable explicit proxy must not trigger direct downloads or a GUI install."""
    result = run_bootstrap(bootstrap, '--prepare-only', '--proxy-url', 'http://127.0.0.1:1')
    assert result.returncode == 1
    assert 'Cannot reach GitHub Releases' in result.stderr


def test_corrupt_uv_archive_is_rejected(
    bootstrap: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stub the downloader and verify a fresh install stops before extraction."""
    if os.name == 'nt':
        powershell = shutil.which('powershell.exe')
        assert powershell
        monkeypatch.delenv('PSModulePath', raising=False)
        monkeypatch.setenv('PATH', str(Path(powershell).parent))
        script = tmp_path / 'bad-download.ps1'
        script.write_text(
            'function curl.exe { Set-Content -LiteralPath $args[-2] -Value bad; $global:LASTEXITCODE = 0 }\n'
            "& '.\\new machine\\scripts\\installer\\bootstrap.ps1' --prepare-only --proxy-url=\n",
            encoding='ascii',
        )
        result = run_bootstrap([powershell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)])
    else:
        curl = tmp_path / 'curl'
        curl.write_text('#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\necho bad > "$2"\n', encoding='ascii')
        curl.chmod(0o700)
        monkeypatch.setenv('PATH', f'{tmp_path}:/usr/bin:/bin')
        if shutil.which('uv'):
            pytest.skip('System uv cannot be hidden from PATH')
        result = run_bootstrap(bootstrap, '--prepare-only', '--proxy-url=')
    assert result.returncode == 1
    assert 'SHA-256 mismatch' in result.stderr


@pytest.mark.parametrize('proxy', ['', 'http://127.0.0.1:8118'])
def test_bootstrap_forwards_proxy_args_and_status(bootstrap: list[str], proxy: str) -> None:
    """Preserve repeated options, spaces, direct mode and the child exit code."""
    args = ['--desktop-apps-only', '--dry-run', '--app', 'one', '--app', 'two', '--dotfiles-dir', 'with spaces']
    options = ['--proxy-url', proxy] if proxy else ['--proxy-url=']
    result = run_bootstrap(bootstrap, *options, *args)
    assert result.returncode == 17, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == [
        [*args, f'--proxy-url={proxy}'], proxy or None, 'localhost,127.0.0.1' if proxy else '*',
    ]


@pytest.fixture
def offline_bootstrap(bootstrap: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Expose the shell utilities without curl, uv or Python."""
    if os.name == 'nt':
        powershell = shutil.which('powershell.exe')
        assert powershell
        folder = Path(powershell).parent
    else:
        folder = tmp_path / 'utilities'
        folder.mkdir()
        for name in ('dirname', 'uname', 'awk'):
            (folder / name).symlink_to(shutil.which(name))
    monkeypatch.setenv('PATH', str(folder))
    return bootstrap


@pytest.mark.parametrize('args', [
    ['--desktop-apps-only', '--dry-run'], ['--scan-desktop-apps'], ['--uninstallagents'], ['--uninstall-agents'],
])
def test_offline_modes_use_python_without_uv(
    offline_bootstrap: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    """Do not bootstrap anything for commands which only need an interpreter."""
    if os.name == 'nt':
        # Get-Command can also return a WindowsApps alias alongside the real Python.
        (tmp_path / 'python.exe').touch()
        monkeypatch.setenv('PATH', str(tmp_path), prepend=os.pathsep)
    monkeypatch.setenv('PATH', str(Path(sys.executable).parent), prepend=os.pathsep)
    result = run_bootstrap(offline_bootstrap, *args)
    assert result.returncode == 17, result.stderr
    assert json.loads(result.stdout.splitlines()[-1])[0] == args
    assert 'Downloading' not in result.stdout


def test_offline_mode_without_python_fails_before_downloading(offline_bootstrap: list[str]) -> None:
    """Missing prerequisites should yield an actionable error without invoking an installer."""
    result = run_bootstrap(offline_bootstrap, '--desktop-apps-only', '--dry-run')
    assert result.returncode == 1
    assert 'Python 3.10+' in result.stderr
    assert '--prepare-only' in result.stderr
    assert 'Downloading' not in result.stdout


@pytest.fixture
def probe_bootstrap(bootstrap: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Simulate HTTPS checks and GUI launch while keeping the actual routing logic."""
    for name in ('http_proxy', 'https_proxy', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    if os.name == 'nt':
        powershell = shutil.which('powershell.exe')
        assert powershell
        monkeypatch.delenv('PSModulePath', raising=False)
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
        (tmp_path / 'Clash Verge').mkdir()
        (tmp_path / 'Clash Verge/clash-verge.exe').touch()
        script = tmp_path / 'probe.ps1'
        script.write_text(
            'function Start-Process { Add-Content probes.txt launch; $env:WAIT_FOR_CLASH = $null }\n'
            'function Start-Sleep { throw "Unexpected retry" }\n'
            'function curl.exe {\n'
            '  Add-Content probes.txt "proxy=$env:HTTPS_PROXY"\n'
            '  $global:LASTEXITCODE = 1\n'
            '  if ($env:WAIT_FOR_CLASH) { return }\n'
            '  if ("$env:HTTPS_PROXY" -eq "$env:TEST_ENDPOINT") { $global:LASTEXITCODE = 0; "$uvHash  uv" }\n'
            '}\n'
            "& '.\\new machine\\scripts\\installer\\bootstrap.ps1' @args\n"
            'exit $LASTEXITCODE\n',
            encoding='ascii',
        )
        return [powershell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)]
    (tmp_path / 'Applications/Clash Verge.app').mkdir(parents=True)
    script = tmp_path / 'probe.bash'
    script.write_text(
        'uname() { if [[ $1 == -s ]]; then echo Darwin; else command uname "$@"; fi; }\n'
        'open() { echo launch >>probes.txt; unset WAIT_FOR_CLASH; }\n'
        'sleep() { exit 1; }\n'
        'curl() {\n'
        '  echo "proxy=$HTTPS_PROXY" >>probes.txt\n'
        '  [[ ! $WAIT_FOR_CLASH && $HTTPS_PROXY == "$TEST_ENDPOINT" ]] && echo "$uv_hash  uv"\n'
        '}\n',
        encoding='ascii',
    )
    monkeypatch.setenv('BASH_ENV', str(script))
    return bootstrap


@pytest.mark.skipif(not shutil.which('uv'), reason='Run the online bootstrap path with a preinstalled uv')
@pytest.mark.parametrize(('url', 'launch'), [
    ('http://127.0.0.1:7890', False), ('http://127.0.0.1:7897', False), ('', False), ('http://127.0.0.1:7897', True),
])
def test_bootstrap_forwards_working_endpoint(
    probe_bootstrap: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, launch: bool
) -> None:
    """Check both ports before direct access and again after a forced Clash launch."""
    monkeypatch.setenv('TEST_ENDPOINT', url)
    if launch:
        monkeypatch.setenv('WAIT_FOR_CLASH', '1')
    args = ['--clash'] if launch else []
    result = run_bootstrap(probe_bootstrap, *args, '--no-init')
    assert result.returncode == 17, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == [
        ['--no-init', f'--proxy-url={url}'], url or None, 'localhost,127.0.0.1' if url else '*',
    ]
    probes = ['proxy=http://127.0.0.1:7890', 'proxy=http://127.0.0.1:7897', 'proxy=']
    expected = [*probes[:2], 'launch'] if launch else []
    expected.extend(probes[:probes.index(f'proxy={url}') + 1])
    assert (tmp_path / 'probes.txt').read_text().splitlines() == expected


@pytest.mark.skipif(not shutil.which('uv'), reason='Reuse test requires an installed uv')
def test_prepare_only_does_not_run_install_py(bootstrap: list[str]) -> None:
    """Stop before the sentinel installer when preparing prerequisites only."""
    result = run_bootstrap(bootstrap, '--prepare-only', '--proxy-url=')
    assert result.returncode == 0, result.stderr
    assert 'Ready' in result.stdout


def test_inherited_proxy_remains_session_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep inherited network settings when the platform setup begins."""
    (tmp_path / '.dotter').mkdir()
    (tmp_path / '.dotter/global.toml').touch()
    monkeypatch.setenv('https_proxy', 'http://inherited:8123')
    monkeypatch.delenv('GLOBAL_AGENT_HTTPS_PROXY', raising=False)
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda url: pytest.fail('Unexpected local proxy probe'))
    contexts: list[InstallContext] = []
    monkeypatch.setattr(cli, 'install_ai_clis_only', contexts.append)
    assert cli.main(['--dotfiles-dir', str(tmp_path), '--ai-clis-only']) == 0
    ctx = contexts[0]
    assert ctx.proxy_url == ''
    assert not platform_linux._configure_proxy_and_bashrc(ctx)
    assert ctx.env['GLOBAL_AGENT_HTTPS_PROXY'] == 'http://inherited:8123'
    monkeypatch.setattr(common_steps, 'run_cmd', lambda *a, **kw: pytest.fail('Touched global Git proxy'))
    common_steps._sync_git_proxy(ctx, probe_proxy=True, force_proxy=False)
    assert shell.apt_get_command(ctx) == ['apt-get']


def test_python_installer_finds_clash_verge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The standalone Python entry point also falls back to the bundled client's port."""
    env: dict[str, str] = {}
    monkeypatch.setattr(shell, 'is_proxy_reachable', lambda url: url.endswith(':7897'))
    url = cli._configure_proxy(None, env, is_windows=False)
    assert url == env['https_proxy'] == env['HTTPS_PROXY'] == 'http://127.0.0.1:7897'


def test_bashrc_upgrade_is_idempotent(tmp_path: Path) -> None:
    """Only the managed block should change when upgrading an existing 7890-only shell."""
    ctx = InstallContext(tmp_path, PlatformInfo('linux', 'x64'), home=tmp_path)
    bashrc = tmp_path / '.bashrc'
    bashrc.write_text('before\n# >>> dotfiles proxy >>>\nold\n# <<< dotfiles proxy <<<\nafter\n', encoding='utf-8')
    platform_linux._patch_bashrc_proxy_block(ctx)
    platform_linux._patch_bashrc_proxy_block(ctx)
    content = bashrc.read_text(encoding='utf-8')
    assert content == f'before{platform_linux._BASHRC_PROXY_BLOCK}after\n'
    assert '7897' in content


def test_direct_access_overrides_apt_proxy_for_each_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Override a stale 01proxy for both APT protocols without editing the system file."""
    ctx = InstallContext(tmp_path, PlatformInfo('linux', 'x64'), env={}, proxy_url='', proxy_explicit=True)
    commands = []

    def run(argv: list[str], *_args: object, **_kwargs: object) -> shell.CmdResult:
        if argv[0] == 'dpkg-query':
            return shell.CmdResult(1)
        commands.append(argv)
        return shell.CmdResult(0)

    monkeypatch.setattr(platform_linux, 'run_cmd', run)
    monkeypatch.setattr(platform_linux, '_configure_ubuntu_apt_mirror', lambda ctx: None)
    platform_linux._configure_ubuntu_apt_mirror_and_proxy(ctx, proxy_reachable=False)
    assert not commands
    assert platform_linux._install_apt_base_packages(ctx)
    assert len(commands) == 2
    for argv, action in zip(commands, ('update', 'install'), strict=True):
        assert argv[argv.index('apt-get'):argv.index(action)] == [
            'apt-get', '-o', 'Acquire::http::Proxy=DIRECT', '-o', 'Acquire::https::Proxy=DIRECT',
        ]


def test_windows_does_not_persist_an_unavailable_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An inactive default proxy must not enter the user's environment or Git config."""
    ctx = InstallContext(tmp_path, PlatformInfo('windows', 'x64'), home=tmp_path, env={})
    writes = {}
    monkeypatch.setattr(platform_windows, '_set_user_env_var', lambda ctx, key, value: writes.update({key: value}))
    monkeypatch.setattr(platform_windows, 'configure_git_global', lambda ctx, **kw: writes.update(kw))
    monkeypatch.setattr(platform_windows, 'configure_ssh_github_443', lambda ctx: None)
    monkeypatch.setattr(platform_windows, '_update_user_path', lambda *args, **kwargs: None)
    platform_windows._configure_windows_env_and_paths(ctx)
    assert 'HTTPS_PROXY' not in writes
    assert not writes['force_proxy']
