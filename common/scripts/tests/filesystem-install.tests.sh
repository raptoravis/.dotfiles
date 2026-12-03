#!/usr/bin/env bash
set -euo pipefail
scripts="$(cd "$(dirname "$0")/.." && pwd)"
source "$scripts/install-filesystem.sh"
fixture="$(mktemp -d)"
trap 'rm -rf -- "$fixture"' EXIT
mkdir -p "$fixture/target" "$fixture/old" "$fixture/ordinary" "$fixture/checkout/.git"
printf marker > "$fixture/target/marker"
printf marker > "$fixture/ordinary/marker"
ensure_skill_link "$fixture/target" "$fixture/link"
ln() { echo 'unexpected identical-link mutation' >&2; return 1; }
rm() { echo 'unexpected identical-link deletion' >&2; return 1; }
ensure_skill_link "$fixture/target" "$fixture/link"
ensure_skill_link "$fixture/target" "$fixture/link"
unset -f ln rm
ln -s "$fixture/old" "$fixture/wrong"
ensure_skill_link "$fixture/target" "$fixture/wrong"
[ -d "$fixture/old" ]
ln -s "$fixture/missing" "$fixture/dangling"
ensure_skill_link "$fixture/target" "$fixture/dangling"
[ "$(readlink "$fixture/dangling")" = "$fixture/target" ]
if ensure_skill_link "$fixture/target" "$fixture/ordinary"; then exit 1; fi
[ "$(cat "$fixture/ordinary/marker")" = marker ]
printf marker > "$fixture/file"
if ensure_skill_link "$fixture/target" "$fixture/file"; then exit 1; fi
[ "$(cat "$fixture/file")" = marker ]
printf marker > "$fixture/checkout/local-edit"
git() {
  printf '%s\n' "$*" >> "$fixture/git-trace"
  if [ "$1" = clone ]; then mkdir -p "${@: -1}/.git"; return 0; fi
  return 1
}
if refresh_checkout url "$fixture/checkout"; then exit 1; fi
[ "$(cat "$fixture/checkout/local-edit")" = marker ]
if refresh_checkout url "$fixture/ordinary"; then exit 1; fi
[ "$(cat "$fixture/ordinary/marker")" = marker ]
refresh_checkout url "$fixture/new"
if refresh_checkout url "$fixture/new"; then exit 1; fi
[ "$(grep -c '^clone' "$fixture/git-trace")" = 1 ]
echo 'filesystem shell fixtures passed'
