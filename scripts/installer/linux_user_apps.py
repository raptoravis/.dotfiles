"""Install relocatable Debian packages without running system maintainer scripts."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path

from .context import InstallContext
from .shell import apt_get_command, run_cmd


def _download_packages(ctx: InstallContext, package: str, work: Path) -> list[Path]:
    # Resolve missing dependencies against the host's APT index without changing dpkg state.
    apt = apt_get_command(ctx)
    result = run_cmd([*apt, '-s', '--no-install-recommends', 'install', package], ctx, env={'LC_ALL': 'C'})
    if not result.ok:
        raise RuntimeError(f'Cannot resolve {package}: {result.stderr}')
    packages = {package, *re.findall(r'^Inst (\S+)', result.stdout, re.MULTILINE)}
    if package == 'redis-server':
        packages.add('redis-tools')  # redis-server links to redis-check-rdb from redis-tools.
    result = run_cmd([*apt, 'download', *sorted(packages)], ctx, cwd=work)
    if not result.ok:
        raise RuntimeError(f'Cannot download {package}: {result.stderr}')
    return sorted(work.glob('*.deb'))


def _executable(root: Path, binary: str) -> Path:
    path = root / 'usr/bin' / binary
    if path.is_symlink() and path.readlink().is_absolute():
        path = root / path.readlink().relative_to('/')
    if binary == '7z' and (root / 'usr/lib/p7zip/7z').is_file():
        # The packaged /usr/bin/7z shell script hardcodes /usr/lib.
        path = root / 'usr/lib/p7zip/7z'
    if not path.is_file():
        matches = list((root / 'opt').glob(f'*/{binary}'))
        if len(matches) == 1:
            path = matches[0]
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file() or not os.access(path, os.X_OK):
        raise RuntimeError(f'No relocatable executable found for {binary}')
    return path


def _desktop_files(ctx: InstallContext, root: Path, binary: str, rollback: ExitStack) -> None:
    share = ctx.home / '.local/share'
    source = root / 'usr/share'
    for entry in (source / 'applications').glob('*.desktop'):
        dest = share / 'applications' / entry.name
        if dest.exists() or dest.is_symlink():
            continue
        content = re.sub(
            rf'(?m)^(Exec|TryExec)=(?:/usr/bin/|/opt/[^/\n]+/)?{re.escape(binary)}(?=\s|$)',
            lambda match: f'{match[1]}="{ctx.local_bin / binary}"',
            entry.read_text(encoding='utf-8'),
        )
        # Older desktop-file-utils (including Mint 21) rejects this optional GNOME hint.
        content = re.sub(r'(?m)^SingleMainWindow=.*\n?', '', content)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('x', encoding='utf-8') as stream:
            rollback.callback(dest.unlink, missing_ok=True)
            stream.write(content)
    for icon in (source / 'icons').rglob('*'):
        if icon.is_file() and icon.resolve().is_relative_to(root.resolve()):
            dest = share / icon.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists() and not dest.is_symlink():
                dest.symlink_to(icon)
                rollback.callback(dest.unlink, missing_ok=True)


def _redis_launcher(root: Path, binary: str) -> str:
    libs = [path for path in (root / 'usr/lib').glob('*-linux-gnu*') if path.is_dir()]
    lines = ['#!/bin/sh']
    for path in libs:
        lines.append(f'export LD_LIBRARY_PATH={shlex.quote(str(path))}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}')
        lines.append(f'export LUA_CPATH={shlex.quote(str(path / "lua/5.1/?.so") + ";;")}')
    lines.append(f'exec {shlex.quote(str(root / "usr/bin" / binary))} "$@"')
    return '\n'.join(lines) + '\n'


def install_user_deb(ctx: InstallContext, app_id: str, binary: str, package: str | Path) -> None:
    """Stage a verified release or APT download and publish its user launchers without overwriting existing files."""
    if not all(re.fullmatch(r'[A-Za-z0-9][\w.-]*', name) for name in (app_id, binary)):
        raise RuntimeError(f'{app_id} needs a system installation with sudo')
    root = ctx.home / '.local/opt' / app_id
    launcher = ctx.local_bin / binary
    if root.exists() or root.is_symlink() or launcher.exists() or launcher.is_symlink():
        raise RuntimeError(f'Refusing to overwrite {root} or {launcher}')
    ctx.log(f'RESTORE {app_id}: user installation in {root}')
    root.parent.mkdir(parents=True, exist_ok=True)
    ctx.local_bin.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        work = Path(tmp)
        stage = work / 'payload'
        archives = [package] if isinstance(package, Path) else _download_packages(ctx, package, work)
        for archive in archives:
            result = run_cmd(['dpkg-deb', '-x', str(archive), str(stage)], ctx)
            if not result.ok:
                raise RuntimeError(f'Cannot extract {archive.name}: {result.stderr}')
        target = _executable(stage, binary).relative_to(stage)
        # Publish the tree and its launchers together, undoing only files created by this attempt.
        with ExitStack() as rollback:
            stage.rename(root)
            rollback.callback(shutil.rmtree, root)
            _publish(ctx, app_id, root, binary, target, rollback)
            rollback.pop_all()


def _publish(ctx: InstallContext, app_id: str, root: Path, binary: str, target: Path, rollback: ExitStack) -> None:
    if app_id == 'redis':
        for name in ('redis-cli', 'redis-benchmark', 'redis-check-aof', 'redis-check-rdb', binary):
            dest = ctx.local_bin / name
            if name != binary and (dest.exists() or dest.is_symlink() or not (root / 'usr/bin' / name).is_file()):
                continue
            with dest.open('x', encoding='utf-8') as stream:
                rollback.callback(dest.unlink, missing_ok=True)
                stream.write(_redis_launcher(root, name))
            dest.chmod(0o755)
        return
    launcher = ctx.local_bin / binary
    launcher.symlink_to(root / target)
    rollback.callback(launcher.unlink, missing_ok=True)
    for name in ('antigravity-server', 'directlook'):
        helper = root / 'usr/bin' / name
        dest = ctx.local_bin / name
        if helper.is_file() and not dest.exists() and not dest.is_symlink():
            dest.symlink_to(helper)
            rollback.callback(dest.unlink, missing_ok=True)
    _desktop_files(ctx, root, binary, rollback)
