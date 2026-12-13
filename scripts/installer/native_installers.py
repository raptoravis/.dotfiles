"""Native binary installers (Claude Code, OMP, Grok, OpenCode Windows, Go tools, herdr, agy)."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import zipfile
from pathlib import Path

from .context import InstallContext
from .semver import (
    compare_loose_versions,
    compare_versions,
    extract_grok_version,
    parse_grok_version,
    parse_native_version,
)
from .shell import (
    cmd_exists,
    http_download,
    http_get_json,
    http_get_text,
    http_head_final_url,
    preferred_powershell,
    prepend_path,
    run_cmd,
    sha256_file,
    which,
)


_HEX64_RE = re.compile(r'^[0-9a-fA-F]{64}$')
_POS_INT_RE = re.compile(r'^[1-9][0-9]*$')
_OPENCODE_URL_RE = re.compile(r'^https://opencode\.ai/files/bin/(2\.[0-9]+\.[0-9]+)/opencode-windows-(x64|arm64)\.zip$')
_OPENCODE_VER_PREFIX_RE = re.compile(r'^(?:opencode\s+)?v?')
_GROK_CHANNELS = frozenset({'stable', 'alpha', 'enterprise'})


def _run_ps1_url(ctx: InstallContext, url: str, extra_args: list[str], prefix: str) -> bool:
    tmp_file = Path(tempfile.gettempdir()) / f'{prefix}-{os.getpid()}-{time.time_ns()}.ps1'
    try:
        http_download(url, tmp_file, timeout=60, env=ctx.env)
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  failed downloading {url}: {exc}')
        tmp_file.unlink(missing_ok=True)
        return False
    try:
        res = run_cmd(
            [preferred_powershell(ctx), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(tmp_file), *extra_args],
            ctx,
            capture=False,
        )
        return res.ok
    finally:
        tmp_file.unlink(missing_ok=True)


def _run_sh_url(ctx: InstallContext, url: str, extra_args: list[str], *, shell_bin: str = 'bash') -> bool:
    try:
        script = http_get_text(url, timeout=60, env=ctx.env)
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  failed downloading {url}: {exc}')
        return False
    argv = [shell_bin, '-s', '--', *extra_args] if extra_args else [shell_bin]
    res = run_cmd(argv, ctx, input_text=script, capture=False)
    return res.ok


# ---------------------------------------------------------------------------
# Claude Code native installer
# ---------------------------------------------------------------------------


def _inspect_legacy_claude_npm(ctx: InstallContext) -> Path | None:
    if not cmd_exists('npm', ctx):
        return None
    root_res = run_cmd(['npm', 'root', '-g'], ctx)
    root_str = root_res.stdout.strip().splitlines()[-1].strip() if root_res.stdout.strip() else ''
    if not root_res.ok or not root_str or not Path(root_str).is_absolute() or not Path(root_str).is_dir():
        return None
    candidate = Path(root_str) / '@anthropic-ai' / 'claude-code'
    if not candidate.is_dir():
        return None
    try:
        pkg_json = json.loads((candidate / 'package.json').read_text(encoding='utf-8-sig'))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        isinstance(pkg_json, dict)
        and pkg_json.get('name') == '@anthropic-ai/claude-code'
        and isinstance(pkg_json.get('version'), str)
        and parse_native_version(pkg_json['version']) is not None
    ):
        return candidate
    return None


def _launcher_in_legacy(launcher: Path, legacy_package: Path | None) -> bool:
    if legacy_package is None or not (launcher.exists() or launcher.is_symlink()):
        return False
    try:
        real_launcher = os.path.realpath(str(launcher))
        real_legacy = os.path.realpath(str(legacy_package))
        return os.path.commonpath([real_launcher, real_legacy]) == real_legacy
    except (OSError, ValueError):
        return False


def _validate_claude_manifest(manifest: object, platform_tag: str) -> bool:
    if not isinstance(manifest, dict):
        return False
    platforms = manifest.get('platforms')
    if not isinstance(platforms, dict):
        return False
    entry = platforms.get(platform_tag)
    if not isinstance(entry, dict):
        return False
    checksum = str(entry.get('checksum', ''))
    binary = str(entry.get('binary', ''))
    size = str(entry.get('size', ''))
    return bool(_HEX64_RE.match(checksum) and binary and _POS_INT_RE.match(size))


def _restore_claude_launcher(launcher: Path, backup: Path | None, symlink_target: str | None) -> None:
    if backup is not None and backup.exists():
        if not launcher.exists() and not launcher.is_symlink():
            launcher.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, launcher)
        backup.unlink(missing_ok=True)
    if symlink_target is None:
        return
    target_path = Path(symlink_target)
    resolved = target_path if target_path.is_absolute() else (launcher.parent / target_path)
    if not resolved.is_file():
        return
    if not launcher.exists() and not launcher.is_symlink():
        launcher.symlink_to(symlink_target)
    elif launcher.is_symlink() and str(launcher.readlink()) != symlink_target:
        launcher.unlink()
        launcher.symlink_to(symlink_target)


def _retire_legacy_claude_packages(ctx: InstallContext, launcher: Path) -> None:
    backup: Path | None = None
    symlink_target: str | None = str(launcher.readlink()) if launcher.is_symlink() else None

    def _backup_launcher() -> None:
        nonlocal backup
        if backup is None and not symlink_target and launcher.is_file():
            fd, tmp_name = tempfile.mkstemp(prefix='claude-launcher-')
            os.close(fd)
            backup = Path(tmp_name)
            shutil.copy2(launcher, backup)

    try:
        if cmd_exists('npm', ctx):
            current_legacy = _inspect_legacy_claude_npm(ctx)
            if current_legacy is not None:
                if _launcher_in_legacy(launcher, current_legacy):
                    ctx.warn('Claude: launcher still belongs to legacy npm package; preserving npm copy')
                else:
                    _backup_launcher()
                    if not run_cmd(['npm', 'uninstall', '-g', '@anthropic-ai/claude-code'], ctx).ok:
                        ctx.warn('Claude: cannot retire legacy npm package; preserving existing files')
        if not ctx.platform.is_windows and cmd_exists('brew', ctx):
            for cask in ('claude-code', 'claude-code@latest'):
                if run_cmd(['brew', 'list', '--cask', cask], ctx).ok:
                    _backup_launcher()
                    run_cmd(['brew', 'uninstall', '--cask', cask], ctx)
    finally:
        _restore_claude_launcher(launcher, backup, symlink_target)


def _resolve_claude_target(ctx: InstallContext, target: str | None) -> str | None:
    resolved = target or ctx.env.get('CLAUDE_TARGET') or 'latest'
    if resolved in {'latest', 'stable'}:
        try:
            resolved = http_get_text(
                f'https://downloads.claude.ai/claude-code-releases/{resolved}', timeout=30, env=ctx.env
            ).strip()
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'Claude: release channel unavailable; skipping install: {exc}')
            return None
    if parse_native_version(resolved) != resolved:
        ctx.warn(f'Claude: invalid target version {resolved!r}; skipping install')
        return None
    return resolved


def _decide_claude_install(
    ctx: InstallContext, launcher: Path, resolved_target: str, legacy_owned: bool
) -> tuple[bool, str] | None:
    if not (launcher.exists() or launcher.is_symlink()):
        return True, resolved_target
    ver_res = run_cmd([str(launcher), '--version'], ctx)
    installed = parse_native_version(ver_res.stdout.strip()) if ver_res.ok else None
    if not installed:
        ctx.warn('Claude: installed version unknown; skipping install')
        return None
    ordering = compare_versions(installed, resolved_target)
    if ordering is None:
        ctx.warn('Claude: version comparison failed; skipping install')
        return None
    needs_install = ordering < 0 or legacy_owned
    adjusted_target = installed if (legacy_owned and ordering == 1) else resolved_target
    return needs_install, adjusted_target


def _fetch_and_validate_claude_manifest(ctx: InstallContext, target: str, platform_tag: str) -> bool:
    try:
        manifest = http_get_json(
            f'https://downloads.claude.ai/claude-code-releases/{target}/manifest.json', timeout=30, env=ctx.env
        )
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        ctx.warn(f'Claude: manifest unavailable or invalid; skipping install: {exc}')
        return False
    if not _validate_claude_manifest(manifest, platform_tag):
        ctx.warn(f'Claude: manifest invalid for {platform_tag}; skipping install')
        return False
    return True


def _install_claude_windows(ctx: InstallContext, target: str) -> bool:
    """Run the official verified bootstrap binary using the shared download transport."""
    bootstrap = _resolve_claude_target(ctx, 'latest')
    if bootstrap is None:
        return False
    platform_tag = ctx.platform.native_platform_tag
    base = f'https://downloads.claude.ai/claude-code-releases/{bootstrap}'
    try:
        manifest = http_get_json(f'{base}/manifest.json', timeout=30, env=ctx.env)
        if not _validate_claude_manifest(manifest, platform_tag):
            ctx.warn(f'Claude: bootstrap manifest invalid for {platform_tag}')
            return False
        entry = manifest['platforms'][platform_tag]
        with tempfile.TemporaryDirectory(prefix='claude-install-') as tmp:
            binary = Path(tmp) / 'claude.exe'
            http_download(f'{base}/{platform_tag}/claude.exe', binary, env=ctx.env)
            if binary.stat().st_size != int(entry['size']) or sha256_file(binary).lower() != entry['checksum'].lower():
                ctx.warn('Claude: bootstrap binary checksum or size mismatch')
                return False
            return run_cmd([str(binary), 'install', target], ctx, capture=False).ok
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        ctx.warn(f'Claude: Windows bootstrap failed: {exc}')
        return False


def install_claude_native(ctx: InstallContext, target: str | None = None) -> bool:
    """Install or update Claude Code via official native installer and retire legacy npm/brew copies."""
    platform_tag = ctx.platform.native_platform_tag
    if not platform_tag:
        ctx.warn('Claude: unsupported platform/architecture; skipping install')
        return True

    resolved_target = _resolve_claude_target(ctx, target)
    if resolved_target is None:
        return True

    launcher = ctx.local_bin / ('claude.exe' if ctx.platform.is_windows else 'claude')
    legacy_package = _inspect_legacy_claude_npm(ctx) if not ctx.platform.is_windows else None
    legacy_owned = _launcher_in_legacy(launcher, legacy_package)

    plan = _decide_claude_install(ctx, launcher, resolved_target, legacy_owned)
    if plan is None:
        return True
    needs_install, resolved_target = plan

    if not _fetch_and_validate_claude_manifest(ctx, resolved_target, platform_tag):
        return True

    if needs_install:
        ok = (
            _install_claude_windows(ctx, resolved_target)
            if ctx.platform.is_windows
            else _run_sh_url(ctx, 'https://claude.ai/install.sh', [resolved_target])
        )
        if not ok:
            ctx.warn('Claude: native installer failed')
            return False

    if not run_cmd([str(launcher), '--version'], ctx).ok:
        ctx.warn('Claude: native executable validation failed')
        return False

    if legacy_owned and _launcher_in_legacy(launcher, legacy_package):
        ctx.warn('Claude: installer left the launcher inside the legacy npm package; preserving npm copy')
        return True

    _retire_legacy_claude_packages(ctx, launcher)
    return run_cmd([str(launcher), '--version'], ctx).ok


# ---------------------------------------------------------------------------
# OMP native installer
# ---------------------------------------------------------------------------


def _omp_platform_target(ctx: InstallContext) -> str | None:
    arch = 'x86_64' if ctx.platform.arch == 'x64' else ('arm64' if ctx.platform.arch == 'arm64' else None)
    if not arch:
        return None
    if ctx.platform.is_windows:
        return f'windows-{arch}'
    if ctx.platform.is_mac:
        return f'macos-{arch}'
    if ctx.platform.is_linux:
        return f'linux-musl-{arch}' if ctx.platform.is_musl else f'linux-{arch}'
    return None


def install_omp_native(ctx: InstallContext) -> bool:
    """Install or update OMP native binary with pinned release metadata validation."""
    target = _omp_platform_target(ctx)
    if not target:
        ctx.warn('OMP: unsupported architecture; skipping install')
        return True

    base = (ctx.env.get('PI_BUILD_URL') or 'https://build.stencil.so').rstrip('/')
    try:
        meta = http_get_json(f'{base}/api/products/omp/latest/{target}?channel=stable', timeout=30, env=ctx.env)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        ctx.warn(f'OMP: metadata unavailable or invalid; skipping install: {exc}')
        return True

    build = meta.get('build') if isinstance(meta, dict) else None
    file_info = meta.get('file') if isinstance(meta, dict) else None
    download = meta.get('download') if isinstance(meta, dict) else None
    raw_ver = str(build.get('version', '')) if isinstance(build, dict) else ''
    version = raw_ver.lstrip('v')
    sha256 = str(file_info.get('sha256', '')) if isinstance(file_info, dict) else ''
    file_name = str(file_info.get('name', '')) if isinstance(file_info, dict) else ''

    if (
        parse_native_version(version) != version
        or not _HEX64_RE.match(sha256)
        or not file_name
        or not isinstance(download, str)
        or not download.startswith('https://')
    ):
        ctx.warn('OMP: metadata validation failed; skipping install')
        return True

    exe = ctx.omp_install_dir / ('omp.exe' if ctx.platform.is_windows else 'omp')
    if exe.exists() or exe.is_symlink():
        ver_res = run_cmd([str(exe), '--version'], ctx)
        installed = parse_native_version(ver_res.stdout.strip()) if ver_res.ok else None
        if not installed:
            ctx.warn('OMP: installed version unknown; skipping install')
            return True
        ordering = compare_versions(installed, version)
        if ordering is not None and ordering >= 0:
            ctx.log(f'  OMP {installed} already installed; skipping download')
            return True

    if ctx.platform.is_windows:
        ok = _run_ps1_url(ctx, 'https://omp.sh/install.ps1', ['-Binary', '-Ref', f'v{version}'], 'omp-install')
    else:
        ok = _run_sh_url(ctx, 'https://omp.sh/install', ['--binary', '--ref', f'v{version}'])
    if not ok:
        ctx.warn('OMP: native installer failed')
    return ok


# ---------------------------------------------------------------------------
# Grok Build native installer
# ---------------------------------------------------------------------------


def _resolve_grok_target(ctx: InstallContext, channel: str) -> str | None:
    pinned = ctx.env.get('GROK_VERSION', '').strip()
    if pinned:
        return parse_grok_version(pinned)
    for base in ('https://x.ai/cli', 'https://storage.googleapis.com/grok-build-public-artifacts/cli'):
        try:
            text = http_get_text(f'{base}/{channel}', timeout=30, env=ctx.env).strip()
            if version := parse_grok_version(text):
                return version
            ctx.warn(f'Grok: invalid version response from {base}/{channel}')
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'Grok: channel request failed for {base}/{channel}: {exc}')
            continue
    return None


def install_grok_native(ctx: InstallContext) -> bool:
    """Install or update Grok Build CLI via official native installer with channel fallback."""
    channel = ctx.env.get('GROK_CHANNEL') or 'stable'
    if channel not in _GROK_CHANNELS:
        ctx.warn(f'Invalid GROK_CHANNEL: {channel}')
        return False

    prepend_path(ctx, ctx.grok_bin_dir)
    target = _resolve_grok_target(ctx, channel)
    if not target:
        ctx.warn('Cannot resolve a valid Grok target version; skipping install')
        return False

    exe = ctx.grok_bin_dir / ('grok.exe' if ctx.platform.is_windows else 'grok')
    if exe.is_file():
        ver_res = run_cmd([str(exe), '--version'], ctx)
        installed = extract_grok_version(ver_res.stdout) if ver_res.ok else None
        ordering = compare_loose_versions(installed, target) if installed else None
        if installed and ordering is not None and ordering >= 0:
            ctx.log(f'  Grok {installed} already installed; skipping download')
            return True

    ok = (
        _run_ps1_url(ctx, 'https://x.ai/cli/install.ps1', ['-Version', target], 'grok-install')
        if ctx.platform.is_windows
        else _run_sh_url(ctx, 'https://x.ai/cli/install.sh', [target])
    )
    if not ok:
        ctx.warn('Grok Build native installer failed')
    return ok


# ---------------------------------------------------------------------------
# OpenCode Windows standalone native installer
# ---------------------------------------------------------------------------


def _parse_opencode_output(output: str) -> str:
    first = output.splitlines()[0].strip() if output.strip() else ''
    return _OPENCODE_VER_PREFIX_RE.sub('', first)


def _cleanup_staging_dir(ctx: InstallContext, staging: Path) -> None:
    temp_root = str(Path(tempfile.gettempdir()).resolve()).rstrip('\\/') + os.sep
    resolved = str(staging.resolve())
    if not resolved.lower().startswith(temp_root.lower()):
        ctx.warn(f'OpenCode staging directory escaped temporary root: {resolved}')
        return
    for attempt in range(3):
        try:
            if staging.exists():
                shutil.rmtree(staging)
        except OSError as exc:
            if attempt < 2:
                time.sleep(0.5)
            else:
                ctx.warn(f'OpenCode temporary cleanup failed at {resolved}: {exc}')
        else:
            return


def _stage_opencode_candidate(ctx: InstallContext, resolved: str, latest: str, staging: Path) -> Path | None:
    zip_path = staging / 'opencode.zip'
    http_download(resolved, zip_path, timeout=120, env=ctx.env)
    expanded = staging / 'expanded'
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(expanded)
    found = [p for p in expanded.rglob('opencode.exe') if p.is_file()]
    if len(found) != 1:
        ctx.warn('Archive must contain exactly one opencode.exe')
        return None
    candidate = found[0]
    cand_res = run_cmd([str(candidate), '--version'], ctx)
    if not cand_res.ok or _parse_opencode_output(cand_res.stdout) != latest:
        ctx.warn('Downloaded OpenCode executable version validation failed')
        return None
    return candidate


def _retire_opencode_legacy_npm(ctx: InstallContext) -> bool:
    if not cmd_exists('npm', ctx):
        return True
    root_res = run_cmd(['npm', 'root', '-g'], ctx)
    npm_root = root_res.stdout.strip().splitlines()[-1].strip() if root_res.stdout.strip() else ''
    if not root_res.ok or not npm_root:
        ctx.warn('Cannot resolve global npm root')
        return False
    for legacy_pkg in ('opencode-ai', '@opencode/cli'):
        if (Path(npm_root) / legacy_pkg).exists() and not run_cmd(['npm', 'uninstall', '-g', legacy_pkg], ctx).ok:
            ctx.warn(f'OpenCode npm migration failed: {legacy_pkg}')
            return False
    return True


def _resolve_opencode_windows_release(ctx: InstallContext) -> tuple[str, str] | None:
    arch = ctx.platform.arch
    if arch not in {'x64', 'arm64'}:
        ctx.warn(f'Unsupported OpenCode architecture: {arch}')
        return None
    try:
        resolved = http_head_final_url(
            f'https://opencode.ai/update/api/latest/cli/opencode/opencode-windows-{arch}.zip', timeout=30, env=ctx.env
        )
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'OpenCode metadata request failed: {exc}')
        return None
    match = _OPENCODE_URL_RE.match(resolved)
    if not match or match.group(2) != arch:
        ctx.warn(f'Unexpected OpenCode download URL: {resolved}')
        return None
    return resolved, match.group(1)


def _check_opencode_windows_ready(ctx: InstallContext, exe: Path, latest: str) -> bool | None:
    if not exe.exists():
        return False
    ver_res = run_cmd([str(exe), '--version'], ctx)
    installed = _parse_opencode_output(ver_res.stdout) if ver_res.ok else ''
    if not installed or parse_native_version(installed) != installed:
        ctx.warn(f'Cannot determine installed OpenCode version; preserving executable: {exe}')
        return None
    cmp_val = compare_versions(installed, latest)
    return cmp_val is not None and cmp_val >= 0


def install_opencode_windows(ctx: InstallContext) -> bool:
    """Install/update OpenCode v2 standalone Windows binary and retire legacy npm copies."""
    release = _resolve_opencode_windows_release(ctx)
    if release is None:
        return False
    resolved, latest = release

    exe = ctx.local_bin / 'opencode.exe'
    ready = _check_opencode_windows_ready(ctx, exe, latest)
    if ready is None:
        return False

    staging = Path(tempfile.mkdtemp(prefix='opencode-install-'))
    try:
        if ready:
            candidate: Path | None = staging / 'opencode.exe'
            shutil.copy2(exe, candidate)
        else:
            candidate = _stage_opencode_candidate(ctx, resolved, latest, staging)
            if candidate is None:
                return False
            ctx.local_bin.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, exe)

        if not _retire_opencode_legacy_npm(ctx):
            return False

        if not exe.exists() and candidate.exists():
            ctx.local_bin.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, exe)
    except (OSError, urllib.error.URLError, zipfile.BadZipFile) as exc:
        ctx.warn(f'OpenCode Windows install failed: {exc}')
        return False
    else:
        if not run_cmd([str(exe), '--version'], ctx).ok:
            ctx.warn('Installed OpenCode validation failed')
            return False
        prepend_path(ctx, ctx.local_bin)
        return True
    finally:
        _cleanup_staging_dir(ctx, staging)


def _resolve_go_bin_dir(ctx: InstallContext, tool: str) -> str | None:
    gobin_res = run_cmd(['go', 'env', 'GOBIN'], ctx)
    if not gobin_res.ok:
        ctx.warn(f'{tool}: GOBIN query failed; preserving installed state')
        return None
    gobin = gobin_res.stdout.strip()
    if gobin:
        return gobin
    gopath_res = run_cmd(['go', 'env', 'GOPATH'], ctx)
    if not gopath_res.ok or not gopath_res.stdout.strip():
        ctx.warn(f'{tool}: GOPATH query failed; preserving installed state')
        return None
    return str(Path(gopath_res.stdout.strip().split(os.pathsep)[0]) / 'bin')


def _read_go_local_version(ctx: InstallContext, installed_path: str, module: str, tool: str) -> str | None:
    meta_res = run_cmd(['go', 'version', '-m', installed_path], ctx)
    if not meta_res.ok:
        ctx.warn(f'{tool}: build metadata unavailable; preserving installed state')
        return None
    for line in meta_res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == 'mod' and parts[1] == module:
            if compare_versions(parts[2], parts[2]) is not None:
                return parts[2]
            break
    ctx.warn(f'{tool}: invalid or missing local module version; preserving installed state')
    return None


def install_go_tool(ctx: InstallContext, module: str, tool: str) -> bool:
    """Install or update a Go CLI tool only when missing or older than @latest."""
    if not cmd_exists('go', ctx):
        ctx.warn(f'{tool}: go unavailable; preserving installed state')
        return True

    gobin = _resolve_go_bin_dir(ctx, tool)
    if gobin is None:
        return True

    exe_name = f'{tool}.exe' if ctx.platform.is_windows else tool
    candidate = Path(gobin) / exe_name
    installed_path = str(candidate) if (candidate.exists() or candidate.is_symlink()) else which(tool, ctx)

    local_version = ''
    if installed_path:
        parsed_local = _read_go_local_version(ctx, installed_path, module, tool)
        if parsed_local is None:
            return True
        local_version = parsed_local

    latest_res = run_cmd(['go', 'list', '-m', '-f', '{{.Version}}', f'{module}@latest'], ctx)
    latest = latest_res.stdout.strip() if latest_res.ok else ''
    if not latest or compare_versions(latest, latest) is None:
        ctx.warn(f'{tool}: latest version query failed or invalid; preserving installed state')
        return True

    if local_version and (compare_versions(local_version, latest) or 0) >= 0:
        return True

    install_res = run_cmd(['go', 'install', f'{module}@{latest}'], ctx, capture=False)
    if not install_res.ok:
        ctx.warn(f'  {tool} failed')
    return install_res.ok


# ---------------------------------------------------------------------------
# herdr & Antigravity CLI (agy)
# ---------------------------------------------------------------------------


def install_herdr(ctx: InstallContext) -> bool:
    """Install herdr coding-agent runtime if missing."""
    if cmd_exists('herdr', ctx):
        ctx.log('herdr already installed')
        return True
    ctx.log('Installing herdr (coding-agent runtime)')
    if ctx.platform.is_windows:
        ok = _run_ps1_url(ctx, 'https://herdr.dev/install.ps1', [], 'herdr-install')
    else:
        ok = _run_sh_url(ctx, 'https://herdr.dev/install.sh', [], shell_bin='sh')
        prepend_path(ctx, ctx.local_bin, require_exists=True)
    if not ok:
        ctx.warn('  herdr install failed')
    return ok


def install_agy(ctx: InstallContext) -> bool:
    """Install Antigravity CLI (agy) if missing and ensure its bin dir is on PATH."""
    if not cmd_exists('agy', ctx):
        ctx.log('Installing Antigravity CLI (agy)')
        if ctx.platform.is_windows:
            ok = _run_ps1_url(ctx, 'https://antigravity.google/cli/install.ps1', [], 'agy-install')
        else:
            ok = _run_sh_url(ctx, 'https://antigravity.google/cli/install.sh', [])
        if not ok:
            ctx.warn('  agy install failed')
    if ctx.platform.is_windows:
        prepend_path(ctx, ctx.local_app_data / 'agy' / 'bin', require_exists=True)
    else:
        prepend_path(ctx, ctx.local_bin)
    return cmd_exists('agy', ctx)
