#!/usr/bin/env bash
# Bootstrap helpers: awk compares versions; optional python3 validates native JSON metadata.
native_version() {
    local value="${1#omp/}"
    value="${value#omp }"
    [[ "$value" =~ ^v?([0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?)([[:space:]]|$) ]] || return 1
    local version="${BASH_REMATCH[1]}" part core pre
    core="${version%%-*}"
    for part in ${core//./ }; do [[ "$part" == 0 || "$part" != 0* ]] || return 1; done
    if [[ "$version" == *-* ]]; then
        pre="${version#*-}"
        [[ "$pre" != .* && "$pre" != *. && "$pre" != *..* ]] || return 1
        for part in ${pre//./ }; do
            if [[ "$part" =~ ^[0-9]+$ && "$part" != 0 && "$part" == 0* ]]; then return 1; fi
        done
    fi
    printf '%s\n' "$version"
}
native_compare() {
    awk -v a="$1" -v b="$2" 'BEGIN {
      sub(/^[v]/,"",a); sub(/^[v]/,"",b); split(a,aa,"-"); split(b,bb,"-");
      split(aa[1],x,"."); split(bb[1],y,".");
      for(i=1;i<=3;i++) if(x[i]+0!=y[i]+0) { print (x[i]+0>y[i]+0?1:-1); exit }
      ap=substr(a,length(aa[1])+2); bp=substr(b,length(bb[1])+2);
      if(ap==bp) {print 0;exit} if(ap==""){print 1;exit} if(bp==""){print -1;exit}
      n=split(ap,x,"."); m=split(bp,y,".");
      for(i=1;i<=n && i<=m;i++) if(x[i]!=y[i]) {
        xn=x[i]~/^[0-9]+$/; yn=y[i]~/^[0-9]+$/;
        if(xn && yn) print(x[i]+0>y[i]+0?1:-1);
        else if(xn!=yn) print(xn?-1:1); else print(x[i]>y[i]?1:-1); exit
      } print(n>m?1:-1)
    }'
}
# Parse complete JSON; missing Python is an unknown state, never an install decision.
native_json() {
    command -v python3 >/dev/null 2>&1 || return 1
    python3 -c 'import json,sys
try:
 value=json.load(sys.stdin)
 for key in sys.argv[1][2:].strip("/").split("/"): value=value[key]
 if isinstance(value,(str,int)) and not isinstance(value,bool): print(value)
 else: sys.exit(1)
except Exception: sys.exit(1)' "--$1"
}
native_platform() {
    local os arch
    os="$(uname -s)"; arch="$(uname -m)"
    if [[ "$os" == Darwin ]] && [[ "$(sysctl -in sysctl.proc_translated 2>/dev/null || true)" == 1 ]]; then arch=arm64; fi
    case "$arch" in x86_64|amd64) arch=x64;; arm64|aarch64) arch=arm64;; *) return 1;; esac
    case "$os" in Darwin) printf 'darwin-%s\n' "$arch";; Linux)
      if ldd --version 2>&1 | grep -qi musl; then printf 'linux-%s-musl\n' "$arch"; else printf 'linux-%s\n' "$arch"; fi;; *) return 1;; esac
}
