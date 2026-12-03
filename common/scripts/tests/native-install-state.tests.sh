#!/usr/bin/env bash
set -euo pipefail
scripts="$(cd "$(dirname "$0")/.." && pwd)"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/tools"
cat > "$root/tools/curl" <<'MOCK'
#!/usr/bin/env bash
url="${!#}"
printf '%s\n' "$url" >> "$CALLS"
[[ "$CASE" != offline ]] || exit 1
[[ "$CASE" != invalid ]] || { echo '{}'; exit 0; }
case "$url" in
  */install.sh|*/install)
    echo 'printf "%s\n" "$*" >> "$INSTALLS"'
    [[ "$CASE" != npm-symlink-still-owned ]] || exit 0
    echo 'mkdir -p "$HOME/.local/bin"; rm -f "$HOME/.local/bin/claude"; printf "#!/usr/bin/env bash\necho %s\n" "$1" > "$HOME/.local/bin/claude"; chmod +x "$HOME/.local/bin/claude"'
    ;;
  */manifest.json) printf '{"platforms":{"linux-x64":{"checksum":"%064d","binary":"claude","size":100}}}' 0 ;;
  */stable|*/latest) echo '2.0.0' ;;
  *) printf '{"build":{"version":"2.0.0"},"file":{"name":"omp","sha256":"%064d"},"download":"https://fixture.invalid/omp"}' 0 ;;
esac
MOCK
cat > "$root/tools/uname" <<'MOCK'
#!/usr/bin/env bash
if [[ "$1" == -s ]]; then echo Linux; else echo x86_64; fi
MOCK
cat > "$root/tools/ldd" <<'MOCK'
#!/usr/bin/env bash
echo glibc
MOCK
cat > "$root/tools/npm" <<'MOCK'
#!/usr/bin/env bash
if [[ "$1" == root ]]; then [[ "$CASE" != npm-failed ]] || exit 1; echo "${LEGACY_NPM_ROOT:-$HOME/npm}"; exit; fi
[[ "$1" == uninstall ]] || exit 1
echo "$*" >> "$MIGRATIONS"
rm -rf "${LEGACY_NPM_ROOT:-$HOME/npm}/@anthropic-ai/claude-code"
rm "$HOME/.local/bin/claude"
MOCK
cat > "$root/tools/brew" <<'MOCK'
#!/usr/bin/env bash
exit 1
MOCK
chmod +x "$root/tools/"*
export PATH="$root/tools:$PATH" PI_BUILD_URL=https://fixture.invalid CLAUDE_TARGET=stable
for tool in omp claude; do
  for CASE in current newer prerelease older missing unknown offline invalid migration npm-failed; do
    export CASE HOME="$root/$tool-$CASE" CALLS="$root/$tool-$CASE.calls" INSTALLS="$root/$tool-$CASE.installs" MIGRATIONS="$root/$tool-$CASE.migrations"
    export PI_INSTALL_DIR="$HOME/custom omp"
    mkdir -p "$HOME/.local/bin" "$PI_INSTALL_DIR" "$HOME/npm"
    exe="$HOME/.local/bin/claude"
    [[ "$tool" != omp ]] || exe="$PI_INSTALL_DIR/omp"
    case "$CASE" in newer) version=3.0.0;; prerelease) version=2.0.0-rc.1;; older) version=1.0.0;; unknown) version=unknown;; *) version=2.0.0;; esac
    [[ "$tool" != omp || "$version" == unknown ]] || version="omp/$version"
    if [[ "$CASE" != missing ]]; then printf '#!/usr/bin/env bash\necho %s\n' "$version" > "$exe"; chmod +x "$exe"; fi
    if [[ "$CASE" == migration ]]; then
      mkdir -p "$HOME/npm/@anthropic-ai/claude-code"
      printf '{"name":"@anthropic-ai/claude-code","version":"1.0.0"}' > "$HOME/npm/@anthropic-ai/claude-code/package.json"
    fi
    bash "$scripts/install-$tool-native.sh" > "$root/output" 2>&1 || { cat "$root/output"; exit 1; }
    case "$CASE" in
      older|missing|prerelease)
        [[ -f "$INSTALLS" ]] || { cat "$root/output"; exit 1; }
        if [[ "$tool" == omp ]]; then grep -q -- '--binary --ref v2.0.0' "$INSTALLS"; else grep -q '^2.0.0$' "$INSTALLS"; fi;;
      *)
        [[ ! -f "$INSTALLS" ]]
        bash "$scripts/install-$tool-native.sh" > "$root/output" 2>&1
        [[ ! -f "$INSTALLS" ]]
        ! grep -q '/install.sh' "$CALLS";;
    esac
    if [[ "$tool" == claude && "$CASE" == migration ]]; then [[ "$(wc -l < "$MIGRATIONS")" == 1 ]]; fi
    [[ "$CASE" == missing ]] || [[ -f "$exe" ]]
    echo "$tool/$CASE PASS"
  done
done
source "$scripts/install-native-state.sh"
[[ "$(native_compare 1.0.0-beta.9 1.0.0-beta.10)" == -1 ]]
[[ "$(native_compare 1.0.0 1.0.0-rc.1)" == 1 ]]
[[ "$(native_compare 1.0.0-beta 1.0.0-alpha)" == 1 ]]

# Identical/newer npm versions must migrate to a separate native launcher.
for CASE in npm-symlink-current npm-symlink-newer npm-symlink-still-owned; do
  export CASE HOME="$root/$CASE" CALLS="$root/$CASE.calls" INSTALLS="$root/$CASE.installs" MIGRATIONS="$root/$CASE.migrations"
  mkdir -p "$HOME/.local/bin" "$HOME/.local/lib/node_modules/@anthropic-ai/claude-code"
  legacy="$HOME/.local/lib/node_modules/@anthropic-ai/claude-code"
  version=2.0.0
  [[ "$CASE" != npm-symlink-newer ]] || version=3.0.0
  printf '{"name":"@anthropic-ai/claude-code","version":"%s"}' "$version" > "$legacy/package.json"
  printf '#!/usr/bin/env bash\necho %s\n' "$version" > "$legacy/cli.js"
  chmod +x "$legacy/cli.js"
  ln -s ../lib/node_modules/@anthropic-ai/claude-code/cli.js "$HOME/.local/bin/claude"
  # npm mock root must match the prefix owning the relative launcher.
  export LEGACY_NPM_ROOT="$HOME/.local/lib/node_modules"
  bash "$scripts/install-claude-native.sh" > "$root/output" 2>&1 || { cat "$root/output"; exit 1; }
  if [[ "$CASE" == npm-symlink-still-owned ]]; then
    [[ -L "$HOME/.local/bin/claude" && -f "$legacy/cli.js" && ! -f "$MIGRATIONS" ]]
  else
    [[ "$("$HOME/.local/bin/claude" --version)" == "$version" ]]
    [[ ! -e "$legacy" && "$(wc -l < "$MIGRATIONS")" == 1 ]]
    grep -qx "$version" "$INSTALLS"
    bash "$scripts/install-claude-native.sh" > "$root/output" 2>&1
    [[ "$(wc -l < "$INSTALLS")" == 1 && "$(wc -l < "$MIGRATIONS")" == 1 ]]
  fi
  echo "claude/$CASE PASS"
done
