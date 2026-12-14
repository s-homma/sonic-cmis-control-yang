#!/bin/sh
# Run only inside the disposable --network none Management Framework image.
set -eu
cd /workspace
: "${CMIS_PLATFORM_COMMON:?Mount pinned platform-common}"
: "${CMIS_PY_COMMON:?Mount pinned sonic-py-common}"
if [ "${1:-}" != "--emulator" ]; then
    export PYTHONPATH="/workspace/src:/workspace:$CMIS_PLATFORM_COMMON:$CMIS_PY_COMMON"
fi
runtime=$(mktemp -d)
export CMIS_POC_RPC_SOCKET="$runtime/bridge.sock"
redis_socket="$runtime/redis.sock"
export CVL_SCHEMA_PATH=/build/sonic-mgmt-common/build/cvl/schema
export GLOG_logtostderr=1
pids=
rest=
verifier=
paused_supervisor=
cleanup() {
    result=$?
    if [ -n "$paused_supervisor" ]; then kill -CONT "$paused_supervisor" 2>/dev/null || true; fi
    if [ "$result" -ne 0 ] && [ "$result" -ne 78 ]; then
        for file in "$runtime/rest.log" "$runtime/bridge.log" "$runtime/sshd.log"; do
            if [ -f "$file" ]; then tail -75 "$file"; fi
        done
    fi
    for pid in $pids; do kill "$pid" 2>/dev/null || true; done
    if [ -n "$verifier" ]; then kill "$verifier" 2>/dev/null || true; fi
    if [ -n "$rest" ]; then kill "$rest" 2>/dev/null || true; fi
}
trap cleanup EXIT
trap 'exit 1' INT TERM

mkdir -p /run/sshd /etc/sonic /run/redis/sonic-db
if [ "${1:-}" = "--emulator" ]; then
    useradd --system --user-group --shell /bin/false cmis-rest
    frontend_uid=$(id -u cmis-rest)
    frontend_gid=$(id -g cmis-rest)
    chgrp "$frontend_gid" "$runtime"
    chmod 0750 "$runtime"
    export CMIS_POC_BRIDGE_UID="$(id -u)"
    export CMIS_POC_MANAGEMENT_SOCKET="$runtime/management.sock"
fi
if [ "${1:-}" != "--emulator" ]; then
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
else
    start_emulator() {
        if [ "${1:-}" = "--https-disconnect" ]; then
            mkdir "$runtime/fault"
            set -- /workspace/tests/integration/https_disconnect.py serve "$runtime/fault"
        elif [ "${1:-}" = "--policy-parity" ] || [ "${1:-}" = "--multiport-policy" ] || [ "${1:-}" = "--multiport-revoke-under-load" ]; then
            set -- /workspace/tests/integration/policy_parity.py serve-restconf "$runtime/policy-fault"
        elif [ "${1:-}" = "--register-restart" ]; then
            set -- /workspace/tests/integration/controller_restart.py serve "$runtime/register-fault" restconf-register-restart
        elif [ "${1:-}" = "--restore-failure" ] || [ "${1:-}" = "--restore-frontend-failure" ]; then
            set -- /workspace/tests/integration/restore_failure.py serve "$runtime/restore-fault"
        else
            set -- -m integration.sonic.emulator_server
        fi
        exec python3 "$@" restconf --socket "$CMIS_POC_RPC_SOCKET" \
            --management-socket "$CMIS_POC_MANAGEMENT_SOCKET" \
            --peer-uid "$frontend_uid" --peer-gid "$frontend_gid"
    }
    start_emulator "${2:-}" > "$runtime/bridge.log" 2>&1 &
fi
bridge=$!
pids="$pids $bridge"
bridge_ready() {
    test -S "$CMIS_POC_RPC_SOCKET" &&
        { [ -z "${CMIS_POC_MANAGEMENT_SOCKET:-}" ] || test -S "$CMIS_POC_MANAGEMENT_SOCKET"; }
}
for attempt in $(seq 1 30); do bridge_ready && break; kill -0 "$bridge"; sleep 1; done
bridge_ready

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
if [ "${1:-}" = "--emulator" ]; then
    chgrp "$frontend_gid" "$runtime/key.pem"
    chmod 0640 "$runtime/key.pem"
fi
start_rest() {
    set -- /build/sonic-mgmt-framework/build/rest_server/rest_server -port 8443 -client_auth user \
        -cert "$runtime/cert.pem" -key "$runtime/key.pem" -logtostderr
    if [ -n "${frontend_uid:-}" ]; then
        set -- setpriv --reuid="$frontend_uid" --regid="$frontend_gid" --clear-groups "$@"
    fi
    "$@" >> "$runtime/rest.log" 2>&1 &
    rest=$!
}
start_rest
base=https://127.0.0.1:8443/restconf
target=/data/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control
wait_rest() {
    for attempt in $(seq 1 60); do
        if curl -sS --max-time 1 --cacert "$runtime/cert.pem" "$@" "$base$target" > /dev/null 2>&1; then
            return 0
        fi
        kill -0 "$rest" || return 1
        sleep .3
    done
    printf '%s\n' 'RESTCONF listener did not become ready' >&2
    return 1
}
wait_rest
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
if [ "${1:-}" = "--emulator" ]; then
    operator="cmis-operator:$operator_password"
    administrator="cmis-admin:$admin_password"
    write="$base/operations/ietf-cmis-control-rpc:cmis-write"
    read="$base/operations/ietf-cmis-control-rpc:cmis-read"
    entry="$base$target/remote-write-allowed-pages=176"
    list='{"ietf-cmis-control:remote-write-allowed-pages":[{"page-num":176}]}'
    # The generated certificate is only accepted when explicitly trusted.
    if curl -sS --max-time 3 "$base$target" > /dev/null 2> "$runtime/untrusted-cert.log"; then
        printf '%s\n' 'Accepted an untrusted TLS certificate' >&2
        exit 1
    else
        test "$?" -eq 60
    fi
    if [ "${2:-}" = "--policy-parity" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/policy_parity.py check-restconf "$runtime/policy-fault" \
                "$runtime/bridge.log" "$runtime/cert.pem"
        test "$(grep -c 'Test policy EXEC rejected by Redis WATCH' "$runtime/bridge.log")" -eq 2
        exit
    fi
    if [ "${2:-}" = "--multiport-policy" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/policy_parity.py multiport-restconf "$runtime/policy-fault" \
                "$runtime/bridge.log" "$runtime/cert.pem"
        test "$(grep -c 'Test policy EXEC rejected by Redis WATCH' "$runtime/bridge.log")" -eq 2
        exit
    fi
    if [ "${2:-}" = "--revoke-under-load" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/policy_parity.py load-restconf "$runtime/cert.pem" "$runtime/bridge.log"
        exit
    fi
    if [ "${2:-}" = "--multiport-revoke-under-load" ]; then
        test "${CMIS_TEST_MULTI_PORT:-}" = 1
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/multiport_return_under_load.py restconf \
                "$runtime/bridge.log" "$runtime/cert.pem"
        exit
    fi
    if [ "${2:-}" = "--guard-audit" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/policy_parity.py guard-restconf "$runtime/bridge.log" \
                "$runtime/cert.pem"
        exit
    fi
    if [ "${2:-}" = "--register-data" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/policy_parity.py register-restconf "$runtime/cert.pem"
        exit
    fi
    if [ "${2:-}" = "--register-restart" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/controller_restart.py verify "$runtime/register-fault" \
                restconf-register-restart "$runtime/bridge.log" "$runtime/cert.pem"
        exit
    fi
    if [ "${2:-}" = "--restore-failure" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/restore_failure.py verify "$runtime/restore-fault" \
                restconf "$runtime/bridge.log" "$runtime/cert.pem"
        exit
    fi
    if [ "${2:-}" = "--restore-frontend-failure" ]; then
        CMIS_TEST_REST_ADMIN="$administrator" CMIS_TEST_REST_OPERATOR="$operator" \
            python3 /workspace/tests/integration/restore_failure.py verify-restconf-frontend \
                "$runtime/restore-fault" "$runtime/bridge.log" "$runtime/cert.pem" &
        verifier=$!
        for attempt in $(seq 1 200); do
            test -f "$runtime/restore-fault.paused" && break
            kill -0 "$verifier" || break
            sleep .05
        done
        test -f "$runtime/restore-fault.paused"
        previous_rest=$rest
        kill -KILL "$rest"
        wait "$rest" || true
        rest=
        touch "$runtime/restore-fault.resume"
        start_rest
        test "$rest" -ne "$previous_rest"
        wait_rest -f -u "$administrator"
        touch "$runtime/restore-fault.restarted"
        wait "$verifier"
        verifier=
        exit
    fi
    write_input() {
        printf '{"ietf-cmis-control-rpc:input":{"interface-name":"%s","page":176,"bank":%s,"offset":128,"data":"%s"}}' \
            "${3:-Ethernet0}" "$1" "$2"
    }
    assert_response() {
        python3 - "$runtime/response.json" "$1" <<'PY'
import json
import sys
with open(sys.argv[1]) as stream:
    assert json.load(stream)["ietf-cmis-control-rpc:output"] == json.loads(sys.argv[2])
PY
    }
    verify_suspended_banks() {
        for bank in 0 1; do
            request 200 -u "$operator" --data "$(write_input "$bank" /w==)" "$write"
            assert_response '{"status":"not-permitted"}'
            input=$(printf '{"ietf-cmis-control-rpc:input":{"interface-name":"Ethernet0","page":176,"bank":%s,"offset":128,"size":2}}' "$bank")
            request 200 -u "$operator" --data "$input" "$read"
            value=AQM=
            if [ "$bank" -eq 1 ]; then value=${1:-AQc=}; fi
            assert_response "$(printf '{"data":"%s"}' "$value")"
        done
    }
    seed_banks() {
        for bank in 0 1; do
            value=AQM=
            if [ "$bank" -eq 1 ]; then value=AQc=; fi
            request 200 -u "$operator" --data "$(write_input "$bank" "$value")" "$write"
            assert_response "$(printf '{"status":"success","post-write-value":"%s"}' "$value")"
        done
    }
    request 200 -u "$operator" --data "$(write_input 0 AQM=)" "$write"
    assert_response '{"status":"not-permitted"}'
    request 403 -X PUT -u "$operator" --data "$list" "$entry"
    request 201 -X PUT -u "$administrator" --data "$list" "$entry"
    oversized=$(python3 -c 'import json; print(json.dumps({"input": {"data": "A" * 4096}}))')
    request 413 -u "$operator" --data "$oversized" "$write"
    request 413 -u "$operator" -H 'Transfer-Encoding: chunked' --data "$oversized" "$write"
    request 400 -u "$operator" --data "$(write_input 0 invalid!)" "$write"
    request 403 -u "$administrator" --data "$(write_input 0 AQM=)" "$write"
    printf '%s\n' 'RESTCONF TLS trust, role separation, Base64 validation and body limits passed'
    seed_banks
    if [ "${2:-}" = "--https-disconnect" ]; then
        write_count=$(grep -c 'Platform API write request=' "$runtime/bridge.log")
        python3 /workspace/tests/integration/https_disconnect.py disconnect \
            "$runtime/fault" "$runtime/cert.pem" "$operator" before
        verify_suspended_banks
        test "$(grep -c 'Platform API write request=' "$runtime/bridge.log")" = "$write_count"
        printf '%s\n' 'HTTPS disconnect before the write closed the bridge early and issued no new Platform API writes'
        request 204 -X DELETE -u "$administrator" "$entry"
        request 201 -X PUT -u "$administrator" --data "$list" "$entry"
        seed_banks
        write_count=$(grep -c 'Platform API write request=' "$runtime/bridge.log")
        python3 /workspace/tests/integration/https_disconnect.py disconnect \
            "$runtime/fault" "$runtime/cert.pem" "$operator" after
        verify_suspended_banks P6I=
        test "$(grep -c 'Platform API write request=' "$runtime/bridge.log")" = "$((write_count + 1))"
        grep 'RESTCONF bridge response lost after cmis-write' "$runtime/bridge.log"
        printf '%s\n' 'HTTPS disconnect after the write closed the bridge early and left exactly one applied write'
    fi
    if [ "${2:-}" = "--host-loss" ]; then
        host_pid=$(sed -n 's/^INFO:root:CMIS xcvrd pid=//p' "$runtime/bridge.log")
        worker_pid=$(sed -n 's/^INFO:root:CMIS controller pid=//p' "$runtime/bridge.log")
        paused_supervisor=$bridge
        # Keep the existing controller alive while injecting a fault into its xcvrd peer.
        python3 - "$bridge" "$host_pid" "$worker_pid" <<'PY'
import os
import select
import signal
import sys
from pathlib import Path
from time import monotonic, sleep

from integration.sonic.emulator_server import require_container_isolation

require_container_isolation()
supervisor, host, worker = map(int, sys.argv[1:])
children = Path(f"/proc/{supervisor}/task/{supervisor}/children")
if set(map(int, children.read_text().split())) != {host, worker} or host == worker:
    raise RuntimeError("The emulator supervisor must own both test processes")
host_handle = os.pidfd_open(host)
try:
    os.kill(supervisor, signal.SIGSTOP)
    deadline = monotonic() + 2
    status = Path(f"/proc/{supervisor}/status")
    while not any(line.split()[:2] == ["State:", "T"] for line in status.read_text().splitlines()):
        if monotonic() >= deadline:
            raise RuntimeError("The test supervisor did not pause")
        sleep(0.01)
    signal.pidfd_send_signal(host_handle, signal.SIGKILL)
    poll = select.poll()
    poll.register(host_handle, select.POLLIN)
    if not poll.poll(2000):
        raise RuntimeError("The test xcvrd did not exit")
finally:
    os.close(host_handle)
PY
        write_count=$(grep -c 'Platform API write request=' "$runtime/bridge.log")
        for bank in 0 1; do
            request 200 -u "$operator" --data "$(write_input "$bank" /w==)" "$write"
            assert_response '{"status":"io-error"}'
        done
        test "$(grep -c 'Platform API write request=' "$runtime/bridge.log")" = "$write_count"
        test "$(sed -n 's/^INFO:root:CMIS controller pid=//p' "$runtime/bridge.log")" = "$worker_pid"
        printf '%s\n' 'The original RESTCONF controller rejected both writes after xcvrd exit without calling the Platform API'
        kill -CONT "$paused_supervisor"
        paused_supervisor=
        for attempt in $(seq 1 100); do
            if grep -Fq "Replaced xcvrd while retaining controller pid=$worker_pid" "$runtime/bridge.log"; then break; fi
            kill -0 "$bridge"
            sleep .2
        done
        grep -F "Replaced xcvrd while retaining controller pid=$worker_pid" "$runtime/bridge.log"
        test "$(sed -n 's/^INFO:root:CMIS controller pid=//p' "$runtime/bridge.log")" = "$worker_pid"
        for temperature in 31 32 33; do
            grep -F "xcvrd STATE_DB temperature=$temperature.0 " "$runtime/bridge.log"
        done
        verify_suspended_banks
        test "$(grep -c 'Platform API write request=' "$runtime/bridge.log")" = "$write_count"
        printf '%s\n' 'xcvrd recovered monitoring with the same RESTCONF controller and the old grant stayed suspended'
    fi
    if [ "${2:-}" = "--restart" ] || [ "${2:-}" = "--host-restart" ]; then
        if [ "$2" = "--restart" ]; then
            kill -HUP "$bridge"
            recovery_marker='Reopening controller with retained fixture after exit -9'
        else
            kill -USR1 "$bridge"
            recovery_marker='Replacing xcvrd and the controller on the retained fixture'
        fi
        for attempt in $(seq 1 75); do
            if grep -q 'retained grant suspended=True' "$runtime/bridge.log" &&
               curl -fsS --max-time 1 --cacert "$runtime/cert.pem" -u "$administrator" "$base$target" > /dev/null; then
                break
            fi
            kill -0 "$bridge"
            sleep .2
        done
        grep "$recovery_marker" "$runtime/bridge.log"
        grep 'retained grant suspended=True' "$runtime/bridge.log"
        if [ "$2" != "--restart" ]; then
            for temperature in 31 32 33; do
                grep -F "xcvrd STATE_DB temperature=$temperature.0 " "$runtime/bridge.log"
            done
        fi
        verify_suspended_banks
        printf '%s\n' 'RESTCONF controller restart retained EEPROM and suspended the grant on both banks'
    elif [ "${2:-}" = "--frontend-restart" ]; then
        kill "$rest"
        wait "$rest" || true
        start_rest
        wait_rest -f -u "$administrator"
        grep 'RESTCONF peer replaced, active controller grants suspended' "$runtime/bridge.log"
        for bank in 0 1; do
            request 200 -u "$operator" --data "$(write_input "$bank" /w==)" "$write"
            assert_response '{"status":"not-permitted"}'
        done
        printf '%s\n' 'RESTCONF frontend restart suspended the grant on both banks'
    elif [ "${2:-}" = "--topology-change" ]; then
        # Change only the test's isolated CONFIG_DB. Both fixtures remain present.
        redis-cli -s /run/redis/redis.sock -n 4 HSET 'PORT|Ethernet0' index 2 > /dev/null
        request 200 -u "$operator" --data "$(write_input 0 /w==)" "$write"
        assert_response '{"status":"not-permitted"}'
        redis-cli -s /run/redis/redis.sock -n 4 HSET 'PORT|Ethernet0' index 1 > /dev/null
        for bank in 0 1; do
            request 200 -u "$operator" --data "$(write_input "$bank" /w==)" "$write"
            assert_response '{"status":"not-permitted"}'
        done
        printf '%s\n' 'RESTCONF rejected writes during port remapping and kept the original grant suspended'
    elif [ "${2:-}" = "--breakout-change" ]; then
        # Model a logical port split on the same physical fixture in the isolated CONFIG_DB.
        redis-cli -s /run/redis/redis.sock -n 4 > /dev/null <<'REDIS'
MULTI
DEL PORT|Ethernet0
HSET PORT|Ethernet1 index 1 alias Ethernet1 lanes 1,2 speed 50000 admin_status up
HSET PORT|Ethernet2 index 1 alias Ethernet2 lanes 3,4 speed 50000 admin_status up
EXEC
REDIS
        write_count=$(grep -c 'Platform API write request=' "$runtime/bridge.log")
        for bank in 0 1; do
            request 200 -u "$operator" --data "$(write_input "$bank" /w==)" "$write"
            assert_response '{"status":"not-permitted"}'
            for sibling in Ethernet1 Ethernet2; do
                request 404 -u "$operator" --data "$(write_input "$bank" /w== "$sibling")" "$write"
            done
        done
        redis-cli -s /run/redis/redis.sock -n 4 > /dev/null <<'REDIS'
MULTI
DEL PORT|Ethernet1 PORT|Ethernet2
HSET PORT|Ethernet0 index 1 alias Ethernet0 lanes 1,2,3,4 speed 100000 admin_status up
EXEC
REDIS
        verify_suspended_banks
        test "$(grep -c 'Platform API write request=' "$runtime/bridge.log")" = "$write_count"
        printf '%s\n' 'RESTCONF rejected writes through the split ports and did not renew the original grant'
    fi
    request 204 -X DELETE -u "$administrator" "$entry"
    for bank in 0 1; do
        input=$(printf '{"ietf-cmis-control-rpc:input":{"interface-name":"Ethernet0","page":176,"bank":%s,"offset":128,"size":2}}' "$bank")
        request 200 -u "$operator" --data "$input" "$read"
        assert_response '{"data":"AAE="}'
        request 200 -u "$operator" --data "$(write_input "$bank" AQM=)" "$write"
        assert_response '{"status":"not-permitted"}'
    done
    printf '%s\n' 'RESTCONF emulator delegation, both bank writes and return passed'
    exit
fi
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
