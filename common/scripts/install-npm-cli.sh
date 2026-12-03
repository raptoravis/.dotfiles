#!/usr/bin/env bash
# Source this helper after resolving DOTFILES_DIR, or run with PACKAGE LABEL [FLAGS].
_npm_helper_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
semver_lt() { node "$_npm_helper_dir/install-state.mjs" less-than "$1" "$2"; }
npm_install_if_stale() {
  local pkg="$1"; shift 2
  node "$_npm_helper_dir/install-state.mjs" install "$pkg" "$@"
}
npm_install_if_missing() { node "$_npm_helper_dir/install-state.mjs" missing-only "$@"; }
npm_migrate_legacy() { node "$_npm_helper_dir/install-state.mjs" migrate "$1"; }
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then npm_install_if_stale "$@"; fi
