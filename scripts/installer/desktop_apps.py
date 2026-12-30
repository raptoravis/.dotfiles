"""Inventory and restore explicitly catalogued desktop applications across Windows, macOS, and Linux."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

from .context import InstallContext
from .fcitx5 import configure_fcitx_login, configure_wetype
from .linux_user_apps import install_user_deb
from .rustdesk import disable_udp
from .shell import apt_get_command, cmd_exists, http_download, preferred_powershell, run_cmd, sha256_file


UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'
_MAC_APPLICATIONS_DIR = Path('/Applications')
_MAC_INPUT_METHODS_DIR = Path('/Library/Input Methods')

_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_GITHUB_RELEASE_URL_RE = re.compile(r'^https://github\.com/[\w.-]+/[\w.-]+/releases/download/[^\s?#]+$')
_GITHUB_REPO_URL_RE = re.compile(r'^https://github\.com/[\w.-]+/[\w.-]+(?:\.git)?$')
_SCOOP_SPEC_RE = re.compile(r'^(?:[A-Za-z0-9_-]+/)?[A-Za-z0-9._-]+$')
_WINGET_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._+-]*\.[A-Za-z0-9._+-]+$')
_BREW_TOKEN_RE = re.compile(r'^(?:[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/)?[A-Za-z0-9@._+-]+$')
_BREW_TAP_RE = re.compile(r'^[A-Za-z0-9_-]+/[A-Za-z0-9_-]+$')
_PKG_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9.+_-]*$')
_BINARY_NAME_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_MAC_APP_NAME_RE = re.compile(r'^[^/\\]+\.app$')
_ASSET_PATTERNS: dict[str, re.Pattern[str]] = {
    'windows': re.compile(r'^[\w.+-]+\.(?:exe|msi)$'),
    'mac': re.compile(r'^[\w.+-]+\.(?:dmg|zip|tar\.bz2|tar\.gz)$'),
    'linux': re.compile(r'^[\w.+-]+$'),
}
_UU_WINDOWS_DOWNLOAD = 'https://api.nrd.nie.163.com/api/v1/release/dl/1?channel=gwqd'
_UU_LINUX_DOWNLOAD = 'https://api.nrd.nie.163.com/api/v1/release/dl/8?channel=gwqd'
_VENDOR_ASSETS = {
    'mac': re.compile(
        r'https://(?:ima-app\.image\.myqcloud\.com/app/ima\.copilot_universal_[\d._]+\.dmg'
        r'|cdn\.dida365\.cn/download/mac/didalist_[\d._]+\.dmg)'
    ),
    'linux': re.compile(
        r'https://(?:download\.codebuddy\.cn/workbuddy/saas/linux-(?:x64|arm64)-deb/WorkBuddy-linux-[\w.-]+\.deb'
        r'|storage\.googleapis\.com/antigravity-public/antigravity-hub/[\d.-]+/linux-(?:x64|arm)/Antigravity\.tar\.gz'
        r'|persistent\.oaistatic\.com/codex-app-prod/linux/deb/pool/main/c/chatgpt/chatgpt_[\d.]+_(?:amd64|arm64)\.deb'
        r'|downloads\.claude\.ai/claude-desktop/apt/stable/pool/main/c/claude-desktop/claude-desktop_[\d.]+_(?:amd64|arm64)\.deb)'
    ),
}
_FLATPAK_ID_RE = re.compile(r'[A-Za-z][\w-]*(?:\.[A-Za-z][\w-]*){2,}')
_VALID_ARCHES = frozenset({'x64', 'arm64'})
# 0 = OK, 3010 = reboot required, 0x8A15002B / 0x8A150061 = already installed / no applicable update
_WINGET_OK_CODES = frozenset({0, 3010, -1978335189, 2316632107, -1978335135, 2316632161})


# ---------------------------------------------------------------------------
# Catalogue loading, Windows registry inventory & validation
# ---------------------------------------------------------------------------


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


def catalog_path(repo_root: Path) -> Path:
    """Return the cross-platform catalogue path, falling back to the legacy Windows path."""
    shared = repo_root / 'common' / 'desktop-apps.json'
    if shared.is_file():
        return shared
    return repo_root / 'windows' / 'desktop-apps.json'


def load_catalog(repo_root: Path) -> list[dict]:
    """Read the portable, reviewed restore catalogue."""
    data = json.loads(catalog_path(repo_root).read_text(encoding='utf-8'))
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
    """Write a focused Windows inventory, keeping unknown sources separate from install recipes."""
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
                    'restore_status': (
                        'ready' if recipe and (recipe.get('release') or recipe.get('package_managers')) else 'needs-recipe'
                    ),
                }
            )
    report = {
        'schema_version': 1,
        'scanned_at': datetime.now(timezone.utc).isoformat(),  # noqa: UP017 - Python 3.10 on Linux Mint 21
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


def validate_platform_release(release: dict, os_name: str = 'windows') -> None:
    """Require a pinned release asset with a SHA-256 digest for ``os_name``."""
    if not _SHA256_RE.fullmatch(release['sha256']):
        raise ValueError('Missing or invalid SHA-256')
    if os_name == 'windows' and release['url'] == _UU_WINDOWS_DOWNLOAD:
        match = re.fullmatch(r'UURemote_Setup_(\d+(?:\.\d+){3})_\d+_gwqd\.exe', release['asset'])
        if not match or match[1] != release['version']:
            raise ValueError('Invalid UU Remote Windows installer name or version')
        return
    if os_name == 'linux' and release['url'] == _UU_LINUX_DOWNLOAD:
        if not re.fullmatch(r'nrd-uuyc_[\d.-]+_amd64\.deb', release['asset']):
            raise ValueError('Invalid UU Remote installer name')
        return
    vendor = _VENDOR_ASSETS.get(os_name)
    if not _GITHUB_RELEASE_URL_RE.fullmatch(release['url']) and not (vendor and vendor.fullmatch(release['url'])):
        raise ValueError('Expected a pinned GitHub release or supported vendor download URL')
    pattern = _ASSET_PATTERNS.get(os_name)
    if pattern is None or not pattern.fullmatch(release['asset']):
        raise ValueError(f'Unexpected {os_name} installer asset name: {release["asset"]!r}')
    if not release['url'].endswith('/' + release['asset'].replace(' ', '%20')):
        raise ValueError('Installer name does not match download URL')


def validate_release(release: dict) -> None:
    """Require a pinned Windows installer asset (EXE/MSI) with a SHA-256 digest."""
    validate_platform_release(release, 'windows')


def validate_package_managers(package_managers: dict) -> None:
    """Validate optional Windows Scoop and winget package identifiers for an application recipe."""
    if not isinstance(package_managers, dict):
        raise TypeError('package_managers must be an object')
    unknown = set(package_managers) - {'scoop', 'scoop_bucket_url', 'winget'}
    if unknown:
        raise ValueError(f'Unsupported package manager keys: {", ".join(sorted(unknown))}')
    scoop_spec = package_managers.get('scoop')
    if scoop_spec is not None and (not isinstance(scoop_spec, str) or not _SCOOP_SPEC_RE.fullmatch(scoop_spec)):
        raise ValueError(f'Invalid Scoop package spec: {scoop_spec!r}')
    bucket_url = package_managers.get('scoop_bucket_url')
    if bucket_url is not None:
        if not scoop_spec or '/' not in scoop_spec:
            raise ValueError('scoop_bucket_url requires a bucket-qualified scoop package spec')
        if not isinstance(bucket_url, str) or not _GITHUB_REPO_URL_RE.fullmatch(bucket_url):
            raise ValueError(f'Invalid Scoop bucket URL: {bucket_url!r}')
    winget_id = package_managers.get('winget')
    if winget_id is not None and (not isinstance(winget_id, str) or not _WINGET_ID_RE.fullmatch(winget_id)):
        raise ValueError(f'Invalid winget package ID: {winget_id!r}')


def _validate_releases_map(releases: object, os_name: str) -> None:
    if not isinstance(releases, dict) or not releases:
        raise TypeError(f'{os_name} releases must be a non-empty arch mapping')
    unknown = set(releases) - _VALID_ARCHES
    if unknown:
        raise ValueError(f'Unsupported {os_name} architectures: {", ".join(sorted(unknown))}')
    for rel in releases.values():
        validate_platform_release(rel, os_name)


def validate_mac_spec(spec: dict) -> None:
    """Validate a macOS installation recipe."""
    if not isinstance(spec, dict):
        raise TypeError('mac recipe must be an object')
    allowed = {
        'architectures', 'mas_id', 'app_names', 'binary', 'brew_cask', 'brew_formula', 'brew_tap', 'brew_tap_url',
        'releases',
    }
    unknown = set(spec) - allowed
    if unknown:
        raise ValueError(f'Unsupported mac recipe keys: {", ".join(sorted(unknown))}')
    if spec.get('brew_cask') and spec.get('brew_formula'):
        raise ValueError('mac recipe cannot set both brew_cask and brew_formula')
    for key in ('brew_cask', 'brew_formula'):
        val = spec.get(key)
        if val is not None and (not isinstance(val, str) or not _BREW_TOKEN_RE.fullmatch(val)):
            raise ValueError(f'Invalid {key}: {val!r}')
    tap = spec.get('brew_tap')
    if tap is not None and (not isinstance(tap, str) or not _BREW_TAP_RE.fullmatch(tap)):
        raise ValueError(f'Invalid brew_tap: {tap!r}')
    tap_url = spec.get('brew_tap_url')
    if tap_url is not None:
        if not tap:
            raise ValueError('brew_tap_url requires brew_tap')
        if not isinstance(tap_url, str) or not _GITHUB_REPO_URL_RE.fullmatch(tap_url):
            raise ValueError(f'Invalid brew_tap_url: {tap_url!r}')
    _validate_mac_targets(spec)


def _validate_mac_targets(spec: dict) -> None:
    if 'mas_id' in spec and (type(spec['mas_id']) is not int or spec['mas_id'] <= 0):
        raise ValueError('Invalid Mac App Store ID')
    arches = spec.get('architectures')
    if arches is not None and (not isinstance(arches, list) or not arches or not set(arches) <= _VALID_ARCHES):
        raise ValueError('Invalid macOS architectures')
    app_names = spec.get('app_names')
    if app_names is not None and (
        not isinstance(app_names, list)
        or not all(isinstance(n, str) and _MAC_APP_NAME_RE.fullmatch(n) for n in app_names)
    ):
        raise ValueError(f'Invalid mac app_names: {app_names!r}')
    binary = spec.get('binary')
    if binary is not None and (not isinstance(binary, str) or not _BINARY_NAME_RE.fullmatch(binary)):
        raise ValueError(f'Invalid mac binary name: {binary!r}')
    if 'releases' in spec:
        _validate_releases_map(spec['releases'], 'mac')


def _validate_flatpak(spec: dict) -> None:
    if 'flatpak' in spec or 'flatpak_arches' in spec:
        arches = spec.get('flatpak_arches')
        if not _FLATPAK_ID_RE.fullmatch(spec.get('flatpak', '')):
            raise ValueError('Invalid Flatpak ID')
        if not isinstance(arches, list) or not arches or not set(arches) <= _VALID_ARCHES:
            raise ValueError('Invalid Flatpak architectures')


def validate_linux_spec(spec: dict) -> None:
    """Validate a Linux installation recipe."""
    if not isinstance(spec, dict):
        raise TypeError('linux recipe must be an object')
    allowed = {
        'flatpak', 'flatpak_arches', 'binary', 'deb_packages', 'apt', 'brew_formula', 'system_provided', 'releases',
    }
    unknown = set(spec) - allowed
    if unknown:
        raise ValueError(f'Unsupported linux recipe keys: {", ".join(sorted(unknown))}')
    _validate_flatpak(spec)
    apt_pkg = spec.get('apt')
    if apt_pkg is not None and (not isinstance(apt_pkg, str) or not _PKG_NAME_RE.fullmatch(apt_pkg)):
        raise ValueError(f'Invalid apt package name: {apt_pkg!r}')
    deb_pkgs = spec.get('deb_packages')
    if deb_pkgs is not None and (
        not isinstance(deb_pkgs, list)
        or not all(isinstance(p, str) and _PKG_NAME_RE.fullmatch(p) for p in deb_pkgs)
    ):
        raise ValueError(f'Invalid deb_packages: {deb_pkgs!r}')
    formula = spec.get('brew_formula')
    if formula is not None and (not isinstance(formula, str) or not _BREW_TOKEN_RE.fullmatch(formula)):
        raise ValueError(f'Invalid linux brew_formula: {formula!r}')
    binary = spec.get('binary')
    if binary is not None and (not isinstance(binary, str) or not _BINARY_NAME_RE.fullmatch(binary)):
        raise ValueError(f'Invalid linux binary name: {binary!r}')
    if 'releases' in spec:
        _validate_releases_map(spec['releases'], 'linux')


# ---------------------------------------------------------------------------
# Shared download & cache helpers
# ---------------------------------------------------------------------------


def _cache_root(ctx: InstallContext) -> Path:
    if ctx.platform.is_windows:
        base = Path(ctx.env.get('LOCALAPPDATA') or os.environ['LOCALAPPDATA'])
        return base / 'dotfiles' / 'desktop-app-installers'
    if ctx.platform.is_mac:
        return ctx.home / 'Library' / 'Caches' / 'dotfiles' / 'desktop-app-installers'
    xdg_cache = Path(ctx.env['XDG_CACHE_HOME']) if ctx.env.get('XDG_CACHE_HOME') else ctx.home / '.cache'
    return xdg_cache / 'dotfiles' / 'desktop-app-installers'


def _vendored_installer(ctx: InstallContext, app_id: str, release: dict) -> Path | None:
    """Return the repo-bundled installer ``common/vendor/<app_id>/<asset>`` when its SHA-256 matches the pin.

    Bundled installers break the bootstrap loop for apps (e.g. Clash Verge) that are needed to reach the
    network which a normal download would require.
    """
    bundled = ctx.dotfiles_dir / 'common' / 'vendor' / app_id / release['asset']
    if bundled.is_file() and sha256_file(bundled).lower() == release['sha256']:
        return bundled
    return None


def _download_verified(ctx: InstallContext, app_id: str, release: dict, cache: Path) -> Path:
    """Resolve a pinned release asset (repo-bundled first, else download into ``cache``) and verify its SHA-256."""
    bundled = _vendored_installer(ctx, app_id, release)
    if bundled is not None:
        ctx.log(f'VENDORED {app_id} {release["version"]}: {bundled}')
        return bundled
    installer = cache / app_id / release['version'] / release['asset']
    if not installer.is_file() or sha256_file(installer).lower() != release['sha256']:
        partial = installer.with_name(installer.name + '.partial')
        http_download(release['url'], partial, env=ctx.env)
        if sha256_file(partial).lower() != release['sha256']:
            partial.unlink(missing_ok=True)
            raise ValueError('Installer SHA-256 mismatch')
        partial.replace(installer)
    return installer


def _extract_tar_binary(archive: Path, binary_name: str, target_dir: Path) -> Path:
    """Safely extract one named binary from a tar archive into ``target_dir``."""
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / binary_name
    with tarfile.open(archive, mode='r:*') as tf:
        for member in tf.getmembers():
            if member.isfile() and Path(member.name).name == binary_name:
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, dest.open('wb') as out:
                    shutil.copyfileobj(src, out)
                dest.chmod(0o755)
                return dest
    raise RuntimeError(f'Binary {binary_name!r} not found inside {archive.name}')


# ---------------------------------------------------------------------------
# Windows: Scoop, winget & pinned EXE/MSI restoration
# ---------------------------------------------------------------------------


def _scoop_bucket_and_name(spec: str) -> tuple[str, str]:
    """Split a Scoop package spec such as ``extras/orca-ide`` into ``(bucket, name)``."""
    if '/' in spec:
        bucket, name = spec.split('/', 1)
        return bucket, name
    return '', spec


def installed_scoop_apps(ctx: InstallContext) -> set[str]:
    """Return lowercase names of successfully installed Scoop packages."""
    roots = [Path(ctx.env['SCOOP']) if ctx.env.get('SCOOP') else ctx.home / 'scoop']
    if ctx.env.get('SCOOP_GLOBAL'):
        roots.append(Path(ctx.env['SCOOP_GLOBAL']))
    elif ctx.env.get('ProgramData'):
        roots.append(Path(ctx.env['ProgramData']) / 'scoop')
    names: set[str] = set()
    for root in roots:
        apps_dir = root / 'apps'
        if not apps_dir.is_dir():
            continue
        for entry in apps_dir.iterdir():
            if entry.is_dir() and (entry / 'current').is_dir():
                names.add(entry.name.lower())
    return names


def _installed_winget_ids(ctx: InstallContext) -> set[str]:
    """Return lowercased package IDs reported by ``winget list --source winget``."""
    if not cmd_exists('winget', ctx):
        return set()
    res = run_cmd(['winget', 'list', '--source', 'winget', '--accept-source-agreements'], ctx)
    if not res.ok:
        return set()
    tokens: set[str] = set()
    for line in res.stdout.splitlines():
        for token in line.split():
            if '.' in token:
                tokens.add(token.lower())
    return tokens


def _ensure_scoop_bucket(
    ctx: InstallContext, bucket: str, ensured_buckets: set[str], *, bucket_url: str | None = None
) -> bool:
    """Ensure a non-default Scoop bucket is registered before installing from it."""
    if not bucket or bucket == 'main' or bucket in ensured_buckets:
        return True
    scoop_root = Path(ctx.env['SCOOP']) if ctx.env.get('SCOOP') else ctx.home / 'scoop'
    if (scoop_root / 'buckets' / bucket).is_dir():
        ensured_buckets.add(bucket)
        return True
    ctx.log(f'Adding Scoop bucket: {bucket}' + (f' ({bucket_url})' if bucket_url else ''))
    argv = ['scoop', 'bucket', 'add', bucket, bucket_url] if bucket_url else ['scoop', 'bucket', 'add', bucket]
    res = run_cmd(argv, ctx)
    if res.ok and (scoop_root / 'buckets' / bucket).is_dir():
        ensured_buckets.add(bucket)
        return True
    detail = (res.stderr.strip() or res.stdout.strip() or 'bucket directory missing').splitlines()[-1]
    ctx.warn(f'Failed to add Scoop bucket {bucket} (exit {res.returncode}): {detail}')
    return False


def _install_via_scoop(
    ctx: InstallContext, app: dict, spec: str, ensured_buckets: set[str], *, bucket_url: str | None = None
) -> bool:
    """Install an application via Scoop when available."""
    if not cmd_exists('scoop', ctx):
        return False
    bucket, _ = _scoop_bucket_and_name(spec)
    if not _ensure_scoop_bucket(ctx, bucket, ensured_buckets, bucket_url=bucket_url):
        return False
    ctx.log(f'RESTORE {app["id"]}: scoop install {spec}')
    res = run_cmd(['scoop', 'install', spec], ctx, capture=False)
    if res.ok and _scoop_bucket_and_name(spec)[1].lower() in installed_scoop_apps(ctx):
        return True
    ctx.warn(f'{app["id"]}: scoop install {spec} did not complete (exit {res.returncode})')
    return False


def _install_via_winget(ctx: InstallContext, app: dict, winget_id: str) -> bool:
    """Install an application via winget when available."""
    if not cmd_exists('winget', ctx):
        return False
    ctx.log(f'RESTORE {app["id"]}: winget install {winget_id}')
    res = run_cmd(
        [
            'winget',
            'install',
            '--id',
            winget_id,
            '--exact',
            '--source',
            'winget',
            '--silent',
            '--accept-package-agreements',
            '--accept-source-agreements',
        ],
        ctx,
        capture=False,
    )
    if res.returncode in _WINGET_OK_CODES:
        return True
    ctx.warn(f'{app["id"]}: winget install {winget_id} failed (exit {res.returncode})')
    return False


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


def _format_plan(candidates: list[str]) -> str:
    if not candidates:
        raise ValueError('No available package manager or pinned release installer')
    if len(candidates) == 1:
        return candidates[0]
    return f'{candidates[0]} [fallback: {", ".join(candidates[1:])}]'


def _plan_windows_install(ctx: InstallContext, app: dict) -> str:
    pkg_mgrs = app.get('package_managers') or {}
    release = app.get('release')
    candidates: list[str] = []
    if pkg_mgrs.get('scoop') and cmd_exists('scoop', ctx):
        bucket_note = f' (bucket: {pkg_mgrs["scoop_bucket_url"]})' if pkg_mgrs.get('scoop_bucket_url') else ''
        candidates.append(f'scoop install {pkg_mgrs["scoop"]}{bucket_note}')
    if pkg_mgrs.get('winget') and cmd_exists('winget', ctx):
        candidates.append(f'winget install {pkg_mgrs["winget"]}')
    if release:
        candidates.append(f'release {release["version"]} ({release["url"]})')
    return _format_plan(candidates)


def _restore_windows_release(ctx: InstallContext, app: dict, cache: Path, *, download_only: bool) -> None:
    release = app['release']
    validate_release(release)
    ctx.log(f'{"CACHE" if download_only else "RESTORE"} {app["id"]} {release["version"]}: {release["url"]}')
    installer = _download_verified(ctx, app['id'], release, cache)
    if download_only:
        return
    wait_for_exit = app.get('wait_for_exit', True)
    if not wait_for_exit:
        ctx.log(f'{app["id"]}: complete the installation dialog; waiting up to 300 seconds for registration')
    _execute_installer(ctx, installer, app['installer_args'], wait_for_exit=wait_for_exit)
    _confirm_registration(app, timeout=0 if wait_for_exit else 300)


def _install_via_windows_package_managers(
    ctx: InstallContext, app: dict, pkg_mgrs: dict, ensured_buckets: set[str]
) -> bool:
    scoop_spec = pkg_mgrs.get('scoop')
    if scoop_spec and _install_via_scoop(
        ctx, app, scoop_spec, ensured_buckets, bucket_url=pkg_mgrs.get('scoop_bucket_url')
    ):
        return True
    winget_id = pkg_mgrs.get('winget')
    return bool(winget_id and _install_via_winget(ctx, app, winget_id))


def _restore_windows_one(
    ctx: InstallContext,
    app: dict,
    cache: Path,
    *,
    dry_run: bool,
    download_only: bool,
    ensured_buckets: set[str],
) -> None:
    pkg_mgrs = app.get('package_managers')
    if pkg_mgrs is not None:
        validate_package_managers(pkg_mgrs)
    release = app.get('release')
    if release is not None:
        validate_release(release)

    if dry_run:
        ctx.log(f'PLAN {app["id"]}: {_plan_windows_install(ctx, app)}')
        return

    if download_only:
        if release is None:
            ctx.log(f'SKIP {app["id"]}: managed via package manager (no direct installer to cache)')
            return
        _restore_windows_release(ctx, app, cache, download_only=True)
        return

    if release is not None and _vendored_installer(ctx, app['id'], release):
        _restore_windows_release(ctx, app, cache, download_only=False)
        return

    if pkg_mgrs and _install_via_windows_package_managers(ctx, app, pkg_mgrs, ensured_buckets):
        return

    if release is not None:
        _restore_windows_release(ctx, app, cache, download_only=False)
        return

    raise RuntimeError('No available package manager or release installer succeeded')


def _windows_installed_source(
    ctx: InstallContext,
    app: dict,
    records: list[dict[str, str]],
    scoop_installed: set[str],
    winget_cache: dict[str, set[str]],
) -> str | None:
    pkg_mgrs = app.get('package_managers')
    if pkg_mgrs is not None:
        validate_package_managers(pkg_mgrs)
    if any(matches_app(record, app) for record in records):
        return 'already installed'
    pkg_mgrs = pkg_mgrs or {}
    scoop_spec = pkg_mgrs.get('scoop')
    if scoop_spec and _scoop_bucket_and_name(scoop_spec)[1].lower() in scoop_installed:
        return 'already installed (scoop)'
    winget_id = pkg_mgrs.get('winget')
    if winget_id:
        if 'ids' not in winget_cache:
            winget_cache['ids'] = _installed_winget_ids(ctx)
        if winget_id.lower() in winget_cache['ids']:
            return 'already installed (winget)'
    return None


def _restore_windows_apps(
    ctx: InstallContext, selected: list[dict], *, dry_run: bool, download_only: bool, explicit_selection: bool
) -> int:
    records = installed_apps()
    scoop_installed = installed_scoop_apps(ctx)
    winget_cache: dict[str, set[str]] = {}
    ensured_buckets: set[str] = set()
    failures: list[str] = []
    cache = _cache_root(ctx)
    for app in selected:
        if not app.get('release') and not app.get('package_managers'):
            ctx.log(f'PENDING {app["id"]}: {app["notes"]}')
            if explicit_selection:
                failures.append(app['id'])
            continue
        if ctx.platform.arch not in app['architectures']:
            ctx.warn(f'Unsupported architecture for {app["id"]}: {ctx.platform.arch}')
            failures.append(app['id'])
            continue
        try:
            reason = (
                None if download_only else _windows_installed_source(ctx, app, records, scoop_installed, winget_cache)
            )
            if reason is not None:
                ctx.log(f'SKIP {app["id"]}: {reason}')
            else:
                _restore_windows_one(
                    ctx, app, cache, dry_run=dry_run, download_only=download_only, ensured_buckets=ensured_buckets
                )
            if app['id'] == 'rustdesk' and not dry_run and not download_only:
                disable_udp()
        except (OSError, TypeError, ValueError, RuntimeError, urllib.error.URLError) as exc:
            ctx.warn(f'{app["id"]}: {exc}')
            failures.append(app['id'])
    if failures:
        ctx.warn('Failed Windows apps: ' + ', '.join(failures))
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# Shared Homebrew helpers (macOS & Linuxbrew)
# ---------------------------------------------------------------------------


def _brew_installed_sets(ctx: InstallContext, brew_cache: dict[str, set[str]]) -> dict[str, set[str]]:
    if 'casks' in brew_cache:
        return brew_cache
    casks: set[str] = set()
    formulas: set[str] = set()
    if cmd_exists('brew', ctx):
        if ctx.platform.is_mac:
            res_c = run_cmd(['brew', 'list', '--cask'], ctx)
            if res_c.ok:
                casks = {line.strip().lower() for line in res_c.stdout.splitlines() if line.strip()}
        res_f = run_cmd(['brew', 'list', '--formula'], ctx)
        if res_f.ok:
            formulas = {line.strip().lower() for line in res_f.stdout.splitlines() if line.strip()}
    brew_cache['casks'] = casks
    brew_cache['formulas'] = formulas
    return brew_cache


def _ensure_brew_tap(ctx: InstallContext, tap: str, tap_url: str | None, ensured_taps: set[str]) -> bool:
    if not tap or tap in ensured_taps:
        return True
    ctx.log(f'Tapping Homebrew repository: {tap}' + (f' ({tap_url})' if tap_url else ''))
    argv = ['brew', 'tap', tap, tap_url] if tap_url else ['brew', 'tap', tap]
    res = run_cmd(argv, ctx)
    if res.ok:
        ensured_taps.add(tap)
        return True
    ctx.warn(f'Failed to tap {tap} (exit {res.returncode})')
    return False


def _install_via_brew(
    ctx: InstallContext,
    app_id: str,
    *,
    cask: str | None = None,
    formula: str | None = None,
    tap: str | None = None,
    tap_url: str | None = None,
    ensured_taps: set[str],
) -> bool:
    if not cmd_exists('brew', ctx):
        return False
    if tap and not _ensure_brew_tap(ctx, tap, tap_url, ensured_taps):
        return False
    if cask:
        target = f'{tap}/{cask}' if tap and '/' not in cask else cask
        ctx.log(f'RESTORE {app_id}: brew install --cask {target}')
        res = run_cmd(['brew', 'install', '--cask', target], ctx, capture=False)
        if res.ok:
            return True
        ctx.warn(f'{app_id}: brew install --cask {target} failed (exit {res.returncode})')
        return False
    if formula:
        target = f'{tap}/{formula}' if tap and '/' not in formula else formula
        ctx.log(f'RESTORE {app_id}: brew install {target}')
        res = run_cmd(['brew', 'install', target], ctx, capture=False)
        if res.ok:
            return True
        ctx.warn(f'{app_id}: brew install {target} failed (exit {res.returncode})')
        return False
    return False


# ---------------------------------------------------------------------------
# macOS: Homebrew cask/formula & pinned DMG/ZIP/tar fallback
# ---------------------------------------------------------------------------


def _mac_installed_source(ctx: InstallContext, spec: dict, brew_cache: dict[str, set[str]]) -> str | None:
    app_roots = (
        _MAC_APPLICATIONS_DIR,
        ctx.home / 'Applications',
        _MAC_INPUT_METHODS_DIR,
        ctx.home / 'Library' / 'Input Methods',
    )
    for app_name in spec.get('app_names') or ():
        if any((root / app_name).is_dir() for root in app_roots):
            return 'already installed'
    binary = spec.get('binary')
    if binary and (cmd_exists(binary, ctx) or (ctx.local_bin / binary).is_file()):
        return 'already installed'
    if spec.get('mas_id') and cmd_exists('mas', ctx):
        installed = run_cmd(['mas', 'list'], ctx)
        if installed.ok and any(line.split()[:1] == [str(spec['mas_id'])] for line in installed.stdout.splitlines()):
            return 'already installed (Mac App Store)'
    cask = spec.get('brew_cask')
    if cask and cask.split('/')[-1].lower() in _brew_installed_sets(ctx, brew_cache)['casks']:
        return 'already installed (brew cask)'
    formula = spec.get('brew_formula')
    if formula and formula.split('/')[-1].lower() in _brew_installed_sets(ctx, brew_cache)['formulas']:
        return 'already installed (brew)'
    return None


def _copy_mac_app_bundle(ctx: InstallContext, source_app: Path) -> None:
    dest = _MAC_APPLICATIONS_DIR / source_app.name
    if run_cmd(['ditto', str(source_app), str(dest)], ctx).ok:
        return
    res = run_cmd(['sudo', 'ditto', str(source_app), str(dest)], ctx, capture=False)
    if not res.ok:
        raise RuntimeError(f'Failed to copy {source_app.name} into {_MAC_APPLICATIONS_DIR}')


def _find_app_bundle(root: Path, preferred_names: list[str]) -> Path:
    for name in preferred_names:
        direct = root / name
        if direct.is_dir():
            return direct
    matches = sorted(root.glob('*.app'))
    if not matches:
        matches = sorted(root.glob('*/*.app'))
    if not matches:
        raise RuntimeError(f'No .app bundle found in {root}')
    return matches[0]


def _install_mac_release_asset(ctx: InstallContext, spec: dict, downloaded: Path) -> None:
    name_low = downloaded.name.lower()
    if name_low.endswith(('.tar.bz2', '.tar.gz')):
        binary = spec.get('binary')
        if not binary:
            raise RuntimeError(f'macOS archive {downloaded.name} requires a binary name')
        _extract_tar_binary(downloaded, binary, ctx.local_bin)
        return

    preferred = list(spec.get('app_names') or ())
    tmp_dir = Path(tempfile.mkdtemp(prefix='dotfiles-mac-app-'))
    try:
        if name_low.endswith('.dmg'):
            mount = tmp_dir / 'mount'
            mount.mkdir()
            attach = run_cmd(['hdiutil', 'attach', str(downloaded), '-nobrowse', '-readonly', '-mountpoint', str(mount)], ctx)
            if not attach.ok:
                raise RuntimeError(f'hdiutil attach failed (exit {attach.returncode})')
            try:
                _copy_mac_app_bundle(ctx, _find_app_bundle(mount, preferred))
            finally:
                run_cmd(['hdiutil', 'detach', str(mount), '-quiet'], ctx)
            return
        if name_low.endswith('.zip'):
            extracted = tmp_dir / 'extracted'
            extracted.mkdir()
            if not run_cmd(['ditto', '-x', '-k', str(downloaded), str(extracted)], ctx).ok:
                raise RuntimeError(f'Failed to extract {downloaded.name}')
            _copy_mac_app_bundle(ctx, _find_app_bundle(extracted, preferred))
            return
        raise RuntimeError(f'Unsupported macOS asset format: {downloaded.name}')
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _plan_mac_install(ctx: InstallContext, spec: dict, release: dict | None) -> str:
    if spec.get('mas_id'):
        return f'mas install {spec["mas_id"]} (Mac App Store)'
    candidates: list[str] = []
    if cmd_exists('brew', ctx):
        tap = spec.get('brew_tap')
        if spec.get('brew_cask'):
            cask = f'{tap}/{spec["brew_cask"]}' if tap and '/' not in spec['brew_cask'] else spec['brew_cask']
            tap_note = f' (tap: {tap})' if tap else ''
            candidates.append(f'brew install --cask {cask}{tap_note}')
        elif spec.get('brew_formula'):
            formula = (
                f'{tap}/{spec["brew_formula"]}' if tap and '/' not in spec['brew_formula'] else spec['brew_formula']
            )
            tap_note = f' (tap: {tap})' if tap else ''
            candidates.append(f'brew install {formula}{tap_note}')
    if release:
        candidates.append(f'release {release["version"]} ({release["url"]})')
    return _format_plan(candidates)


def _install_via_mas(ctx: InstallContext, app_id: str, mas_id: int, ensured_taps: set[str]) -> None:
    if not cmd_exists('mas', ctx) and not _install_via_brew(ctx, 'mas', formula='mas', ensured_taps=ensured_taps):
        raise RuntimeError('Mac App Store installation requires mas')
    app_arg = str(mas_id)
    ctx.log(f'RESTORE {app_id}: mas install {app_arg}')
    if run_cmd(['mas', 'install', app_arg], ctx, capture=False).ok:
        return
    ctx.log(f'RESTORE {app_id}: mas get {app_arg} (acquiring free App Store app)')
    if not run_cmd(['mas', 'get', app_arg], ctx, capture=False).ok:
        raise RuntimeError(
            f'Mac App Store installation failed. Check sign-in and regional availability, '
            f'or claim it once in App Store (mas open {app_arg}).'
        )


def _restore_mac_one(
    ctx: InstallContext,
    app_id: str,
    spec: dict,
    cache: Path,
    *,
    dry_run: bool,
    download_only: bool,
    ensured_taps: set[str],
) -> None:
    releases = spec.get('releases') or {}
    release = releases.get(ctx.platform.arch)
    if dry_run:
        ctx.log(f'PLAN {app_id}: {_plan_mac_install(ctx, spec, release)}')
        return
    if download_only:
        if release is None:
            ctx.log(f'SKIP {app_id}: managed via Homebrew (no direct installer for mac/{ctx.platform.arch})')
            return
        ctx.log(f'CACHE {app_id} {release["version"]}: {release["url"]}')
        _download_verified(ctx, app_id, release, cache)
        return
    if spec.get('mas_id'):
        _install_via_mas(ctx, app_id, spec['mas_id'], ensured_taps)
        return
    if release is not None and _vendored_installer(ctx, app_id, release):
        downloaded = _download_verified(ctx, app_id, release, cache)
        _install_mac_release_asset(ctx, spec, downloaded)
        return
    if (spec.get('brew_cask') or spec.get('brew_formula')) and _install_via_brew(
        ctx,
        app_id,
        cask=spec.get('brew_cask'),
        formula=spec.get('brew_formula'),
        tap=spec.get('brew_tap'),
        tap_url=spec.get('brew_tap_url'),
        ensured_taps=ensured_taps,
    ):
        return
    if release is not None:
        ctx.log(f'RESTORE {app_id} {release["version"]}: {release["url"]}')
        downloaded = _download_verified(ctx, app_id, release, cache)
        _install_mac_release_asset(ctx, spec, downloaded)
        return
    raise RuntimeError(f'No available macOS package manager or release installer for {ctx.platform.arch}')


def _has_mac_target(ctx: InstallContext, spec: dict) -> bool:
    if ctx.platform.arch not in spec.get('architectures', _VALID_ARCHES):
        return False
    return bool(
        spec.get('brew_cask') or spec.get('brew_formula') or spec.get('mas_id')
        or ctx.platform.arch in spec.get('releases', {})
    )


def _restore_mac_apps(
    ctx: InstallContext, selected: list[dict], *, dry_run: bool, download_only: bool, explicit_selection: bool
) -> int:
    brew_cache: dict[str, set[str]] = {}
    ensured_taps: set[str] = set()
    failures = 0
    cache = _cache_root(ctx)
    for app in selected:
        spec = app.get('mac')
        if not spec or not _has_mac_target(ctx, spec):
            if explicit_selection:
                ctx.warn(f'{app["id"]}: not available on macOS')
                failures += 1
            else:
                ctx.log(f'SKIP {app["id"]}: not available on macOS')
            continue
        try:
            validate_mac_spec(spec)
            reason = None if download_only else _mac_installed_source(ctx, spec, brew_cache)
            if reason is not None:
                ctx.log(f'SKIP {app["id"]}: {reason}')
            else:
                _restore_mac_one(
                    ctx, app['id'], spec, cache, dry_run=dry_run, download_only=download_only, ensured_taps=ensured_taps
                )
            if app['id'] == 'rustdesk' and not dry_run and not download_only:
                disable_udp()
        except (OSError, TypeError, ValueError, RuntimeError, urllib.error.URLError) as exc:
            ctx.warn(f'{app["id"]}: {exc}')
            failures += 1
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# Linux: apt, Linuxbrew & pinned .deb/tar/binary fallback
# ---------------------------------------------------------------------------


def _dpkg_installed(ctx: InstallContext, package: str) -> bool:
    if not cmd_exists('dpkg-query', ctx):
        return False
    res = run_cmd(['dpkg-query', '-W', '-f=${Status}', package], ctx)
    return res.ok and 'install ok installed' in res.stdout


def _linux_installed_source(ctx: InstallContext, spec: dict, brew_cache: dict[str, set[str]]) -> str | None:
    if spec.get('system_provided'):
        return 'provided by system'
    binary = spec.get('binary')
    if binary:
        launcher = ctx.local_bin / binary
        if cmd_exists(binary, ctx) or (launcher.is_file() and os.access(launcher, os.X_OK)):
            return 'already installed'
    if spec.get('flatpak') and cmd_exists('flatpak', ctx) and run_cmd(['flatpak', 'info', spec['flatpak']], ctx).ok:
        return 'already installed (Flatpak)'
    for pkg in spec.get('deb_packages') or ():
        if _dpkg_installed(ctx, pkg):
            return 'already installed (dpkg)'
    apt_pkg = spec.get('apt')
    if apt_pkg and _dpkg_installed(ctx, apt_pkg):
        return 'already installed (dpkg)'
    formula = spec.get('brew_formula')
    if formula and formula.split('/')[-1].lower() in _brew_installed_sets(ctx, brew_cache)['formulas']:
        return 'already installed (brew)'
    return None


def _install_via_apt(ctx: InstallContext, app_id: str, package: str | Path, binary: str = '') -> bool:
    if not ctx.sudo_unavailable and cmd_exists('apt-get', ctx) and cmd_exists('sudo', ctx):
        ctx.log(f'RESTORE {app_id}: apt-get install {package}')
        result = run_cmd(
            ['sudo', *apt_get_command(ctx), 'install', '-y', str(package)],
            ctx,
            env={'DEBIAN_FRONTEND': 'noninteractive'},
            capture=False,
        )
        if result.ok:
            return True
        # sudo returns 1 for denied elevation. APT reports package errors with status 100.
        if result.returncode not in {1, 127}:
            raise RuntimeError(f'apt-get install {package} failed (exit {result.returncode})')
        ctx.sudo_unavailable = True
    if not binary:
        raise RuntimeError(f'{app_id} requires a system installation with sudo and apt-get')
    if isinstance(package, Path) or cmd_exists('apt-get', ctx):
        install_user_deb(ctx, app_id, binary, package)
        return True
    return False


def _build_wetype_plugin(ctx: InstallContext, work: Path) -> Path:
    """Build the v0.1.8 plugin against older distro libraries."""
    archive = work / 'source.tar.gz'
    http_download('https://codeload.github.com/yu1745/wetype-ime-linux/tar.gz/refs/tags/v0.1.8', archive, env=ctx.env)
    if sha256_file(archive).lower() != 'f67fef292ad2867708d5b731edd1e0a6e74efc140c21465c9914dff9b00f958a':
        raise ValueError('WeType source SHA-256 mismatch')
    source = 'wetype-ime-linux-0.1.8/fcitx5-wetype'
    for command in (
        ['tar', '-xzf', str(archive), source],
        ['cmake', '-S', source, '-B', 'build', '-DBUILD_TESTING=OFF', '-DCMAKE_BUILD_TYPE=Release'],
        ['cmake', '--build', 'build'],
    ):
        if not run_cmd(command, ctx, cwd=work, capture=False).ok:
            raise RuntimeError('WeType plugin build failed. Check CMake, C++20 and Fcitx5 development headers.')
    return work / 'build/libfcitx5-wetype.so'


def _install_wetype(ctx: InstallContext, image: Path) -> None:
    """Install the unofficial Fcitx 5 integration with the upstream user installer."""
    if ctx.platform.is_wsl or os.geteuid() == 0:
        raise RuntimeError('Run WeType as a desktop user on native Linux')
    version = os.confstr('CS_GNU_LIBC_VERSION') or ''
    build_plugin = not version or tuple(map(int, version.split()[-1].split('.'))) < (2, 38)
    if cmd_exists('fcitx5', ctx):
        build_plugin |= run_cmd(['fcitx5', '--version'], ctx).stdout.strip().startswith('5.0.')
    packages = []
    if not cmd_exists('fcitx5', ctx):
        packages.extend(['fcitx5', 'im-config', 'fcitx5-config-qt', 'fcitx5-frontend-gtk3', 'fcitx5-frontend-qt5'])
    if ctx.platform.arch == 'arm64' and not cmd_exists('patchelf', ctx):
        packages.append('patchelf')
    if build_plugin and cmd_exists('apt-get', ctx):
        packages.extend(pkg for pkg in ('build-essential', 'cmake', 'libfcitx5core-dev') if not _dpkg_installed(ctx, pkg))
    if packages and not (
        not ctx.sudo_unavailable
        and cmd_exists('apt-get', ctx)
        and run_cmd(['sudo', *apt_get_command(ctx), 'install', '-y', *packages], ctx, capture=False).ok
    ):
        raise RuntimeError(f'WeType requires: {", ".join(packages)}')
    image.chmod(0o755)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        command = [str(image)]
        if build_plugin:
            plugin = _build_wetype_plugin(ctx, work)
            if not run_cmd([str(image), '--appimage-extract'], ctx, cwd=work).ok:
                raise RuntimeError('WeType AppImage extraction failed')
            app = work / 'squashfs-root'
            shutil.copy2(plugin, app / 'usr/lib/fcitx5' / plugin.name)
            command = [str(app / 'AppRun')]
        result = run_cmd(
            [*command, 'install', '--user'], ctx, env={'APPIMAGE_EXTRACT_AND_RUN': '1'}, capture=False
        )
        if not result.ok:
            raise RuntimeError('WeType installation failed')


def _install_antigravity(ctx: InstallContext, archive: Path, binary: str) -> None:
    """Keep the Electron runtime and resources together under the user's local prefix."""
    title = 'Antigravity'
    dest = ctx.home / '.local/opt' / binary
    launcher = ctx.local_bin / binary
    desktop = ctx.xdg_data_home / 'applications' / f'{binary}.desktop'
    if dest.exists() or launcher.is_symlink() or desktop.exists() or desktop.is_symlink():
        raise RuntimeError(f'Existing {title} files found. Preserve them before reinstalling.')
    dest.parent.mkdir(parents=True, exist_ok=True)
    ctx.local_bin.mkdir(parents=True, exist_ok=True)
    desktop.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as work, tarfile.open(archive) as bundle:
        bundle.extractall(work, filter='data')
        candidates = list(Path(work).glob(f'*/{binary}'))
        if len(candidates) != 1 or not candidates[0].is_file():
            raise RuntimeError(f'Unexpected {title} archive contents')
        candidates[0].parent.rename(dest)
    launcher.symlink_to(dest / binary)
    desktop.write_text(
        f'[Desktop Entry]\nType=Application\nName={title}\nExec="{launcher}" %U\nCategories=Development;\n',
        encoding='utf-8',
    )


def _install_linux_release_asset(ctx: InstallContext, spec: dict, downloaded: Path, *, app_id: str = '') -> None:
    name_low = downloaded.name.lower()
    if name_low.endswith('.pkg.tar.zst'):
        if not run_cmd(['sudo', 'pacman', '-U', '--needed', '--noconfirm', str(downloaded)], ctx, capture=False).ok:
            raise RuntimeError(f'pacman installation failed for {app_id}')
        return
    if name_low.endswith('.deb'):
        _install_via_apt(ctx, app_id or spec.get('binary', downloaded.stem), downloaded, spec.get('binary', ''))
        return
    binary = spec.get('binary')
    if not binary:
        raise RuntimeError(f'Linux asset {downloaded.name} requires a binary name')
    if binary == 'antigravity':
        _install_antigravity(ctx, downloaded, binary)
        return
    if name_low.endswith(('.tar.bz2', '.tar.gz')):
        _extract_tar_binary(downloaded, binary, ctx.local_bin)
        return
    ctx.local_bin.mkdir(parents=True, exist_ok=True)
    dest = ctx.local_bin / binary
    shutil.copy2(downloaded, dest)
    dest.chmod(0o755)


def _install_flatpak(ctx: InstallContext, app_id: str) -> None:
    if not cmd_exists('flatpak', ctx) and not _install_via_apt(ctx, 'flatpak', 'flatpak'):
        raise RuntimeError('Flatpak is required for this desktop app')
    remote = [
        'flatpak', '--user', 'remote-add', '--if-not-exists', 'flathub',
        'https://dl.flathub.org/repo/flathub.flatpakrepo',
    ]
    if not run_cmd(remote, ctx, capture=False).ok:
        raise RuntimeError('Could not configure Flathub for this user')
    ctx.log(f'RESTORE {app_id}: Flatpak (user)')
    if not run_cmd(['flatpak', '--user', 'install', '-y', '--noninteractive', 'flathub', app_id], ctx, capture=False).ok:
        raise RuntimeError(f'Flatpak installation failed for {app_id}')


def _plan_linux_install(ctx: InstallContext, spec: dict, release: dict | None) -> str:
    if spec.get('flatpak'):
        return f'flatpak --user install flathub {spec["flatpak"]}'
    candidates: list[str] = []
    if spec.get('apt') and cmd_exists('apt-get', ctx):
        candidates.append(f'apt-get install {spec["apt"]}')
    if spec.get('brew_formula') and cmd_exists('brew', ctx):
        candidates.append(f'brew install {spec["brew_formula"]}')
    if release:
        candidates.append(f'release {release["version"]} ({release["url"]})')
    return _format_plan(candidates)


def _restore_linux_one(
    ctx: InstallContext,
    app_id: str,
    spec: dict,
    cache: Path,
    *,
    dry_run: bool,
    download_only: bool,
    ensured_taps: set[str],
) -> None:
    releases = spec.get('releases') or {}
    release = releases.get(ctx.platform.arch)
    if dry_run:
        ctx.log(f'PLAN {app_id}: {_plan_linux_install(ctx, spec, release)}')
        return
    if download_only:
        if release is None:
            ctx.log(f'SKIP {app_id}: managed via system/package manager (no direct installer for linux/{ctx.platform.arch})')
            return
        ctx.log(f'CACHE {app_id} {release["version"]}: {release["url"]}')
        _download_verified(ctx, app_id, release, cache)
        return
    if release is not None and app_id != 'wetype' and _vendored_installer(ctx, app_id, release):
        downloaded = _download_verified(ctx, app_id, release, cache)
        _install_linux_release_asset(ctx, spec, downloaded, app_id=app_id)
        return
    if spec.get('flatpak'):
        _install_flatpak(ctx, spec['flatpak'])
        return
    if spec.get('apt') and _install_via_apt(ctx, app_id, spec['apt'], spec.get('binary', '')):
        return
    if spec.get('brew_formula') and _install_via_brew(
        ctx, app_id, formula=spec['brew_formula'], ensured_taps=ensured_taps
    ):
        return
    if release is not None:
        ctx.log(f'RESTORE {app_id} {release["version"]}: {release["url"]}')
        downloaded = _download_verified(ctx, app_id, release, cache)
        if app_id == 'wetype':
            _install_wetype(ctx, downloaded)
        else:
            _install_linux_release_asset(ctx, spec, downloaded, app_id=app_id)
        return
    raise RuntimeError(f'No available Linux package manager or release installer for {ctx.platform.arch}')


def _has_linux_target(ctx: InstallContext, spec: dict) -> bool:
    if spec.get('flatpak'):
        return not ctx.platform.is_wsl and ctx.platform.arch in spec.get('flatpak_arches', [])
    if spec.get('system_provided') or spec.get('apt') or spec.get('brew_formula'):
        return True
    return ctx.platform.arch in (spec.get('releases') or {})


def _configure_linux_app(ctx: InstallContext, app_id: str, *, dry_run: bool) -> None:
    if app_id == 'rustdesk':
        if dry_run:
            ctx.log('PLAN rustdesk: enable and start rustdesk.service, then disable UDP')
        elif not run_cmd(['sudo', 'systemctl', 'enable', '--now', 'rustdesk.service'], ctx, capture=False).ok:
            raise RuntimeError('Could not enable and start rustdesk.service')
        else:
            disable_udp()
    elif app_id == 'wetype':
        if dry_run:
            ctx.log('PLAN wetype: start Fcitx 5 in keyboard mode at login with WeType available')
        else:
            configure_wetype(ctx)
            configure_fcitx_login(ctx)


def _restore_linux_apps(
    ctx: InstallContext, selected: list[dict], *, dry_run: bool, download_only: bool, explicit_selection: bool
) -> int:
    brew_cache: dict[str, set[str]] = {}
    ensured_taps: set[str] = set()
    failures = 0
    cache = _cache_root(ctx)
    for app in selected:
        spec = app.get('linux')
        if ctx.platform.is_wsl and app['id'] in {'wetype', 'uu-remote', 'flameshot', 'rustdesk'}:
            spec = None
        elif 'linux_pacman' in app and cmd_exists('pacman', ctx):
            spec = app['linux_pacman']
        if not spec or not _has_linux_target(ctx, spec):
            msg = f'not available on linux/{ctx.platform.arch}' if spec else 'not available on linux'
            if explicit_selection:
                ctx.warn(f'{app["id"]}: {msg}')
                failures += 1
            else:
                ctx.log(f'SKIP {app["id"]}: {msg}')
            continue
        try:
            validate_linux_spec(spec)
            reason = None if download_only else _linux_installed_source(ctx, spec, brew_cache)
            if reason:
                ctx.log(f'SKIP {app["id"]}: {reason}')
            else:
                _restore_linux_one(
                    ctx, app['id'], spec, cache, dry_run=dry_run, download_only=download_only, ensured_taps=ensured_taps
                )
            if not download_only:
                _configure_linux_app(ctx, app['id'], dry_run=dry_run)
        except (OSError, TypeError, ValueError, RuntimeError, tarfile.TarError) as exc:
            ctx.warn(f'{app["id"]}: {exc}')
            failures += 1
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# Cross-platform entry point
# ---------------------------------------------------------------------------


def restore_apps(ctx: InstallContext, *, dry_run: bool, download_only: bool, app_ids: list[str]) -> int:
    """Restore missing desktop apps for the current platform, preferring native package managers."""
    catalog = load_catalog(ctx.dotfiles_dir)
    unknown = set(app_ids) - {app['id'] for app in catalog}
    if unknown:
        ctx.warn(f'Unknown app IDs: {", ".join(sorted(unknown))}')
        return 1
    selected = [app for app in catalog if not app_ids or app['id'] in app_ids]
    explicit = bool(app_ids)
    if ctx.platform.is_windows:
        return _restore_windows_apps(
            ctx, selected, dry_run=dry_run, download_only=download_only, explicit_selection=explicit
        )
    if ctx.platform.is_mac:
        return _restore_mac_apps(
            ctx, selected, dry_run=dry_run, download_only=download_only, explicit_selection=explicit
        )
    return _restore_linux_apps(
        ctx, selected, dry_run=dry_run, download_only=download_only, explicit_selection=explicit
    )
