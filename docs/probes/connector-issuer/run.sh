#!/usr/bin/env bash
set -euo pipefail
pin=a2a5cff0b782dc90dca3de801212dc0816854b70
here=$(cd "$(dirname "$0")" && pwd)
export GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1
if [[ $# != 2 ]] || ! git -C "$1" cat-file -e "$pin^{commit}" 2>/dev/null; then
    echo "Need local github.com/tailscale/tsidp checkout containing $pin and offline Go proxy directory" >&2
    exit 2
fi
proxy=$(realpath -e "$2")
[[ -d "$proxy" && "$proxy" != *"|"* && "$proxy" != *","* ]] || exit 2
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
mkdir "$scratch/tsidp" "$scratch/home"
git -C "$1" archive "$pin" | tar -x -C "$scratch/tsidp"
cp "$here/issuer_test.go" "$scratch/tsidp/server/connector_issuer_test.go"
(
    cd "$scratch/tsidp"
    grep -qx 'module github.com/tailscale/tsidp' go.mod
    export HOME="$scratch/home" GOCACHE="$scratch/build" GOPATH="$scratch/gopath"
    export GOMODCACHE="$GOPATH/pkg/mod" GOENV=off GOWORK=off GOTOOLCHAIN=local
    export GOPROXY="file://$proxy" GONOPROXY=none GOPRIVATE='' GOSUMDB=off GOVCS='*:off'
    export GOFLAGS=-modcacherw GOAUTH=off
    go test -c -p 2 -mod=readonly -o "$scratch/issuer" ./server
)
python3 -I "$here/probe.py" "$scratch/issuer" "$scratch/home"
