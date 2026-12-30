#!/usr/bin/env bash
set -euo pipefail
pin=ac61632fd213c1757a94762547be6c23ccd31bce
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
git -C "$1" archive "$pin" | tar -x -C "$scratch"
cd "$scratch"
grep -qx 'module github.com/tailscale/tsidp' go.mod
cp "$here"/gemini_probe_test.go "$here"/client.py server/
export HOME="$scratch/home" GOCACHE="$scratch/build" GOPATH="$scratch/gopath"
export GOMODCACHE="$GOPATH/pkg/mod" GOENV=off GOWORK=off GOTOOLCHAIN=local
export GOPROXY="file://$proxy" GONOPROXY=none GOPRIVATE='' GOSUMDB=off GOVCS='*:off'
export GOFLAGS=-modcacherw GOAUTH=off
go test -p 2 -mod=readonly -count=1 -timeout=30s ./server -run '^TestGeminiProbe$' -v
