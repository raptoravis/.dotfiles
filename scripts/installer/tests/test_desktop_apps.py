"""Regression tests for desktop inventory and safe, repeatable restoration."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import tarfile
from pathlib import Path

import pytest

from scripts.installer import desktop_apps, linux_user_apps, platform_windows
from scripts.installer.context import InstallContext, PlatformInfo
from scripts.installer.shell import CmdResult


@pytest.fixture
def desktop_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallContext:
    """Create an isolated catalogue and empty machine inventory."""
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setattr(desktop_apps, 'installed_apps', list)
    (tmp_path / 'windows').mkdir()
    app = {
        'id': 'example',
        'name': 'Example',
        'display_name_pattern': r'Example(?: \d.*)?',
        'architectures': ['x64'],
        'installer_args': ['/S'],
        'release': {
            'version': '1.0.0',
            'asset': 'setup.exe',
            'url': 'https://github.com/example/app/releases/download/v1.0.0/setup.exe',
            'sha256': hashlib.sha256(b'installer').hexdigest(),
        },
    }
    (tmp_path / 'windows' / 'desktop-apps.json').write_text(
        json.dumps({'schema_version': 1, 'apps': [app]}), encoding='utf-8'
    )
    return InstallContext(
        dotfiles_dir=tmp_path,
        home=tmp_path,
        platform=PlatformInfo(os_name='windows', arch='x64'),
        env={},
        use_color=False,
    )


def test_dry_run_does_not_download(desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preview a missing application without filesystem or network mutations."""
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected network access'))
    assert desktop_apps.restore_apps(desktop_context, dry_run=True, download_only=False, app_ids=[]) == 0
    assert not (desktop_context.home / 'local').exists()


def test_installed_app_is_skipped(desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave an existing version alone, including versions newer than the catalogue."""
    monkeypatch.setattr(desktop_apps, 'installed_apps', lambda: [{'DisplayName': 'Example 9.0.0'}])
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected download'))
    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0


@pytest.mark.parametrize('payload', [b'installer', b'corrupted'])
def test_download_checks_hash_before_running(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch, payload: bytes
) -> None:
    """Reject corrupted downloads and only run an installer after digest validation."""
    calls = []

    def download(url: str, dest: Path, **kwargs: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        calls.append(argv)
        monkeypatch.setattr(desktop_apps, 'installed_apps', lambda: [{'DisplayName': 'Example'}])
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'http_download', download)
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    result = desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[])
    assert result == (0 if payload == b'installer' else 1)
    assert len(calls) == (1 if payload == b'installer' else 0)


def test_unknown_selection_fails(desktop_context: InstallContext) -> None:
    """Catch misspelled app IDs instead of reporting success with no work done."""
    assert desktop_apps.restore_apps(desktop_context, dry_run=True, download_only=False, app_ids=['typo']) == 1


def test_download_only_reuses_verified_cache(desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pre-download even installed applications and reuse their verified cache on reruns."""
    monkeypatch.setattr(desktop_apps, 'installed_apps', lambda: [{'DisplayName': 'Example'}])
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *a, **k: pytest.fail('Unexpected installer execution'))

    def download(url: str, dest: Path, **kwargs: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'installer')

    monkeypatch.setattr(desktop_apps, 'http_download', download)
    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=True, app_ids=[]) == 0
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected repeat download'))
    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=True, app_ids=[]) == 0


@pytest.mark.parametrize('payload', [b'installer', b'tampered'])
def test_vendored_installer_is_preferred_over_download(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch, payload: bytes
) -> None:
    """Use the repo-bundled installer offline; ignore it when its digest does not match the pin."""
    bundled = desktop_context.dotfiles_dir / 'common' / 'vendor' / 'example' / 'setup.exe'
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(payload)
    calls = []

    def download(url: str, dest: Path, **kwargs: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'installer')

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        calls.append(argv)
        monkeypatch.setattr(desktop_apps, 'installed_apps', lambda: [{'DisplayName': 'Example'}])
        return CmdResult(0)

    if payload == b'installer':
        monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected download'))
    else:
        monkeypatch.setattr(desktop_apps, 'http_download', download)
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0
    assert any(str(bundled) in arg for arg in calls[0]) == (payload == b'installer')


def test_clash_verge_installers_are_bundled_for_every_platform() -> None:
    """Keep the proxy client installable without network access on all supported platforms."""
    root = Path(__file__).resolve().parents[3]
    app = next(a for a in desktop_apps.load_catalog(root) if a['id'] == 'clash-verge')
    releases = [app['release'], app['mac']['releases']['arm64'], app['linux']['releases']['x64']]
    pins = (root / 'scripts/installer/bootstrap.sha256').read_text(encoding='ascii').splitlines()
    assert len(releases) == 3
    for release in releases:
        assert f"{release['sha256']}  clash-verge/{release['asset']}" in pins
        bundled = root / 'common' / 'vendor' / 'clash-verge' / release['asset']
        assert bundled.is_file(), bundled
        assert desktop_apps.sha256_file(bundled).lower() == release['sha256']


def test_updater_metadata_and_repo_detection(tmp_path: Path) -> None:
    """Discover GitHub updater provenance without relying on application folder names."""
    resources = tmp_path / 'unusual-folder' / 'resources'
    resources.mkdir(parents=True)
    (resources / 'app-update.yml').write_text('provider: github\nowner: example\nrepo: app\n', encoding='utf-8')
    assert desktop_apps.updater_sources(tmp_path) == [{'directory': 'unusual-folder', 'repository': 'example/app'}]
    assert desktop_apps.github_repo('https://github.com/example/app/') == 'example/app'
    assert desktop_apps.github_repo('https://github.com.evil.test/example/app') == ''


@pytest.mark.parametrize(
    'url', ['http://github.com/a/b/releases/download/v1/setup.exe', 'https://example.org/setup.exe']
)
def test_untrusted_download_urls_rejected(desktop_context: InstallContext, url: str) -> None:
    """Only allow pinned release downloads in the reviewed restore catalogue."""
    release = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]['release']
    release['url'] = url
    with pytest.raises(ValueError, match='pinned GitHub'):
        desktop_apps.validate_release(release)


def test_msi_uses_elevated_msiexec_with_quoted_path(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preserve spaces and apostrophes in MSI paths while using an elevated Windows Installer."""
    commands = []

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        commands.append(argv)
        return CmdResult(3010)

    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    installer = Path(r"C:\Users\O'Brien\Application Cache\redis.msi")
    desktop_apps._execute_installer(desktop_context, installer, ['/qn', '/norestart'])
    script = commands[0][-1]
    assert 'msiexec.exe' in script
    assert '/i "C:\\Users\\O\'\'Brien\\Application Cache\\redis.msi" /qn /norestart' in script
    assert '-Verb RunAs -Wait -PassThru' in script


def test_self_install_does_not_wait_for_application_exit(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A self-installing GUI stays open after installation; its registration ends the wait."""
    commands = []

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        commands.append(argv)
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    desktop_apps._execute_installer(desktop_context, Path('magpie.exe'), [], wait_for_exit=False)
    assert '-Wait' not in commands[0][-1]
    assert 'exit 0' in commands[0][-1]

    scans = iter([[], [{'DisplayName': 'Example'}]])
    monkeypatch.setattr(desktop_apps, 'installed_apps', lambda: next(scans))
    monkeypatch.setattr(desktop_apps.time, 'sleep', lambda seconds: None)
    desktop_apps._confirm_registration(desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0], timeout=1)


def test_registration_failure_is_reported(desktop_context: InstallContext) -> None:
    """Do not report installation success when the application never registers."""
    with pytest.raises(RuntimeError, match='not registered'):
        desktop_apps._confirm_registration(desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0])


def test_checked_in_catalogue_has_valid_recipes() -> None:
    """Ensure all recorded applications have valid Windows, macOS, and Linux recipes."""
    catalog = desktop_apps.load_catalog(Path(__file__).resolve().parents[3])
    catalog_ids = {app['id'] for app in catalog}
    assert len(catalog_ids) == len(catalog)
    assert {'orca', 'multica', 'rustdesk'} <= catalog_ids
    assert {'t3code', 'ds-bot', 'lobehub', 'octop', 'ollama', 'girru', 'openmausbot', 'terax'}.isdisjoint(catalog_ids)
    windows_ids = {app['id'] for app in catalog if app.get('release') or app.get('package_managers')}
    assert catalog_ids - windows_ids == {'flameshot'}
    for app in catalog:
        if 'release' in app:
            desktop_apps.validate_release(app['release'])
        if 'package_managers' in app:
            desktop_apps.validate_package_managers(app['package_managers'])
        if 'mac' in app:
            desktop_apps.validate_mac_spec(app['mac'])
        if 'linux' in app:
            desktop_apps.validate_linux_spec(app['linux'])
        if 'linux_pacman' in app:
            desktop_apps.validate_linux_spec(app['linux_pacman'])
        assert isinstance(app['installer_args'], list)
    assert {
        app['id'] for app in catalog if app.get('release') and app['release']['asset'].endswith('.msi')
    } == {'redis', 'rustdesk', 'sqlcmd'}
    scoop_ids = {app['id'] for app in catalog if (app.get('package_managers') or {}).get('scoop')}
    winget_ids = {app['id'] for app in catalog if (app.get('package_managers') or {}).get('winget')}
    mac_ids = {app['id'] for app in catalog if 'mac' in app}
    linux_ids = {app['id'] for app in catalog if 'linux' in app}
    assert {
        'orca',
        'multica',
        'winc',
        'clash-verge',
        'picview',
        'dbx',
        'magpie',
        'coreutils',
        'sqlcmd',
        'rustyfiles',
        'geek',
        'notepadplusplus',
        '7zip',
        'potplayer',
        'wiztree',
    } <= scoop_ids
    assert {
        'argus',
        'antigravity-tools',
        'redis',
        'geek',
        'wetype',
        'qq',
        'wechat',
        'weiyun-sync',
        'notepadplusplus',
        'ima',
        'dida',
        '7zip',
        'chrome',
        'everything',
        'potplayer',
        'pwsh',
        'phoxosee',
        'feishu',
        'baidunetdisk',
        'uu-remote',
        'chatgpt',
        'claude-desktop',
        'antigravity',
        'grok-bot',
        'workbuddy',
        'powertoys',
        'wiztree',
    } <= winget_ids
    assert {
        'orca',
        'winc',
        'antigravity-tools',
        'clash-verge',
        'dbx',
        'magpie',
        'rustyfiles',
        'wetype',
        'qq',
        'wechat',
        '7zip',
        'chrome',
        'feishu',
        'baidunetdisk',
        'uu-remote',
        'chatgpt',
        'claude-desktop',
        'antigravity',
        'grok-bot',
        'workbuddy',
        'rustdesk',
        'multica',
        'wiztree',
    } <= mac_ids
    assert {'orca', 'multica', 'winc', 'clash-verge', 'magpie', 'redis', 'coreutils', 'sqlcmd', '7zip'} <= linux_ids
    assert {'ima', 'dida', 'weiyun-sync', 'pwsh'} <= mac_ids
    assert {
        'wetype', 'qq', 'wechat', 'chrome', 'feishu', 'baidunetdisk', 'pwsh', 'rustyfiles', 'chatgpt',
        'claude-desktop', 'workbuddy', 'uu-remote', 'antigravity', 'rustdesk',
    } <= linux_ids
    assert 'Microsoft.PowerToys' not in platform_windows._WINGET_APPS
    powertoys = next(app for app in catalog if app['id'] == 'powertoys')
    for display_name in (
        'PowerToys',
        'Microsoft PowerToys',
        'PowerToys (Preview)',
        'PowerToys (Preview) x64',
        'PowerToys (Preview) ARM64',
        'PowerToys 0.102.3290',
    ):
        assert desktop_apps.matches_app({'DisplayName': display_name}, powertoys)
    assert not desktop_apps.matches_app({'DisplayName': 'EverythingPowerToys'}, powertoys)
    wiztree = next(app for app in catalog if app['id'] == 'wiztree')
    for display_name in ('WizTree', 'WizTree 4.34', 'WizTree v4.34'):
        assert desktop_apps.matches_app({'DisplayName': display_name}, wiztree)


def _write_catalog(ctx: InstallContext, apps: list[dict]) -> None:
    (ctx.dotfiles_dir / 'windows' / 'desktop-apps.json').write_text(
        json.dumps({'schema_version': 1, 'apps': apps}), encoding='utf-8'
    )


def _record_scoop_install(ctx: InstallContext, commands: list[list[str]], argv: list[str]) -> CmdResult:
    commands.append(argv)
    if argv[:3] == ['scoop', 'bucket', 'add']:
        (ctx.home / 'scoop' / 'buckets' / argv[3]).mkdir(parents=True)
    if argv[:2] == ['scoop', 'install']:
        (ctx.home / 'scoop' / 'apps' / argv[2].split('/')[-1] / 'current').mkdir(parents=True)
    return CmdResult(0)


def test_scoop_zero_exit_without_files_is_failure(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed bucket clone must not be cached, and a failed download must not count as installed."""
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda *a: True)
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *a, **k: CmdResult(0))
    buckets: set[str] = set()
    assert not desktop_apps._ensure_scoop_bucket(desktop_context, 'extras', buckets)
    assert not buckets
    assert not desktop_apps._install_via_scoop(desktop_context, {'id': 'example'}, 'main/example', buckets)


def test_prefers_scoop_and_adds_missing_bucket(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prefer Scoop when available, ensuring non-default buckets exist before install."""
    app = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]
    app['package_managers'] = {'scoop': 'extras/example-app', 'winget': 'Example.App'}
    _write_catalog(desktop_context, [app])

    commands: list[list[str]] = []

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        return _record_scoop_install(desktop_context, commands, argv)

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd in {'scoop', 'winget'})
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected direct download'))

    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0
    assert commands == [
        ['winget', 'list', '--source', 'winget', '--accept-source-agreements'],
        ['scoop', 'bucket', 'add', 'extras'],
        ['scoop', 'install', 'extras/example-app'],
    ]


def test_adds_custom_scoop_bucket_url(desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pass custom GitHub bucket URL to ``scoop bucket add`` when configured."""
    app = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]
    app['package_managers'] = {
        'scoop': 'rustyfiles/rustyfiles',
        'scoop_bucket_url': 'https://github.com/gelenmedya/scoop-rustyfiles',
    }
    _write_catalog(desktop_context, [app])

    commands: list[list[str]] = []
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd == 'scoop')
    monkeypatch.setattr(
        desktop_apps, 'run_cmd', lambda argv, *a, **k: _record_scoop_install(desktop_context, commands, argv)
    )
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected direct download'))

    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0
    assert commands == [
        ['scoop', 'bucket', 'add', 'rustyfiles', 'https://github.com/gelenmedya/scoop-rustyfiles'],
        ['scoop', 'install', 'rustyfiles/rustyfiles'],
    ]


def test_falls_back_from_scoop_to_winget(desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fall back to winget when Scoop installation fails."""
    app = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]
    app['package_managers'] = {'scoop': 'extras/example-app', 'winget': 'Example.App'}
    _write_catalog(desktop_context, [app])
    (desktop_context.home / 'scoop' / 'buckets' / 'extras').mkdir(parents=True)

    commands: list[list[str]] = []

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        commands.append(argv)
        if argv[:2] == ['scoop', 'install']:
            return CmdResult(1)
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd in {'scoop', 'winget'})
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected direct download'))

    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0
    assert commands == [
        ['winget', 'list', '--source', 'winget', '--accept-source-agreements'],
        ['scoop', 'install', 'extras/example-app'],
        [
            'winget',
            'install',
            '--id',
            'Example.App',
            '--exact',
            '--source',
            'winget',
            '--silent',
            '--accept-package-agreements',
            '--accept-source-agreements',
        ],
    ]


def test_uu_remote_windows_fallback(desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """WinGet's temporary CDN URL may return 403. Require the official endpoint and a verified payload."""
    catalog = desktop_apps.load_catalog(Path(__file__).resolve().parents[3])
    app = next(entry for entry in catalog if entry['id'] == 'uu-remote')
    release = app['release']
    desktop_apps.validate_release(release)
    for change in ({'url': release['url'].replace('/1?', '/8?')}, {'version': '0'}, {'asset': '../setup.exe'}):
        with pytest.raises(ValueError, match=r'supported vendor download URL|Invalid UU Remote'):
            desktop_apps.validate_release({**release, **change})

    _write_catalog(desktop_context, [app])
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd == 'winget')
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *a, **k: CmdResult(0x80190193))
    monkeypatch.setattr(desktop_apps, '_execute_installer', lambda *a, **k: pytest.fail('Unverified installer'))
    downloads = []

    def download(url: str, dest: Path, **kwargs: object) -> None:
        downloads.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'unexpected new version')

    monkeypatch.setattr(desktop_apps, 'http_download', download)
    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 1
    assert downloads == ['https://api.nrd.nie.163.com/api/v1/release/dl/1?channel=gwqd']


def test_falls_back_from_winget_to_pinned_release(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fall back to the verified GitHub release installer when winget fails."""
    app = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]
    app['package_managers'] = {'winget': 'Example.App'}
    _write_catalog(desktop_context, [app])

    commands: list[list[str]] = []

    def download(url: str, dest: Path, **kwargs: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'installer')

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        commands.append(argv)
        if argv[:2] == ['winget', 'install']:
            return CmdResult(1)
        if argv[:2] != ['winget', 'list']:
            monkeypatch.setattr(desktop_apps, 'installed_apps', lambda: [{'DisplayName': 'Example'}])
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd == 'winget')
    monkeypatch.setattr(desktop_apps, 'http_download', download)
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)

    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0
    assert commands[0][:2] == ['winget', 'list']
    assert commands[1][:2] == ['winget', 'install']
    assert len(commands) == 3


def test_skips_when_already_installed_in_scoop_or_winget(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Detect existing Scoop (current dir only) and winget installs without reinstalling."""
    app = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]
    app['package_managers'] = {'scoop': 'extras/example-app', 'winget': 'Example.App'}
    _write_catalog(desktop_context, [app])

    # A broken Scoop folder without `current/` must not be treated as installed.
    (desktop_context.home / 'scoop' / 'apps' / 'example-app').mkdir(parents=True)
    assert 'example-app' not in desktop_apps.installed_scoop_apps(desktop_context)

    # Once `current/` exists, Scoop detection skips without invoking winget or installers.
    (desktop_context.home / 'scoop' / 'apps' / 'example-app' / 'current').mkdir()
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *a, **k: pytest.fail('Unexpected command'))
    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0

    # Without Scoop install, winget list match skips installation.
    (desktop_context.home / 'scoop' / 'apps' / 'example-app' / 'current').rmdir()
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd == 'winget')

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        assert argv[:2] == ['winget', 'list']
        return CmdResult(0, stdout='Example  Example.App  1.0.0\n')

    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    assert desktop_apps.restore_apps(desktop_context, dry_run=False, download_only=False, app_ids=[]) == 0


def test_dry_run_plans_package_manager_without_mutating(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Preview Scoop/winget install plan without invoking installers or downloads."""
    app = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]
    app['package_managers'] = {'scoop': 'extras/example-app', 'winget': 'Example.App'}
    _write_catalog(desktop_context, [app])

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd in {'scoop', 'winget'})
    monkeypatch.setattr(
        desktop_apps,
        'run_cmd',
        lambda argv, *a, **k: CmdResult(0, stdout='') if argv[:2] == ['winget', 'list'] else pytest.fail('Unexpected'),
    )
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected download'))

    assert desktop_apps.restore_apps(desktop_context, dry_run=True, download_only=False, app_ids=[]) == 0
    out = capsys.readouterr().out
    assert 'PLAN example: scoop install extras/example-app' in out
    assert 'fallback: winget install Example.App' in out


@pytest.mark.parametrize(
    ('bad_pm', 'pattern'),
    [
        ({'choco': 'foo'}, 'Unsupported package manager'),
        ({'scoop': 'extras/bad pkg'}, 'Invalid Scoop package spec'),
        ({'scoop_bucket_url': 'https://github.com/a/b'}, 'bucket-qualified scoop'),
        ({'scoop': 'bare', 'scoop_bucket_url': 'https://github.com/a/b'}, 'bucket-qualified scoop'),
        ({'scoop': 'a/b', 'scoop_bucket_url': 'http://github.com/a/b'}, 'Invalid Scoop bucket URL'),
        ({'winget': 'NoDotHere'}, 'Invalid winget package ID'),
        ({'winget': 'Bad;Injection.Id'}, 'Invalid winget package ID'),
    ],
)
def test_invalid_package_managers_rejected(bad_pm: dict, pattern: str) -> None:
    """Reject unknown package managers or malformed package identifiers."""
    with pytest.raises(ValueError, match=pattern):
        desktop_apps.validate_package_managers(bad_pm)


def _unix_context(tmp_path: Path, os_name: str, arch: str, apps: list[dict]) -> InstallContext:
    (tmp_path / 'common').mkdir(exist_ok=True)
    (tmp_path / 'common' / 'desktop-apps.json').write_text(
        json.dumps({'schema_version': 1, 'apps': apps}), encoding='utf-8'
    )
    return InstallContext(
        dotfiles_dir=tmp_path,
        home=tmp_path,
        platform=PlatformInfo(os_name=os_name, arch=arch),
        env={},
        use_color=False,
    )


@pytest.mark.parametrize(
    ('platform', 'expected'),
    [
        (PlatformInfo('linux', 'x64'), 'apt-get install flameshot'),
        (PlatformInfo('linux', 'x64', is_wsl=True), 'SKIP flameshot'),
        (PlatformInfo('mac', 'x64'), '-macos-intel.dmg'),
        (PlatformInfo('mac', 'arm64'), '-macos-arm64.dmg'),
    ],
)
def test_flameshot_install_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    platform: PlatformInfo,
    expected: str,
) -> None:
    """Use the native package or matching official DMG and skip WSL during bootstrap."""
    catalog = desktop_apps.load_catalog(Path(__file__).resolve().parents[3])
    app = next(app for app in catalog if app['id'] == 'flameshot')
    ctx = InstallContext(dotfiles_dir=tmp_path, home=tmp_path, platform=platform, env={}, use_color=False)
    monkeypatch.setattr(desktop_apps, 'load_catalog', lambda root: [app])
    monkeypatch.setattr(desktop_apps, '_MAC_APPLICATIONS_DIR', tmp_path / 'Applications')
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx: cmd == 'apt-get')
    assert desktop_apps.restore_apps(ctx, dry_run=True, download_only=False, app_ids=[]) == 0
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize('app_id', ['antigravity-tools', 'dbx', 'claude-desktop'])
def test_linux_skips_user_launcher_outside_path(tmp_path: Path, app_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a working executable symlink should suppress installation outside PATH."""
    catalog = desktop_apps.load_catalog(Path(__file__).resolve().parents[3])
    app = next(app for app in catalog if app['id'] == app_id)
    ctx = _unix_context(tmp_path, 'linux', 'x64', [app])
    ctx.env['PATH'] = str(tmp_path / 'empty')
    ctx.local_bin.mkdir(parents=True)
    target = tmp_path / app_id
    launcher = ctx.local_bin / app_id
    launcher.symlink_to(target)
    assert desktop_apps._linux_installed_source(ctx, app['linux'], {}) is None
    target.touch(mode=0o644)
    with monkeypatch.context() as patch:
        if os.name == 'nt':
            # Windows ignores Unix execute bits. Simulate only the denied execute check.
            access = os.access
            patch.setattr(
                os, 'access', lambda path, mode: (path, mode) != (launcher, os.X_OK) and access(path, mode)
            )
        assert desktop_apps._linux_installed_source(ctx, app['linux'], {}) is None
    target.chmod(0o755)
    assert desktop_apps._linux_installed_source(ctx, app['linux'], {}) == 'already installed'


@pytest.mark.parametrize('sudo_present', [False, True])
def test_linux_deb_user_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sudo_present: bool) -> None:
    """Handle missing sudo and denied elevation, including a relocated /opt symlink."""
    ctx = _unix_context(tmp_path, 'linux', 'x64', [])
    spec = {'binary': 'demo'}
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx: cmd == 'apt-get' or (cmd == 'sudo' and sudo_present))
    sudo_calls = []

    def sudo(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        sudo_calls.append(argv)
        return CmdResult(1)

    def extract(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        assert argv[:2] == ['dpkg-deb', '-x']
        root = Path(argv[-1])
        exe = root / 'opt/Demo/demo'
        exe.parent.mkdir(parents=True)
        exe.touch(mode=0o755)
        (root / 'usr/bin').mkdir(parents=True)
        (root / 'usr/bin/demo').symlink_to('/opt/Demo/demo')
        entry = root / 'usr/share/applications/demo.desktop'
        entry.parent.mkdir(parents=True)
        entry.write_text('Exec=/opt/Demo/demo %U\n')
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'run_cmd', sudo)
    monkeypatch.setattr(linux_user_apps, 'run_cmd', extract)
    desktop_apps._install_linux_release_asset(ctx, spec, tmp_path / 'demo.deb', app_id='demo')
    assert len(sudo_calls) == int(sudo_present)
    launcher = ctx.local_bin / 'demo'
    assert launcher.resolve() == tmp_path / '.local/opt/demo/opt/Demo/demo'
    entry = tmp_path / '.local/share/applications/demo.desktop'
    assert entry.read_text() == f'Exec="{launcher}" %U\n'
    assert desktop_apps._linux_installed_source(ctx, spec, {}) == 'already installed'


def test_linux_user_fallback_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep APT failures visible and leave privileged services and existing files alone."""
    ctx = _unix_context(tmp_path, 'linux', 'x64', [])
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda *args: True)
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *args, **kwargs: CmdResult(100))
    with pytest.raises(RuntimeError, match='exit 100'):
        desktop_apps._install_via_apt(ctx, 'redis', 'redis-server', 'redis-server')
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda *args: False)
    with pytest.raises(RuntimeError, match='requires a system installation'):
        desktop_apps._install_via_apt(ctx, 'uu-remote', tmp_path / 'uu.deb')
    ctx.local_bin.mkdir(parents=True)
    (ctx.local_bin / 'dbx').write_text('keep')
    with pytest.raises(RuntimeError, match='Refusing to overwrite'):
        desktop_apps._install_via_apt(ctx, 'dbx', tmp_path / 'dbx.deb', 'dbx')
    assert (ctx.local_bin / 'dbx').read_text() == 'keep'


def test_linux_apt_user_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Download Redis and missing runtime dependencies without installing system packages."""
    ctx = _unix_context(tmp_path, 'linux', 'x64', [])
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx: cmd == 'apt-get')

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        if argv[:2] == ['apt-get', '-s']:
            return CmdResult(0, 'Inst libfoo (1.0)\nInst redis-server (1.0)')
        if argv[:2] == ['apt-get', 'download']:
            assert argv[2:] == ['libfoo', 'redis-server', 'redis-tools']
            (kwargs['cwd'] / 'redis.deb').touch()
        else:
            assert argv[:2] == ['dpkg-deb', '-x']
            folder = Path(argv[-1]) / 'usr/bin'
            folder.mkdir(parents=True)
            for name in ('redis-server', 'redis-cli'):
                (folder / name).touch(mode=0o755)
        return CmdResult(0)

    monkeypatch.setattr(linux_user_apps, 'run_cmd', run)
    assert desktop_apps._install_via_apt(ctx, 'redis', 'redis-server', 'redis-server')
    redis_cli = ctx.home / '.local/opt/redis/usr/bin/redis-cli'
    assert f'exec {shlex.quote(str(redis_cli))} "$@"' in (ctx.local_bin / 'redis-cli').read_text().splitlines()
    assert desktop_apps._linux_installed_source(ctx, {'binary': 'redis-server'}, {}) == 'already installed'


def test_mac_prefers_homebrew_with_custom_tap_and_skips_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MacOS prefers Homebrew cask (tapping custom URL when needed) and skips existing .app bundles."""
    apps_dir = tmp_path / 'Applications'
    apps_dir.mkdir()
    input_methods_dir = tmp_path / 'Input Methods'
    input_methods_dir.mkdir()
    monkeypatch.setattr(desktop_apps, '_MAC_APPLICATIONS_DIR', apps_dir)
    monkeypatch.setattr(desktop_apps, '_MAC_INPUT_METHODS_DIR', input_methods_dir)
    app = {
        'id': 'antigravity-tools',
        'name': 'Antigravity Tools',
        'mac': {
            'app_names': ['Antigravity Tools.app'],
            'brew_tap': 'lbjlaq/antigravity-manager',
            'brew_tap_url': 'https://github.com/lbjlaq/Antigravity-Manager',
            'brew_cask': 'antigravity-tools',
        },
    }
    ctx = _unix_context(tmp_path, 'mac', 'arm64', [app])
    commands: list[list[str]] = []

    def run(argv: list[str], *a: object, **k: object) -> CmdResult:
        commands.append(argv)
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd == 'brew')
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    monkeypatch.setattr(desktop_apps, 'http_download', lambda *a, **k: pytest.fail('Unexpected direct download'))

    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0
    assert ['brew', 'tap', 'lbjlaq/antigravity-manager', 'https://github.com/lbjlaq/Antigravity-Manager'] in commands
    assert ['brew', 'install', '--cask', 'lbjlaq/antigravity-manager/antigravity-tools'] in commands

    # Once .app bundle exists, restore skips without invoking brew.
    (apps_dir / 'Antigravity Tools.app').mkdir()
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *a, **k: pytest.fail('Unexpected command'))
    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0


def test_mac_detects_installed_input_method_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Detect existing macOS Input Method bundles in /Library/Input Methods and ~/Library/Input Methods."""
    apps_dir = tmp_path / 'Applications'
    apps_dir.mkdir()
    input_methods_dir = tmp_path / 'Input Methods'
    input_methods_dir.mkdir()
    monkeypatch.setattr(desktop_apps, '_MAC_APPLICATIONS_DIR', apps_dir)
    monkeypatch.setattr(desktop_apps, '_MAC_INPUT_METHODS_DIR', input_methods_dir)
    app = {'id': 'wetype', 'name': 'WeType', 'mac': {'app_names': ['WeType.app'], 'brew_cask': 'wetype'}}
    ctx = _unix_context(tmp_path, 'mac', 'arm64', [app])
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd == 'brew')

    (input_methods_dir / 'WeType.app').mkdir()
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *a, **k: pytest.fail('Unexpected command'))
    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0

    (input_methods_dir / 'WeType.app').rmdir()
    (ctx.home / 'Library' / 'Input Methods' / 'WeType.app').mkdir(parents=True)
    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0


def test_mac_falls_back_to_verified_dmg_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fall back to verified DMG download + hdiutil/ditto when Homebrew is absent or fails."""
    apps_dir = tmp_path / 'Applications'
    apps_dir.mkdir()
    monkeypatch.setattr(desktop_apps, '_MAC_APPLICATIONS_DIR', apps_dir)
    dmg_bytes = b'fake-dmg-payload'
    app = {
        'id': 'rustyfiles',
        'name': 'rustyfiles',
        'mac': {
            'app_names': ['rustyfiles.app'],
            'releases': {
                'arm64': {
                    'version': '1.2.0',
                    'asset': 'rustyfiles-mac-arm64.dmg',
                    'url': 'https://github.com/gelenmedya/rustyfiles/releases/download/v1.2.0/rustyfiles-mac-arm64.dmg',
                    'sha256': hashlib.sha256(dmg_bytes).hexdigest(),
                }
            },
        },
    }
    ctx = _unix_context(tmp_path, 'mac', 'arm64', [app])
    commands: list[list[str]] = []

    def download(url: str, dest: Path, **kwargs: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(dmg_bytes)

    def run(argv: list[str], *a: object, **k: object) -> CmdResult:
        commands.append(argv)
        if argv[:2] == ['hdiutil', 'attach']:
            mount_dir = Path(argv[argv.index('-mountpoint') + 1])
            (mount_dir / 'rustyfiles.app').mkdir()
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: False)
    monkeypatch.setattr(desktop_apps, 'http_download', download)
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)

    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0
    assert [c[:2] for c in commands] == [['hdiutil', 'attach'], ['ditto', commands[1][1]], ['hdiutil', 'detach']]


def test_linux_apt_deb_binary_tar_and_system_provided(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux handles system_provided, apt, verified .deb, raw binary, tar.gz binary, and unavailable apps."""
    deb_bytes = b'fake-deb'
    bin_bytes = b'#!/bin/sh\necho hi\n'
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode='w:gz') as tf:
        info = tarfile.TarInfo(name='nested/sqlcmd')
        info.size = len(bin_bytes)
        tf.addfile(info, io.BytesIO(bin_bytes))
    tar_bytes = tar_buf.getvalue()

    apps = [
        {'id': 'coreutils', 'linux': {'system_provided': True}},
        {'id': 'redis', 'linux': {'binary': 'redis-server', 'apt': 'redis-server'}},
        {
            'id': 'orca',
            'linux': {
                'deb_packages': ['orca-ide'],
                'releases': {
                    'x64': {
                        'version': '1.4.306',
                        'asset': 'orca-ide_1.4.306_amd64.deb',
                        'url': 'https://github.com/stablyai/orca/releases/download/v1.4.306/orca-ide_1.4.306_amd64.deb',
                        'sha256': hashlib.sha256(deb_bytes).hexdigest(),
                    }
                },
            },
        },
        {
            'id': 'magpie',
            'linux': {
                'binary': 'magpie',
                'releases': {
                    'x64': {
                        'version': '0.1.6280',
                        'asset': 'magpie-linux-amd64',
                        'url': 'https://github.com/yetone/magpie-releases/releases/download/v0.1.6280/magpie-linux-amd64',
                        'sha256': hashlib.sha256(bin_bytes).hexdigest(),
                    }
                },
            },
        },
        {
            'id': 'sqlcmd',
            'linux': {
                'binary': 'sqlcmd',
                'releases': {
                    'x64': {
                        'version': '1.11.0',
                        'asset': 'sqlcmd-linux-amd64.tar.gz',
                        'url': 'https://github.com/microsoft/go-sqlcmd/releases/download/v1.11.0/sqlcmd-linux-amd64.tar.gz',
                        'sha256': hashlib.sha256(tar_bytes).hexdigest(),
                    }
                },
            },
        },
        {'id': 'win-only'},
    ]
    ctx = _unix_context(tmp_path, 'linux', 'x64', apps)
    payloads = {
        'orca-ide_1.4.306_amd64.deb': deb_bytes,
        'magpie-linux-amd64': bin_bytes,
        'sqlcmd-linux-amd64.tar.gz': tar_bytes,
    }
    commands: list[list[str]] = []

    def download(url: str, dest: Path, **kwargs: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        for name, data in payloads.items():
            if url.endswith('/' + name):
                dest.write_bytes(data)
                return
        pytest.fail(f'Unexpected URL: {url}')

    def run(argv: list[str], *a: object, **k: object) -> CmdResult:
        commands.append(argv)
        if argv[0] == 'dpkg-query':
            return CmdResult(1)
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd in {'apt-get', 'dpkg-query', 'sudo'})
    monkeypatch.setattr(desktop_apps, 'http_download', download)
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)

    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0
    assert ['sudo', 'apt-get', 'install', '-y', 'redis-server'] in commands
    assert any(c[:4] == ['sudo', 'apt-get', 'install', '-y'] and c[4].endswith('.deb') for c in commands)
    assert (ctx.local_bin / 'magpie').read_bytes() == bin_bytes
    assert (ctx.local_bin / 'sqlcmd').read_bytes() == bin_bytes
    # Explicit request for a Windows-only app fails cleanly on Linux.
    assert desktop_apps.restore_apps(ctx, dry_run=True, download_only=False, app_ids=['win-only']) == 1


@pytest.mark.parametrize(
    ('validator', 'bad_spec', 'pattern'),
    [
        (desktop_apps.validate_mac_spec, {'brew_cask': 'a', 'brew_formula': 'b'}, 'both brew_cask and brew_formula'),
        (desktop_apps.validate_mac_spec, {'brew_tap_url': 'https://github.com/a/b'}, 'requires brew_tap'),
        (desktop_apps.validate_mac_spec, {'app_names': ['../Evil.app']}, 'Invalid mac app_names'),
        (desktop_apps.validate_linux_spec, {'apt': 'Bad;Pkg'}, 'Invalid apt package'),
        (desktop_apps.validate_mac_spec, {'mas_id': -1}, 'Invalid Mac App Store ID'),
        (desktop_apps.validate_linux_spec, {'flatpak': '--user'}, 'Invalid Flatpak ID'),
        (desktop_apps.validate_linux_spec, {'flatpak': 'com.qq.QQ'}, 'Invalid Flatpak architectures'),
        (desktop_apps.validate_linux_spec, {'unknown': True}, 'Unsupported linux recipe keys'),
    ],
)
def test_invalid_unix_recipes_rejected(validator: object, bad_spec: dict, pattern: str) -> None:
    """Reject malformed macOS and Linux recipe definitions."""
    with pytest.raises(ValueError, match=pattern):
        validator(bad_spec)  # type: ignore[operator]


@pytest.mark.parametrize('arch', ['x64', 'arm64'])
def test_wetype_user_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arch: str) -> None:
    """Invoke the verified AppImage as a user installer, without FUSE or sudo."""
    ctx = _unix_context(tmp_path, 'linux', arch, [])
    image = tmp_path / 'engine.AppImage'
    image.touch()
    commands = []

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        commands.append(argv)
        if argv[0] == 'fcitx5':
            return CmdResult(0, stdout='5.1.10')
        assert kwargs['env'] == {'APPIMAGE_EXTRACT_AND_RUN': '1'}
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps.os, 'geteuid', lambda: 1000, raising=False)
    monkeypatch.setattr(desktop_apps.os, 'confstr', lambda key: 'glibc 2.39', raising=False)
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx: True)
    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    desktop_apps._install_wetype(ctx, image)
    assert commands == [['fcitx5', '--version'], [str(image), 'install', '--user']]


def test_wetype_rejects_modified_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not build an unverified plugin on older distributions."""
    ctx = _unix_context(tmp_path, 'linux', 'x64', [])
    monkeypatch.setattr(desktop_apps, 'http_download', lambda url, dest, **kw: dest.write_bytes(b'bad'))
    with pytest.raises(ValueError, match='source SHA-256 mismatch'):
        desktop_apps._build_wetype_plugin(ctx, tmp_path)


@pytest.mark.parametrize('installed', [True, False])
def test_wetype_starts_in_keyboard_mode_on_install_and_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    """Both a fresh install and a skipped download configure Fcitx 5 exactly once."""
    app = next(app for app in desktop_apps.load_catalog(Path(__file__).resolve().parents[3]) if app['id'] == 'wetype')
    ctx = _unix_context(tmp_path, 'linux', 'x64', [app])
    ctx.env['XDG_CONFIG_HOME'] = str(tmp_path / 'xdg')
    root = tmp_path / 'xdg/fcitx5'
    calls = []
    monkeypatch.setattr(desktop_apps.os, 'geteuid', lambda: 1000, raising=False)
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx: installed)
    monkeypatch.setattr(desktop_apps, '_download_verified', lambda *args: tmp_path / 'engine')
    monkeypatch.setattr(desktop_apps, '_install_wetype', lambda ctx, image: calls.append(image))
    monkeypatch.setattr('scripts.installer.fcitx5.cmd_exists', lambda *args: False)
    for dry, cache in [(True, False), (False, True)]:
        assert desktop_apps.restore_apps(ctx, dry_run=dry, download_only=cache, app_ids=['wetype']) == 0
        assert not root.exists()
        assert not (ctx.xdg_config_home / 'autostart').exists()
    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=['wetype']) == 0
    assert len(calls) == int(not installed)
    assert (ctx.xdg_config_home / 'autostart/org.fcitx.Fcitx5.desktop').is_file()
    profile = (root / 'profile').read_text()
    assert 'DefaultIM=wetype-im' in profile
    assert 'Name=keyboard-us' in profile
    assert 'Name=wetype-im' in profile
    assert '[Behavior]\nActiveByDefault=False' in (root / 'config').read_text()


def test_wetype_preserves_groups_layout_and_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Honor GroupOrder, preserving the other group, keyboard, hotkeys and comments."""
    ctx = _unix_context(tmp_path, 'linux', 'arm64', [])
    monkeypatch.setattr('scripts.installer.fcitx5.cmd_exists', lambda *args: False)
    root = ctx.xdg_config_home / 'fcitx5'
    root.mkdir(parents=True)
    profile, config = root / 'profile', root / 'config'
    other = '[Groups/0]\nName=Other\nDefaultIM=rime\n'
    profile.write_text(
        other + '[Groups/1]\nName=Work\nDefault Layout=de\nDefaultIM=pinyin\n'
        '[Groups/1/Items/0]\nName=keyboard-de\n[Groups/1/Items/1]\nName=pinyin\n'
        '[GroupOrder]\n0=Work\n1=Other\n'
    )
    original = '# custom\n[Hotkey/TriggerKeys]\n0=Control+space\n[Behavior]\nActiveByDefault=True\nShareInputState=All\n'
    config.write_text(original)
    desktop_apps.configure_wetype(ctx)
    updated = profile.read_text()
    assert updated.startswith(other)
    assert 'Default Layout=de\nDefaultIM=wetype-im' in updated
    assert 'Name=keyboard-de' in updated
    assert 'Name=pinyin' in updated
    assert '[Groups/1/Items/2]\nName=wetype-im' in updated
    assert config.read_text() == original.replace('True', 'False')
    desktop_apps.configure_wetype(ctx)
    assert profile.read_text() == updated
    assert config.read_text() == original.replace('True', 'False')


def test_linux_flatpak_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preview without installing, install once, then skip an existing Flatpak."""
    spec = {'flatpak': 'com.baidu.NetDisk', 'flatpak_arches': ['x64']}
    ctx = _unix_context(tmp_path, 'linux', 'x64', [{'id': 'baidunetdisk', 'linux': spec}])
    calls = []
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda name, ctx: name == 'flatpak')

    def run(argv, *args, **kwargs):
        if argv[1] == 'info':
            return CmdResult(0 if calls else 1)
        calls.append(argv)
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    assert desktop_apps.restore_apps(ctx, dry_run=True, download_only=False, app_ids=[]) == 0
    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=True, app_ids=[]) == 0
    assert not calls
    for _ in range(2):
        assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0
    assert calls[0][:4] == ['flatpak', '--user', 'remote-add', '--if-not-exists']
    assert calls[1:] == [['flatpak', '--user', 'install', '-y', '--noninteractive', 'flathub', 'com.baidu.NetDisk']]
    ctx.platform = PlatformInfo('linux', 'arm64')
    assert not desktop_apps._has_linux_target(ctx, spec)


def test_mac_store_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use mas only during an actual restore and respect the App Store inventory."""
    ctx = _unix_context(tmp_path, 'mac', 'arm64', [{'id': 'dida', 'mac': {'mas_id': 966085870}}])
    calls = []
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda name, ctx: name == 'mas')

    def run(argv, *args, **kwargs):
        if argv == ['mas', 'list']:
            return CmdResult(0, stdout='966085870 Dida' if calls else '')
        calls.append(argv)
        return CmdResult(0)

    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    assert desktop_apps.restore_apps(ctx, dry_run=True, download_only=False, app_ids=[]) == 0
    assert not calls
    for _ in range(2):
        assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0
    assert calls == [['mas', 'install', '966085870']]


def test_mac_store_falls_back_to_mas_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fall back from mas install to mas get for unacquired free App Store apps."""
    ctx = _unix_context(tmp_path, 'mac', 'arm64', [{'id': 'dida', 'mac': {'mas_id': 966085870}}])
    calls: list[list[str]] = []
    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda name, ctx: name == 'mas')

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        if argv == ['mas', 'list']:
            return CmdResult(0, stdout='')
        calls.append(argv)
        return CmdResult(1 if argv[:2] == ['mas', 'install'] else 0)

    monkeypatch.setattr(desktop_apps, 'run_cmd', run)
    assert desktop_apps.restore_apps(ctx, dry_run=False, download_only=False, app_ids=[]) == 0
    assert calls == [['mas', 'install', '966085870'], ['mas', 'get', '966085870']]
    assert 'RESTORE dida: mas install 966085870' in capsys.readouterr().out


def test_linux_google_archive(tmp_path: Path) -> None:
    """Keep all Electron runtime files next to the executable and add a menu entry."""
    binary = 'antigravity'
    ctx = _unix_context(tmp_path, 'linux', 'x64', [])
    archive = tmp_path / 'bundle.tar.gz'
    with tarfile.open(archive, 'w:gz') as bundle:
        for name in (binary, 'resources/app.asar'):
            info = tarfile.TarInfo('App Folder/' + name)
            info.mode = 0o755
            bundle.addfile(info)
    desktop_apps._install_linux_release_asset(ctx, {'binary': binary}, archive)
    assert (ctx.local_bin / binary).is_file()
    assert (ctx.local_bin / binary).resolve().with_name('resources').joinpath('app.asar').is_file()
    assert (ctx.xdg_data_home / 'applications' / f'{binary}.desktop').is_file()
