#!/usr/bin/env bash
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install-native-state.sh"
fail() { echo "OMP: $*; skipping install" >&2; exit 0; }
platform="$(native_platform)" || fail 'unsupported platform'
case "$platform" in darwin-*) target="macos-${platform#darwin-}";; linux-*-musl) target="linux-musl-${platform#linux-}"; target="${target%-musl}";; *) target="$platform";; esac
target="${target/x64/x86_64}"
base="${PI_BUILD_URL:-https://build.stencil.so}"
metadata="$(curl -fsSL --max-time 30 "${base%/}/api/products/omp/latest/$target?channel=stable")" || fail 'metadata unavailable'
version="$(printf '%s' "$metadata" | native_json /build/version)" || fail 'invalid metadata'
version="${version#v}"
[[ "$(native_version "$version" || true)" == "$version" ]] || fail 'invalid release version'
checksum="$(printf '%s' "$metadata" | native_json /file/sha256)" || fail 'invalid checksum metadata'
[[ "$checksum" =~ ^[0-9a-fA-F]{64}$ ]] || fail 'invalid checksum'
name="$(printf '%s' "$metadata" | native_json /file/name)" || fail 'invalid filename metadata'
download="$(printf '%s' "$metadata" | native_json /download)" || fail 'invalid download metadata'
[[ -n "$name" && "$download" == https://* ]] || fail 'invalid download metadata'
exe="${PI_INSTALL_DIR:-$HOME/.local/bin}/omp"
if [[ -e "$exe" || -L "$exe" ]]; then
    output="$("$exe" --version 2>/dev/null)" || fail 'installed version unreadable'
    installed="$(native_version "${output#omp }" || true)"
    [[ -n "$installed" ]] || fail 'installed version unknown'
    if [[ "$(native_compare "$installed" "$version")" != -1 ]]; then
        echo "  OMP $installed already installed; skipping download"; exit 0
    fi
fi
curl -fsSL https://omp.sh/install | bash -s -- --binary --ref "v$version"
