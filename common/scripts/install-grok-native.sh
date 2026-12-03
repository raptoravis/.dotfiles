#!/usr/bin/env bash
# Shared by macOS and Linux/WSL; only the small channel pointer is fetched on reruns.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install-native-state.sh"
channel="${GROK_CHANNEL:-stable}"
case "$channel" in stable|alpha|enterprise) ;; *) echo "Invalid GROK_CHANNEL: $channel" >&2; exit 1 ;; esac
target="$(curl -fsSL --max-time 30 "https://x.ai/cli/$channel" ||
  curl -fsSL --max-time 30 "https://storage.googleapis.com/grok-build-public-artifacts/cli/$channel")"
target="$(printf '%s' "$target" | tr -d '\r\n')"
if [[ ! "$target" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9._]+)?$ ]]; then
  echo 'Cannot resolve a valid Grok target version; skipping install' >&2
  exit 1
fi
exe="${GROK_BIN_DIR:-$HOME/.grok/bin}/grok"
if [[ -x "$exe" ]] && output="$("$exe" --version 2>/dev/null)"; then
  if [[ "$output" =~ ^(grok[[:space:]]+)?v?([0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9._]+)?)([[:space:]]|$) ]] &&
    [[ "$(native_compare "${BASH_REMATCH[2]}" "$target")" != -1 ]]; then
    printf '  Grok %s already installed; skipping download\n' "${BASH_REMATCH[2]}"
    exit 0
  fi
fi
# Pin the checked version so a channel update cannot race the comparison.
curl -fsSL https://x.ai/cli/install.sh | bash -s -- "$target"
