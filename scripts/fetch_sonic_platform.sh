#!/bin/sh
# Populate a new dependency directory with pinned SONiC sources.
set -eu
: "${1:?Usage: fetch_sonic_platform.sh <new-directory> [--with-xcvrd]}"
if [ "$#" -gt 2 ] || { [ "$#" -eq 2 ] && [ "$2" != "--with-xcvrd" ]; }; then
    printf '%s\n' 'Usage: fetch_sonic_platform.sh <new-directory> [--with-xcvrd]' >&2
    exit 2
fi
mkdir "$1"
workspace=$(cd "$1" && pwd)

checkout() {
    destination=$1
    repository=$2
    revision=$3
    shift 3
    git init -q "$destination"
    git -C "$destination" remote add origin "$repository"
    if [ "$#" -gt 0 ]; then
        git -C "$destination" config remote.origin.promisor true
        git -C "$destination" config remote.origin.partialclonefilter blob:none
        git -C "$destination" fetch -q --depth 1 --filter=blob:none origin "$revision"
        git -C "$destination" sparse-checkout set "$@"
    else
        git -C "$destination" fetch -q --depth 1 origin "$revision"
    fi
    git -C "$destination" checkout -q --detach FETCH_HEAD
    test "$(git -C "$destination" rev-parse HEAD)" = "$revision"
}

checkout "$workspace/platform-common" https://github.com/sonic-net/sonic-platform-common.git \
    910b38bc5d94eb3475cd670a42a0f95250bdc184
checkout "$workspace/buildimage" https://github.com/sonic-net/sonic-buildimage.git \
    b67580123d8af1b24b1ea4bf7fa5a464104316e2 src/sonic-py-common

if [ "${2:-}" = "--with-xcvrd" ]; then
    checkout "$workspace/platform-daemons" https://github.com/sonic-net/sonic-platform-daemons.git \
        d1411ff309c2ba1c97059f5712332b67dd12fdbc sonic-xcvrd
fi
