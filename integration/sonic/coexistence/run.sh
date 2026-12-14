#!/bin/sh
# Execute inside a disposable container with no host ports or device mappings.
set -eu
cd /workspace
: "${CMIS_PLATFORM_COMMON:?Mount pinned platform-common}"
: "${CMIS_PY_COMMON:?Mount pinned sonic-py-common}"
: "${CMIS_XCVRD:?Mount pinned sonic-xcvrd}"
export CMIS_SONIC_PORT_MODEL="${CMIS_SONIC_PORT_MODEL:-/usr/share/cmis-sonic/sonic-port.yang}"
python3 -c 'from swsscommon import swsscommon'
export PYTHONPATH="/workspace/src:/workspace:/workspace/integration/sonic/coexistence:$CMIS_PLATFORM_COMMON:$CMIS_PY_COMMON:$CMIS_XCVRD"
runtime=$(mktemp -d)
export CMIS_VIRTUAL_ROOT="$runtime/eeprom"
if [ "${1:-}" != "--skip_cmis_mgr" ]; then
    export CMIS_REQUIRE_MANAGER_READY=1
fi
mkdir -p "$runtime/bin"
cat > "$runtime/bin/sonic-db-cli" <<'CLI'
#!/bin/sh
set -eu
test "$1" = STATE_DB
shift
exec redis-cli -s /run/redis/redis.sock -n 6 "$@"
CLI
chmod +x "$runtime/bin/sonic-db-cli"
export PATH="$runtime/bin:$PATH"
mkdir -p /run/redis/sonic-db /etc/sonic /host /usr/share/sonic/device/x86_64-kvm_x86_64-r0
install -m 644 /usr/share/cmis-sonic/database_config.json /run/redis/sonic-db/database_config.json
printf 'onie_platform=x86_64-kvm_x86_64-r0\n' > /host/machine.conf
cat > /etc/sonic/sonic_version.yml <<'YAML'
build_version: 202605-cmis-poc
asic_type: vs
YAML
redis-server --save '' --appendonly no --protected-mode yes --bind 127.0.0.1 \
    --unixsocket /run/redis/redis.sock --notify-keyspace-events AKE > "$runtime/redis.log" 2>&1 &
redis=$!
xcvrd=
syslog=
cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        tail -60 "$runtime/redis.log"
        if [ -f "$runtime/xcvrd.log" ]; then tail -100 "$runtime/xcvrd.log"; fi
        if [ -f "$runtime/syslog.log" ]; then tail -35 "$runtime/syslog.log"; fi
    fi
    if [ -n "$xcvrd" ]; then kill "$xcvrd" 2>/dev/null || true; fi
    if [ -n "$syslog" ]; then kill "$syslog" 2>/dev/null || true; fi
    kill "$redis" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 1' INT TERM
for attempt in $(seq 1 20); do
    redis-cli -s /run/redis/redis.sock ping >/dev/null 2>&1 && break
    kill -0 "$redis"
    sleep 0.1
done
redis-cli -s /run/redis/redis.sock ping | grep -q PONG
redis-cli -n 4 HSET 'DEVICE_METADATA|localhost' platform x86_64-kvm_x86_64-r0 hwsku Force10-S6000 asic_type vs >/dev/null
redis-cli -n 4 HSET 'PORT|Ethernet0' index 1 alias Ethernet0 lanes 1,2,3,4 speed 100000 admin_status up >/dev/null
redis-cli -n 4 HSET 'PORT|Ethernet4' index 2 alias Ethernet4 lanes 5,6,7,8 speed 100000 admin_status up >/dev/null
case "${1:-}" in
    --netconf-multiport-policy|--restconf-multiport-policy|--netconf-multiport-revoke-under-load|--restconf-multiport-revoke-under-load)
        export CMIS_TEST_MULTI_PORT=1
        redis-cli -n 4 HSET 'PORT|Ethernet1' index 1 alias Ethernet1 lanes 1,2,3,4 speed 100000 admin_status up >/dev/null
        ;;
esac
redis-cli -n 4 SET CONFIG_DB_INITIALIZED 1 >/dev/null

# Publish PORT initialization via the normal Redis key-space notification.
python3 -u -c '
import socket
with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
    receiver.bind("/dev/log")
    while True:
        print(receiver.recv(65536).decode(errors="replace").rstrip("\x00"))
' > "$runtime/syslog.log" 2>&1 &
syslog=$!
for attempt in $(seq 1 20); do test -S /dev/log && break; kill -0 "$syslog"; sleep .1; done
test -S /dev/log
case "${1:-}" in
    --handover) python3 -m integration.sonic.emulator_demo --xcvrd; exit ;;
    --netconf-emulator) /workspace/integration/yang_server/container-demo.sh --emulator; exit ;;
    --netconf-policy-parity) /workspace/integration/yang_server/container-demo.sh --emulator --policy-parity; exit ;;
    --netconf-multiport-policy) /workspace/integration/yang_server/container-demo.sh --emulator --multiport-policy; exit ;;
    --netconf-multiport-revoke-under-load) /workspace/integration/yang_server/container-demo.sh --emulator --multiport-revoke-under-load; exit ;;
    --netconf-grouped-prepare-failure) /workspace/integration/yang_server/container-demo.sh --emulator --grouped-prepare-failure; exit ;;
    --netconf-guard-audit) /workspace/integration/yang_server/container-demo.sh --emulator --guard-audit; exit ;;
    --netconf-register-data) /workspace/integration/yang_server/container-demo.sh --emulator --register-data; exit ;;
    --netconf-receive-limit) /workspace/integration/yang_server/container-demo.sh --receive-limit; exit ;;
    --restconf-emulator) /workspace/integration/sonic/restconf/run.sh --emulator; exit ;;
    --restconf-policy-parity) /workspace/integration/sonic/restconf/run.sh --emulator --policy-parity; exit ;;
    --restconf-multiport-policy) /workspace/integration/sonic/restconf/run.sh --emulator --multiport-policy; exit ;;
    --restconf-revoke-under-load) /workspace/integration/sonic/restconf/run.sh --emulator --revoke-under-load; exit ;;
    --restconf-multiport-revoke-under-load) /workspace/integration/sonic/restconf/run.sh --emulator --multiport-revoke-under-load; exit ;;
    --restconf-guard-audit) /workspace/integration/sonic/restconf/run.sh --emulator --guard-audit; exit ;;
    --restconf-register-data) /workspace/integration/sonic/restconf/run.sh --emulator --register-data; exit ;;
    --restconf-register-restart) /workspace/integration/sonic/restconf/run.sh --emulator --register-restart; exit ;;
    --netconf-restart) /workspace/integration/yang_server/container-demo.sh --emulator --restart; exit ;;
    --netconf-restore-restart) /workspace/integration/yang_server/container-demo.sh --emulator --restore-restart; exit ;;
    --netconf-multiport-restore-restart) /workspace/integration/yang_server/container-demo.sh --emulator --multiport-restore-restart; exit ;;
    --netconf-register-restart) /workspace/integration/yang_server/container-demo.sh --emulator --register-restart; exit ;;
    --netconf-restore-failure) /workspace/integration/yang_server/container-demo.sh --emulator --restore-failure; exit ;;
    --netconf-restore-frontend-failure) /workspace/integration/yang_server/container-demo.sh --emulator --restore-frontend-failure; exit ;;
    --restconf-restore-failure) /workspace/integration/sonic/restconf/run.sh --emulator --restore-failure; exit ;;
    --restconf-restore-frontend-failure) /workspace/integration/sonic/restconf/run.sh --emulator --restore-frontend-failure; exit ;;
    --netconf-tcp-disconnect) /workspace/integration/yang_server/container-demo.sh --emulator --tcp-disconnect; exit ;;
    --netconf-frontend-restart) /workspace/integration/yang_server/container-demo.sh --emulator --frontend-restart; exit ;;
    --restconf-restart) /workspace/integration/sonic/restconf/run.sh --emulator --restart; exit ;;
    --restconf-frontend-restart) /workspace/integration/sonic/restconf/run.sh --emulator --frontend-restart; exit ;;
    --restconf-https-disconnect) /workspace/integration/sonic/restconf/run.sh --emulator --https-disconnect; exit ;;
    --restconf-host-restart) /workspace/integration/sonic/restconf/run.sh --emulator --host-restart; exit ;;
    --restconf-host-loss) /workspace/integration/sonic/restconf/run.sh --emulator --host-loss; exit ;;
    --restconf-topology-change) /workspace/integration/sonic/restconf/run.sh --emulator --topology-change; exit ;;
    --restconf-breakout-change) /workspace/integration/sonic/restconf/run.sh --emulator --breakout-change; exit ;;
esac
python3 -m integration.sonic.fixture "$CMIS_VIRTUAL_ROOT" init
python3 -m integration.sonic.coexistence.port_schema --dom_update_interval 1 "$@" > "$runtime/xcvrd.log" 2>&1 &
xcvrd=$!
python3 -m integration.sonic.coexistence.observer "$xcvrd"
