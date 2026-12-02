#!/usr/bin/env bash
# Official native installer; retire the npm copy that owns the same command.
set -euo pipefail
# Validate the native installation before retiring the working npm/cask copy.
curl -fsSL https://claude.ai/install.sh | bash
"$HOME/.local/bin/claude" --version
native_target="$(readlink "$HOME/.local/bin/claude")"
case "$native_target" in
  /*) ;;
  *) native_target="$HOME/.local/bin/$native_target" ;;
esac
restore_launcher() {
  if [ -x "$native_target" ]; then ln -sfn "$native_target" "$HOME/.local/bin/claude"; fi
}
trap restore_launcher EXIT
if command -v npm >/dev/null 2>&1; then
  npm_root="$(npm root -g)"
  if [ -d "$npm_root/@anthropic-ai/claude-code" ]; then
    npm uninstall -g @anthropic-ai/claude-code
  fi
fi
if command -v brew >/dev/null 2>&1; then
  for cask in claude-code claude-code@latest; do
    if brew list --cask "$cask" >/dev/null 2>&1; then
      brew uninstall --cask "$cask"
    fi
  done
fi
restore_launcher
"$HOME/.local/bin/claude" --version
