"""Shared cross-platform bootstrap steps: Rust, Cargo, uv, Oh My Zsh, mise, Git, SSH, and Dotter."""

from __future__ import annotations

import re
import shutil
import tempfile
import urllib.error
from pathlib import Path
from urllib.parse import urlparse

from .context import InstallContext
from .shell import (
    cmd_exists,
    http_download,
    http_get_text,
    is_proxy_reachable,
    is_socks5_proxy,
    preferred_powershell,
    prepend_path,
    run_cmd,
)


_OHMYZSH_PLUGINS: tuple[tuple[str, str], ...] = (
    ('https://github.com/Aloxaf/fzf-tab', 'fzf-tab'),
    ('https://github.com/zsh-users/zsh-autosuggestions', 'zsh-autosuggestions'),
    ('https://github.com/zsh-users/zsh-syntax-highlighting', 'zsh-syntax-highlighting'),
    ('https://github.com/zsh-users/zsh-completions', 'zsh-completions'),
)
_UNIX_UV_TOOLS: tuple[str, ...] = (
    'netwatch-scan',  # https://github.com/kyegomez/netwatch (macOS & Linux; uses os.geteuid())
)
_STALE_DOTTER_CACHE_RE = re.compile(r'^"common/(claude|codex|grok|opencode)/')


def _download_and_run_rustup(ctx: InstallContext) -> bool:
    ctx.log('Installing Rust toolchain (silent)')
    if ctx.platform.is_windows:
        installer = Path(tempfile.gettempdir()) / 'rustup-init.exe'
        try:
            http_download('https://win.rustup.rs/x86_64', installer, timeout=120, env=ctx.env)
            return run_cmd(
                [str(installer), '-y', '--no-modify-path', '--default-toolchain', 'stable'], ctx, capture=False
            ).ok
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  rustup download failed: {exc}')
            return False
        finally:
            installer.unlink(missing_ok=True)
    try:
        script = http_get_text('https://sh.rustup.rs', timeout=60, env=ctx.env)
        return run_cmd(
            ['sh', '-s', '--', '-y', '--no-modify-path', '--default-toolchain', 'stable'],
            ctx,
            input_text=script,
            capture=False,
        ).ok
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  rustup download failed: {exc}')
        return False


def _ensure_rust_components(ctx: InstallContext) -> None:
    if not cmd_exists('rustup', ctx):
        return
    if ctx.platform.is_windows:
        comp_res = run_cmd(['rustup', 'component', 'list', '--installed'], ctx)
        installed_text = comp_res.stdout if comp_res.ok else ''
        for comp in ('clippy', 'rustfmt'):
            if comp not in installed_text:
                run_cmd(['rustup', 'component', 'add', comp], ctx)
        return
    run_cmd(['rustup', 'component', 'add', 'clippy', 'rustfmt'], ctx)
    rlibs = list((ctx.home / '.rustup' / 'toolchains').glob('*/lib/rustlib/*/lib/libstd-*.rlib'))
    if not rlibs:
        ctx.warn('rust-std missing/corrupt — reinstalling stable toolchain')
        run_cmd(['rustup', 'toolchain', 'uninstall', 'stable'], ctx)
        run_cmd(['rustup', 'toolchain', 'install', 'stable', '--profile', 'default'], ctx, capture=False)
        run_cmd(['rustup', 'component', 'add', 'clippy', 'rustfmt'], ctx)


def install_rust_toolchain(ctx: InstallContext, *, fatal_on_fail: bool = False) -> bool:
    """Install Rust via rustup, add clippy/rustfmt, and self-heal missing rust-std on Unix."""
    prepend_path(ctx, ctx.cargo_bin, require_exists=True)
    if not cmd_exists('rustup', ctx) and not _download_and_run_rustup(ctx):
        if fatal_on_fail:
            ctx.err('Rust toolchain installation failed.')
        else:
            ctx.warn('  Rust toolchain install failed')
        return False
    prepend_path(ctx, ctx.cargo_bin, require_exists=True)
    _ensure_rust_components(ctx)
    return True


def install_cargo_tools(
    ctx: InstallContext, tools: list[tuple[str, str]], *, special_args: dict[str, list[str]] | None = None
) -> None:
    """Install Cargo CLI crates if their produced binary is not already on PATH."""
    if not cmd_exists('cargo', ctx):
        ctx.warn('cargo not on PATH — skipping Cargo tools')
        return
    ctx.log('Installing Cargo tools')
    overrides = special_args or {}
    ext = '.exe' if ctx.platform.is_windows else ''

    for crate, binary in tools:
        if cmd_exists(binary, ctx):
            ctx.log(f'  {crate} already installed ({binary} on PATH)')
            continue
        ctx.log(f'  installing {crate} ...')
        args = overrides.get(crate, [crate])
        res = run_cmd(['cargo', 'install', *args], ctx, capture=True)
        bin_path = ctx.cargo_bin / f'{binary}{ext}'
        if res.ok:
            if bin_path.is_file():
                ctx.log(f'    -> {bin_path}')
            else:
                ctx.warn(f'  {crate}: cargo reported OK but {bin_path} not found')
        else:
            tail = '\n'.join(f'{res.stdout}\n{res.stderr}'.strip().splitlines()[-40:])
            ctx.warn(f'  failed: {crate}')
            if tail:
                ctx.err(tail)


def _collect_uv_tool_packages(ctx: InstallContext) -> list[str]:
    packages: list[str] = []
    uv_file = ctx.dotfiles_dir / 'uv-tools.txt'
    if uv_file.is_file():
        for raw_line in uv_file.read_text(encoding='utf-8-sig').splitlines():
            pkg = raw_line.strip()
            if pkg and not pkg.startswith('#') and pkg not in packages:
                packages.append(pkg)
    if not ctx.platform.is_windows:
        for pkg in _UNIX_UV_TOOLS:
            if pkg not in packages:
                packages.append(pkg)
    return packages


def install_uv_and_tools(ctx: InstallContext) -> None:
    """Install uv Python tool manager, packages from uv-tools.txt, and Unix uv tools."""
    if not cmd_exists('uv', ctx):
        ctx.log('Installing uv')
        if ctx.platform.is_windows:
            tmp_ps1 = Path(tempfile.gettempdir()) / 'uv-install.ps1'
            try:
                http_download('https://astral.sh/uv/install.ps1', tmp_ps1, timeout=60, env=ctx.env)
                run_cmd(
                    [preferred_powershell(ctx), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(tmp_ps1)],
                    ctx,
                    capture=False,
                )
            except (OSError, urllib.error.URLError) as exc:
                ctx.warn(f'  uv install failed: {exc}')
            finally:
                tmp_ps1.unlink(missing_ok=True)
        else:
            try:
                script = http_get_text('https://astral.sh/uv/install.sh', timeout=60, env=ctx.env)
                run_cmd(['sh'], ctx, input_text=script, capture=False)
            except (OSError, urllib.error.URLError) as exc:
                ctx.warn(f'  uv install failed: {exc}')
        prepend_path(ctx, ctx.local_bin, require_exists=True)

    if not cmd_exists('uv', ctx):
        return

    packages = _collect_uv_tool_packages(ctx)
    if not packages:
        return

    ctx.log('Installing uv tools')
    installed_res = run_cmd(['uv', 'tool', 'list'], ctx)
    installed_tools = {
        line.split()[0]
        for line in (installed_res.stdout.splitlines() if installed_res.ok else [])
        if line.strip() and not line.startswith('-')
    }
    for pkg in packages:
        if pkg in installed_tools:
            continue
        if not run_cmd(['uv', 'tool', 'install', pkg], ctx).ok:
            ctx.warn(f'  skip {pkg} (already installed or failed)')


def _restore_oh_my_zsh(ctx: InstallContext, zsh_dir: Path) -> None:
    ctx.log('Restoring Oh My Zsh alongside existing custom plugins')
    tmp_dir = Path(tempfile.mkdtemp(prefix='omz-restore-'))
    try:
        clone_dest = tmp_dir / 'ohmyzsh'
        clone_res = run_cmd(
            ['git', 'clone', '--depth=1', '--quiet', 'https://github.com/ohmyzsh/ohmyzsh.git', str(clone_dest)], ctx
        )
        if not clone_res.ok:
            ctx.warn('  Oh My Zsh restore failed')
            return
        for item in clone_dest.iterdir():
            dest_item = zsh_dir / item.name
            if dest_item.exists():
                continue
            if item.is_dir():
                shutil.copytree(item, dest_item)
            else:
                shutil.copy2(item, dest_item)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def install_oh_my_zsh(ctx: InstallContext) -> None:
    """Install Oh My Zsh (with incomplete-directory recovery) and its 4 custom plugins."""
    zsh_dir = ctx.zsh_custom_dir
    ctx.env['ZSH'] = str(zsh_dir)

    if not (zsh_dir / 'oh-my-zsh.sh').is_file():
        custom_dir = zsh_dir / 'custom'
        only_custom = (
            zsh_dir.is_dir()
            and not zsh_dir.is_symlink()
            and custom_dir.is_dir()
            and not custom_dir.is_symlink()
            and all(p.name == 'custom' for p in zsh_dir.iterdir())
        )
        if only_custom:
            _restore_oh_my_zsh(ctx, zsh_dir)
        elif zsh_dir.exists() or zsh_dir.is_symlink():
            ctx.warn(f'Existing incomplete Oh My Zsh directory preserved: {zsh_dir}')
        else:
            ctx.log(f'Installing Oh My Zsh into {zsh_dir}')
            try:
                script = http_get_text(
                    'https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh', timeout=60, env=ctx.env
                )
                run_cmd(
                    ['sh', '-s', '--', '--unattended'],
                    ctx,
                    input_text=script,
                    env={'ZSH': str(zsh_dir), 'RUNZSH': 'no', 'CHSH': 'no', 'KEEP_ZSHRC': 'yes'},
                    capture=False,
                )
            except (OSError, urllib.error.URLError) as exc:
                ctx.warn(f'  Oh My Zsh install failed: {exc}')
    else:
        ctx.log(f'Oh My Zsh already present at {zsh_dir}')

    ctx.log('Cloning Oh My Zsh plugins')
    plugins_dir = zsh_dir / 'custom' / 'plugins'
    plugins_dir.mkdir(parents=True, exist_ok=True)
    for url, name in _OHMYZSH_PLUGINS:
        dest = plugins_dir / name
        if dest.is_dir():
            ctx.log(f'  {name} already present')
            continue
        if not run_cmd(['git', 'clone', '--depth=1', '--quiet', url, str(dest)], ctx).ok:
            ctx.warn(f'  clone failed: {name}')


def run_mise_install(ctx: InstallContext) -> None:
    """Run `mise install` in dotfiles_dir when mise is available."""
    if cmd_exists('mise', ctx):
        ctx.log("Running 'mise install' for declared runtimes")
        run_cmd(['mise', 'install'], ctx, cwd=ctx.dotfiles_dir)


def ensure_zshenv_zdotdir(ctx: InstallContext) -> None:
    """Ensure ~/.zshenv bootstraps ZDOTDIR=$HOME/.config/zsh."""
    zshenv = ctx.home / '.zshenv'
    existing = zshenv.read_text(encoding='utf-8', errors='replace') if zshenv.is_file() else ''
    if 'ZDOTDIR' not in existing:
        ctx.log('Writing ZDOTDIR bootstrap to ~/.zshenv')
        with zshenv.open('a', encoding='utf-8', newline='\n') as handle:
            handle.write('export ZDOTDIR=$HOME/.config/zsh\n')


def _set_git_if_changed(ctx: InstallContext, key: str, value: str) -> None:
    cur_res = run_cmd(['git', 'config', '--global', '--get', key], ctx)
    current = cur_res.stdout.strip() if cur_res.ok else '__unset__'
    if current != value:
        run_cmd(['git', 'config', '--global', key, value], ctx)
        ctx.log(f'set git {key} = {value}')


def _unset_git_if_value(ctx: InstallContext, key: str, value: str) -> None:
    cur_res = run_cmd(['git', 'config', '--global', '--get', key], ctx)
    if cur_res.ok and cur_res.stdout.strip() == value:
        run_cmd(['git', 'config', '--global', '--unset', key], ctx)
        ctx.log(f'unset git {key} (was {value})')


def _ensure_git_multi_value(ctx: InstallContext, key: str, value: str) -> None:
    cur_res = run_cmd(['git', 'config', '--global', '--get-all', key], ctx)
    existing = {line.strip() for line in cur_res.stdout.splitlines()} if cur_res.ok else set()
    if value not in existing:
        run_cmd(['git', 'config', '--global', '--add', key, value], ctx)
        ctx.log(f'added git {key} = {value}')


def _gh_has_repo_https_auth(ctx: InstallContext) -> bool:
    """Return True when GitHub CLI is authenticated with full repo scope for HTTPS credentials."""
    if not cmd_exists('gh', ctx):
        return False
    extra_env: dict[str, str] | None = None
    if ctx.proxy_url:
        effective = _git_proxy_url(ctx.proxy_url)
        if effective != ctx.proxy_url:
            extra_env = {'HTTP_PROXY': effective, 'HTTPS_PROXY': effective}
    res = run_cmd(['gh', 'auth', 'status'], ctx, env=extra_env)
    return res.ok and "'repo'" in f'{res.stdout}\n{res.stderr}'


def _git_proxy_url(proxy_url: str) -> str:
    """Prefer socks5h:// for mixed-port proxies (e.g. Clash 7890) since Git HTTPS is faster over SOCKS5h."""
    parsed = urlparse(proxy_url if '://' in proxy_url else f'http://{proxy_url}')
    if parsed.scheme in {'http', 'https'} and parsed.hostname and parsed.port and is_socks5_proxy(proxy_url):
        return f'socks5h://{parsed.hostname}:{parsed.port}'
    return proxy_url


def _sync_git_proxy(ctx: InstallContext, *, probe_proxy: bool, force_proxy: bool) -> None:
    if force_proxy and ctx.proxy_url:
        effective = _git_proxy_url(ctx.proxy_url)
        _set_git_if_changed(ctx, 'http.proxy', effective)
        _set_git_if_changed(ctx, 'https.proxy', effective)
        return
    if not probe_proxy:
        return
    if ctx.proxy_url and is_proxy_reachable(ctx.proxy_url):
        effective = _git_proxy_url(ctx.proxy_url)
        _set_git_if_changed(ctx, 'http.proxy', effective)
        _set_git_if_changed(ctx, 'https.proxy', effective)
        return
    for key in ('http.proxy', 'https.proxy'):
        cur = run_cmd(['git', 'config', '--global', '--get', key], ctx)
        if cur.ok and '127.0.0.1:7890' in cur.stdout:
            run_cmd(['git', 'config', '--global', '--unset', key], ctx)
            ctx.log(f'cleared git {key} (7890 proxy unreachable)')


def configure_git_global(
    ctx: InstallContext, *, probe_proxy: bool = True, force_proxy: bool = False, longpaths: bool = False
) -> None:
    """Configure git global defaults, optional identity from env, and proxy settings."""
    if not cmd_exists('git', ctx):
        return

    for env_key, git_key in (('GIT_USER_NAME', 'user.name'), ('GIT_USER_EMAIL', 'user.email')):
        val = ctx.env.get(env_key, '').strip()
        if val:
            existing = run_cmd(['git', 'config', '--global', '--get', git_key], ctx)
            if not (existing.ok and existing.stdout.strip()):
                _set_git_if_changed(ctx, git_key, val)

    _set_git_if_changed(ctx, 'http.version', 'HTTP/2')
    _set_git_if_changed(ctx, 'protocol.version', '2')
    _set_git_if_changed(ctx, 'fetch.parallel', '0')
    _unset_git_if_value(ctx, 'http.postBuffer', '524288000')
    _unset_git_if_value(ctx, 'core.compression', '0')
    if longpaths:
        _set_git_if_changed(ctx, 'core.longpaths', 'true')
    _set_git_if_changed(ctx, 'core.quotepath', 'false')
    _sync_git_proxy(ctx, probe_proxy=probe_proxy, force_proxy=force_proxy)
    if _gh_has_repo_https_auth(ctx):
        run_cmd(['gh', 'auth', 'setup-git'], ctx)
        for prefix in ('git@github.com:', 'ssh://git@github.com/'):
            _ensure_git_multi_value(ctx, 'url.https://github.com/.insteadOf', prefix)


def _append_ssh_block(ssh_config: Path, content: str, block: str, *, is_windows: bool) -> str:
    prefix = '\n' if (content and not content.endswith('\n')) else ''
    with ssh_config.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(prefix + block)
    if not is_windows:
        ssh_config.chmod(0o600)
    return content + prefix + block


def configure_ssh_github_443(ctx: InstallContext) -> None:
    """Route github.com SSH traffic over port 443 (with conditional SOCKS5 proxy on Unix) idempotently."""
    ssh_dir = ctx.home / '.ssh'
    ssh_config = ssh_dir / 'config'
    ssh_dir.mkdir(parents=True, exist_ok=True)
    if not ctx.platform.is_windows:
        ssh_dir.chmod(0o700)
    if not ssh_config.exists():
        ssh_config.write_text('', encoding='utf-8')
        if not ctx.platform.is_windows:
            ssh_config.chmod(0o600)

    content = ssh_config.read_text(encoding='utf-8', errors='replace')
    if not re.search(r'(?m)^\s*Hostname\s+ssh\.github\.com\b', content):
        block = (
            'Host github.com\n  Hostname ssh.github.com\n  Port 443\n  User git\n'
            if ctx.platform.is_windows
            else (
                'Host github.com\n'
                '  Hostname ssh.github.com\n'
                '  Port 443\n'
                '  User git\n'
                '  ControlMaster auto\n'
                '  ControlPath ~/.ssh/cm-%C\n'
                '  ControlPersist 10m\n'
            )
        )
        content = _append_ssh_block(ssh_config, content, block, is_windows=ctx.platform.is_windows)
        ctx.log(f'appended github.com:443 block to {ssh_config}')

    if (
        not ctx.platform.is_windows
        and ctx.proxy_url
        and not re.search(r'(?m)^\s*ProxyCommand\b', content)
        and not re.search(r'(?m)^\s*Match\s+(?:original)?host\s+[^\n]*github\.com\b', content)
    ):
        parsed = urlparse(ctx.proxy_url if '://' in ctx.proxy_url else f'http://{ctx.proxy_url}')
        host = parsed.hostname or '127.0.0.1'
        port = parsed.port or 7890
        proxy_block = (
            f'Match host github.com,ssh.github.com exec "nc -z -w 1 {host} {port} >/dev/null 2>&1"\n'
            f'  ProxyCommand nc -X 5 -x {host}:{port} %h %p\n'
        )
        _append_ssh_block(ssh_config, content, proxy_block, is_windows=False)
        ctx.log(f'appended conditional github.com SOCKS5 ProxyCommand ({host}:{port}) to {ssh_config}')


def prune_stale_dotter_cache(ctx: InstallContext) -> None:
    """Remove stale script-managed agent entries from .dotter/cache.toml."""
    cache_file = ctx.dotfiles_dir / '.dotter' / 'cache.toml'
    if not cache_file.is_file():
        return
    try:
        lines = cache_file.read_text(encoding='utf-8-sig').splitlines(keepends=True)
        filtered = [line for line in lines if not _STALE_DOTTER_CACHE_RE.match(line)]
        if len(filtered) != len(lines):
            cache_file.write_text(''.join(filtered), encoding='utf-8')
    except OSError as exc:
        ctx.warn(f'  could not prune stale dotter cache: {exc}')


def deploy_dotter(ctx: InstallContext, *, fatal: bool = False) -> bool:
    """Deploy dotfiles symlinks via dotter."""
    if not cmd_exists('dotter', ctx):
        msg = 'dotter not on PATH — skipping symlinks. Open a new shell and re-run.'
        if fatal:
            ctx.err(msg)
            return False
        ctx.warn(msg)
        return True

    prune_stale_dotter_cache(ctx)
    ctx.log('Symlinking dotfiles via dotter')
    args = ['dotter', '-v', '--force'] if ctx.platform.is_windows else ['dotter', '-v', '--force', '--noconfirm']
    res = run_cmd(args, ctx, cwd=ctx.dotfiles_dir, capture=True)

    combined = '\n'.join(part for part in (res.stdout, res.stderr) if part)
    for line in combined.splitlines():
        if ctx.platform.is_windows and re.search(r'already exists\. Skipping\.|Some files were skipped\.', line):
            ctx.warn(line.replace('[ERROR]', '[WARN ]'))
        else:
            print(line, flush=True)

    if not res.ok:
        if fatal:
            ctx.err('dotter exited with errors')
            return False
        ctx.warn('dotter exited with errors')
    return res.ok
