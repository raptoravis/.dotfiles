#!/usr/bin/env bash
# Source this file. A failed refresh is deliberately distinguishable from fresh data.
refresh_checkout() {
  local url="$1" destination="$2" branch="${3:-}"
  if [ -L "$destination" ]; then
    printf 'warning: preserving checkout link collision: %s\n' "$destination" >&2
    return 1
  fi
  if [ -e "$destination" ]; then
    if [ ! -d "$destination/.git" ] && [ ! -f "$destination/.git" ]; then
      printf 'warning: preserving non-git checkout collision: %s\n' "$destination" >&2
      return 1
    fi
    if git -C "$destination" pull --ff-only --quiet; then return 0; fi
    printf 'warning: refresh failed; preserving checkout: %s\n' "$destination" >&2
    return 1
  fi
  if [ -n "$branch" ]; then
    git clone --depth=1 --branch "$branch" --quiet "$url" "$destination" && return 0
  else
    git clone --depth=1 --quiet "$url" "$destination" && return 0
  fi
  printf 'warning: clone failed: %s\n' "$destination" >&2
  return 1
}

ensure_skill_link() {
  local target="$1" link="$2" current
  if [ -L "$link" ]; then
    current="$(readlink "$link")" || return 1
    if [ "$current" = "$target" ] || { [ -e "$link" ] && [ "$link" -ef "$target" ]; }; then
      return 0
    fi
    # Remove only the verified symlink entry, never its directory target.
    rm -- "$link" || return 1
  elif [ -e "$link" ]; then
    printf 'warning: preserving existing skill collision: %s\n' "$link" >&2
    return 1
  fi
  ln -s -- "$target" "$link"
}
