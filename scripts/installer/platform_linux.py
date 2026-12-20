"""Linux & WSL2 bootstrap orchestrator."""

from __future__ import annotations

import gzip
import os
import re
import shutil
import socket
import tarfile
import tempfile
import urllib.error
import zipfile
from pathlib import Path

from .agents import install_all_agent_ecosystem
from .common_steps import (
    configure_git_global,
    configure_ssh_github_443,
    deploy_dotter,
    ensure_zshenv_zdotdir,
    install_cargo_tools,
    install_oh_my_zsh,
    install_rust_toolchain,
    install_uv_and_tools,
)
from .context import InstallContext
from .native_installers import install_go_tool
from .shell import (
    cmd_exists,
    http_download,
    http_get_text,
    is_proxy_reachable,
    prepend_path,
    run_cmd,
    sha256_file,
    which,
)


_PROXY_ENV_KEYS: tuple[str, ...] = (
    'http_proxy',
    'https_proxy',
    'all_proxy',
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'ALL_PROXY',
    'GLOBAL_AGENT_HTTP_PROXY',
    'GLOBAL_AGENT_HTTPS_PROXY',
)

_APT_BASE_PKGS: tuple[str, ...] = (
    'zsh',
    'fzf',
    'ripgrep',
    'fd-find',
    'bat',
    'neovim',
    'cmake',
    'curl',
    'git',
    'build-essential',
    'pkg-config',
    'libssl-dev',
    'tmux',
    'mosh',
    'libfontconfig1-dev',
    'libfreetype6-dev',
    'libharfbuzz-dev',
    'at-spi2-core',
    'libxcb1-dev',
    'libxcb-render0-dev',
    'libxcb-shape0-dev',
    'libxcb-xfixes0-dev',
    'unzip',
    'ca-certificates',
    'gnupg',
    'jq',
    'ffmpeg',
)

_LINUX_CARGO_TOOLS: list[tuple[str, str]] = [
    ('dotter', 'dotter'),
    ('cargo-update', 'cargo-install-update'),
    ('cargo-make', 'cargo-make'),
    ('vivid', 'vivid'),
    ('bottom', 'btm'),
    ('bat', 'bat'),
    ('abtop', 'abtop'),
    ('silicon', 'silicon'),
    ('ast-grep', 'ast-grep'),
]
_LINUX_CARGO_OVERRIDES: dict[str, list[str]] = {
    'silicon': ['--git', 'https://github.com/Aloxaf/silicon', '--tag', 'v0.5.3', '--locked', 'silicon']
}

_BASHRC_PROXY_START = '# >>> dotfiles proxy >>>'
_BASHRC_PROXY_END = '# <<< dotfiles proxy <<<'
_BASHRC_PROXY_BLOCK = """
# >>> dotfiles proxy >>>
# Clash proxy — only exported when 127.0.0.1:7890 is reachable; otherwise clean stale values.
if (exec 3<>/dev/tcp/127.0.0.1/7890) 2>/dev/null; then
  export PROXY_URL="http://127.0.0.1:7890"
  export http_proxy="$PROXY_URL" https_proxy="$PROXY_URL" all_proxy="$PROXY_URL"
  export HTTP_PROXY="$PROXY_URL" HTTPS_PROXY="$PROXY_URL" ALL_PROXY="$PROXY_URL"
  export GLOBAL_AGENT_HTTP_PROXY="$PROXY_URL" GLOBAL_AGENT_HTTPS_PROXY="$PROXY_URL"
  export GLOBAL_AGENT_NO_PROXY="localhost,127.0.0.1"
  export NODE_USE_ENV_PROXY=1
else
  for _v in http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY \\
            GLOBAL_AGENT_HTTP_PROXY GLOBAL_AGENT_HTTPS_PROXY; do
    case "${!_v:-}" in *127.0.0.1:7890*) unset "$_v" ;; esac
  done
  unset _v GLOBAL_AGENT_NO_PROXY NODE_USE_ENV_PROXY
fi
# <<< dotfiles proxy <<<
"""


def _patch_bashrc_proxy_block(ctx: InstallContext) -> None:
    bashrc = ctx.home / '.bashrc'
    if not bashrc.is_file():
        return
    content = bashrc.read_text(encoding='utf-8', errors='replace')
    if _BASHRC_PROXY_START in content:
        broken_line = '  exec 3>&- 3<&- 2>/dev/null || true\n'
        start_idx = content.find(_BASHRC_PROXY_START)
        end_idx = content.find(_BASHRC_PROXY_END, start_idx)
        if broken_line in content and end_idx != -1:
            section = content[start_idx:end_idx].replace(broken_line, '')
            bashrc.write_text(content[:start_idx] + section + content[end_idx:], encoding='utf-8')
        return
    if 'mirrors common/zsh/.zshenv' in content:
        ctx.log('替换 ~/.bashrc 里的旧代理块（静态 exports）')  # noqa: RUF001
        kept: list[str] = []
        skipping = False
        for line in content.splitlines(keepends=True):
            if 'mirrors common/zsh/.zshenv' in line:
                skipping = True
                continue
            if skipping and line.strip() == 'export NODE_USE_ENV_PROXY=1':
                skipping = False
                continue
            if not skipping:
                kept.append(line)
        bashrc.write_text(''.join(kept), encoding='utf-8')
    ctx.log('写入 ~/.bashrc 代理块（探测后启用）')  # noqa: RUF001
    with bashrc.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(_BASHRC_PROXY_BLOCK)


def _configure_proxy_and_bashrc(ctx: InstallContext) -> bool:
    reachable = is_proxy_reachable(ctx.proxy_url)
    if reachable:
        ctx.log('检测到 7890 代理 — 设置全局 http(s)_proxy')
        for key in _PROXY_ENV_KEYS:
            ctx.env[key] = ctx.proxy_url
        for key in ('no_proxy', 'NO_PROXY', 'GLOBAL_AGENT_NO_PROXY'):
            ctx.env[key] = 'localhost,127.0.0.1'
        ctx.env['NODE_USE_ENV_PROXY'] = '1'
    else:
        for key in _PROXY_ENV_KEYS:
            if '127.0.0.1:7890' in ctx.env.get(key, ''):
                ctx.env.pop(key, None)
        if ctx.env.get('NODE_USE_ENV_PROXY') == '1':
            ctx.env.pop('NODE_USE_ENV_PROXY', None)
        if ctx.platform.is_wsl:
            mode_res = run_cmd(['wslinfo', '--networking-mode'], ctx)
            net_mode = mode_res.stdout.strip() if mode_res.ok and mode_res.stdout.strip() else 'unknown'
            ctx.warn(
                f'未检测到 7890 代理（WSL 网络模式: {net_mode}，127.0.0.1 不是 Windows 宿主）— 已清除继承的代理变量，直连出网'  # noqa: RUF001
            )
            ctx.warn(
                '  需要走代理时：Windows 侧 Clash 打开 Allow LAN 后改连宿主 IP，或让 .wslconfig 的 networkingMode=mirrored 生效'  # noqa: RUF001
            )
        else:
            ctx.warn('未检测到 7890 代理（Clash 未运行？）— 已清除继承的代理变量，直连出网')  # noqa: RUF001

    _patch_bashrc_proxy_block(ctx)
    return reachable


def _sudo_write_file(ctx: InstallContext, path: Path, content: str) -> bool:
    return run_cmd(['sudo', 'tee', str(path)], ctx, input_text=content).ok


def _configure_ubuntu_apt_mirror_and_proxy(ctx: InstallContext, proxy_reachable: bool) -> None:
    os_release = Path('/etc/os-release')
    if os_release.is_file():
        text = os_release.read_text(encoding='utf-8', errors='replace')
        if re.search(r'(?m)^ID=ubuntu$', text):
            mirror = ctx.env.get('APT_MIRROR') or 'https://mirrors.aliyun.com/ubuntu/'
            codename_match = re.search(r'(?m)^VERSION_CODENAME=(.+)$', text)
            codename = codename_match.group(1).strip().strip('"') if codename_match else ''
            if not codename:
                lsb = run_cmd(['lsb_release', '-cs'], ctx)
                codename = lsb.stdout.strip() if lsb.ok else ''
            if codename:
                deb822 = Path('/etc/apt/sources.list.d/ubuntu.sources')
                sources = deb822 if deb822.is_file() else Path('/etc/apt/sources.list')
                existing = sources.read_text(encoding='utf-8', errors='replace') if sources.is_file() else ''
                if mirror in existing:
                    ctx.log(f'apt 已使用镜像源 {mirror} — 跳过换源')
                else:
                    ctx.log(f'切换 apt 源到国内镜像: {mirror} ({codename})')
                    run_cmd(['sudo', 'cp', str(sources), f'{sources}.bak'], ctx)
                    if sources == deb822:
                        body = (
                            f'Types: deb\nURIs: {mirror}\n'
                            f'Suites: {codename} {codename}-updates {codename}-backports\n'
                            'Components: main universe restricted multiverse\n'
                            'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n\n'
                            f'Types: deb\nURIs: {mirror}\nSuites: {codename}-security\n'
                            'Components: main universe restricted multiverse\n'
                            'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n'
                        )
                    else:
                        body = (
                            '\n'.join(
                                f'deb {mirror} {suite} main universe restricted multiverse'
                                for suite in (
                                    codename,
                                    f'{codename}-updates',
                                    f'{codename}-backports',
                                    f'{codename}-security',
                                )
                            )
                            + '\n'
                        )
                    _sudo_write_file(ctx, sources, body)

    proxy_conf = Path('/etc/apt/apt.conf.d/01proxy')
    existing_proxy = proxy_conf.read_text(encoding='utf-8', errors='replace') if proxy_conf.is_file() else ''
    if proxy_reachable:
        if ctx.proxy_url in existing_proxy:
            ctx.log('apt 已走 7890 代理 — 跳过')
        else:
            ctx.log('配置 apt 走 7890 代理')
            _sudo_write_file(
                ctx, proxy_conf, f'Acquire::http::Proxy "{ctx.proxy_url}";\nAcquire::https::Proxy "{ctx.proxy_url}";\n'
            )
    elif ctx.proxy_url and ctx.proxy_url in existing_proxy:
        ctx.log(f'清除失效的 apt 代理配置 ({proxy_conf})')
        run_cmd(['sudo', 'rm', '-f', str(proxy_conf)], ctx)


def _install_apt_base_packages(ctx: InstallContext) -> bool:
    missing: list[str] = []
    for pkg in _APT_BASE_PKGS:
        res = run_cmd(['dpkg-query', '-W', '-f=${db:Status-Status}', pkg], ctx)
        if not res.ok or res.stdout.strip() != 'installed':
            missing.append(pkg)
    if missing:
        ctx.log('Updating apt and installing missing base packages')
        for args in (['update', '-qq'], ['install', '-y', '-qq', *missing]):
            result = run_cmd(['sudo', 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', *args], ctx, capture=False)
            if not result.ok:
                ctx.sudo_unavailable = result.returncode in {1, 127}
                ctx.err(f'Base package installation failed (apt-get {args[0]}, exit {result.returncode}).')
                return False
    else:
        ctx.log('apt base packages already installed — skipping (no sudo)')

    if ctx.platform.is_wsl and not run_cmd(['dpkg', '-s', 'wslu'], ctx).ok:
        run_cmd(['sudo', 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'install', '-y', '-qq', 'wslu'], ctx)
    return True


def _install_node24_linux(ctx: InstallContext) -> None:
    node_major = 0
    if cmd_exists('node', ctx, local_only=True):
        ver = run_cmd(['node', '-p', 'process.versions.node.split(".")[0]'], ctx)
        if ver.ok and ver.stdout.strip().isdigit():
            node_major = int(ver.stdout.strip())
    if node_major < 24:
        ctx.log(f'Installing Node.js 24.x via NodeSource (current major: {node_major or "none"})')
        try:
            script = http_get_text('https://deb.nodesource.com/setup_24.x', timeout=60, env=ctx.env)
            run_cmd(
                ['sudo', '--preserve-env=http_proxy,https_proxy,HTTP_PROXY,HTTPS_PROXY,no_proxy,NO_PROXY', 'bash', '-'],
                ctx,
                input_text=script,
                capture=False,
            )
            run_cmd(
                ['sudo', 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'install', '-y', '-qq', 'nodejs'],
                ctx,
                capture=False,
            )
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  NodeSource install failed: {exc}')
    else:
        ctx.log(f'Node.js v{node_major} meets the Node.js 24+ requirement — skipping NodeSource')

    if cmd_exists('npm', ctx) and not run_cmd(['npm', 'config', 'set', 'prefix', str(ctx.home / '.local')], ctx).ok:
        ctx.warn('  npm prefix config failed')


def _install_apt_repo_package(
    ctx: InstallContext,
    *,
    cmd_name: str,
    pkg_name: str,
    label: str,
    key_url: str,
    keyring_path: Path,
    dearmor: bool,
    list_path: Path,
    repo_line: str,
) -> None:
    if cmd_exists(cmd_name, ctx):
        return
    ctx.log(f'Installing {label} via official apt repo')
    run_cmd(['sudo', 'mkdir', '-p', str(keyring_path.parent)], ctx)
    try:
        key_bytes = http_get_text(key_url, timeout=60, env=ctx.env) if dearmor else ''
        if dearmor:
            run_cmd(['sudo', 'gpg', '--yes', '--dearmor', '-o', str(keyring_path)], ctx, input_text=key_bytes)
        else:
            tmp_key = Path(tempfile.gettempdir()) / f'{pkg_name}-keyring.gpg'
            try:
                http_download(key_url, tmp_key, timeout=60, env=ctx.env)
                run_cmd(['sudo', 'cp', str(tmp_key), str(keyring_path)], ctx)
            finally:
                tmp_key.unlink(missing_ok=True)
        run_cmd(['sudo', 'chmod', 'go+r', str(keyring_path)], ctx)
        _sudo_write_file(ctx, list_path, repo_line.rstrip('\n') + '\n')
        run_cmd(['sudo', 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'update', '-qq'], ctx)
        if not run_cmd(
            ['sudo', 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'install', '-y', '-qq', pkg_name], ctx
        ).ok:
            ctx.warn(f'  {pkg_name} install failed')
    except (OSError, urllib.error.URLError) as exc:
        ctx.warn(f'  {pkg_name} repo setup failed: {exc}')


def _apt_has_candidate(ctx: InstallContext, tool: str) -> bool:
    policy = run_cmd(['apt-cache', 'policy', tool], ctx, env={'LC_ALL': 'C'})
    if not policy.ok:
        return False
    for line in policy.stdout.splitlines():
        if line.strip().startswith('Candidate:'):
            cand = line.split(':', 1)[1].strip()
            return bool(cand and cand != '(none)')
    return False


def _install_apt_or_release(ctx: InstallContext, tool: str, url: str, member: str) -> None:
    if cmd_exists(tool, ctx):
        return
    if _apt_has_candidate(ctx, tool):
        ctx.log(f'Installing {tool} via apt')
        if run_cmd(['sudo', 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'install', '-y', '-qq', tool], ctx).ok:
            return
    if not url:
        ctx.warn(f'  No {tool} release fallback for {ctx.platform.arch}')
        return
    ctx.log(f'Installing {tool} from its upstream release')
    tmp_dir = Path(tempfile.mkdtemp(prefix=f'{tool}-rel-'))
    try:
        archive_path = tmp_dir / 'release.tar.gz'
        http_download(url, archive_path, timeout=120, env=ctx.env)
        dest_bin = tmp_dir / tool
        with tarfile.open(archive_path, 'r:gz') as tar:
            extracted = tar.extractfile(member)
            if extracted is None:
                ctx.warn(f'  {tool} archive missing member {member}')
                return
            dest_bin.write_bytes(extracted.read())
        dest_bin.chmod(0o755)
        if not run_cmd([str(dest_bin), '--version'], ctx).ok:
            ctx.warn(f'  {tool} release binary validation failed')
            return
        ctx.local_bin.mkdir(parents=True, exist_ok=True)
        final_bin = ctx.local_bin / tool
        shutil.copy2(dest_bin, final_bin)
        final_bin.chmod(0o755)
    except (OSError, urllib.error.URLError, tarfile.TarError, KeyError) as exc:
        ctx.warn(f'  {tool} install failed: {exc}')
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _supports_tailremote(ctx: InstallContext) -> bool:
    return (
        ctx.platform.is_linux
        and not ctx.platform.is_wsl
        and ctx.platform.arch == 'x64'
        and cmd_exists('pacman', ctx)
        and cmd_exists('Hyprland', ctx)
    )


def _enable_tailremote(ctx: InstallContext) -> bool:
    command = ['systemctl', '--user', 'enable', '--now', 'tailremote-host.service']
    if not run_cmd(command, ctx, capture=False).ok:
        ctx.err(f'TailRemote installed but service setup failed. Retry with: {" ".join(command)}')
        return False
    return True


def install_tailremote(ctx: InstallContext) -> bool:
    """Install the official Arch package and enable the user service."""
    if not _supports_tailremote(ctx):
        ctx.err('TailRemote requires native x86_64 Arch Linux / Omarchy with pacman and Hyprland.')
        return False
    if run_cmd(['pacman', '-Q', 'tailremote'], ctx).ok:
        ctx.log('TailRemote already installed')
        return _enable_tailremote(ctx)

    name = 'tailremote-x86_64.pkg.tar.zst'
    ctx.log('Installing TailRemote')
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / name
        for base in (
            'https://github.com/LewisOrton/tailremote/releases/latest/download',
            'https://dl.tailremote.com/releases/latest',
        ):
            try:
                sums = http_get_text(f'{base}/SHA256SUMS.txt', timeout=60, env=ctx.env)
                match = re.search(rf'^([a-fA-F0-9]{{64}}) +[*]?{re.escape(name)}$', sums, re.MULTILINE)
                if not match:
                    ctx.warn(f'TailRemote checksum missing from {base}')
                    continue
                http_download(f'{base}/{name}', package, env=ctx.env)
            except (OSError, RuntimeError) as exc:
                ctx.warn(f'TailRemote download failed: {exc}')
                continue
            if sha256_file(package) != match[1].upper():
                ctx.err('TailRemote SHA256 mismatch')
                return False
            if not run_cmd(['sudo', 'pacman', '-U', '--needed', '--noconfirm', str(package)], ctx, capture=False).ok:
                ctx.err('TailRemote installation failed')
                return False
            return _enable_tailremote(ctx)
    ctx.err('Could not download TailRemote and its checksum')
    return False


def _ensure_tailscale_linux(ctx: InstallContext) -> None:
    if not cmd_exists('tailscale', ctx):
        ctx.log('Installing Tailscale')
        try:
            script = http_get_text('https://tailscale.com/install.sh', timeout=60, env=ctx.env)
            if not run_cmd(['sh'], ctx, input_text=script, capture=False).ok:
                ctx.warn('  tailscale install failed')
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  tailscale install failed: {exc}')
    if not cmd_exists('tailscale', ctx):
        return
    if (
        cmd_exists('systemctl', ctx)
        and not run_cmd(['systemctl', 'is-active', '--quiet', 'tailscaled'], ctx).ok
        and not run_cmd(['sudo', 'systemctl', 'enable', '--now', 'tailscaled'], ctx).ok
    ):
        ctx.warn("  tailscaled start failed (WSL without systemd? use the Windows host's Tailscale)")
    if not run_cmd(['tailscale', 'status'], ctx).ok:
        ctx.log('  Attempting Tailscale connection (up to 10 seconds)')
        if not run_cmd(['sudo', '-n', 'tailscale', 'up', '--timeout=10s'], ctx).ok:
            ctx.warn("  Tailscale is pending. Run 'sudo tailscale up' after setup to connect.")


def _install_witr_and_debian_links(ctx: InstallContext) -> None:
    if not cmd_exists('witr', ctx):
        ctx.log('Installing witr via upstream install.sh')
        ctx.local_bin.mkdir(parents=True, exist_ok=True)
        (ctx.home / '.local' / 'share' / 'man' / 'man1').mkdir(parents=True, exist_ok=True)
        try:
            script = http_get_text(
                'https://raw.githubusercontent.com/pranshuparmar/witr/main/install.sh', timeout=60, env=ctx.env
            )
            if not run_cmd(['bash'], ctx, input_text=script, env={'INSTALL_PREFIX': str(ctx.home / '.local')}).ok:
                ctx.warn('  witr install failed')
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  witr install failed: {exc}')

    ctx.local_bin.mkdir(parents=True, exist_ok=True)
    for debian_cmd, short_name in (('fdfind', 'fd'), ('batcat', 'bat')):
        found = which(debian_cmd, ctx)
        dest = ctx.local_bin / short_name
        if found and not dest.exists() and not dest.is_symlink():
            dest.symlink_to(found)
    prepend_path(ctx, ctx.local_bin)


def _install_linux_third_party_tools(ctx: InstallContext) -> None:
    _ensure_tailscale_linux(ctx)

    if not ctx.platform.is_wsl:
        _install_apt_repo_package(
            ctx,
            cmd_name='wezterm',
            pkg_name='wezterm',
            label='WezTerm',
            key_url='https://apt.fury.io/wez/gpg.key',
            keyring_path=Path('/etc/apt/keyrings/wezterm-fury.gpg'),
            dearmor=True,
            list_path=Path('/etc/apt/sources.list.d/wezterm.list'),
            repo_line='deb [signed-by=/etc/apt/keyrings/wezterm-fury.gpg] https://apt.fury.io/wez/ * *',
        )
        _install_apt_repo_package(
            ctx,
            cmd_name='code',
            pkg_name='code',
            label='VS Code',
            key_url='https://packages.microsoft.com/keys/microsoft.asc',
            keyring_path=Path('/etc/apt/keyrings/packages.microsoft.gpg'),
            dearmor=True,
            list_path=Path('/etc/apt/sources.list.d/vscode.list'),
            repo_line='deb [signed-by=/etc/apt/keyrings/packages.microsoft.gpg] https://packages.microsoft.com/repos/code stable main',
        )
    else:
        ctx.log('  WSL detected — VS Code available via Windows host (code .)')

    dpkg_arch_res = run_cmd(['dpkg', '--print-architecture'], ctx)
    dpkg_arch = dpkg_arch_res.stdout.strip() if dpkg_arch_res.ok and dpkg_arch_res.stdout.strip() else 'amd64'
    _install_apt_repo_package(
        ctx,
        cmd_name='gh',
        pkg_name='gh',
        label='GitHub CLI',
        key_url='https://cli.github.com/packages/githubcli-archive-keyring.gpg',
        keyring_path=Path('/etc/apt/keyrings/githubcli-archive-keyring.gpg'),
        dearmor=True,
        list_path=Path('/etc/apt/sources.list.d/github-cli.list'),
        repo_line=f'deb [arch={dpkg_arch} signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main',
    )
    _install_apt_repo_package(
        ctx,
        cmd_name='cloudflared',
        pkg_name='cloudflared',
        label='cloudflared',
        key_url='https://pkg.cloudflare.com/cloudflare-main.gpg',
        keyring_path=Path('/usr/share/keyrings/cloudflare-main.gpg'),
        dearmor=False,
        list_path=Path('/etc/apt/sources.list.d/cloudflared.list'),
        repo_line='deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main',
    )

    _install_witr_and_debian_links(ctx)

    if ctx.platform.arch == 'x64':
        ff_url = 'https://github.com/fastfetch-cli/fastfetch/releases/latest/download/fastfetch-linux-amd64-polyfilled.tar.gz'
        ff_member = 'fastfetch-linux-amd64-polyfilled/usr/bin/fastfetch'
        eza_url = 'https://github.com/eza-community/eza/releases/latest/download/eza_x86_64-unknown-linux-musl.tar.gz'
    elif ctx.platform.arch == 'arm64':
        ff_url = 'https://github.com/fastfetch-cli/fastfetch/releases/latest/download/fastfetch-linux-aarch64-polyfilled.tar.gz'
        ff_member = 'fastfetch-linux-aarch64-polyfilled/usr/bin/fastfetch'
        eza_url = 'https://github.com/eza-community/eza/releases/latest/download/eza_aarch64-unknown-linux-gnu.tar.gz'
    else:
        ff_url, ff_member, eza_url = '', '', ''
    _install_apt_or_release(ctx, 'fastfetch', ff_url, ff_member)
    _install_apt_or_release(ctx, 'eza', eza_url, './eza')


def _install_prebuilt_yazi_and_treesitter(ctx: InstallContext) -> None:
    yazi_arch = 'x86_64' if ctx.platform.arch == 'x64' else ('aarch64' if ctx.platform.arch == 'arm64' else '')
    if not (cmd_exists('yazi', ctx) and cmd_exists('ya', ctx)):
        if not yazi_arch:
            ctx.warn(f'  unsupported arch ({ctx.platform.arch}) — skipping yazi')
        else:
            ctx.log('Installing yazi via official GitHub Release')
            tmp_dir = Path(tempfile.mkdtemp(prefix='yazi-'))
            try:
                zip_path = tmp_dir / 'yazi.zip'
                url = f'https://github.com/sxyazi/yazi/releases/latest/download/yazi-{yazi_arch}-unknown-linux-gnu.zip'
                http_download(url, zip_path, timeout=120, env=ctx.env)
                with zipfile.ZipFile(zip_path) as archive:
                    archive.extractall(tmp_dir)  # noqa: S202
                src_dir = tmp_dir / f'yazi-{yazi_arch}-unknown-linux-gnu'
                ctx.local_bin.mkdir(parents=True, exist_ok=True)
                for binary in ('yazi', 'ya'):
                    dst = ctx.local_bin / binary
                    shutil.copy2(src_dir / binary, dst)
                    dst.chmod(0o755)
                ctx.log(f'  -> yazi + ya -> {ctx.local_bin}')
            except (OSError, urllib.error.URLError, zipfile.BadZipFile) as exc:
                ctx.warn(f'  yazi install failed: {exc}')
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    if not cmd_exists('tree-sitter', ctx):
        ts_asset = (
            'tree-sitter-linux-x64.gz'
            if ctx.platform.arch == 'x64'
            else ('tree-sitter-linux-arm64.gz' if ctx.platform.arch == 'arm64' else '')
        )
        if not ts_asset:
            ctx.warn(f'  unsupported arch ({ctx.platform.arch}) — skipping tree-sitter')
        else:
            ctx.log('Installing tree-sitter CLI via official GitHub Release')
            tmp_dir = Path(tempfile.mkdtemp(prefix='tree-sitter-'))
            try:
                gz_path = tmp_dir / 'ts.gz'
                url = f'https://github.com/tree-sitter/tree-sitter/releases/latest/download/{ts_asset}'
                http_download(url, gz_path, timeout=120, env=ctx.env)
                ctx.local_bin.mkdir(parents=True, exist_ok=True)
                dst = ctx.local_bin / 'tree-sitter'
                with gzip.open(gz_path, 'rb') as src_f, dst.open('wb') as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                dst.chmod(0o755)
                ctx.log(f'  -> tree-sitter -> {ctx.local_bin}')
            except (OSError, urllib.error.URLError) as exc:
                ctx.warn(f'  tree-sitter install failed: {exc}')
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)


def _go_meets_1_25(ctx: InstallContext) -> bool:
    if not cmd_exists('go', ctx):
        return False
    res = run_cmd(['go', 'env', 'GOVERSION'], ctx)
    match = re.match(r'^go(\d+)\.(\d+)', res.stdout.strip()) if res.ok else None
    if not match:
        return False
    major, minor = int(match.group(1)), int(match.group(2))
    return major > 1 or (major == 1 and minor >= 25)


def _ensure_go_and_tools(ctx: InstallContext) -> None:
    if not _go_meets_1_25(ctx) and cmd_exists('mise', ctx):
        ctx.log('Installing a compatible Go toolchain via mise')
        if run_cmd(['mise', 'install', 'go@latest'], ctx, capture=False).ok:
            where_res = run_cmd(['mise', 'where', 'go@latest'], ctx)
            if where_res.ok and where_res.stdout.strip():
                prepend_path(ctx, Path(where_res.stdout.strip()) / 'bin', require_exists=True)
        else:
            ctx.warn('  Could not install a compatible Go toolchain')

    if not _go_meets_1_25(ctx):
        ctx.warn('  Skipping lazygit, lazydocker, and vhs because Go 1.25 or newer is unavailable')
        return

    ctx.log('Installing lazygit + lazydocker + vhs via go install')
    for mod, tool in (
        ('github.com/jesseduffield/lazygit', 'lazygit'),
        ('github.com/jesseduffield/lazydocker', 'lazydocker'),
        ('github.com/charmbracelet/vhs', 'vhs'),
    ):
        install_go_tool(ctx, mod, tool)
    gobin = run_cmd(['go', 'env', 'GOBIN'], ctx).stdout.strip()
    if not gobin:
        gopath = run_cmd(['go', 'env', 'GOPATH'], ctx).stdout.strip()
        if gopath:
            gobin = str(Path(gopath.split(os.pathsep)[0]) / 'bin')
    if gobin:
        prepend_path(ctx, Path(gobin), require_exists=True)


def _install_mise_go_and_starship(ctx: InstallContext) -> None:
    if not cmd_exists('mise', ctx):
        ctx.log('Installing mise')
        try:
            script = http_get_text('https://mise.jdx.dev/install.sh', timeout=60, env=ctx.env)
            run_cmd(['sh'], ctx, input_text=script, capture=False)
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  mise install failed: {exc}')
        prepend_path(ctx, ctx.local_bin, require_exists=True)

    _ensure_go_and_tools(ctx)

    if not cmd_exists('starship', ctx):
        ctx.log('Installing starship prompt')
        try:
            script = http_get_text('https://starship.rs/install.sh', timeout=60, env=ctx.env)
            run_cmd(['sh', '-s', '--', '-y'], ctx, input_text=script, capture=False)
        except (OSError, urllib.error.URLError) as exc:
            ctx.warn(f'  starship install failed: {exc}')


def _configure_wsl_conf_and_hostname(ctx: InstallContext) -> None:
    if not ctx.platform.is_wsl:
        return
    src = ctx.dotfiles_dir / 'windows' / 'wsl' / 'wsl.conf'
    dst = Path('/etc/wsl.conf')
    if src.is_file():
        if dst.is_file() and src.read_bytes() == dst.read_bytes():
            ctx.log('wsl.conf already up to date — skipping')
        else:
            ctx.log(f'Deploying {src} -> {dst}')
            run_cmd(['sudo', 'cp', str(src), str(dst)], ctx)
    else:
        ctx.warn(f'wsl.conf not found at {src} — skipping')

    if ctx.set_hostname:
        ctx.log(f'Setting hostname -> {ctx.set_hostname}')
        run_cmd(['sudo', 'hostnamectl', 'set-hostname', ctx.set_hostname], ctx)
    else:
        ctx.log(f'SET_HOSTNAME not provided — leaving hostname unchanged ({socket.gethostname()})')


def run_linux_install(ctx: InstallContext) -> int:
    """Execute the full Linux / WSL2 bootstrap workflow."""
    if ctx.platform.is_wsl:
        if ctx.platform.wsl_release:
            ctx.log(f'WSL detected (engine {ctx.platform.wsl_release})')
        else:
            ctx.log('WSL detected (engine version unavailable)')
    else:
        ctx.log('Pure Linux detected')

    # Arch hosts cannot reach the third-party tools step after the APT bootstrap.
    if _supports_tailremote(ctx):
        install_tailremote(ctx)

    proxy_reachable = _configure_proxy_and_bashrc(ctx)
    ctx.env['DEBIAN_FRONTEND'] = 'noninteractive'
    _configure_ubuntu_apt_mirror_and_proxy(ctx, proxy_reachable)
    if not _install_apt_base_packages(ctx):
        return 1

    _install_node24_linux(ctx)
    _install_linux_third_party_tools(ctx)

    if not install_rust_toolchain(ctx, fatal_on_fail=True):
        return 1
    install_cargo_tools(ctx, _LINUX_CARGO_TOOLS, special_args=_LINUX_CARGO_OVERRIDES)
    _install_prebuilt_yazi_and_treesitter(ctx)
    _install_mise_go_and_starship(ctx)
    install_oh_my_zsh(ctx)
    install_uv_and_tools(ctx)
    install_all_agent_ecosystem(ctx)

    _configure_wsl_conf_and_hostname(ctx)
    ensure_zshenv_zdotdir(ctx)

    local_toml = ctx.dotfiles_dir / '.dotter' / 'local.toml'
    if local_toml.is_file():
        ctx.log('.dotter/local.toml already exists')
    else:
        ctx.log('Creating .dotter/local.toml (packages: common + linux)')
        local_toml.write_text('packages = [ "common", "linux" ]\n', encoding='utf-8')

    configure_git_global(ctx, probe_proxy=True)
    configure_ssh_github_443(ctx)

    if not deploy_dotter(ctx, fatal=True):
        return 1

    if cmd_exists('wezterm', ctx):
        (ctx.home / '.local' / 'share' / 'wezterm' / 'sessions').mkdir(parents=True, exist_ok=True)

    zsh_bin = which('zsh', ctx) or '/usr/bin/zsh'
    if ctx.env.get('SHELL', '') != zsh_bin:
        ctx.log(f'Default shell is {ctx.env.get("SHELL", "")} — to switch, run: chsh -s {zsh_bin}')

    ctx.warn(
        'ego lite has no Linux release. On WSL, install it on the Windows host with '
        '`python install.py` and finish GUI onboarding.'
    )
    ctx.log("Done. Open a new terminal (or 'wsl --shutdown' on WSL) to pick up the environment.")
    print('\n' + '=' * 60, flush=True)
    return 0
