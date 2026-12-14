#!/bin/sh
# Run inside a disposable container with no host ports or mounts for SSH state.
set -eu
cd /workspace
if [ "${1:-}" != "--emulator" ]; then
    export PYTHONPATH=/workspace/src:/workspace
fi
if [ "${1:-}" = "--emulator" ]; then
    export CMIS_DATASTORE_VALUES=1
fi
case "${1:-}" in
    --channel-read|--channel-watch-read)
        export CMIS_POC_BACKEND=mock
        python3 -c 'from integration.sonic.emulator_server import require_container_isolation; require_container_isolation()'
        ;;
esac
scripts/install_level2_models.sh

keys=$(mktemp -d)
if [ "${2:-}" = "--multiport-policy" ] || [ "${2:-}" = "--multiport-revoke-under-load" ]; then
    test "${CMIS_TEST_MULTI_PORT:-}" = 1
    cat > "$keys/alias.xml" <<'XML'
<interfaces xmlns="urn:ietf:params:xml:ns:yang:ietf-interfaces"
            xmlns:iana="urn:ietf:params:xml:ns:yang:iana-if-type">
  <interface><name>Ethernet1</name><type>iana:ethernetCsmacd</type></interface>
</interfaces>
XML
    sysrepocfg --edit="$keys/alias.xml" -f xml -m ietf-interfaces -d running
fi
if [ "${1:-}" = "--sonic" ]; then
    export CMIS_POC_BACKEND=sonic CMIS_VIRTUAL_ROOT="$keys/eeprom"
    export PYTHONPATH="$PYTHONPATH:${CMIS_PLATFORM_COMMON:?mount pinned platform-common}:${CMIS_PY_COMMON:?mount pinned sonic-py-common}"
    python3 -m integration.sonic.fixture "$CMIS_VIRTUAL_ROOT" init
fi
install -d -m 700 /root/.ssh
# Generate a fresh ECDSA host key for this isolated run.
host_key=$(openssl ecparam -name prime256v1 -genkey -noout -outform DER | openssl base64 -A)
cat > "$keys/ssh-host-key.xml" <<XML
<keystore xmlns="urn:ietf:params:xml:ns:yang:ietf-keystore"
          xmlns:ct="urn:ietf:params:xml:ns:yang:ietf-crypto-types">
  <asymmetric-keys><asymmetric-key>
    <name>genkey</name>
    <public-key-format>ct:ssh-public-key-format</public-key-format>
    <private-key-format>ct:ec-private-key-format</private-key-format>
    <cleartext-private-key>$host_key</cleartext-private-key>
  </asymmetric-key></asymmetric-keys>
</keystore>
XML
sysrepocfg --edit="$keys/ssh-host-key.xml" -f xml -m ietf-keystore -d running
for user in cmis-admin cmis-operator; do
    useradd --create-home --shell /bin/false "$user"
    # Give the isolated account an unknown password so it is not marked locked.
    printf '%s:%s\n' "$user" "$(openssl rand -hex 32)" | chpasswd
    install -d -m 700 -o "$user" -g "$user" "/home/$user/.ssh"
    ssh-keygen -q -t ed25519 -N "" -f "$keys/$user"
    install -m 600 -o "$user" -g "$user" "$keys/$user.pub" "/home/$user/.ssh/authorized_keys"
done
cat > "$keys/ssh-users.xml" <<'XML'
<netconf-server xmlns="urn:ietf:params:xml:ns:yang:ietf-netconf-server">
  <listen><endpoints><endpoint><name>default-ssh</name>
    <ssh><ssh-server-parameters><client-authentication><users>
      <user><name>cmis-admin</name><public-keys>
        <use-system-keys xmlns="urn:cesnet:libnetconf2-netconf-server"/>
      </public-keys></user>
      <user><name>cmis-operator</name><public-keys>
        <use-system-keys xmlns="urn:cesnet:libnetconf2-netconf-server"/>
      </public-keys></user>
    </users></client-authentication></ssh-server-parameters></ssh>
  </endpoint></endpoints></listen>
</netconf-server>
XML
sysrepocfg --edit="$keys/ssh-users.xml" -f xml -m ietf-netconf-server -d running

adapter_module=integration.yang_server.adapter
if [ "${1:-}" = "--failures" ]; then
    adapter_module=integration.yang_server.failure_harness
    export CMIS_TEST_FAULT_FILE="$keys/fault"
fi
if [ "${1:-}" = "--emulator" ]; then
    adapter_module=integration.sonic.emulator_server
    export CMIS_NETCONF_PIDFILE="$keys/netopeer.pid"
    if [ -f /opt/cmis-env/.netconf-peer-port ]; then
        export CMIS_NETCONF_WATCH_SESSION=1
    fi
fi
if [ "${1:-}" = "--channel-watch-read" ]; then
    if [ ! -f /opt/cmis-env/.netconf-channel-watch ]; then
        printf '%s\n' 'Build the NETCONF image with SSH channel monitoring before running this check.' >&2
        exit 2
    fi
    export CMIS_NETCONF_CHANNEL_READ_TEST="$keys/channel-test"
    mkdir -m 700 "$CMIS_NETCONF_CHANNEL_READ_TEST"
fi
if [ -f /opt/cmis-env/.netconf-channel-watch ] &&
   { [ "${1:-}" = "--emulator" ] || [ "${1:-}" = "--channel-watch-read" ]; }; then
    export CMIS_NETCONF_CHANNEL_DIR="$keys/channels"
    mkdir -m 700 "$CMIS_NETCONF_CHANNEL_DIR"
fi
start_adapter() {
    if [ "${1:-}" = "--channel-watch-read" ]; then
        exec python3 /workspace/tests/integration/netconf_channel_watch_probe.py serve
    fi
    if [ "${2:-}" = "--tcp-disconnect" ]; then
        test "${CMIS_NETCONF_WATCH_SESSION:-}" = 1
        export CMIS_NETCONF_DISCONNECT_DIR="$keys/disconnect"
        mkdir "$CMIS_NETCONF_DISCONNECT_DIR"
        exec python3 /workspace/tests/integration/netconf_tcp_disconnect.py
    fi
    case "${2:-}" in
        --policy-parity|--multiport-policy|--multiport-revoke-under-load)
            exec python3 /workspace/tests/integration/policy_parity.py serve-netconf "$keys/policy-fault"
            ;;
        --grouped-prepare-failure)
            exec python3 /workspace/tests/integration/netconf_grouped_prepare.py serve "$keys/prepare-fault"
            ;;
        --restore-restart|--multiport-restore-restart|--register-restart)
            exec python3 /workspace/tests/integration/controller_restart.py serve "$keys/restore-fault" "${2#--}"
            ;;
        --restore-failure|--restore-frontend-failure)
            exec python3 /workspace/tests/integration/restore_failure.py serve "$keys/restore-fault"
            ;;
    esac
    exec python3 -m "$adapter_module"
}
CMIS_DEMO_HOST_PROBE=1 start_adapter "$@" > "$keys/adapter.log" 2>&1 &
adapter=$!
server=
cleanup() {
    result=$?
    if [ "$result" -ne 0 ] && [ "$result" -ne 78 ]; then
        cat "$keys/adapter.log"
        if [ -f "$keys/server.log" ]; then cat "$keys/server.log"; fi
        if [ -f "$keys/netopeer-restarted.log" ]; then cat "$keys/netopeer-restarted.log"; fi
    fi
    if [ -n "$server" ]; then kill "$server" 2>/dev/null || true; fi
    kill "$adapter" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 1' INT TERM

for attempt in $(seq 1 20); do
    grep -q 'CMIS subscriptions ready' "$keys/adapter.log" && break
    kill -0 "$adapter"
    sleep 1
done
grep -q 'CMIS subscriptions ready' "$keys/adapter.log"

netopeer2-server -d -v 2 > "$keys/server.log" 2>&1 &
server=$!
if [ -n "${CMIS_NETCONF_PIDFILE:-}" ]; then
    (umask 077; printf '%s\n' "$server" > "$CMIS_NETCONF_PIDFILE")
fi
# The container runs with --network none. The loopback listener is this server.
for attempt in $(seq 1 20); do
    ssh-keyscan -t ecdsa -T 1 -p 830 127.0.0.1 > /root/.ssh/known_hosts 2>/dev/null && break
    kill -0 "$server"
    sleep 1
done
test -s /root/.ssh/known_hosts
if [ "${1:-}" = "--receive-limit" ]; then
    python3 /workspace/tests/integration/netconf_receive_limit.py "$keys/cmis-operator"
    test "$(grep -c 'NETCONF receive limit exceeded' "$keys/server.log")" -eq 2
    exit
elif [ "${1:-}" = "--channel-read" ]; then
    python3 /workspace/tests/integration/netconf_channel_read.py "$keys/cmis-operator" "$keys/server.log"
    exit
elif [ "${1:-}" = "--channel-watch-read" ]; then
    python3 /workspace/tests/integration/netconf_channel_watch_probe.py verify \
        "$keys/cmis-operator" "$keys/server.log" "$server"
    exit
elif [ "$adapter_module" = integration.yang_server.failure_harness ]; then
    python3 -m integration.yang_server.failure_client --admin-key "$keys/cmis-admin" \
        --operator-key "$keys/cmis-operator"
    test "$(grep -c 'policy event=abort ' "$keys/adapter.log")" -eq 2
    grep 'injected write failure for Ethernet0 bank=1' "$keys/adapter.log"
    grep 'CMIS denied request: IO_FAILURE' "$keys/adapter.log"
elif [ "${1:-}" = "--emulator" ]; then
    ssh-keygen -q -t ecdsa -N '' -f "$keys/untrusted-host"
    awk '{print "[127.0.0.1]:830", $1, $2}' "$keys/untrusted-host.pub" > "$keys/untrusted-known-hosts"
    if LC_ALL=C ssh -o BatchMode=yes -o StrictHostKeyChecking=yes \
        -o "UserKnownHostsFile=$keys/untrusted-known-hosts" \
        -o GlobalKnownHostsFile=/dev/null -p 830 -s cmis-admin@127.0.0.1 netconf \
        < /dev/null > "$keys/untrusted-ssh.log" 2>&1; then
        printf '%s\n' 'Accepted an unexpected SSH host key' >&2
        exit 1
    fi
    grep -q 'REMOTE HOST IDENTIFICATION HAS CHANGED' "$keys/untrusted-ssh.log"
    printf '%s\n' 'NETCONF SSH rejected a mismatching host key'
    if [ "${2:-}" = "--policy-parity" ]; then
        python3 /workspace/tests/integration/policy_parity.py check-netconf "$keys/policy-fault" \
            "$keys/adapter.log" "$keys/cmis-admin" "$keys/cmis-operator"
        test "$(grep -c 'policy event=abort ' "$keys/adapter.log")" -eq 2
        exit
    fi
    if [ "${2:-}" = "--multiport-policy" ]; then
        python3 /workspace/tests/integration/policy_parity.py multiport-netconf "$keys/policy-fault" \
            "$keys/adapter.log" "$keys/cmis-admin" "$keys/cmis-operator"
        test "$(grep -c 'rejected prepared edit' "$keys/adapter.log")" -eq 2
        exit
    fi
    if [ "${2:-}" = "--multiport-revoke-under-load" ]; then
        python3 /workspace/tests/integration/multiport_return_under_load.py netconf \
            "$keys/adapter.log" "$keys/cmis-admin" "$keys/cmis-operator"
        exit
    fi
    if [ "${2:-}" = "--guard-audit" ]; then
        python3 /workspace/tests/integration/policy_parity.py guard-netconf "$keys/adapter.log" \
            "$keys/cmis-admin" "$keys/cmis-operator"
        exit
    fi
    if [ "${2:-}" = "--register-data" ]; then
        python3 /workspace/tests/integration/policy_parity.py register-netconf "$keys/cmis-admin" "$keys/cmis-operator"
        exit
    fi
    case "${2:-}" in
        --grouped-prepare-failure)
            python3 /workspace/tests/integration/netconf_grouped_prepare.py verify "$keys/prepare-fault" \
                "$keys/adapter.log" "$keys/cmis-admin" "$keys/cmis-operator"
            exit
            ;;
        --restore-frontend-failure)
            python3 /workspace/tests/integration/restore_failure.py verify-frontend "$keys/restore-fault" \
                "$keys/adapter.log" "$CMIS_NETCONF_PIDFILE" "$keys/cmis-admin" "$keys/cmis-operator"
            exit
            ;;
        --restore-failure)
            python3 /workspace/tests/integration/restore_failure.py verify "$keys/restore-fault" netconf \
                "$keys/adapter.log" "$keys/cmis-admin" "$keys/cmis-operator"
            exit
            ;;
        --restore-restart|--multiport-restore-restart|--register-restart)
            python3 /workspace/tests/integration/controller_restart.py verify "$keys/restore-fault" "${2#--}" \
                "$keys/adapter.log" "$keys/cmis-admin" "$keys/cmis-operator"
            exit
            ;;
    esac
    set -- "${2:-}"
    if [ "$1" = "--restart" ]; then
        set -- --restart-pid "$adapter" --restart-log "$keys/adapter.log"
    elif [ "$1" = "--frontend-restart" ]; then
        set -- --frontend-pidfile "$CMIS_NETCONF_PIDFILE"
    elif [ "$1" = "--tcp-disconnect" ]; then
        set -- --disconnect-dir "$keys/disconnect"
    else
        set --
    fi
    python3 -m integration.sonic.netconf_client --emulator --admin-key "$keys/cmis-admin" \
        --operator-key "$keys/cmis-operator" "$@"
    exit
elif [ "${1:-}" = "--sonic" ]; then
    python3 -m integration.sonic.netconf_client --admin-key "$keys/cmis-admin" \
        --operator-key "$keys/cmis-operator"
    grep 'SONiC Platform API:' "$keys/adapter.log"
    grep -E 'EEPROM request=.*slot=1 .*linear=(22656|55424)' "$keys/adapter.log"
    exit 0
else
    python3 examples/netconf_demo.py 127.0.0.1 --admin-key "$keys/cmis-admin" \
        --operator-key "$keys/cmis-operator"
fi
grep 'host-probe .*delegated=True write=FORBIDDEN' "$keys/adapter.log"
grep 'host-probe .*delegated=False write=allowed' "$keys/adapter.log"
