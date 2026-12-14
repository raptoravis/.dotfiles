"""Regression tests for desktop inventory and safe, repeatable restoration."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from scripts.installer import desktop_apps, platform_windows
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
    assert {'orca', 'multica', 'tailremote'} <= catalog_ids
    assert {'t3code', 'ds-bot', 'lobehub', 'octop', 'ollama', 'girru', 'openmausbot', 'terax'}.isdisjoint(catalog_ids)
    for app in catalog:
        assert app.get('release') or app.get('package_managers')
        if 'release' in app:
            desktop_apps.validate_release(app['release'])
        if 'package_managers' in app:
            desktop_apps.validate_package_managers(app['package_managers'])
        if 'mac' in app:
            desktop_apps.validate_mac_spec(app['mac'])
        if 'linux' in app:
            desktop_apps.validate_linux_spec(app['linux'])
        assert isinstance(app['installer_args'], list)
    assert {
        app['id'] for app in catalog if app.get('release') and app['release']['asset'].endswith('.msi')
    } == {'redis', 'sqlcmd'}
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
        'antigravity-ide',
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
        'antigravity-ide',
        'grok-bot',
        'workbuddy',
        'tailremote',
        'multica',
        'wiztree',
    } <= mac_ids
    assert {'orca', 'multica', 'winc', 'clash-verge', 'magpie', 'redis', 'coreutils', 'sqlcmd', '7zip'} <= linux_ids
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


def test_prefers_scoop_and_adds_missing_bucket(
    desktop_context: InstallContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prefer Scoop when available, ensuring non-default buckets exist before install."""
    app = desktop_apps.load_catalog(desktop_context.dotfiles_dir)[0]
    app['package_managers'] = {'scoop': 'extras/example-app', 'winget': 'Example.App'}
    _write_catalog(desktop_context, [app])

    commands: list[list[str]] = []

    def run(argv: list[str], *args: object, **kwargs: object) -> CmdResult:
        commands.append(argv)
        return CmdResult(0)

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
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda argv, *a, **k: (commands.append(argv), CmdResult(0))[1])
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


def test_mac_prefers_homebrew_with_custom_tap_and_skips_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MacOS prefers Homebrew cask (tapping custom URL when needed) and skips existing .app bundles."""
    apps_dir = tmp_path / 'Applications'
    apps_dir.mkdir()
    monkeypatch.setattr(desktop_apps, '_MAC_APPLICATIONS_DIR', apps_dir)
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
    assert ['brew', 'install', '--cask', '--no-quarantine', 'antigravity-tools'] in commands

    # Once .app bundle exists, restore skips without invoking brew.
    (apps_dir / 'Antigravity Tools.app').mkdir()
    monkeypatch.setattr(desktop_apps, 'run_cmd', lambda *a, **k: pytest.fail('Unexpected command'))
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

    monkeypatch.setattr(desktop_apps, 'cmd_exists', lambda cmd, ctx=None: cmd in {'apt-get', 'dpkg-query'})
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
        (desktop_apps.validate_linux_spec, {'unknown': True}, 'Unsupported linux recipe keys'),
    ],
)
def test_invalid_unix_recipes_rejected(validator: object, bad_spec: dict, pattern: str) -> None:
    """Reject malformed macOS and Linux recipe definitions."""
    with pytest.raises(ValueError, match=pattern):
        validator(bad_spec)  # type: ignore[operator]
