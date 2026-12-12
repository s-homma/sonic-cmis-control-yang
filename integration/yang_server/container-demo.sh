#!/bin/sh
# Run inside a disposable container with no host ports or mounts for SSH state.
set -eu
cd /workspace
export PYTHONPATH=/workspace/src:/workspace
scripts/install_level2_models.sh

keys=$(mktemp -d)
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
CMIS_DEMO_HOST_PROBE=1 python3 -m "$adapter_module" > "$keys/adapter.log" 2>&1 &
adapter=$!
server=
cleanup() {
    result=$?
    if [ "$result" -ne 0 ]; then
        cat "$keys/adapter.log"
        if [ -f "$keys/server.log" ]; then cat "$keys/server.log"; fi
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
# The container runs with --network none. The loopback listener is this server.
for attempt in $(seq 1 20); do
    ssh-keyscan -t ecdsa -T 1 -p 830 127.0.0.1 > /root/.ssh/known_hosts 2>/dev/null && break
    kill -0 "$server"
    sleep 1
done
test -s /root/.ssh/known_hosts
if [ "$adapter_module" = integration.yang_server.failure_harness ]; then
    python3 -m integration.yang_server.failure_client --admin-key "$keys/cmis-admin" \
        --operator-key "$keys/cmis-operator"
    test "$(grep -c 'policy event=abort ' "$keys/adapter.log")" -eq 2
    grep 'injected write failure for Ethernet0 bank=1' "$keys/adapter.log"
    grep 'CMIS denied request: IO_FAILURE' "$keys/adapter.log"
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
