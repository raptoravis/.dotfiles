#!/usr/bin/env bash
# CLI-only cargo-make entry uses the same guards as platform bootstraps.
set -euo pipefail
scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$scripts/install-npm-cli.sh"
bash "$scripts/install-claude-native.sh" || echo 'Claude native inspection/install failed' >&2
for pkg in @openai/codex @deepseek-ai/dsh @deepseek-harness-tui/dsh-tui; do
  npm_install_if_stale "$pkg" "$pkg" || echo "$pkg inspection/install failed" >&2
done
if npm_migrate_legacy @mariozechner/pi-coding-agent; then
  npm_install_if_stale @earendil-works/pi-coding-agent Pi --ignore-scripts || echo 'Pi inspection/install failed' >&2
fi
if npm_migrate_legacy opencode-ai; then
  npm_install_if_stale @opencode/cli OpenCode || echo 'OpenCode inspection/install failed' >&2
fi
if npm_migrate_legacy @xai-official/grok; then
  bash "$scripts/install-grok-native.sh" || echo 'Grok inspection/install failed' >&2
fi
bash "$scripts/install-omp-native.sh" || echo 'OMP inspection/install failed' >&2
if ! command -v agy >/dev/null 2>&1; then
  (set -o pipefail; curl -fsSL https://antigravity.google/cli/install.sh | bash) || echo 'Antigravity install failed' >&2
fi
