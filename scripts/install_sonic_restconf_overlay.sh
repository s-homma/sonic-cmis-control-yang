#!/bin/sh
# Apply the CMIS RPC overlay to disposable, matching SONiC source checkouts.
set -eu
repo=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
common=${1:?Usage: install_sonic_restconf_overlay.sh <mgmt-common> <mgmt-framework>}
framework=${2:?Pass the mgmt-framework checkout}
test "$(git -C "$common" rev-parse HEAD)" = 0d663291805a3ce776ece27087ab0b9a7208aca4
test "$(git -C "$framework" rev-parse HEAD)" = e931a063c170e3e8beef3b9a310f53148d3e69db
patches="$repo/integration/sonic/patches"
git -C "$common" apply --check "$patches/0002-mgmt-common-cmis-action.patch"
git -C "$framework" apply --check "$patches/0003-mgmt-framework-cmis-auth.patch"
test ! -e "$common/translib/cmis_poc.go"
test ! -e "$common/models/yang/ietf-interfaces.yang"
for filename in ietf-cmis-control@2026-07-12.yang ietf-cmis-control-rpc@2026-07-12.yang cmis-control-poc-deviations.yang; do
    test -f "$repo/yang/$filename"
    test ! -e "$common/models/yang/$filename"
done
git -C "$common" apply "$patches/0002-mgmt-common-cmis-action.patch"
git -C "$framework" apply "$patches/0003-mgmt-framework-cmis-auth.patch"
install -m 644 "$repo/integration/sonic/restconf/cmis_poc.go" "$common/translib/cmis_poc.go"
for filename in ietf-cmis-control@2026-07-12.yang ietf-cmis-control-rpc@2026-07-12.yang cmis-control-poc-deviations.yang; do
    install -m 644 "$repo/yang/$filename" "$common/models/yang/$filename"
done
ln -s common/ietf-interfaces.yang "$common/models/yang/ietf-interfaces.yang"
