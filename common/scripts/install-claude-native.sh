#!/usr/bin/env bash
# Official native installer; retire the npm copy that owns the same command.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install-native-state.sh"
fail() { echo "Claude: $*; skipping install" >&2; exit 0; }
target="${1:-${CLAUDE_TARGET:-latest}}"
case "$target" in latest|stable)
  target="$(curl -fsSL --max-time 30 "https://downloads.claude.ai/claude-code-releases/$target")" || fail 'channel unavailable';;
esac
target="$(printf '%s' "$target" | tr -d '\r\n')"
[[ -n "$target" && "$(native_version "$target" || true)" == "$target" ]] || fail 'invalid release version'
platform="$(native_platform)" || fail 'unsupported platform'
# A working npm launcher is not proof that the separate native installation exists.
legacy_package=""
launcher_in_legacy() {
  python3 -c 'import os,sys
launcher,package=map(os.path.realpath,sys.argv[1:])
sys.exit(0 if os.path.commonpath([launcher,package])==package else 1)' "$HOME/.local/bin/claude" "$legacy_package"
}
if command -v npm >/dev/null 2>&1; then
  if npm_root="$(npm root -g)" && [[ "$npm_root" == /* && -d "$npm_root" ]]; then
    candidate_legacy="$npm_root/@anthropic-ai/claude-code"
    if [[ -d "$candidate_legacy" ]] && node -e 'const fs=require("fs");try{const p=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));if(p.name!=="@anthropic-ai/claude-code"||typeof p.version!=="string"||!/^\d+\.\d+\.\d+/.test(p.version))process.exit(1)}catch{process.exit(1)}' "$candidate_legacy/package.json"; then
      legacy_package="$candidate_legacy"
    fi
  fi
fi
legacy_owned=0
if [[ -n "$legacy_package" ]] && launcher_in_legacy; then legacy_owned=1; fi
needs_install=1
if [[ -e "$HOME/.local/bin/claude" || -L "$HOME/.local/bin/claude" ]]; then
  output="$("$HOME/.local/bin/claude" --version 2>/dev/null)" || fail 'installed version unreadable'
  installed="$(native_version "$output" || true)"
  [[ -n "$installed" ]] || fail 'installed version unknown'
  ordering="$(native_compare "$installed" "$target")"
  [[ "$ordering" == -1 ]] || needs_install=0
  if [[ "$legacy_owned" == 1 ]]; then
    needs_install=1
    # Migrate a newer npm installation without downgrading its working version.
    [[ "$ordering" != 1 ]] || target="$installed"
  fi
fi
manifest="$(curl -fsSL --max-time 30 "https://downloads.claude.ai/claude-code-releases/$target/manifest.json")" || fail 'manifest unavailable'
checksum="$(printf '%s' "$manifest" | native_json "/platforms/$platform/checksum")" || fail 'invalid manifest'
[[ "$checksum" =~ ^[0-9a-fA-F]{64}$ ]] || fail 'invalid checksum'
binary="$(printf '%s' "$manifest" | native_json "/platforms/$platform/binary")" || fail 'invalid binary metadata'
size="$(printf '%s' "$manifest" | native_json "/platforms/$platform/size")" || fail 'invalid size metadata'
[[ -n "$binary" && "$size" =~ ^[1-9][0-9]*$ ]] || fail 'invalid binary metadata'
if [[ "$needs_install" == 1 ]]; then
  curl -fsSL https://claude.ai/install.sh | bash -s -- "$target"
fi
# Validate native installation before retiring the working npm/cask copy.
"$HOME/.local/bin/claude" --version
if [[ "$legacy_owned" == 1 ]] && launcher_in_legacy; then
  fail 'installer left the launcher inside the legacy npm package; preserving npm copy'
fi
native_target="$(readlink "$HOME/.local/bin/claude" || true)"
native_link="$native_target"
if [[ -z "$native_target" ]]; then native_target="$HOME/.local/bin/claude"; fi
case "$native_target" in
  /*) ;;
  *) native_target="$HOME/.local/bin/$native_target" ;;
esac
native_backup=""
backup_launcher() {
  if [[ "$native_target" == "$HOME/.local/bin/claude" && -f "$native_target" && ! -L "$native_target" && -z "$native_backup" ]]; then
    native_backup="$(mktemp "${TMPDIR:-/tmp}/claude-launcher.XXXXXX")"
    cp -p "$native_target" "$native_backup"
  fi
}
restore_launcher() {
  if [[ -n "$native_backup" ]]; then
    if [[ ! -e "$HOME/.local/bin/claude" && ! -L "$HOME/.local/bin/claude" ]]; then
      cp -p "$native_backup" "$HOME/.local/bin/claude" || { echo "Claude: launcher backup retained at $native_backup" >&2; return 1; }
    fi
    rm -f "$native_backup"
    native_backup=""
  fi
  if [ "$native_target" != "$HOME/.local/bin/claude" ] && [ -x "$native_target" ]; then
    if [[ ! -e "$HOME/.local/bin/claude" && ! -L "$HOME/.local/bin/claude" ]]; then
      ln -s "$native_link" "$HOME/.local/bin/claude"
    elif [[ -L "$HOME/.local/bin/claude" && "$(readlink "$HOME/.local/bin/claude")" != "$native_link" ]]; then
      rm "$HOME/.local/bin/claude"
      ln -s "$native_link" "$HOME/.local/bin/claude"
    fi
  fi
}
trap restore_launcher EXIT
if command -v npm >/dev/null 2>&1; then
  if npm_root="$(npm root -g)" && [[ "$npm_root" == /* && -d "$npm_root" ]]; then
   if [ -d "$npm_root/@anthropic-ai/claude-code" ]; then
    if node -e 'const fs=require("fs");try{const p=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));if(p.name!=="@anthropic-ai/claude-code"||typeof p.version!=="string"||!/^\d+\.\d+\.\d+/.test(p.version))process.exit(1)}catch{process.exit(1)}' "$npm_root/@anthropic-ai/claude-code/package.json"; then
      if [[ -n "$legacy_package" ]] && launcher_in_legacy; then
        echo 'Claude: launcher still belongs to legacy npm package; preserving npm copy' >&2
      else
        backup_launcher
        npm uninstall -g @anthropic-ai/claude-code
      fi
    else
      echo 'Claude: invalid legacy manifest; preserving npm copy' >&2
    fi
   fi
  else
    echo 'Claude: cannot inspect npm root; preserving npm copy' >&2
  fi
fi
if command -v brew >/dev/null 2>&1; then
  for cask in claude-code claude-code@latest; do
    if brew list --cask "$cask" >/dev/null 2>&1; then
      backup_launcher
      brew uninstall --cask "$cask"
    fi
  done
fi
restore_launcher
"$HOME/.local/bin/claude" --version
