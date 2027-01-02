#!/usr/bin/env bash
# Reproducible build check for the sign-in server used by the connector probes.
# Builds the pinned tsidp commit from a fresh full clone with empty caches and
# compares the result with the recorded size and sha256. The binary is never run.
# A difference is a finding: read it, do not adjust the build until it matches.
set -euo pipefail

repo=https://github.com/tailscale/tsidp
commit=a2a5cff0b782dc90dca3de801212dc0816854b70
go_version=go1.27.5
want_size=43785734
want_sha256=491d92dd404858c22dea00c74d6383aeabc345c1199e7bb4eb118d394a576166

work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/signin-server-build.XXXXXX")
echo "work folder: $work"
export GOCACHE="$work/gocache" GOMODCACHE="$work/gomodcache"
export GOTOOLCHAIN=local GOENV=off GOWORK=off

echo "runner image: ${ImageOS:-unknown} ${ImageVersion:-unknown}"
uname -srm
go version
[[ "$(go env GOVERSION)" == "$go_version" ]] || {
    echo "need exactly $go_version" >&2
    exit 2
}

# The full history and all tags matter: go build writes the commit, its time
# and a version derived from the tags into the binary.
git clone --quiet "$repo" "$work/tsidp"
cd "$work/tsidp"
git -c advice.detachedHead=false checkout --quiet "$commit"
[[ "$(git rev-parse HEAD)" == "$commit" ]]
[[ "$(git rev-parse --is-shallow-repository)" == false ]]
status=$(git status --porcelain)
[[ -z "$status" ]] || {
    printf 'checkout is not clean:\n%s\n' "$status" >&2
    exit 2
}
go mod verify

CGO_ENABLED=0 GOOS=linux GOARCH=amd64 GOAMD64=v1 GOFLAGS= go build -trimpath -mod=readonly -buildvcs=true -o tsidp-server .

size=$(stat -c %s tsidp-server)
sha256=$(sha256sum tsidp-server | cut -d' ' -f1)
echo "expected: $want_size bytes, sha256 $want_sha256"
echo "built:    $size bytes, sha256 $sha256"
if [[ "$size" == "$want_size" && "$sha256" == "$want_sha256" ]]; then
    echo "result: equal"
else
    echo "result: DIFFERENT"
    go version -m tsidp-server
    exit 1
fi
