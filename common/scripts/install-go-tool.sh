#!/usr/bin/env bash
# Inspect Go's own build metadata. This runs before Node is bootstrapped.
set -euo pipefail
module="$1"
tool="$2"
skip() { printf 'warning: %s: %s; preserving installed state\n' "$tool" "$*" >&2; exit 0; }

# Print -1, 0, 1 using SemVer precedence (including Go pseudo-versions).
compare_versions() {
  local left="${1#v}" right="${2#v}" a b i x y
  local -a core_a core_b pre_a pre_b
  left="${left%%+*}"; right="${right%%+*}"
  local valid='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$'
  [[ "$left" =~ $valid ]] || return 1
  [[ "$right" =~ $valid ]] || return 1
  for a in "$left" "$right"; do
    if [[ "$a" = *-* ]]; then
      IFS=. read -r -a pre_a <<< "${a#*-}"
      for b in "${pre_a[@]}"; do
        [[ "$b" =~ ^0[0-9]+$ ]] && return 1
      done
    fi
  done
  IFS=. read -r -a core_a <<< "${left%%-*}"
  IFS=. read -r -a core_b <<< "${right%%-*}"
  for i in 0 1 2; do
    a="${core_a[$i]}"; b="${core_b[$i]}"
    if ((${#a}<${#b})); then echo -1; return; fi
    if ((${#a}>${#b})); then echo 1; return; fi
    if [[ "$a" < "$b" ]]; then echo -1; return; fi
    if [[ "$a" > "$b" ]]; then echo 1; return; fi
  done
  if [[ "$left" != *-* && "$right" != *-* ]]; then echo 0; return; fi
  if [[ "$left" != *-* ]]; then echo 1; return; fi
  if [[ "$right" != *-* ]]; then echo -1; return; fi
  IFS=. read -r -a pre_a <<< "${left#*-}"
  IFS=. read -r -a pre_b <<< "${right#*-}"
  for ((i=0; i<${#pre_a[@]} || i<${#pre_b[@]}; i++)); do
    if ((i>=${#pre_a[@]})); then echo -1; return; fi
    if ((i>=${#pre_b[@]})); then echo 1; return; fi
    x="${pre_a[$i]}"; y="${pre_b[$i]}"
    [ "$x" = "$y" ] && continue
    if [[ "$x" =~ ^[0-9]+$ && "$y" =~ ^[0-9]+$ ]]; then
      # Length comparison avoids overflow in numeric prerelease identifiers.
      if ((${#x}<${#y})); then echo -1; return; fi
      if ((${#x}>${#y})); then echo 1; return; fi
    elif [[ "$x" =~ ^[0-9]+$ ]]; then echo -1; return
    elif [[ "$y" =~ ^[0-9]+$ ]]; then echo 1; return
    fi
    if [[ "$x" < "$y" ]]; then echo -1; else echo 1; fi
    return
  done
  echo 0
}
export LC_ALL=C
command -v go >/dev/null 2>&1 || skip 'go unavailable'
gobin="$(go env GOBIN 2>/dev/null)" || skip 'GOBIN query failed'
if [ -z "$gobin" ]; then
  gopath="$(go env GOPATH 2>/dev/null)" || skip 'GOPATH query failed'
  [ -n "$gopath" ] || skip 'empty GOPATH'
  gobin="${gopath%%:*}/bin"
fi
installed="$gobin/$tool"
if [ ! -e "$installed" ] && [ ! -L "$installed" ]; then
  installed="$(command -v "$tool" 2>/dev/null || true)"
fi
local_version=''
if [ -n "$installed" ]; then
  metadata="$(go version -m "$installed" 2>/dev/null)" || skip 'build metadata unavailable'
  local_version="$(printf '%s\n' "$metadata" | awk -v module="$module" '$1 == "mod" && $2 == module {print $3}')"
  [ -n "$local_version" ] || skip 'module version missing'
  compare_versions "$local_version" "$local_version" >/dev/null || skip 'invalid installed version'
fi
latest="$(go list -m -f '{{.Version}}' "$module@latest" 2>/dev/null)" || skip 'latest version query failed'
compare_versions "$latest" "$latest" >/dev/null || skip 'invalid latest version'
if [ -n "$local_version" ]; then
  ordering="$(compare_versions "$local_version" "$latest")" || skip 'invalid version comparison'
  [ "$ordering" = -1 ] || exit 0
fi
go install "$module@$latest"
