"""Regression tests for desktop inventory and safe, repeatable restoration."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.installer import desktop_apps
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
    """Ensure all recorded applications have valid pinned assets, including both MSI recipes."""
    catalog = desktop_apps.load_catalog(Path(__file__).resolve().parents[3])
    assert len({app['id'] for app in catalog}) == len(catalog)
    for app in catalog:
        desktop_apps.validate_release(app['release'])
        assert isinstance(app['installer_args'], list)
    assert {app['id'] for app in catalog if app['release']['asset'].endswith('.msi')} == {'redis', 'sqlcmd'}
