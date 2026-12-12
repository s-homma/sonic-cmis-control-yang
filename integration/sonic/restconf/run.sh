#!/bin/sh
# Run only inside the disposable --network none Management Framework image.
set -eu
cd /workspace
: "${CMIS_PLATFORM_COMMON:?Mount pinned platform-common}"
: "${CMIS_PY_COMMON:?Mount pinned sonic-py-common}"
export PYTHONPATH="/workspace/src:/workspace:$CMIS_PLATFORM_COMMON:$CMIS_PY_COMMON"
runtime=$(mktemp -d)
export CMIS_POC_RPC_SOCKET="$runtime/bridge.sock"
redis_socket="$runtime/redis.sock"
export CVL_SCHEMA_PATH=/build/sonic-mgmt-common/build/cvl/schema
export GLOG_logtostderr=1
pids=
cleanup() {
    result=$?
    if [ "$result" -ne 0 ]; then
        for file in "$runtime/rest.log" "$runtime/bridge.log" "$runtime/sshd.log"; do
            if [ -f "$file" ]; then tail -75 "$file"; fi
        done
    fi
    for pid in $pids; do kill "$pid" 2>/dev/null || true; done
}
trap cleanup EXIT
trap 'exit 1' INT TERM

mkdir -p /run/sshd /etc/sonic /run/redis/sonic-db
python3 - "$redis_socket" <<'PY'
import json
import sys
from pathlib import Path

databases = {"APPL_DB": 0, "ASIC_DB": 1, "COUNTERS_DB": 2, "LOGLEVEL_DB": 3,
             "CONFIG_DB": 4, "STATE_DB": 6}
config = {
    "INSTANCES": {"redis": {"hostname": "127.0.0.1", "port": 6379, "unix_socket_path": sys.argv[1]}},
    "DATABASES": {name: {"id": id_, "instance": "redis", "separator": ":" if id_ in (0, 1, 2) else "|"}
                  for name, id_ in databases.items()},
}
Path("/run/redis/sonic-db/database_config.json").write_text(json.dumps(config))
PY
redis-server --bind 127.0.0.1 --unixsocket "$redis_socket" --save '' --appendonly no > "$runtime/redis.log" 2>&1 &
pids="$pids $!"
for attempt in $(seq 1 20); do redis-cli -s "$redis_socket" ping >/dev/null 2>&1 && break; sleep .1; done
redis-cli -s "$redis_socket" ping | grep -q PONG
python3 -m integration.sonic.fixture "$runtime/eeprom" init
python3 -m integration.sonic.restconf.bridge --socket "$CMIS_POC_RPC_SOCKET" \
    --peer-uid "$(id -u)" --virtual-root "$runtime/eeprom" --config-db-socket "$redis_socket" \
    > "$runtime/bridge.log" 2>&1 &
bridge=$!
pids="$pids $bridge"
for attempt in $(seq 1 20); do test -S "$CMIS_POC_RPC_SOCKET" && break; kill -0 "$bridge"; sleep .1; done
test -S "$CMIS_POC_RPC_SOCKET"

useradd --shell /bin/false admin
useradd --groups admin --shell /bin/sh cmis-admin
useradd --shell /bin/sh cmis-operator
admin_password=$(openssl rand -hex 24)
operator_password=$(openssl rand -hex 24)
printf 'cmis-admin:%s\ncmis-operator:%s\n' "$admin_password" "$operator_password" | chpasswd
ssh-keygen -A > "$runtime/hostkeys.log" 2>&1
/usr/sbin/sshd -D -e -o ListenAddress=127.0.0.1 -o PasswordAuthentication=yes \
    -o PermitRootLogin=no > "$runtime/sshd.log" 2>&1 &
pids="$pids $!"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
    -addext subjectAltName=IP:127.0.0.1 -keyout "$runtime/key.pem" -out "$runtime/cert.pem" \
    > "$runtime/cert.log" 2>&1
/build/sonic-mgmt-framework/build/rest_server/rest_server -port 8443 -client_auth user \
    -cert "$runtime/cert.pem" -key "$runtime/key.pem" -logtostderr > "$runtime/rest.log" 2>&1 &
rest=$!
pids="$pids $rest"
base=https://127.0.0.1:8443/restconf
target=/data/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control
for attempt in $(seq 1 30); do
    curl -sS --max-time 1 --cacert "$runtime/cert.pem" "$base$target" > /dev/null 2>&1 && break
    kill -0 "$rest"
    sleep .3
done
request() {
    expected=$1
    shift
    actual=$(curl -sS --max-time 5 --cacert "$runtime/cert.pem" -o "$runtime/response.json" \
        -w '%{http_code}' -H 'Accept: application/yang-data+json' \
        -H 'Content-Type: application/yang-data+json' "$@")
    if [ "$expected" != "$actual" ]; then
        printf 'expected HTTP %s, received %s\n' "$expected" "$actual" >&2
        cat "$runtime/response.json" >&2
        return 1
    fi
}
request 401 "$base$target"
request 200 -u "cmis-operator:$operator_password" "$base$target"
python3 - "$runtime/response.json" <<'PY'
import json
import sys

state = json.load(open(sys.argv[1]))["ietf-cmis-control:cmis-control"]
assert state["cmis-enabled"] is True and state["cmis-version"] == "5.0", state
PY
rpc="$base/operations/ietf-cmis-control-rpc:cmis-read"
input='{"ietf-cmis-control-rpc:input":{"interface-name":"Ethernet0","page":176,"bank":1,"offset":128,"size":4}}'
request 204 -X PUT -u "cmis-admin:$admin_password" --data '{"ietf-cmis-control:default-policy":"disabled"}' "$base$target/default-policy"
request 403 -u "cmis-operator:$operator_password" --data "$input" "$rpc"
page="$base$target/remote-read-allowed-pages=176"
list='{"ietf-cmis-control:remote-read-allowed-pages":[{"page-num":176}]}'
request 403 -X PUT -u "cmis-operator:$operator_password" --data "$list" "$page"
request 201 -X PUT -u "cmis-admin:$admin_password" --data "$list" "$page"
request 200 -u "cmis-operator:$operator_password" --data "$input" "$rpc"
python3 - "$runtime/response.json" <<'PY'
import json
import sys

assert json.load(open(sys.argv[1])) == {"ietf-cmis-control-rpc:output": {"data": "AAEAKw=="}}
PY
request 403 -u "cmis-admin:$admin_password" --data "$input" "$rpc"
request 200 -u "cmis-operator:$operator_password" \
    --data '{"ietf-cmis-control-rpc:input":{"interface-name":"Ethernet0","page":176,"bank":1,"offset":128,"data":"AQ=="}}' \
    "$base/operations/ietf-cmis-control-rpc:cmis-write"
python3 - "$runtime/response.json" <<'PY'
import json
import sys

assert json.load(open(sys.argv[1])) == {"ietf-cmis-control-rpc:output": {"status": "not-permitted"}}
PY
request 204 -X DELETE -u "cmis-admin:$admin_password" "$page"
request 403 -u "cmis-operator:$operator_password" --data "$input" "$rpc"
echo "SONiC RESTCONF HTTPS: authentication, config, read, write rejection and revocation passed"
