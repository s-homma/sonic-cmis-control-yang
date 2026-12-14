"""Verify isolated controller recovery after exit during an EEPROM edit."""

import logging
import os
import re
import signal
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from cmis_control.backends.sonic_emulator import HOST_DEFAULT
from examples.netconf_demo import check
from integration.sonic import emulator_server
from integration.sonic.emulator_fixture import EmulatorFixture, VENDOR_OFFSETS
from integration.sonic.fixture import PORTS
from integration.sonic.restconf.bridge import Bridge
from integration.sonic.restconf.config_db import ConfigPolicies
from integration.yang_server.register_data import register_address
from integration.yang_server.adapter import Adapter
from policy_parity import WRITE, netconf_client, restconf_client

LOG = logging.getLogger(__name__)
COMMITTED = "removal-committed"
REGISTER_RESTART = "register-restart"
RESTCONF_REGISTER_RESTART = "restconf-register-restart"
REGISTER_COMMITTED = "register-committed"
REGISTER_UPDATED = b"\x01\x0b"
REGISTER_UPDATED_WIRE = "AQs="
CASES = {
    "restore-restart": (("Ethernet0",), (1, 2)),
    "multiport-restore-restart": (("Ethernet0", "Ethernet4"), (2, 3)),
}
MUTATED_VALUES = {"Ethernet0": ("AQM=", "AQc="), "Ethernet4": ("AgM=", "Agc=")}
DEFAULT_VALUE = "AAE="
NETCONF_READY = "CMIS subscriptions ready"
RESTCONF_READY = "RESTCONF test bridge ready"
RESTART = "Reopening controller with retained fixture after exit -9"
API_WRITE = re.compile(r"Platform API write request=\S+ slot=(\d+) generation=\d+ linear=(\d+) size=(\d+)")


def bank_checkpoint(slot, offset):
    return f"slot-{slot}-bank-{VENDOR_OFFSETS.index(offset)}-verified"


def serve(marker, slots, *, register_edit=False, restconf=False):
    emulator_server.require_container_isolation()
    record = EmulatorFixture.record_mutation
    change = Adapter.change
    reconcile = ConfigPolicies.reconcile
    management_queue = Bridge.management_queue

    def armed(checkpoint):
        try:
            return marker.read_text(encoding="ascii") == checkpoint
        except FileNotFoundError:
            return False

    def stop(checkpoint):
        marker.unlink()
        LOG.warning("Stopping test controller at %s", checkpoint)
        # This hook runs only in the disposable controller process.
        os.kill(os.getpid(), signal.SIGKILL)

    def record_and_stop(fixture, index, insertion, offset, data, state):
        record(fixture, index, insertion, offset, data, state)
        if index not in slots or offset not in VENDOR_OFFSETS:
            return
        if register_edit:
            if offset != VENDOR_OFFSETS[0] or data != REGISTER_UPDATED:
                return
            checkpoint = f"register-{state}"
        elif state == "verified" and data == HOST_DEFAULT:
            checkpoint = bank_checkpoint(index, offset)
        else:
            return
        if armed(checkpoint):
            fixture.require_gate(index, insertion, "blocked")
            stop(checkpoint)

    def change_and_stop(adapter, session, event, request_id, private_data):
        checkpoint = REGISTER_COMMITTED if register_edit else COMMITTED
        if event == "done" and armed(checkpoint):
            key = (session.get_netconf_id(), request_id, session.get_user())
            entries = adapter.pending.get(key, ())
            if register_edit:
                edited = {entry.slot.number for entry in entries if entry.register_values
                          and entry.register_values[0] == REGISTER_UPDATED}
                if key in adapter.pending_registers and edited == slots:
                    stop(checkpoint)
            else:
                removed = {entry.slot.number for entry in entries if entry.restored and entry.new_owner is None}
                if removed == slots:
                    stop(checkpoint)
        return change(adapter, session, event, request_id, private_data)

    def reconcile_and_stop(config):
        if armed(REGISTER_COMMITTED):
            pending = config.pending_edits.get("Ethernet0")
            key = config.key("Ethernet0")
            address = register_address(176, 0, 128, 2)
            if pending is not None and config.parse_registers(pending.expected[key]).get(address) == REGISTER_UPDATED:
                # _edit_emulator calls reconcile after a successful EXEC.
                check(config.db.hgetall(key), pending.expected[key])
                stop(REGISTER_COMMITTED)
        return reconcile(config)

    @contextmanager
    def report_bridge_ready(bridge, path, group=None):
        with management_queue(bridge, path, group) as handle_ready:
            LOG.info(RESTCONF_READY)
            yield handle_ready

    with ExitStack() as stack:
        stack.enter_context(patch.object(EmulatorFixture, "record_mutation", record_and_stop))
        if restconf:
            stack.enter_context(patch.object(ConfigPolicies, "reconcile", reconcile_and_stop))
            stack.enter_context(patch.object(Bridge, "management_queue", report_bridge_ready))
        else:
            stack.enter_context(patch.object(Adapter, "change", change_and_stop))
        emulator_server.main()


def writes(log):
    return [tuple(map(int, fields)) for fields in API_WRITE.findall(log.read_text())]


def wait_for_restart(marker, log, checkpoint, prior, ready=NETCONF_READY):
    deadline = monotonic() + 20
    while monotonic() < deadline:
        lines = log.read_text()
        if lines.count(ready) == prior + 1 and lines.count(RESTART) == prior:
            check(lines.count(f"Stopping test controller at {checkpoint}"), 1)
            check(marker.exists(), False)
            return
        sleep(0.05)
    raise AssertionError(f"Controller did not recover from {checkpoint}")


def verify_return(marker, log, administrator, operator, ports, stops):
    from ncclient.operations import RPCError

    first, *others = ports
    ranges = [(PORTS[port], offset, 2) for port in ports for offset in VENDOR_OFFSETS]
    checkpoints = [(bank_checkpoint(*ranges[count - 1][:2]), count) for count in stops]
    checkpoints.append((COMMITTED, len(ranges)))

    with ExitStack() as stack:
        edit, policy, rpc, *_ = netconf_client(stack, administrator, operator)
        for attempt, (checkpoint, restored_count) in enumerate(checkpoints, start=1):
            edit(WRITE, 176, port=first, also=others)
            for port in ports:
                check(policy(port), ("read-only", (), (176,)))
                for bank, data in enumerate(MUTATED_VALUES[port]):
                    check(rpc(bank, data, port=port), {"status": "success", "post-write-value": data})
            committed = checkpoint == COMMITTED
            before = len(writes(log))
            marker.write_text(checkpoint, encoding="ascii")
            try:
                edit(WRITE, None, port=first, also=others, abort=not committed)
            except RPCError:
                if not committed:
                    raise
            wait_for_restart(marker, log, checkpoint, attempt)

            restored = set(ranges[:restored_count])
            for port in ports:
                check(policy(port), ("read-only", (), () if committed else (176,)))
                for bank, offset in enumerate(VENDOR_OFFSETS):
                    data = DEFAULT_VALUE if (PORTS[port], offset, 2) in restored else MUTATED_VALUES[port][bank]
                    check(rpc(bank, port=port), {"data": data})
                    check(rpc(bank, "/w==", port=port), {"status": "not-permitted"})
            calls = writes(log)
            check(calls[before:], ranges[:restored_count])

            if not committed:
                edit(WRITE, None, port=first, also=others)
            for port in ports:
                check(policy(port), ("read-only", (), ()))
                for bank in range(len(VENDOR_OFFSETS)):
                    check(rpc(bank, port=port), {"data": DEFAULT_VALUE})
                    check(rpc(bank, "/w==", port=port), {"status": "not-permitted"})
            retry = writes(log)[len(calls):]
            check(retry, ranges[restored_count:])
            print(f"{checkpoint}: retained grants={not committed}, verified defaults, retry ranges={retry}")


def verify_register_edit(marker, log, client, interrupt, ready):
    ranges = [(PORTS["Ethernet0"], offset, 2) for offset in VENDOR_OFFSETS]
    checkpoints = ("register-applying", "register-verified", REGISTER_COMMITTED)
    original = MUTATED_VALUES["Ethernet0"]
    updated = (REGISTER_UPDATED_WIRE, original[1])
    edit, policy, rpc, register, register_data = client

    for attempt, checkpoint in enumerate(checkpoints, start=1):
        edit(WRITE, 176)
        for bank, value in enumerate(original):
            register(bank, value, create=True)
            check(register_data(bank), value)
            check(rpc(bank), {"data": value})

        committed = checkpoint == REGISTER_COMMITTED
        before = len(writes(log))
        marker.write_text(checkpoint, encoding="ascii")
        interrupt(register, committed)
        wait_for_restart(marker, log, checkpoint, attempt, ready)

        check(policy(), ("read-only", (), (176,)))
        configured = updated if committed else original
        applied = checkpoint != "register-applying"
        eeprom = updated if applied else original
        for bank, value in enumerate(eeprom):
            check(register_data(bank), configured[bank])
            check(rpc(bank), {"data": value})
            register(bank, "AgM=", denied=True)
            check(rpc(bank, "AgM="), {"status": "not-permitted"})
        calls = writes(log)
        check(calls[before:], ranges[:1] if applied else [])

        edit(WRITE, None)
        check(policy(), ("read-only", (), ()))
        for bank, value in enumerate(configured):
            check(register_data(bank), value)
            check(rpc(bank), {"data": DEFAULT_VALUE})
            register(bank, None)
            check(register_data(bank, missing=True), None)
        check(writes(log)[len(calls):], ranges)
        print(f"{checkpoint}: config committed={committed}, edit applied={applied}, "
              f"startup writes=0, denied edits and RPC writes, return ranges={ranges}")


def verify_netconf_register_edit(marker, log, administrator, operator):
    from ncclient.operations import RPCError

    def interrupt(register, committed):
        try:
            register(0, REGISTER_UPDATED_WIRE, denied=not committed)
        except RPCError:
            if not committed:
                raise

    with ExitStack() as stack:
        client = netconf_client(stack, administrator, operator)
        verify_register_edit(marker, log, client, interrupt, NETCONF_READY)


def verify_restconf_register_edit(marker, log, cert):
    def interrupt(register, _committed):
        register(0, REGISTER_UPDATED_WIRE, status=502)

    with ExitStack() as stack:
        client = restconf_client(stack, cert)
        verify_register_edit(marker, log, client, interrupt, RESTCONF_READY)


if __name__ == "__main__":
    action, path, scenario, *arguments = sys.argv[1:]
    restconf = scenario == RESTCONF_REGISTER_RESTART
    register_edit = restconf or scenario == REGISTER_RESTART
    ports, stops = (("Ethernet0",), ()) if register_edit else CASES[scenario]
    if action == "serve":
        del sys.argv[1:4]
        serve(Path(path), {PORTS[port] for port in ports}, register_edit=register_edit, restconf=restconf)
    elif action == "verify":
        emulator_server.require_container_isolation()
        log, *connection = arguments
        if restconf:
            verify_restconf_register_edit(Path(path), Path(log), *connection)
        elif register_edit:
            verify_netconf_register_edit(Path(path), Path(log), *connection)
        else:
            verify_return(Path(path), Path(log), *connection, ports, stops)
    else:
        raise SystemExit("Expected serve or verify")
