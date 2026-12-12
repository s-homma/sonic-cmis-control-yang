#!/bin/sh
# Use only in the isolated PoC datastore. Imports replace the initial demo data.
set -eu
cd "$(dirname "$0")/.."
: "${YANG_DEPS:?Path containing pinned ietf-interfaces, iana-if-type and imports}"
iface="$YANG_DEPS/ietf-interfaces@2018-02-20.yang"
iana="$YANG_DEPS/iana-if-type@2021-06-21.yang"
control=yang/ietf-cmis-control@2026-07-12.yang
rpc=yang/ietf-cmis-control-rpc@2026-07-12.yang
deviations=yang/cmis-control-poc-deviations.yang
pyang -p "$YANG_DEPS:yang" "$iface" "$iana" "$control" "$rpc" "$deviations"
for model in "$iface" "$iana" "$control" "$rpc" "$deviations"; do
    sysrepoctl -i "$model" -s "$YANG_DEPS:yang"
done
for datastore in startup running; do
    sysrepocfg --import=integration/yang_server/interfaces.xml -f xml -m ietf-interfaces -d "$datastore"
    sysrepocfg --import=integration/yang_server/nacm.xml -f xml -m ietf-netconf-acm -d "$datastore"
done
