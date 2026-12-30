#!/usr/bin/env bash
# Bash 3.2+ (including the system Bash on macOS). No Python, git or jq required.
set -eo pipefail

root=$(cd -- "$(dirname -- "$0")" && pwd)
pins="$root/scripts/installer/bootstrap.sha256"
local_proxies=(http://127.0.0.1:7890 http://127.0.0.1:7897)
bin="$HOME/.local/bin"
unset proxy
prepare=false
clash=false
offline_mode=false
installer_args=()

die() { echo "[bootstrap] $*" >&2; exit 1; }

while (( $# )); do
    case "$1" in
        --prepare-only) prepare=true ;;
        --clash) clash=true ;;
        --proxy-url)
            [[ $# -gt 1 && $2 != --* ]] || die 'Missing --proxy-url value (use --proxy-url= for direct access)'
            shift
            proxy=$1 ;;
        --proxy-url=*) proxy=${1#*=} ;;
        -h|--help)
            echo 'Usage: bash bootstrap.sh [--prepare-only] [--clash | --proxy-url URL] [install.py options]'
            echo 'Default: prepare networking, uv and Python, then run install.py. Use --proxy-url= for direct access.'
            exit 0 ;;
        *)
            case "$1" in --dry-run|--scan-desktop-apps|--uninstallagents|--uninstall-agents) offline_mode=true ;; esac
            installer_args+=("$1") ;;
    esac
    shift
done
[[ -f "$root/install.py" && -f "$pins" ]] || die 'Run from a complete checkout of the dotfiles repository.'
if $clash && [[ -n ${proxy+x} ]]; then die 'Use either --clash or --proxy-url.'; fi

case "$(uname -m)" in
    x86_64|amd64) arch=x86_64 ;;
    arm64|aarch64) arch=aarch64 ;;
    *) die "Unsupported architecture: $(uname -m)" ;;
esac
os=$(uname -s)
case "$os" in
    Darwin) target=apple-darwin ;;
    Linux)
        target=unknown-linux-gnu
        if compgen -G '/lib/ld-musl-*.so.1' >/dev/null; then target=unknown-linux-musl; fi ;;
    *) die 'Use bootstrap.cmd on Windows.' ;;
esac

# The same release pins are used by bootstrap.ps1.
pin() {
    awk -v suffix="$1" 'substr($2, length($2) - length(suffix) + 1) == suffix {print; exit}' "$pins"
}
verify() {
    local digest
    if [[ "$os" == Darwin ]]; then digest=$(shasum -a 256 "$1"); else digest=$(sha256sum "$1"); fi
    [[ -n "$2" && ${digest%% *} == "$2" ]] || die "SHA-256 mismatch: $1"
}
uv_name="uv-$arch-$target"
read -r uv_hash uv_release <<< "$(pin "/$uv_name.tar.gz")"
[[ -n "$uv_release" ]] || die "No uv release for $uv_name"
uv_url="https://github.com/astral-sh/uv/releases/download/$uv_release"

as_root() {
    if (( EUID == 0 )); then
        "$@"
    else
        sudo --preserve-env=http_proxy,https_proxy,HTTP_PROXY,HTTPS_PROXY,no_proxy,NO_PROXY "$@"
    fi
}
set_proxy() {
    unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
    if [[ -n "$1" ]]; then
        export http_proxy="$1" https_proxy="$1" all_proxy="$1" HTTP_PROXY="$1" HTTPS_PROXY="$1" ALL_PROXY="$1"
        export no_proxy=localhost,127.0.0.1 NO_PROXY=localhost,127.0.0.1
    else
        export no_proxy='*' NO_PROXY='*'
    fi
}
probe() {
    local result
    result=$(curl -q -fsL --proto '=https' --connect-timeout 3 --max-time 8 "$uv_url.sha256") &&
        [[ ${result%% *} == "$uv_hash" ]]
}

bootstrap_apt() {
    local opts=()
    if [[ $no_proxy == '*' ]]; then
        opts=(-o Acquire::http::Proxy=DIRECT -o Acquire::https::Proxy=DIRECT)
    fi
    as_root apt-get "${opts[@]}" "$@"
}

ensure_curl() {
    if command -v curl >/dev/null; then return; fi
    command -v apt-get >/dev/null || die 'Install curl and CA certificates first.'
    bootstrap_apt update
    bootstrap_apt install -y curl ca-certificates
}

start_clash() {
    local hash asset app mount
    if [[ "$os" == Darwin ]]; then
        app="/Applications/Clash Verge.app"
        if [[ -d "$HOME/Applications/Clash Verge.app" ]]; then app="$HOME/Applications/Clash Verge.app"; fi
        if [[ ! -d "$app" ]]; then
            [[ "$arch" == aarch64 ]] || die 'No bundled Intel Mac installer. Start a proxy or pass --proxy-url URL.'
            read -r hash asset <<< "$(pin '_aarch64.dmg')"
            verify "$root/common/vendor/$asset" "$hash"
            if [[ ! -w /Applications ]]; then app="$HOME/Applications/Clash Verge.app"; fi
            mount=$(mktemp -d)
            (
                trap 'hdiutil detach "$mount" -quiet; if [[ -d "$mount" ]]; then rmdir "$mount"; fi' EXIT
                hdiutil attach "$root/common/vendor/$asset" -readonly -nobrowse -mountpoint "$mount"
                ditto "$mount/Clash Verge.app" "$app"
            )
        fi
        open "$app"
    else
        if [[ -n $WSL_DISTRO_NAME ]] || grep -qi microsoft /proc/sys/kernel/osrelease; then
            die 'Start Clash on the Windows host. Use mirrored networking or --proxy-url http://HOST_IP:PORT in WSL.'
        fi
        [[ -n $DISPLAY || -n $WAYLAND_DISPLAY ]] || die 'No graphical session. Pass --proxy-url URL for a reachable proxy.'
        if ! command -v clash-verge >/dev/null; then
            [[ "$arch" == x86_64 && -x /usr/bin/apt-get ]] || die 'No bundled installer for this host. Pass --proxy-url URL.'
            read -r hash asset <<< "$(pin '_amd64.deb')"
            verify "$root/common/vendor/$asset" "$hash"
            bootstrap_apt install -y "$root/common/vendor/$asset"
        fi
        nohup clash-verge </dev/null >/dev/null 2>&1 &
    fi
}

try_local_proxy() {
    local url
    for url in "${local_proxies[@]}"; do
        set_proxy "$url"
        if probe; then
            echo "[bootstrap] Using local proxy $url."
            installer_args+=("--proxy-url=$url")
            return 0
        fi
    done
    set_proxy ''
    return 1
}

configure_network() {
    if try_local_proxy; then return; fi
    if ! $clash && probe; then
        echo '[bootstrap] GitHub Releases reachable directly.'
        installer_args+=(--proxy-url=)
        return
    fi
    echo '[bootstrap] Starting Clash Verge...'
    start_clash
    echo '[bootstrap] Import your subscription and select a working node in Clash (port 7890 or 7897).'
    local deadline=$((SECONDS + 300))
    until try_local_proxy; do
        (( SECONDS < deadline )) || die 'Proxy not ready after 5 minutes. Check Clash and rerun.'
        sleep 3
    done
}

# Never silently bypass a custom proxy. An explicit empty URL forces direct access.
inherited=${https_proxy:-${HTTPS_PROXY:-${http_proxy:-${HTTP_PROXY:-${all_proxy:-$ALL_PROXY}}}}}
auto=true
if [[ -n ${proxy+x} ]]; then
    auto=false
    set_proxy "$proxy"
    installer_args+=("--proxy-url=$proxy")
elif ! $clash && [[ -n "$inherited" &&
    "$inherited" != "${local_proxies[0]}" && "$inherited" != "${local_proxies[1]}" ]]; then
    auto=false
    export https_proxy="$inherited" HTTPS_PROXY="$inherited"
fi
if ! $offline_mode; then
    ensure_curl
    if $auto; then
        configure_network
    elif [[ -n $HTTPS_PROXY ]]; then
        probe || die 'Cannot reach GitHub Releases with the configured proxy. Check it or use --proxy-url= for direct access.'
    fi
fi

install_uv() (
    local tmp
    ensure_curl
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    echo "[bootstrap] Downloading $uv_release"
    curl -q -fsSL --proto '=https' --retry 2 --connect-timeout 15 --max-time 300 -o "$tmp/uv.tar.gz" "$uv_url"
    verify "$tmp/uv.tar.gz" "$uv_hash"
    tar -xzf "$tmp/uv.tar.gz" -C "$tmp"
    mkdir -p "$bin"
    install -m 755 "$tmp/$uv_name/uv" "$tmp/$uv_name/uvx" "$bin/"
)

find_installed_python() {
    local candidate
    for candidate in python3 python; do
        if "$candidate" -I -S -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
            command -v "$candidate"
            return
        fi
    done
    uv python find --offline --system --no-python-downloads '>=3.10' 2>/dev/null
}

if ! command -v uv >/dev/null && [[ -x "$bin/uv" ]]; then
    export PATH="$bin:$PATH"
fi
if $offline_mode; then
    python_exe=$(find_installed_python) ||
        die 'This mode requires an existing Python 3.10+. Run bash bootstrap.sh --prepare-only first.'
else
    if ! command -v uv >/dev/null; then
        install_uv
        "$bin/uv" python update-shell || echo "[bootstrap] Add $bin to PATH in new shells."
        export PATH="$bin:$PATH"
    fi
    uv --version
    if ! python_exe=$(uv python find --system --no-python-downloads '>=3.10' 2>/dev/null); then
        uv python install --default 3.13
        python_exe=$(uv python find --system --no-python-downloads '>=3.10')
    fi
fi
export PATH="${python_exe%/*}:$PATH"
"$python_exe" --version
if $prepare; then
    echo "[bootstrap] Ready ($python_exe). Rerun without --prepare-only to start install.py."
    exit 0
fi
exec "$python_exe" "$root/install.py" "${installer_args[@]}"
