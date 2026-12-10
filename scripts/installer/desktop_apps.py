"""Inventory and restore explicitly catalogued Windows desktop applications."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
from datetime import UTC, datetime
from pathlib import Path

from .context import InstallContext
from .shell import http_download, preferred_powershell, run_cmd, sha256_file


UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'


def installed_apps() -> list[dict[str, str]]:
    """Read both registry views without invoking installers or Win32_Product."""
    import winreg

    records = {}
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                root = winreg.OpenKey(hive, UNINSTALL_KEY, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                            values = {}
                            for field in (
                                'DisplayName',
                                'DisplayVersion',
                                'Publisher',
                                'InstallLocation',
                                'URLInfoAbout',
                            ):
                                try:
                                    values[field] = str(winreg.QueryValueEx(key, field)[0])
                                except OSError:
                                    values[field] = ''
                            if values['DisplayName']:
                                records[(values['DisplayName'], values['DisplayVersion'])] = values
                    except OSError:
                        continue
    return sorted(records.values(), key=lambda item: item['DisplayName'].casefold())


def load_catalog(repo_root: Path) -> list[dict]:
    """Read the portable, reviewed restore catalogue."""
    path = repo_root / 'windows' / 'desktop-apps.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    if data['schema_version'] != 1:
        raise ValueError('Unsupported desktop application catalogue version')
    return data['apps']


def matches_app(record: dict, app: dict) -> bool:
    """Match a catalogue name while allowing a version suffix in DisplayName."""
    return bool(re.fullmatch(app['display_name_pattern'], record['DisplayName'], re.IGNORECASE))


def github_repo(url: str) -> str:
    """Extract a GitHub owner/repository pair from a project homepage."""
    match = re.match(r'https://github\.com/([\w.-]+/[\w.-]+)(?:/|$)', url, re.IGNORECASE)
    return match[1].removesuffix('.git') if match else ''


def updater_sources(programs: Path) -> list[dict[str, str]]:
    """Inspect only conventional Electron updater metadata, without reading user data."""
    sources = []
    for path in sorted(programs.glob('*/resources/app-update.yml')):
        content = path.read_text(encoding='utf-8-sig', errors='replace')
        fields = dict(re.findall(r'^(owner|repo|provider):\s*[\'"]?([^\s\'"#]+)', content, re.MULTILINE))
        if fields.get('provider') == 'github' and fields.get('owner') and fields.get('repo'):
            sources.append({'directory': path.parents[1].name, 'repository': f'{fields["owner"]}/{fields["repo"]}'})
    return sources


def scan_apps(ctx: InstallContext) -> int:
    """Write a focused inventory, keeping unknown sources separate from install recipes."""
    records = installed_apps()
    catalog = load_catalog(ctx.dotfiles_dir)
    found = []
    for record in records:
        recipe = next((app for app in catalog if matches_app(record, app)), None)
        repo = github_repo(record['URLInfoAbout'])
        if recipe or repo:
            found.append(
                {
                    'name': record['DisplayName'],
                    'version': record['DisplayVersion'],
                    'publisher': record['Publisher'],
                    'homepage': record['URLInfoAbout'],
                    'repository': recipe.get('repository', repo) if recipe else repo,
                    'catalog_id': recipe['id'] if recipe else None,
                    'restore_status': 'ready' if recipe and recipe.get('release') else 'needs-recipe',
                }
            )
    report = {
        'schema_version': 1,
        'scanned_at': datetime.now(UTC).isoformat(),
        'platform': 'windows',
        'registry_entries_scanned': len(records),
        'scope': 'Registry GitHub URLs, catalogued candidates, and conventional Electron updater metadata; '
        'portable apps and applications without source metadata may be missed.',
        'apps': found,
        'github_updaters': updater_sources(Path(os.environ['LOCALAPPDATA']) / 'Programs'),
    }
    target = ctx.dotfiles_dir / 'windows' / 'desktop-apps.inventory.json'
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    ctx.log(f'Scanned {len(records)} registry entries; recorded {len(found)} candidates: {target}')
    return 0


def validate_release(release: dict) -> None:
    """Require a pinned GitHub installer asset with a SHA-256 digest."""
    if not re.fullmatch(r'[0-9a-f]{64}', release['sha256']):
        raise ValueError('Missing or invalid SHA-256')
    if not re.fullmatch(r'https://github\.com/[\w.-]+/[\w.-]+/releases/download/[^\s?#]+', release['url']):
        raise ValueError('Expected a pinned GitHub release download URL')
    if not re.fullmatch(r'[\w.+-]+\.(?:exe|msi)', release['asset']):
        raise ValueError('Expected an EXE or MSI installer basename')
    if not release['url'].endswith('/' + release['asset']):
        raise ValueError('Installer name does not match download URL')


def _execute_installer(
    ctx: InstallContext, installer: Path, installer_args: list[str], *, wait_for_exit: bool = True
) -> None:
    """Use Windows ShellExecute so installer manifests can request UAC elevation."""
    is_msi = installer.suffix.lower() == '.msi'
    executable = Path(ctx.env.get('SystemRoot', r'C:\Windows')) / 'System32' / 'msiexec.exe' if is_msi else installer
    argv = ['/i', str(installer), *installer_args] if is_msi else installer_args
    quoted_path = "'" + str(executable).replace("'", "''") + "'"
    # Start-Process joins array arguments, so supply one Windows-quoted command line.
    quoted_args = "'" + subprocess.list2cmdline(argv).replace("'", "''") + "'"
    arguments = f' -ArgumentList {quoted_args}' if argv else ''
    elevation = ' -Verb RunAs' if is_msi else ''
    wait = ' -Wait' if wait_for_exit else ''
    exit_command = 'exit $process.ExitCode' if wait_for_exit else 'exit 0'
    script = (
        "$ErrorActionPreference = 'Stop'; "
        f'$process = Start-Process -FilePath {quoted_path}{arguments}{elevation}{wait} -PassThru; '
        f'{exit_command}'
    )
    result = run_cmd([preferred_powershell(ctx), '-NoProfile', '-Command', script], ctx, capture=False)
    if result.returncode not in (0, 3010):
        raise RuntimeError(f'Installer returned {result.returncode}')


def _confirm_registration(app: dict, *, timeout: int = 0) -> None:
    """Wait for a self-installing GUI to register without waiting for the app to close."""
    deadline = time.monotonic() + timeout
    while not any(matches_app(record, app) for record in installed_apps()):
        if time.monotonic() >= deadline:
            raise RuntimeError('Installer finished or timed out but application was not registered')
        time.sleep(1)


def _restore_one(ctx: InstallContext, app: dict, cache: Path, *, dry_run: bool, download_only: bool) -> None:
    """Validate, cache, and optionally execute one pinned installer."""
    release = app['release']
    validate_release(release)
    ctx.log(f'{"PLAN" if dry_run else "RESTORE"} {app["id"]} {release["version"]}: {release["url"]}')
    if dry_run:
        return
    installer = cache / app['id'] / release['version'] / release['asset']
    if not installer.is_file() or sha256_file(installer).lower() != release['sha256']:
        partial = installer.with_name(installer.name + '.partial')
        http_download(release['url'], partial, env=ctx.env)
        if sha256_file(partial).lower() != release['sha256']:
            partial.unlink(missing_ok=True)
            raise ValueError('Installer SHA-256 mismatch')
        partial.replace(installer)
    if download_only:
        return
    wait_for_exit = app.get('wait_for_exit', True)
    if not wait_for_exit:
        ctx.log(f'{app["id"]}: complete the installation dialog; waiting up to 300 seconds for registration')
    _execute_installer(ctx, installer, app['installer_args'], wait_for_exit=wait_for_exit)
    _confirm_registration(app, timeout=0 if wait_for_exit else 300)


def restore_apps(ctx: InstallContext, *, dry_run: bool, download_only: bool, app_ids: list[str]) -> int:
    """Download verified installers and restore missing apps, leaving installed versions alone."""
    catalog = load_catalog(ctx.dotfiles_dir)
    unknown = set(app_ids) - {app['id'] for app in catalog}
    if unknown:
        ctx.warn(f'Unknown app IDs: {", ".join(sorted(unknown))}')
        return 1
    records = installed_apps()
    failures = 0
    cache = Path(os.environ['LOCALAPPDATA']) / 'dotfiles' / 'desktop-app-installers'
    for app in catalog:
        if app_ids and app['id'] not in app_ids:
            continue
        release = app.get('release')
        if not release:
            ctx.log(f'PENDING {app["id"]}: {app["notes"]}')
            if app_ids:
                failures += 1
            continue
        if ctx.platform.arch not in app['architectures']:
            ctx.warn(f'Unsupported architecture for {app["id"]}: {ctx.platform.arch}')
            failures += 1
            continue
        if not download_only and any(matches_app(record, app) for record in records):
            ctx.log(f'SKIP {app["id"]}: already installed')
            continue
        try:
            _restore_one(ctx, app, cache, dry_run=dry_run, download_only=download_only)
        except (OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
            ctx.warn(f'{app["id"]}: {exc}')
            failures += 1
    return 1 if failures else 0
