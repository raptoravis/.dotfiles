#!/usr/bin/env bash
set -euo pipefail
scripts="$(cd "$(dirname "$0")/.." && pwd)"
fixture="$(mktemp -d)"
trap 'rm -rf -- "$fixture"' EXIT
mkdir -p "$fixture/mock" "$fixture/bin"
export GO_FIXTURE="$fixture"
cat > "$fixture/mock/go" <<'MOCK'
#!/usr/bin/env bash
case "$1 $2" in
  'env GOBIN') if [ "${USE_GOPATH:-}" = 1 ]; then echo ''; else printf '%s/bin\n' "$GO_FIXTURE"; fi ;;
  'env GOPATH') printf '%s:%s/second\n' "$GO_FIXTURE" "$GO_FIXTURE" ;;
  'version -m')
    [ "$LOCAL_VERSION" != fail ] || exit 1
    printf '\tmod\texample.org/tool\t%s\n' "$LOCAL_VERSION" ;;
  'list -m') [ "$REMOTE_VERSION" != fail ] || exit 1; echo "$REMOTE_VERSION" ;;
  'install '*) echo "$*" >> "$GO_FIXTURE/trace" ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$fixture/mock/go"
export PATH="$fixture/mock:$PATH"
run() { bash "$scripts/install-go-tool.sh" example.org/tool fixture-go-tool; }
touch "$fixture/bin/fixture-go-tool"
for versions in 'v1.2.3 v1.2.3' 'v2.0.0 v1.2.3' 'v1.2.3 v1.2.3-rc.1' 'v1.2.3-rc.10 v1.2.3-rc.2' 'fail v2.0.0' 'unknown v2.0.0' 'v1.0.0 fail' 'v1.0.0 garbage' 'v1.0.0 v2.0.0-rc.01'; do
  read -r LOCAL_VERSION REMOTE_VERSION <<< "$versions"
  export LOCAL_VERSION REMOTE_VERSION
  run; run
done
export USE_GOPATH=1 LOCAL_VERSION=v2.0.0 REMOTE_VERSION=v1.0.0
run; run
unset USE_GOPATH
[ ! -f "$fixture/trace" ]
export LOCAL_VERSION=v1.2.3-rc.1 REMOTE_VERSION=v1.2.3
run
[ "$(cat "$fixture/trace")" = 'install example.org/tool@v1.2.3' ]
rm "$fixture/trace" "$fixture/bin/fixture-go-tool"
export REMOTE_VERSION=v2.0.0
run
[ "$(cat "$fixture/trace")" = 'install example.org/tool@v2.0.0' ]
echo 'go command trace fixtures passed'
