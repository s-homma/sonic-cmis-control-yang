#!/bin/sh
# Entrypoint for a freshly provisioned, isolated Sysrepo/Netopeer2 image.
set -eu
cd /workspace
scripts/install_level2_models.sh
export PYTHONPATH=/workspace/src:/workspace
python3 -m integration.yang_server.adapter &
adapter=$!
server=
cleanup() {
    if [ -n "$server" ]; then kill "$server" 2>/dev/null || true; fi
    kill "$adapter" 2>/dev/null || true
    wait || true
}
trap cleanup EXIT
trap 'exit 1' INT TERM
netopeer2-server -d -v 2 &
server=$!
while kill -0 "$adapter" 2>/dev/null && kill -0 "$server" 2>/dev/null; do
    sleep 1
done
exit 1
