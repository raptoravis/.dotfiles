#!/usr/bin/env bash
set -euo pipefail
scripts="$(cd "$(dirname "$0")/.." && pwd)"
repo="$(cd "$scripts/../.." && pwd)"
source "$scripts/install-filesystem.sh"
fixture="$(mktemp -d)"
trap 'rm -rf -- "$fixture"' EXIT
export HOME="$fixture/home" XDG_DATA_HOME="$fixture/data"
mkdir -p "$HOME" "$XDG_DATA_HOME"
log() { :; }; warn() { printf '%s\n' "$*" >&2; }
git() { printf '%s\n' "$*" >> "$fixture/git-trace"; return 1; }
for platform in linux mac; do
  name=YUNXING_SRC; checkout="$XDG_DATA_HOME/yunxing"; relative=skills/productivity/ordinary
  mkdir -p "$checkout/.git" "$checkout/$relative" "$HOME/.gemini/config/skills/$(basename "$relative")"
  printf marker > "$checkout/local-edit"
  printf '%s\n' '---' 'name: ordinary' '---' > "$checkout/$relative/SKILL.md"
  printf marker > "$HOME/.gemini/config/skills/$(basename "$relative")/marker"
  block="$(awk -v name="$name" '$0 ~ "^"name"=" {active=1} active && /^fi$/ {print; exit} active {print}' "$repo/install-$platform.sh")"
  eval "$block"
  eval "$block"
  [ "$(cat "$checkout/local-edit")" = marker ]
  [ "$(cat "$HOME/.gemini/config/skills/$(basename "$relative")/marker")" = marker ]
done
! grep '^clone' "$fixture/git-trace"
echo 'bootstrap filesystem integration fixtures passed'
