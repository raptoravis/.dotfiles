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
  for kind in taste bmad; do
    if [ "$kind" = taste ]; then
      name=TASTE_SKILL_SRC; checkout="$XDG_DATA_HOME/taste-skill"; relative=skills/ordinary
    else
      name=BMAD_SKILLS_SRC; checkout="$XDG_DATA_HOME/bmad-method"; relative=skills/core-tools/bmad
    fi
    mkdir -p "$checkout/.git" "$checkout/$relative" "$HOME/.claude/skills/$(basename "$relative")"
    printf marker > "$checkout/local-edit"
    printf '%s\n' '---' 'name: ordinary' '---' > "$checkout/$relative/SKILL.md"
    printf marker > "$HOME/.claude/skills/$(basename "$relative")/marker"
    ln -s "$checkout/removed" "$HOME/.claude/skills/stale-$kind-$platform"
    [ -L "$HOME/.claude/skills/stale-$kind-$platform" ]
    block="$(awk -v name="$name" '$0 ~ "^"name"=" {active=1} active && /^# ----/ {exit} active {print}' "$repo/install-$platform.sh")"
    eval "$block"
    eval "$block"
    [ "$(cat "$checkout/local-edit")" = marker ]
    [ "$(cat "$HOME/.claude/skills/$(basename "$relative")/marker")" = marker ]
    [ -L "$HOME/.claude/skills/stale-$kind-$platform" ]
  done
done
! grep '^clone' "$fixture/git-trace"
echo 'bootstrap filesystem integration fixtures passed'
