"""Native binary installers (Cua Driver, Claude Code, OMP, Grok, OpenCode Windows, Go tools, herdr, agy)."""

from __future__ import annotations

import base64
import hashlib
import hmac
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
    http_download_parallel,
    http_get_bytes,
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
_DEFAULT_OMP_BUILD_URL = 'https://build.stencil.so'
_OMP_GITHUB_REPO = 'can1357/oh-my-pi'
_OMP_DELTA_UPDATE_ATTEMPTS = 3
_OMP_DELTA_UPDATE_TIMEOUT = 180
_OMP_MANIFEST_CONTEXT = b'stencil.build-manifest.v1\n'
_SHA256_DER_PREFIX = bytes.fromhex('3031300d060960864801650304020105000420')
_STENCIL_RELEASE_KEY_MODULUS = (
    '2TicY6aI2WCeyXRkWzQiGpiMU4R7kFR0bF2oj1zlZaG8zlftHHxmlAuJix+AUsalrkBKrJhmsjI3nr1c9aWbvVhDJsiSh7z9u3BEoiGjgqFOp'
    '9XwkcCjKeG8MkkoMlWXLEsAk0XqeI3U+7j1CU+0nKabtTHUM1yF/gh2MAOW1p/4Gi1JH+GaB+RR6u0WfxRDxvdNNlgeZ6GW/xGDn/9NeEzFcf'
    '6ZH40E4NYrlxDsQrxJvX3Q6pwA47MH1k0cbzOMWp5JK/UC6wDDPtZoCgkSKM3+qMdfOJS5J0CoALTRm4caW5iecqPB/CA+aTY+MM9iRGvcWbW'
    'ndcUZnMr9Ux+1K94E5/tVkTnCsPUwaYHEpB2tsXjfqLldV4XTeEzI1RXt0xf7cgdmDOyvze49ub6QDpC9u9oPwOa+sAeydeYpBuFPC9PL53xMt'
    'mrsfYCTo0OgJJaDdNxM1tLPf4BPxGoQc6riTAkyoC9llu8ohDNiAp5oZsvM+cAk/3QK/ZsLUD97'
)
_STENCIL_RELEASE_KEY_EXPONENT = 'AQAB'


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


def install_cua_driver(ctx: InstallContext) -> bool:
    """Install and verify the driver. The caller runs connect for both fresh and existing installs."""
    if ctx.platform.is_windows:
        default_bin = ctx.local_app_data / 'Programs' / 'Cua' / 'cua-driver' / 'bin'
    else:
        default_bin = Path(ctx.env.get('CUA_DRIVER_BIN_DIR') or ctx.env.get('CUA_DRIVER_RS_BIN_DIR') or ctx.local_bin)
    bin_dir = Path(ctx.env.get('CUA_DRIVER_RS_INSTALL_DIR') or default_bin)
    # The parent shell may still have the old PATH after a previous install.
    if bin_dir.is_dir() and not cmd_exists('cua-driver', ctx, local_only=True):
        prepend_path(ctx, bin_dir)
    if not cmd_exists('cua-driver', ctx, local_only=True):
        ctx.log('Installing Cua Driver')
        if ctx.platform.is_windows:
            ok = _run_ps1_url(
                ctx, 'https://cua.ai/driver/install.ps1', ['-NoAutoStart', '-NoConnect', '-NoTest'], 'cua-driver'
            )
        else:
            ok = _run_sh_url(ctx, 'https://cua.ai/driver/install.sh', ['--no-connect', '--no-test'])
        if not ok:
            ctx.warn('Cua Driver installation failed')
            return False
        prepend_path(ctx, bin_dir, require_exists=True)

    version = run_cmd(['cua-driver', '--version'], ctx, timeout=30)
    if not version.ok:
        ctx.warn(f'cua-driver --version failed. Check {bin_dir} and PATH. {version.stderr.strip()}')
        return False
    ctx.log(version.stdout.strip())
    if ctx.platform.is_mac:
        ctx.log('For desktop access, run `cua-driver permissions grant`.')
    elif ctx.platform.is_wsl:
        ctx.log('To control the Windows desktop, run `python install.py --cua-only` on the Windows host.')
    ctx.log('For `cua-driver call`, keep `cua-driver serve` running in a separate terminal.')
    return True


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


def _verify_stencil_rsa_sha256(manifest: bytes, signature: bytes) -> bool:
    """Verify RSASSA-PKCS1-v1_5 SHA-256 signature on an OMP build manifest using the pinned release key."""
    n = int.from_bytes(base64.b64decode(_STENCIL_RELEASE_KEY_MODULUS), 'big')
    e = int.from_bytes(base64.b64decode(_STENCIL_RELEASE_KEY_EXPONENT), 'big')
    key_len = (n.bit_length() + 7) // 8
    if len(signature) != key_len:
        return False
    sig_int = int.from_bytes(signature, 'big')
    if sig_int >= n:
        return False
    em = pow(sig_int, e, n).to_bytes(key_len, 'big')
    digest_info = _SHA256_DER_PREFIX + hashlib.sha256(_OMP_MANIFEST_CONTEXT + manifest).digest()
    pad_len = key_len - len(digest_info) - 3
    if pad_len < 8:
        return False
    expected = b'\x00\x01' + (b'\xff' * pad_len) + b'\x00' + digest_info
    return hmac.compare_digest(em, expected)


def _parse_omp_signed_manifest(
    manifest: bytes, *, version: str, target: str, file_name: str, channel: str = 'stable'
) -> tuple[str, int] | None:
    try:
        text = manifest.decode('ascii')
    except UnicodeDecodeError:
        return None
    fields: dict[str, str] = {}
    matched: tuple[str, int] | None = None
    for raw_line in text.split('\n'):
        if not raw_line:
            continue
        parts = raw_line.split(' ')
        key = parts[0]
        if key in {'product', 'version', 'channel', 'source'}:
            if key in fields or len(parts) < 2:
                return None
            fields[key] = parts[1]
        elif key == 'file' and len(parts) == 5 and parts[3] == target and parts[4] == file_name:
            if matched is not None or not _HEX64_RE.match(parts[1]) or not _POS_INT_RE.match(parts[2]):
                return None
            matched = (parts[1].lower(), int(parts[2]))
    if fields.get('product') != 'omp' or fields.get('version') != version:
        return None
    if channel and fields.get('channel') != channel:
        return None
    return matched


def _fetch_verified_omp_manifest(
    ctx: InstallContext, *, base: str, version: str, target: str, file_name: str
) -> tuple[str, int] | None:
    manifest_base = f'{base}/web/omp/{version}'
    try:
        manifest = http_get_bytes(f'{manifest_base}/omp-build-manifest.txt', timeout=30, env=ctx.env)
        signature = http_get_bytes(f'{manifest_base}/omp-build-manifest.txt.sig', timeout=30, env=ctx.env)
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'OMP: signed manifest fetch failed: {exc}')
        return None
    if len(manifest) > 65536 or len(signature) > 1024 or not _verify_stencil_rsa_sha256(manifest, signature):
        ctx.warn('OMP: signed manifest verification failed')
        return None
    return _parse_omp_signed_manifest(manifest, version=version, target=target, file_name=file_name)


def _try_omp_delta_update(ctx: InstallContext, exe: Path, installed: str, version: str) -> bool:
    attempts = _OMP_DELTA_UPDATE_ATTEMPTS
    for attempt in range(1, attempts + 1):
        if attempt == 1:
            ctx.log(f'  Updating OMP {installed} -> {version} via delta update (`omp update`)')
        else:
            ctx.log(f'  Retrying OMP delta update ({attempt}/{attempts})')
        res = run_cmd([str(exe), 'update'], ctx, capture=False, timeout=_OMP_DELTA_UPDATE_TIMEOUT)
        ver_res = run_cmd([str(exe), '--version'], ctx, timeout=30)
        updated = parse_native_version(ver_res.stdout.strip()) if ver_res.ok else None
        ordering = compare_versions(updated, version) if updated else None
        if updated and ordering is not None and ordering >= 0:
            ctx.log(f'  OMP updated to {updated}')
            return True
        if res.ok:
            ctx.warn(
                f'  OMP delta update exited 0 at version {updated or installed}; falling back to full binary download'
            )
            return False
        if attempt < attempts:
            ctx.warn(f'  OMP delta update attempt {attempt}/{attempts} failed (exit {res.returncode}); retrying')
            time.sleep(float(attempt))
    ctx.warn('  OMP delta update failed; falling back to full binary download')
    return False


def _download_and_install_omp_binary(
    ctx: InstallContext,
    *,
    exe: Path,
    version: str,
    file_name: str,
    base: str,
    official_download: str,
    expected_sha256: str,
    expected_size: int,
) -> bool:
    candidates: list[tuple[str, str]] = []
    if base == _DEFAULT_OMP_BUILD_URL:
        candidates.append((
            'GitHub Release',
            f'https://github.com/{_OMP_GITHUB_REPO}/releases/download/v{version}/{file_name}',
        ))
    candidates.append(('stencil.so', official_download))

    ctx.omp_install_dir.mkdir(parents=True, exist_ok=True)
    tmp_name = '.omp.download.exe' if ctx.platform.is_windows else '.omp.download'
    tmp_path = ctx.omp_install_dir / tmp_name
    try:
        for label, url in candidates:
            ctx.log(f'  Downloading OMP {version} ({file_name}) from {label} (parallel)')
            try:
                http_download_parallel(url, tmp_path, timeout=300, env=ctx.env, connections=8)
                if tmp_path.stat().st_size != expected_size or sha256_file(tmp_path).lower() != expected_sha256:
                    ctx.warn(f'  OMP: checksum or size mismatch from {label}; trying next source')
                    tmp_path.unlink(missing_ok=True)
                    continue
                if not ctx.platform.is_windows:
                    tmp_path.chmod(0o755)
                tmp_path.replace(exe)
                prepend_path(ctx, ctx.omp_install_dir)
                if run_cmd([str(exe), '--version'], ctx).ok:
                    ctx.log(f'  Installed OMP {version} to {exe}')
                    return True
                ctx.warn('  OMP: installed binary validation failed')
            except (OSError, urllib.error.URLError) as exc:
                ctx.warn(f'  OMP: download from {label} failed: {exc}')
                tmp_path.unlink(missing_ok=True)
    finally:
        tmp_path.unlink(missing_ok=True)
    return False


def _fetch_omp_release_meta(ctx: InstallContext, base: str, target: str) -> tuple[str, str, str, str] | None:
    try:
        meta = http_get_json(f'{base}/api/products/omp/latest/{target}?channel=stable', timeout=30, env=ctx.env)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        ctx.warn(f'OMP: metadata unavailable or invalid; skipping install: {exc}')
        return None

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
        return None
    return version, sha256, file_name, download


def _check_existing_omp(ctx: InstallContext, exe: Path, version: str) -> bool:
    """Return True when OMP is already up to date, unknown (preserve), or delta-updated."""
    if not (exe.exists() or exe.is_symlink()):
        return False
    ver_res = run_cmd([str(exe), '--version'], ctx)
    installed = parse_native_version(ver_res.stdout.strip()) if ver_res.ok else None
    if not installed:
        ctx.warn('OMP: installed version unknown; skipping install')
        return True
    ordering = compare_versions(installed, version)
    if ordering is not None and ordering >= 0:
        ctx.log(f'  OMP {installed} already installed; skipping download')
        return True
    return _try_omp_delta_update(ctx, exe, installed, version)


def install_omp_native(ctx: InstallContext) -> bool:
    """Install or update OMP native binary with delta update, signed manifest check, and parallel download."""
    target = _omp_platform_target(ctx)
    if not target:
        ctx.warn('OMP: unsupported architecture; skipping install')
        return True

    base = (ctx.env.get('PI_BUILD_URL') or _DEFAULT_OMP_BUILD_URL).rstrip('/')
    release = _fetch_omp_release_meta(ctx, base, target)
    if release is None:
        return True
    version, sha256, file_name, download = release

    exe = ctx.omp_install_dir / ('omp.exe' if ctx.platform.is_windows else 'omp')
    if _check_existing_omp(ctx, exe, version):
        return True

    verified = _fetch_verified_omp_manifest(ctx, base=base, version=version, target=target, file_name=file_name)
    if verified is not None and verified[0] == sha256.lower():
        signed_sha256, signed_size = verified
        if _download_and_install_omp_binary(
            ctx,
            exe=exe,
            version=version,
            file_name=file_name,
            base=base,
            official_download=download,
            expected_sha256=signed_sha256,
            expected_size=signed_size,
        ):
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
