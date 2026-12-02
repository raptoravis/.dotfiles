#!/usr/bin/env bash
set -euo pipefail
helper="$(cd "$(dirname "$0")/.." && pwd)/install-grok-native.sh"
test_root="$(mktemp -d "${TMPDIR:-/tmp}/grok-test.XXXXXX")"
mkdir -p "$test_root/tools"
cat > "$test_root/tools/curl" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALLS"
url="${!#}"
case "$url" in
  */install.sh) printf 'printf "installed %%s\\n" "$1" >> "$INSTALLS"\n' ;;
  *)
    if [[ "$CASE" == offline || ( "$CASE" == fallback && "$url" == https://x.ai/* ) ]]; then exit 1; fi
    if [[ "$CASE" == invalid ]]; then echo '<html>error</html>'; else echo '1.0.98'; fi ;;
esac
MOCK
chmod +x "$test_root/tools/curl"
for CASE in current outdated missing broken fallback offline invalid custom-bin alpha; do
  export CASE CALLS="$test_root/$CASE.calls" INSTALLS="$test_root/$CASE.installs"
  export HOME="$test_root/$CASE" GROK_CHANNEL=stable GROK_BIN_DIR=''
  [[ "$CASE" != alpha ]] || GROK_CHANNEL=alpha
  bin="$HOME/.grok/bin"
  [[ "$CASE" != custom-bin ]] || { bin="$HOME/custom bin"; GROK_BIN_DIR="$bin"; }
  mkdir -p "$bin"
  if [[ "$CASE" != missing ]]; then
    printf '#!/usr/bin/env bash\nif [[ "$CASE" == broken ]]; then exit 1; fi\nif [[ "$CASE" == outdated ]]; then echo "grok 1.0.97 (hash)"; else echo "grok 1.0.98 (hash)"; fi\n' > "$bin/grok"
    chmod +x "$bin/grok"
  fi
  result=0
  PATH="$test_root/tools:$PATH" bash "$helper" > "$test_root/$CASE.output" 2>&1 || result=$?
  case "$CASE" in
    offline|invalid) [[ "$result" -ne 0 && ! -f "$INSTALLS" ]] ;;
    missing|broken|outdated) [[ "$result" -eq 0 ]]; grep -q 'installed 1.0.98' "$INSTALLS" ;;
    *) [[ "$result" -eq 0 && ! -f "$INSTALLS" ]]; ! grep -q 'install.sh' "$CALLS" ;;
  esac
  [[ "$CASE" != alpha ]] || grep -q '/alpha$' "$CALLS"
  printf '%s: PASS\n' "$CASE"
done
