"""Windows host bootstrap orchestrator."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import tempfile
import urllib.error
import zipfile
from pathlib import Path

from .agents import install_all_agent_ecosystem, mirror_ego_browser_skill
from .common_steps import (
    configure_git_global,
    configure_ssh_github_443,
    deploy_dotter,
    install_cargo_tools,
    install_rust_toolchain,
    install_uv_and_tools,
)
from .context import InstallContext
from .semver import compare_versions, semver_lt
from .shell import (
    cmd_exists,
    http_download,
    http_get_json,
    http_get_text,
    preferred_powershell,
    prepend_path,
    run_cmd,
    sha256_file,
    sha512_base64_file,
    which,
)


_SCOOP_TOOLS: tuple[str, ...] = (
    'lazygit',
    'gh',
    'neovim',
    'yazi',
    'windows-terminal',
    'fzf',
    'ripgrep',
    'bat',
    'starship',
    'fd',
    'cloudflared',
    'witr',
    'cyberduck',
    'sniffnet',
    'FiraCode-NF',
    'jq',
    'vhs',
    'silicon',
    'ffmpeg',
    'ast-grep',
    'dotter',
)
_SCOOP_LANGUAGES: tuple[str, ...] = ('python', 'go', 'lua', 'lua51', 'luarocks', 'stylua')
_SCOOP_DEPS: tuple[str, ...] = ('autohotkey', 'cmake', 'fastfetch', 'firacode', 'tree-sitter')
_SCOOP_SERVICES: frozenset[str] = frozenset({'cloudflared'})
_SCOOP_PROC_NAMES: dict[str, tuple[str, ...]] = {
    'nodejs-lts': ('node',),
    'neovim': ('nvim',),
    'windows-terminal': ('WindowsTerminal', 'OpenConsole'),
}

_WINGET_APPS: tuple[str, ...] = ('Tailscale.Tailscale', 'PixPin.PixPin')

_WINDOWS_CARGO_TOOLS: list[tuple[str, str]] = [
    ('dotter', 'dotter'),
    ('cargo-update', 'cargo-install-update'),
    ('vivid', 'vivid'),
    ('eza', 'eza'),
    ('bottom', 'btm'),
    ('bat', 'bat'),
    ('mise', 'mise'),
    ('yazi-fm', 'yazi'),
    ('yazi-cli', 'ya'),
    ('pstop', 'pstop'),
    ('psnet', 'psnet'),
    ('abtop', 'abtop'),
    ('rmux', 'rmux'),
]

_PS_MODULES: tuple[str, ...] = ('git-aliases', 'Microsoft.WinGet.Client', 'PSReadLine', 'PSFzf', 'z', 'Terminal-Icons')

_PSMUX_MIN_FLOOR = '3.4.0'
_PSMUX_VER_RE = re.compile(r'(\d+\.\d+\.\d+)')


def _run_ps(ctx: InstallContext, command: str, *, capture: bool = True) -> tuple[bool, str, str]:
    res = run_cmd(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', command], ctx, capture=capture)
    return res.ok, res.stdout, res.stderr


def _set_user_env_var(ctx: InstallContext, name: str, value: str) -> None:
    if not value:
        return
    escaped_name = name.replace("'", "''")
    escaped_val = value.replace("'", "''")
    ps = (
        f"$cur = [Environment]::GetEnvironmentVariable('{escaped_name}', 'User'); "
        f"if ($cur -ne '{escaped_val}') {{ "
        f"[Environment]::SetEnvironmentVariable('{escaped_name}', '{escaped_val}', 'User'); "
        f"Write-Output 'CHANGED' }}"
    )
    ok, out, _ = _run_ps(ctx, ps)
    ctx.env[name] = value
    if ok and 'CHANGED' in out:
        ctx.log(f'  set user env {name} = {value}')


def _update_user_path(ctx: InstallContext, entry: Path, *, prepend: bool = False) -> None:
    entry_str = str(entry)
    escaped = entry_str.replace("'", "''")
    ps = (
        "$cur = [Environment]::GetEnvironmentVariable('PATH', 'User'); "
        "if (-not $cur) { $cur = '' }; "
        f"$entry = '{escaped}'; "
        "$norm = [Environment]::ExpandEnvironmentVariables($entry).TrimEnd('\\','/').ToLowerInvariant(); "
        "$parts = @($cur -split ';' | Where-Object { $_.Trim() -ne '' }); "
        '$filtered = @($parts | Where-Object { '
        "[Environment]::ExpandEnvironmentVariables($_.Trim()).TrimEnd('\\','/').ToLowerInvariant() -ne $norm }); "
        + (
            "$next = (@($entry) + $filtered) -join ';'; "
            if prepend
            else ("if ($filtered.Count -ne $parts.Count) { exit 0 }; $next = (@($parts) + @($entry)) -join ';'; ")
        )
        + "if ($next -ne $cur) { [Environment]::SetEnvironmentVariable('PATH', $next, 'User') }"
    )
    _run_ps(ctx, ps)


# ---------------------------------------------------------------------------
# Scoop installation, repair & package management
# ---------------------------------------------------------------------------


_SCOOP_ARCHIVE_URL = 'https://github.com/ScoopInstaller/Scoop/archive/refs/heads/master.zip'


def _scoop_root(ctx: InstallContext) -> Path:
    for key, val in ctx.env.items():
        if key.upper() == 'SCOOP' and val:
            return Path(val)
    scoop_exe = which('scoop', ctx)
    if scoop_exe:
        parent = Path(scoop_exe).parent
        if parent.name.lower() == 'shims':
            return parent.parent
    return ctx.home / 'scoop'


def _dir_is_non_empty(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        return next(path.iterdir(), None) is not None
    except OSError:
        return True


def _has_scoop_user_data(scoop_root: Path) -> bool:
    known_dirs = {'apps', 'buckets', 'cache', 'persist', 'shims'}
    try:
        if any(entry.name.lower() not in known_dirs for entry in scoop_root.iterdir()):
            return True
        apps_dir = scoop_root / 'apps'
        if apps_dir.is_dir() and any(entry.name.lower() != 'scoop' for entry in apps_dir.iterdir()):
            return True
    except OSError:
        return True
    return _dir_is_non_empty(scoop_root / 'persist') or _dir_is_non_empty(scoop_root / 'buckets')


def _extract_scoop_archive(archive: Path, dest: Path) -> None:
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        infos = [info for info in zf.infolist() if info.filename]
        roots = {info.filename.split('/', 1)[0] for info in infos}
        strip_prefix = f'{next(iter(roots))}/' if len(roots) == 1 else ''
        for info in infos:
            rel_name = info.filename.removeprefix(strip_prefix)
            if info.is_dir() or not rel_name:
                continue
            target = (dest_resolved / rel_name).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as exc:
                raise OSError(f'Unsafe archive member path: {info.filename}') from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open('wb') as out:
                shutil.copyfileobj(src, out)


def _restore_scoop_shim(ctx: InstallContext, scoop_root: Path, scoop_ps1: Path) -> None:
    run_cmd(
        [
            preferred_powershell(ctx),
            '-NoProfile',
            '-ExecutionPolicy',
            'Bypass',
            '-File',
            str(scoop_ps1),
            'shim',
            'add',
            'scoop',
            str(scoop_ps1),
        ],
        ctx,
        capture=False,
    )
    scoop_shims = scoop_root / 'shims'
    prepend_path(ctx, scoop_shims, require_exists=True)
    if scoop_shims.is_dir():
        _update_user_path(ctx, scoop_shims, prepend=False)


def _repair_scoop_in_place(ctx: InstallContext, scoop_root: Path) -> None:
    scoop_app_dir = scoop_root / 'apps' / 'scoop'
    scoop_current = scoop_app_dir / 'current'
    scoop_ps1 = scoop_current / 'bin' / 'scoop.ps1'
    archive = Path(tempfile.gettempdir()) / f'scoop-core-{os.getpid()}.zip'
    staging = Path(tempfile.mkdtemp(prefix='scoop-core-'))
    try:
        http_download(_SCOOP_ARCHIVE_URL, archive, timeout=60, env=ctx.env)
        _extract_scoop_archive(archive, staging)
        if not (staging / 'bin' / 'scoop.ps1').is_file():
            ctx.warn('  Scoop archive missing bin/scoop.ps1 — repair aborted')
            return
        shutil.rmtree(scoop_app_dir, ignore_errors=True)
        scoop_current.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(staging, scoop_current, dirs_exist_ok=True)
    except (OSError, urllib.error.URLError, zipfile.BadZipFile) as exc:
        ctx.warn(f'  Scoop in-place repair failed: {exc}')
        return
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
    _restore_scoop_shim(ctx, scoop_root, scoop_ps1)


def _log_scoop_version(ctx: InstallContext) -> None:
    ver_res = run_cmd(['scoop', '--version'], ctx)
    version = ''
    if ver_res.ok:
        for raw_line in ver_res.stdout.splitlines():
            line = raw_line.strip().removeprefix('Current Scoop version:').strip()
            if not line:
                continue
            if not line.endswith(':'):
                version = line
            break
    ctx.log(f'Scoop already installed: {version or "version unavailable"}')


def _install_scoop(ctx: InstallContext) -> None:
    ctx.log('Installing Scoop')
    _run_ps(ctx, 'Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser -Force')
    installer = Path(tempfile.gettempdir()) / 'scoop-install.ps1'
    try:
        http_download('https://get.scoop.sh', installer, timeout=60, env=ctx.env)
        args = [preferred_powershell(ctx), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(installer)]
        if ctx.platform.is_admin:
            args.append('-RunAsAdmin')
        run_cmd(args, ctx, capture=False)
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  Scoop install failed: {exc}')
    finally:
        installer.unlink(missing_ok=True)
    prepend_path(ctx, _scoop_root(ctx) / 'shims', require_exists=True)


def _ensure_scoop_and_git(ctx: InstallContext) -> None:
    had_scoop_on_path = cmd_exists('scoop', ctx)
    scoop_root = _scoop_root(ctx)
    scoop_shims = scoop_root / 'shims'
    scoop_ps1 = scoop_root / 'apps' / 'scoop' / 'current' / 'bin' / 'scoop.ps1'
    if scoop_shims.is_dir():
        prepend_path(ctx, scoop_shims)

    if cmd_exists('scoop', ctx) and scoop_ps1.is_file():
        if not had_scoop_on_path:
            _update_user_path(ctx, scoop_shims, prepend=False)
        _log_scoop_version(ctx)
    elif scoop_ps1.is_file():
        ctx.warn('Scoop shim missing — restoring')
        _restore_scoop_shim(ctx, scoop_root, scoop_ps1)
        _log_scoop_version(ctx)
    elif _dir_is_non_empty(scoop_root):
        ctx.warn('Scoop installation appears corrupt — repairing')
        if _has_scoop_user_data(scoop_root):
            _repair_scoop_in_place(ctx, scoop_root)
        else:
            shutil.rmtree(scoop_root, ignore_errors=True)
            if _dir_is_non_empty(scoop_root):
                _repair_scoop_in_place(ctx, scoop_root)
            else:
                _install_scoop(ctx)
    else:
        _install_scoop(ctx)

    if not cmd_exists('git', ctx):
        ctx.log('Installing git via Scoop')
        run_cmd(['scoop', 'install', 'git'], ctx)

    ctx.log('Adding Scoop buckets (extras, nerd-fonts, versions)')
    for bucket in ('extras', 'nerd-fonts', 'versions'):
        run_cmd(['scoop', 'bucket', 'add', bucket], ctx)


def _installed_scoop_apps(ctx: InstallContext) -> set[str]:
    res = run_cmd(['scoop', 'export'], ctx)
    if res.ok and res.stdout.strip():
        try:
            data = json.loads(res.stdout)
            apps = data.get('apps', []) if isinstance(data, dict) else []
            return {str(a['Name']).lower() for a in apps if isinstance(a, dict) and a.get('Name')}
        except json.JSONDecodeError:
            pass
    list_res = run_cmd(['scoop', 'list'], ctx)
    names: set[str] = set()
    if list_res.ok:
        for line in list_res.stdout.splitlines():
            parts = line.split()
            if parts and parts[0].lower() not in {'name', '----', 'installed'}:
                names.add(parts[0].lower())
    return names


def _is_scoop_app_running(ctx: InstallContext, pkg: str) -> bool:
    names = _SCOOP_PROC_NAMES.get(pkg, (pkg,))
    joined = ', '.join(f"'{n}'" for n in names)
    ok, out, _ = _run_ps(ctx, f'@(Get-Process -Name @({joined}) -ErrorAction SilentlyContinue).Count')
    return ok and out.strip().isdigit() and int(out.strip()) > 0


def _update_scoop_service_package(ctx: InstallContext, pkg: str) -> None:
    if ctx.platform.is_admin:
        _run_ps(
            ctx,
            f"$svc = Get-Service -Name '{pkg}' -ErrorAction SilentlyContinue; "
            f"if ($svc -and $svc.Status -ne 'Stopped') {{ Stop-Service -Name '{pkg}' -Force -ErrorAction SilentlyContinue }}",
        )
        try:
            run_cmd(['scoop', 'update', pkg], ctx)
        finally:
            _run_ps(
                ctx,
                f"$svc = Get-Service -Name '{pkg}' -ErrorAction SilentlyContinue; "
                f"if ($svc -and $svc.StartType -ne 'Disabled') {{ Start-Service -Name '{pkg}' -ErrorAction SilentlyContinue }}",
            )
        return

    ok, status_out, _ = _run_ps(
        ctx, f"$s = Get-Service -Name '{pkg}' -ErrorAction SilentlyContinue; if ($s) {{ $s.Status }}"
    )
    if ok and status_out.strip() == 'Running':
        outdated_res = run_cmd(['scoop', 'status'], ctx)
        if pkg.lower() not in outdated_res.stdout.lower():
            return
        log_path = Path(tempfile.gettempdir()) / f'{pkg}-scoop-update.log'
        elevated_body = (
            f"& {{ Stop-Service -Name '{pkg}' -Force -ErrorAction SilentlyContinue; "
            f'try {{ scoop update {pkg} }} finally {{ '
            f"Start-Service -Name '{pkg}' -ErrorAction SilentlyContinue }} }} *>> '{log_path}'"
        )
        encoded = base64.b64encode(elevated_body.encode('utf-16-le')).decode('ascii')
        _run_ps(
            ctx,
            f"try {{ Start-Process -Verb RunAs -Wait powershell -ArgumentList '-NoProfile','-EncodedCommand','{encoded}' }} "
            f"catch {{ Write-Warning 'UAC cancelled for {pkg}; update manually as Administrator' }}",
            capture=False,
        )
    else:
        run_cmd(['scoop', 'update', pkg], ctx)


def _install_scoop_group(ctx: InstallContext, label: str, pkgs: tuple[str, ...], installed: set[str]) -> None:
    ctx.log(f'Installing {label}')
    for pkg in pkgs:
        if pkg.lower() in installed:
            if pkg in _SCOOP_SERVICES:
                _update_scoop_service_package(ctx, pkg)
            elif _is_scoop_app_running(ctx, pkg):
                if pkg == 'windows-terminal':
                    ctx.warn(
                        '  windows-terminal is running — close all WT windows and run `scoop update windows-terminal`'
                    )
                else:
                    ctx.log(f'  {pkg} is running — skipping update')
            else:
                result = run_cmd(['scoop', 'update', pkg], ctx)
                if not result.ok:
                    ctx.warn(f'Scoop update failed for {pkg} (exit {result.returncode})')
        else:
            result = run_cmd(['scoop', 'install', pkg], ctx, capture=False)
            if not result.ok or not (_scoop_root(ctx) / 'apps' / pkg / 'current').is_dir():
                ctx.warn(f'Scoop install did not complete for {pkg} (exit {result.returncode})')


def _find_msvc_bin_dir(ctx: InstallContext) -> Path | None:
    prog_x86 = Path(ctx.env.get('ProgramFiles(x86)') or r'C:\Program Files (x86)')
    vswhere = prog_x86 / 'Microsoft Visual Studio' / 'Installer' / 'vswhere.exe'
    if not vswhere.is_file():
        return None
    res = run_cmd(
        [
            str(vswhere),
            '-latest',
            '-products',
            '*',
            '-requires',
            'Microsoft.VisualStudio.Workload.VCTools',
            '-property',
            'installationPath',
        ],
        ctx,
    )
    vs_root = Path(res.stdout.strip().splitlines()[0]) if res.ok and res.stdout.strip() else None
    if not vs_root:
        return None
    msvc_root = vs_root / 'VC' / 'Tools' / 'MSVC'
    if not msvc_root.is_dir():
        return None
    versions = sorted((p for p in msvc_root.iterdir() if p.is_dir()), reverse=True)
    for ver_dir in versions:
        cand = ver_dir / 'bin' / 'Hostx64' / 'x64'
        if (cand / 'cl.exe').is_file():
            return cand
    return None


def _ensure_node_windows(ctx: InstallContext) -> None:
    if not cmd_exists('node', ctx):
        if ctx.platform.is_admin:
            if not cmd_exists('choco', ctx):
                ctx.log('Installing Chocolatey')
                _run_ps(
                    ctx,
                    "Invoke-RestMethod 'https://community.chocolatey.org/install.ps1' | Invoke-Expression",
                    capture=False,
                )
            if cmd_exists('choco', ctx):
                ctx.log('Installing Node.js via Chocolatey')
                if run_cmd(
                    ['choco', 'install', 'nodejs', '--version=24.18.0', '-y', '--no-progress', '--no-color'], ctx
                ).ok:
                    choco_bin = Path(ctx.env.get('ProgramData') or r'C:\ProgramData') / 'chocolatey' / 'bin'
                    prepend_path(ctx, choco_bin, require_exists=True)
        if not cmd_exists('node', ctx):
            ctx.log('Installing Node.js via Scoop (fallback)')
            run_cmd(['scoop', 'install', 'nodejs-lts'], ctx)
    else:
        ver = run_cmd(['node', '-v'], ctx).stdout.strip()
        ctx.log(f'Node.js already installed: {ver}')

    if not cmd_exists('npm', ctx):
        prepend_path(ctx, _scoop_root(ctx) / 'shims', require_exists=True)


# ---------------------------------------------------------------------------
# winget, ego lite, DeepSeek Harness Desktop, Tailscale, VS Build Tools
# ---------------------------------------------------------------------------


def _install_winget_apps(ctx: InstallContext) -> None:
    if not cmd_exists('winget', ctx):
        ctx.warn('winget not on PATH — skipping winget apps')
        return
    ctx.log('Installing winget apps')
    for app_id in _WINGET_APPS:
        check = run_cmd(['winget', 'list', '--id', app_id, '--source', 'winget', '--accept-source-agreements'], ctx)
        if check.ok and app_id in check.stdout:
            continue
        run_cmd(
            [
                'winget',
                'install',
                '--id',
                app_id,
                '--source',
                'winget',
                '--silent',
                '--accept-package-agreements',
                '--accept-source-agreements',
            ],
            ctx,
            capture=False,
        )


def install_ego_lite_windows(ctx: InstallContext) -> None:
    """Install/verify ego lite on Windows x64 and mirror the ego-browser skill."""
    ctx.log('Installing/checking ego lite')
    if cmd_exists('ego-browser', ctx):
        if run_cmd(['ego-browser', 'nodejs', '-e', "console.log('ego-browser ready')"], ctx).ok:
            if not run_cmd(['ego-browser', 'skill'], ctx).ok:
                ctx.warn('  ego-browser skill failed; update ego lite from https://lite.ego.app/')
        else:
            ctx.warn('  ego-browser runtime check failed')
        mirror_ego_browser_skill(ctx)
        return

    ps_check = (
        "$hives = @('HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*', "
        "'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*', "
        "'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'); "
        '$hit = Get-ItemProperty $hives -ErrorAction SilentlyContinue | Where-Object { '
        "$_.PSObject.Properties['DisplayName'] -and $_.DisplayName -match '^ego[ -]?(lite|\\(lite\\))' } | Select-Object -First 1; "
        "if ($hit) { Write-Output 'INSTALLED' }"
    )
    ok, out, _ = _run_ps(ctx, ps_check)
    if ok and 'INSTALLED' in out:
        ctx.log('  ego lite is installed. Finish GUI onboarding, open a new terminal, and run `ego-browser skill`.')
        mirror_ego_browser_skill(ctx)
        return

    if ctx.platform.arch != 'x64':
        ctx.warn('  ego lite Windows installer is x64-only (https://lite.ego.app/)')
        return

    ctx.log('Downloading ego lite (Windows x64)')
    installer = Path(tempfile.gettempdir()) / f'ego-lite-{os.getpid()}.exe'
    try:
        http_download('https://cdn.ego.app/setup/windows/x64/egoliteSetup.exe', installer, timeout=180, env=ctx.env)
        sig_ok, sig_out, _ = _run_ps(ctx, f"(Get-AuthenticodeSignature -LiteralPath '{installer}').Status")
        if not (sig_ok and sig_out.strip() == 'Valid'):
            ctx.warn(f'  ego lite installation failed: Authenticode signature invalid ({sig_out.strip()})')
            return
        res = run_cmd([str(installer)], ctx, capture=False)
        if not res.ok:
            ctx.warn(f'  ego lite installation failed: installer exited with {res.returncode}')
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  ego lite installation failed: {exc}')
    finally:
        installer.unlink(missing_ok=True)
    mirror_ego_browser_skill(ctx)


def _get_dsh_desktop_windows_record(ctx: InstallContext) -> tuple[str, str]:
    """Return (DisplayVersion, InstallLocation) for DeepSeek Harness Desktop from HKCU."""
    ps = (
        "$r = Get-ItemProperty 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*' "
        '-ErrorAction SilentlyContinue | Where-Object { '
        "$_.PSObject.Properties['DisplayName'] -and ($_.DisplayName -eq 'DeepSeek Harness' -or $_.DisplayName -like 'DeepSeek Harness *') "
        '} | Select-Object -First 1; '
        'if ($r) { @{ version = [string]$r.DisplayVersion; location = [string]$r.InstallLocation } | ConvertTo-Json -Compress }'
    )
    ok, out, _ = _run_ps(ctx, ps)
    if ok and out.strip():
        try:
            data = json.loads(out.strip())
            if isinstance(data, dict):
                return str(data.get('version', '')), str(data.get('location', ''))
        except json.JSONDecodeError:
            pass
    return '', ''


def _install_dsh_desktop_windows(ctx: InstallContext) -> str | None:
    """Install/update DeepSeek Harness Desktop on Windows x64 and return bundled dsh.cmd path."""
    ctx.log('Installing/updating DeepSeek Harness Desktop')
    if ctx.platform.arch == 'x64':
        try:
            feed = http_get_text(
                'https://download.deepseek.com/dsh-desk/feeds/win-x64/nightly.yml', timeout=30, env=ctx.env
            )
            ver_m = re.search(r'(?m)^version:\s*([^\r\n]+)', feed)
            url_m = re.search(
                r'(?m)^path:\s*>-\r?\n[ \t]+(https://download\.deepseek\.com/dsh-desk/bin/win-x64/[^\r\n ]+\.exe)\r?$',
                feed,
            )
            sha_m = re.search(r'(?m)^sha512:\s*>-\r?\n[ \t]+([A-Za-z0-9+/=]+)\r?$', feed)
            version = ver_m.group(1).strip() if ver_m else ''
            url = url_m.group(1).strip() if url_m else ''
            checksum = sha_m.group(1).strip() if sha_m else ''

            if version and url and checksum:
                installed_ver, _ = _get_dsh_desktop_windows_record(ctx)
                needs_install = not installed_ver or semver_lt(installed_ver, version)
                if needs_install:
                    ok_p, proc_out, _ = _run_ps(
                        ctx, "@(Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue).Count"
                    )
                    if ok_p and proc_out.strip().isdigit() and int(proc_out.strip()) > 0:
                        ctx.warn('  Quit DeepSeek Harness Desktop before updating, then re-run this script')
                    else:
                        ctx.log(f'Downloading DeepSeek Harness Desktop {version}')
                        installer = Path(tempfile.gettempdir()) / f'deepseek-harness-{os.getpid()}.exe'
                        try:
                            http_download(url, installer, timeout=300, env=ctx.env)
                            if sha512_base64_file(installer) != checksum:
                                ctx.warn('  DeepSeek Harness Desktop SHA-512 mismatch')
                            else:
                                res = run_cmd([str(installer), '/S'], ctx)
                                if not res.ok:
                                    ctx.warn(f'  DeepSeek Harness Desktop installer exited with {res.returncode}')
                        finally:
                            installer.unlink(missing_ok=True)
                else:
                    ctx.log(f'  DeepSeek Harness Desktop @ {installed_ver} is up to date')
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  DeepSeek Harness Desktop check/install failed: {exc}')

    _, install_loc = _get_dsh_desktop_windows_record(ctx)
    candidates = [Path(install_loc)] if install_loc else []
    candidates.append(ctx.local_app_data / 'Programs' / 'DeepSeek Harness')
    for root in candidates:
        dsh_cmd = root / 'resources' / 'runtime' / 'cli' / 'bin' / 'dsh.cmd'
        if dsh_cmd.is_file():
            return str(dsh_cmd)
    return None


def _ensure_tailscale_windows(ctx: InstallContext) -> None:
    ts_exe = which('tailscale', ctx)
    if not ts_exe:
        default_ts = Path(ctx.env.get('ProgramFiles') or r'C:\Program Files') / 'Tailscale' / 'tailscale.exe'
        if default_ts.is_file():
            ts_exe = str(default_ts)
    if not ts_exe:
        return
    _run_ps(
        ctx,
        "foreach ($n in @('Tailscale','tailscaled')) { "
        '$s = Get-Service -Name $n -ErrorAction SilentlyContinue; '
        "if ($s -and $s.Status -ne 'Running') { Start-Service -Name $n -ErrorAction SilentlyContinue; break } }",
    )
    if not run_cmd([ts_exe, 'status'], ctx).ok:
        run_cmd([ts_exe, 'up'], ctx, capture=False)


def _ensure_vs_build_tools(ctx: InstallContext) -> None:
    if _find_msvc_bin_dir(ctx) is not None:
        ctx.log('Visual Studio Build Tools already installed')
        return
    ctx.log('Installing Visual Studio Build Tools (C++ workloads)')
    bootstrapper = Path(tempfile.gettempdir()) / 'vs_BuildTools.exe'
    try:
        http_download('https://aka.ms/vs/17/release/vs_BuildTools.exe', bootstrapper, timeout=180, env=ctx.env)
        res = run_cmd(
            [
                str(bootstrapper),
                '--quiet',
                '--wait',
                '--norestart',
                '--nocache',
                '--add',
                'Microsoft.VisualStudio.Workload.VCTools',
                '--add',
                'Microsoft.VisualStudio.Component.VC.Tools.x86.x64',
                '--add',
                'Microsoft.VisualStudio.Component.Windows11SDK.22621',
                '--includeRecommended',
            ],
            ctx,
            capture=False,
        )
        if res.returncode not in {0, 3010}:
            ctx.warn(f'  VS Build Tools exited with code {res.returncode}')
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  VS Build Tools install failed: {exc}')
    finally:
        bootstrapper.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# psmux, PowerShell modules, $PROFILE, Claude defaultShell, Developer Mode, .wslconfig
# ---------------------------------------------------------------------------


def _install_or_upgrade_psmux(ctx: InstallContext) -> None:
    if not cmd_exists('cargo', ctx):
        return
    target = _PSMUX_MIN_FLOOR
    try:
        crate_meta = http_get_json(
            'https://crates.io/api/v1/crates/psmux',
            timeout=20,
            headers={'User-Agent': 'dotfiles-install-windows'},
            env=ctx.env,
        )
        crate = crate_meta.get('crate', {}) if isinstance(crate_meta, dict) else {}
        cand = str(crate.get('max_stable_version') or '')
        if not cand:
            raw_max = str(crate.get('max_version') or '')
            if raw_max and '-' not in raw_max:
                cand = raw_max
        if cand and compare_versions(cand, target) == 1:
            target = cand
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        pass

    installed = ''
    if cmd_exists('psmux', ctx):
        res = run_cmd(['psmux', '-V'], ctx)
        match = _PSMUX_VER_RE.search(res.stdout) if res.ok else None
        installed = match.group(1) if match else ''

    if not installed:
        ctx.log(f'Installing psmux (target >= {target})')
        run_cmd(['cargo', 'install', 'psmux'], ctx, capture=False)
    elif semver_lt(installed, target):
        ctx.log(f'Upgrading psmux: {installed} -> {target}')
        run_cmd(['cargo', 'install', 'psmux', '--force'], ctx, capture=False)


def _install_powershell_modules_and_profile(ctx: InstallContext) -> None:
    ctx.log('Installing PowerShell modules from PSGallery')
    mod_list = ', '.join(f"'{m}'" for m in _PS_MODULES)
    ps = (
        f'$missing = @(@({mod_list}) | Where-Object {{ -not (Get-Module -ListAvailable -Name $_) }}); '
        'if ($missing.Count -gt 0) { '
        '[Net.ServicePointManager]::SecurityProtocol = '
        '[Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12; '
        "if (-not (Get-PackageProvider -Name NuGet -ListAvailable -ErrorAction SilentlyContinue | Where-Object { $_.Version -ge [version]'2.8.5.201' })) { "
        'Install-PackageProvider -Name NuGet -MinimumVersion 2.8.5.201 -Scope CurrentUser -Force -ForceBootstrap -ErrorAction SilentlyContinue | Out-Null }; '
        "if ((Get-PSRepository -Name PSGallery -ErrorAction SilentlyContinue).InstallationPolicy -ne 'Trusted') { "
        'Set-PSRepository -Name PSGallery -InstallationPolicy Trusted -ErrorAction SilentlyContinue }; '
        'foreach ($m in $missing) { '
        'Install-Module -Name $m -Scope CurrentUser -Force -AllowClobber -ErrorAction Continue } }'
    )
    for shell_name in ('powershell', 'pwsh'):
        if not cmd_exists(shell_name, ctx):
            continue
        run_cmd(
            [shell_name, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', ps],
            ctx,
            capture=False,
        )

    dotfiles_profile = ctx.dotfiles_dir / 'windows' / 'powershell' / 'Microsoft.PowerShell_profile.ps1'
    if not dotfiles_profile.is_file():
        return
    ctx.log('Wiring $PROFILE -> dotfiles powershell profile')
    dot_line = f'. "{dotfiles_profile}"'
    for shell_name in ('powershell', 'pwsh'):
        if not cmd_exists(shell_name, ctx):
            continue
        res = run_cmd([shell_name, '-NoProfile', '-Command', 'Write-Output $PROFILE.CurrentUserCurrentHost'], ctx)
        profile_str = res.stdout.strip() if res.ok else ''
        if not profile_str:
            continue
        profile_path = Path(profile_str)
        existing = profile_path.read_text(encoding='utf-8-sig', errors='replace') if profile_path.is_file() else ''
        if str(dotfiles_profile) not in existing:
            profile_path.parent.mkdir(parents=True, exist_ok=True)
            prefix = '\n' if (existing and not existing.endswith('\n')) else ''
            with profile_path.open('a', encoding='utf-8', newline='\n') as handle:
                handle.write(f'{prefix}{dot_line}\n')


def _configure_claude_default_shell_windows(ctx: InstallContext) -> None:
    shell_path = which('pwsh', ctx) or which('powershell', ctx)
    if not shell_path:
        return
    ctx.log('Configuring Claude Code defaultShell -> PowerShell')
    settings_local = ctx.home / '.claude' / 'settings.local.json'
    doc: dict[str, object] = {}
    if settings_local.is_file():
        try:
            parsed = json.loads(settings_local.read_text(encoding='utf-8-sig'))
            if isinstance(parsed, dict):
                doc = parsed
        except (OSError, json.JSONDecodeError):
            doc = {}
    if doc.get('defaultShell') != shell_path:
        doc['defaultShell'] = shell_path
        settings_local.parent.mkdir(parents=True, exist_ok=True)
        settings_local.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')


def _finalize_windows_omp_and_legacy_cleanup(ctx: InstallContext) -> None:
    omp_exe = ctx.omp_install_dir / 'omp.exe'
    if omp_exe.is_file() and run_cmd([str(omp_exe), '--version'], ctx).ok:
        prepend_path(ctx, ctx.omp_install_dir)
        _update_user_path(ctx, ctx.omp_install_dir, prepend=True)
        bun_dirs = [ctx.home / '.bun' / 'bin']
        if ctx.env.get('BUN_INSTALL'):
            bun_dirs.append(Path(ctx.env['BUN_INSTALL']) / 'bin')
        for bun_dir in bun_dirs:
            if not bun_dir.is_dir():
                continue
            for name in ('omp.exe', 'omp.bunx', 'omp.cmd', 'omp.ps1'):
                (bun_dir / name).unlink(missing_ok=True)


def _enable_developer_mode(ctx: InstallContext) -> None:
    ok, out, _ = _run_ps(
        ctx,
        "(Get-ItemProperty -Path 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\AppModelUnlock' "
        '-Name AllowDevelopmentWithoutDevLicense -ErrorAction SilentlyContinue).AllowDevelopmentWithoutDevLicense',
    )
    if ok and out.strip() == '1':
        ctx.log('Developer Mode already enabled')
        return
    if ctx.platform.is_admin:
        ctx.log('Enabling Developer Mode (for symlink permission)')
        _run_ps(
            ctx,
            "$k = 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\AppModelUnlock'; "
            'if (-not (Test-Path $k)) { New-Item -Path $k -Force | Out-Null }; '
            'Set-ItemProperty -Path $k -Name AllowDevelopmentWithoutDevLicense -Type DWord -Value 1',
        )
    else:
        ctx.warn('Developer Mode is not enabled (run elevated or enable in Settings -> System -> For developers)')


def _ensure_windows_dotter_local_toml(ctx: InstallContext) -> None:
    local_toml = ctx.dotfiles_dir / '.dotter' / 'local.toml'
    herdr_line = 'herdr_shell = "pwsh.exe"'
    if not local_toml.is_file():
        ctx.log('Creating .dotter/local.toml (packages: common + windows)')
        local_toml.write_text(f'packages = [ "common", "windows" ]\n\n[variables]\n{herdr_line}\n', encoding='utf-8')
        return
    content = local_toml.read_text(encoding='utf-8-sig')
    if re.search(r'(?m)^\s*herdr_shell\s*=', content):
        ctx.log('.dotter/local.toml already has herdr_shell')
        return
    if re.search(r'(?m)^\s*\[variables\]\s*$', content):
        updated = re.sub(r'(?m)(^\s*\[variables\]\s*$)', rf'\1\n{herdr_line}', content, count=1)
    else:
        sep = '\n' if content.endswith('\n') else '\n\n'
        updated = f'{content}{sep}[variables]\n{herdr_line}\n'
    local_toml.write_text(updated, encoding='utf-8')
    ctx.log('Added herdr_shell = "pwsh.exe" to .dotter/local.toml')


def _deploy_store_windows_terminal_settings(ctx: InstallContext) -> None:
    """Copy windows/terminal/settings.json into Store/MSIX Windows Terminal LocalState.

    dotter maps the single source file to Scoop's WT path; Windows 11's native
    WindowsApps wt.exe reads the MSIX package's LocalState/settings.json instead
    (and AppContainer processes should receive a real file rather than a
    cross-volume symlink).
    """
    src = ctx.dotfiles_dir / 'windows' / 'terminal' / 'settings.json'
    if not src.is_file():
        return
    local_app_data = Path(os.environ.get('LOCALAPPDATA') or (ctx.home / 'AppData' / 'Local'))
    packages_dir = local_app_data / 'Packages'
    for pkg_name in (
        'Microsoft.WindowsTerminal_8wekyb3d8bbwe',
        'Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe',
    ):
        local_state = packages_dir / pkg_name / 'LocalState'
        if not local_state.is_dir():
            continue
        dst = local_state / 'settings.json'
        is_link = False
        if dst.exists() or dst.is_symlink():
            st = os.lstat(dst)
            reparse = getattr(st, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
            is_link = stat.S_ISLNK(st.st_mode) or bool(reparse)
        needs_copy = not dst.exists() or is_link or sha256_file(src) != sha256_file(dst)
        if not needs_copy:
            ctx.log(f'Store Windows Terminal settings already up to date ({pkg_name})')
            continue
        if is_link:
            dst.unlink(missing_ok=True)
        ctx.log(f'Deploying Store Windows Terminal settings (real copy) -> {dst}')
        shutil.copy2(src, dst)


def _deploy_wslconfig_real_copy(ctx: InstallContext) -> None:
    src = ctx.dotfiles_dir / 'windows' / 'wsl' / '.wslconfig'
    dst = ctx.home / '.wslconfig'
    if not src.is_file():
        return
    is_link = False
    if dst.exists() or dst.is_symlink():
        st = os.lstat(dst)
        reparse = getattr(st, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
        is_link = stat.S_ISLNK(st.st_mode) or bool(reparse)
    needs_copy = not dst.exists() or is_link or sha256_file(src) != sha256_file(dst)
    if not needs_copy:
        ctx.log('~/.wslconfig already up to date (real file)')
        return
    if is_link:
        ctx.log('Replacing symlinked ~/.wslconfig with a real copy (WSL cannot read it across volumes)')
        dst.unlink(missing_ok=True)
    else:
        ctx.log('Deploying ~/.wslconfig (real copy)')
    shutil.copy2(src, dst)
    ctx.warn('  Run `wsl --shutdown` for ~/.wslconfig changes to take effect.')


def _configure_windows_env_and_paths(ctx: InstallContext) -> None:
    ctx.log('Setting user environment variables')
    _set_user_env_var(ctx, 'XDG_CONFIG_HOME', str(ctx.home / '.config'))
    _set_user_env_var(ctx, 'YAZI_CONFIG_HOME', str(ctx.home / '.config' / 'yazi'))
    persist_proxy = bool(ctx.proxy_url) and ctx.env.get('HTTPS_PROXY') == ctx.proxy_url
    if persist_proxy:
        for var in ('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY'):
            _set_user_env_var(ctx, var, ctx.proxy_url)

    configure_git_global(ctx, probe_proxy=False, force_proxy=persist_proxy, longpaths=True)
    configure_ssh_github_443(ctx)

    if ctx.cargo_bin.is_dir():
        _update_user_path(ctx, ctx.cargo_bin, prepend=False)
    _update_user_path(ctx, ctx.app_data / 'npm', prepend=False)
    win_bin = ctx.dotfiles_dir / 'windows' / 'bin'
    if win_bin.is_dir():
        _update_user_path(ctx, win_bin, prepend=False)


def _setup_windows_compiler_and_vscode(ctx: InstallContext) -> None:
    if not cmd_exists('code', ctx):
        ctx.log('Installing VS Code via Scoop')
        run_cmd(['scoop', 'install', 'vscode'], ctx)

    msvc_dir = _find_msvc_bin_dir(ctx)
    if msvc_dir is not None:
        ctx.log(f'VS toolchain: cl.exe + link.exe found at {msvc_dir}')
        prepend_path(ctx, msvc_dir)
    else:
        ctx.log('Installing gcc (MinGW) via Scoop — VS Build Tools not detected')
        run_cmd(['scoop', 'install', 'gcc'], ctx)
        gcc_exe = _scoop_root(ctx) / 'apps' / 'gcc' / 'current' / 'bin' / 'gcc.exe'
        if gcc_exe.is_file():
            run_cmd(['scoop', 'shim', 'add', 'gcc', str(gcc_exe)], ctx)


def run_windows_install(ctx: InstallContext) -> int:
    """Execute the full Windows host bootstrap workflow."""
    _ensure_scoop_and_git(ctx)
    installed_scoop = _installed_scoop_apps(ctx)
    _install_scoop_group(ctx, 'tools', _SCOOP_TOOLS, installed_scoop)
    _install_scoop_group(ctx, 'languages', _SCOOP_LANGUAGES, installed_scoop)
    _install_scoop_group(ctx, 'dependencies', _SCOOP_DEPS, installed_scoop)
    prepend_path(ctx, _scoop_root(ctx) / 'shims', require_exists=True)

    _setup_windows_compiler_and_vscode(ctx)
    _ensure_node_windows(ctx)

    scoopfile = ctx.dotfiles_dir / 'scoopfile.json'
    if scoopfile.is_file():
        ctx.log(f'Importing extras from {scoopfile}')
        run_cmd(['scoop', 'import', str(scoopfile)], ctx)

    _install_winget_apps(ctx)
    install_ego_lite_windows(ctx)
    desktop_dsh = _install_dsh_desktop_windows(ctx)
    _ensure_tailscale_windows(ctx)
    _ensure_vs_build_tools(ctx)

    install_rust_toolchain(ctx)
    install_cargo_tools(ctx, _WINDOWS_CARGO_TOOLS)
    _install_or_upgrade_psmux(ctx)

    _install_powershell_modules_and_profile(ctx)
    install_uv_and_tools(ctx)
    _configure_claude_default_shell_windows(ctx)

    install_all_agent_ecosystem(ctx, desktop_dsh_command=desktop_dsh)
    _finalize_windows_omp_and_legacy_cleanup(ctx)
    _update_user_path(ctx, ctx.local_bin, prepend=True)

    _configure_windows_env_and_paths(ctx)
    _enable_developer_mode(ctx)
    _ensure_windows_dotter_local_toml(ctx)
    deploy_dotter(ctx, fatal=False)
    _deploy_wslconfig_real_copy(ctx)
    _deploy_store_windows_terminal_settings(ctx)

    wt_settings = _scoop_root(ctx) / 'apps' / 'windows-terminal' / 'current' / 'settings'
    if wt_settings.parent.is_dir():
        wt_settings.mkdir(parents=True, exist_ok=True)

    win_bin = ctx.dotfiles_dir / 'windows' / 'bin'
    if (win_bin / 'winutil.bat').is_file():
        ctx.log('WinUtil launcher available on PATH')
    else:
        ctx.warn(f'WinUtil launcher missing at {win_bin / "winutil.bat"}')

    ctx.log('Done. Open a new terminal to pick up the environment.')
    ctx.log('Next: install WSL with `wsl --install`, open Ubuntu, then run `python3 install.py` inside WSL.')
    return 0
