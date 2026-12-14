"""Verify rollback when the second slot of a live NETCONF grant fails to prepare."""

import logging
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from cmis_control import CmisError
from cmis_control.backends.sonic_emulator import HOST_DEFAULT, SonicEmulatorBackend
from cmis_control.emulator_service import EmulatorPolicyTransactions
from examples.netconf_demo import check
from integration.sonic import emulator_server
from integration.sonic.emulator_fixture import EmulatorFixture, VENDOR_OFFSETS
from integration.sonic.emulator_host_link import HostLink
from integration.sonic.emulator_platform import EmulatorPlatform
from integration.sonic.fixture import PORTS
from controller_restart import writes
from policy_parity import WRITE, netconf_client

LOG = logging.getLogger(__name__)
FIRST = "Ethernet0"
SECOND = "Ethernet4"
BANKS = (0, 1)
VALUES = {FIRST: ("AQM=", "AQc="), SECOND: ("AgM=", "Agc=")}
FIRST_PREPARED = "First slot's delegation prepared with its host gate blocked"
SECOND_FAILED = "Injected failure recording the second slot's delegation with its host gate blocked"
ELIGIBILITY = "second-slot eligibility"
READINESS = "second-slot host readiness"
MIXED = "mixed B0h and CDB pages"
RECORD = "second-slot delegation record"


def serve(marker):
    original_record = EmulatorFixture.record_delegation
    original_prepare = EmulatorPolicyTransactions.prepare
    original_regions = SonicEmulatorBackend.writable_regions
    original_check_host = HostLink.check
    original_set_gate = EmulatorFixture.set_gate
    phase = None
    prepared = []
    gates = []
    eligibility = []
    readiness = []
    first_slot, second_slot = PORTS[FIRST], PORTS[SECOND]

    def record(fixture, index, insertion, interface):
        if phase == RECORD and interface == SECOND and index == second_slot:
            check(prepared, [first_slot])
            fixture.require_gate(index, insertion, "blocked")
            check(fixture.recorded_delegation(index, insertion), None)
            LOG.info(SECOND_FAILED)
            raise CmisError("IO_FAILURE")
        original_record(fixture, index, insertion, interface)
        if phase == RECORD and interface == FIRST and index == first_slot:
            fixture.require_gate(index, insertion, "blocked")
            check(fixture.recorded_delegation(index, insertion), FIRST)
            prepared.append(index)
            LOG.info(FIRST_PREPARED)

    def writable_regions(backend, slot, generation, page):
        regions = original_regions(backend, slot, generation, page)
        if phase in (ELIGIBILITY, MIXED) and page == 176:
            check(bool(regions), True)
            eligibility.append(slot.number)
            if phase == ELIGIBILITY and slot.number == second_slot:
                return ()
        return regions

    def check_host(link, index, deadline):
        if phase == READINESS and index == second_slot:
            readiness.append(index)
            raise CmisError("IO_FAILURE")
        answer = original_check_host(link, index, deadline)
        if phase == READINESS:
            readiness.append(index)
        return answer

    def set_gate(fixture, index, insertion, owner, *, decision=None):
        original_set_gate(fixture, index, insertion, owner, decision=decision)
        if phase is not None:
            gates.append((index, owner))

    def prepare(transactions, actor, changes):
        nonlocal phase
        if not marker.is_file() or set(changes) != {FIRST, SECOND}:
            return original_prepare(transactions, actor, changes)
        phase = marker.read_text(encoding="ascii")
        marker.unlink()
        for events in (prepared, gates, eligibility, readiness):
            events.clear()
        try:
            return original_prepare(transactions, actor, changes)
        except CmisError as error:
            check(error.reason, "FORBIDDEN" if phase in (ELIGIBILITY, MIXED) else "IO_FAILURE")
            if phase == ELIGIBILITY:
                check(eligibility, [first_slot, second_slot])
            elif phase == MIXED:
                check(changes[FIRST].write_pages, {176})
                check(changes[SECOND].write_pages, {159})
                check(eligibility, [first_slot])
            if phase == READINESS:
                check(readiness, [first_slot, second_slot])
            expected_gates = {
                ELIGIBILITY: [], MIXED: [], READINESS: [(first_slot, "blocked"), (first_slot, "host")],
                RECORD: [(first_slot, "blocked"), (second_slot, "blocked"),
                         (second_slot, "host"), (first_slot, "host")],
            }
            check(gates, expected_gates[phase])
            LOG.info("Verified grouped rejection at %s, gate transitions=%s", phase, gates)
            fixture = transactions.service.backend.platform.fixture
            host = EmulatorPlatform(fixture, host=True)
            for port in (FIRST, SECOND):
                index = PORTS[port]
                with fixture.lock(index):
                    insertion = fixture.identity(index)
                    fixture.require_gate(index, insertion, "host")
                    check(fixture.recorded_delegation(index, insertion), None)
                    sfp = host.get_sfp(index)
                    for bank, offset in enumerate(VENDOR_OFFSETS):
                        check(sfp.read_eeprom(offset, len(HOST_DEFAULT)), HOST_DEFAULT)
                        check(host.test_host_probe(index, bank), HOST_DEFAULT)
                        LOG.info("Host probe allowed after rejected grant port=%s bank=%d", port, bank)
            raise
        finally:
            phase = None

    with (patch.object(EmulatorFixture, "record_delegation", record),
          patch.object(EmulatorPolicyTransactions, "prepare", prepare),
          patch.object(SonicEmulatorBackend, "writable_regions", writable_regions),
          patch.object(HostLink, "check", check_host),
          patch.object(EmulatorFixture, "set_gate", set_gate)):
        emulator_server.main()


def verify(marker, log, administrator, operator):
    with ExitStack() as stack:
        edit, policy, rpc, *_ = netconf_client(stack, administrator, operator)
        before = len(writes(log))
        for phase in (ELIGIBILITY, READINESS, MIXED, RECORD):
            prior_lines = len(log.read_text().splitlines())
            marker.write_text(phase, encoding="ascii")
            edit(WRITE, 176, also=(SECOND,), abort=True, page_overrides={SECOND: 159} if phase == MIXED else None)
            check(marker.exists(), False)
            for port in (FIRST, SECOND):
                check(policy(port), ("read-only", (), ()))
                for bank in BANKS:
                    check(rpc(bank, port=port), {"data": "AAE="})
                    check(rpc(bank, "AgM=", port=port), {"status": "not-permitted"})
            check(writes(log)[before:], [])
            events = "\n".join(log.read_text().splitlines()[prior_lines:])
            check(events.count(f"Verified grouped rejection at {phase}, gate transitions="), 1)
            if phase == RECORD:
                check(events.count(FIRST_PREPARED), 1)
                check(events.count(SECOND_FAILED), 1)
                check(events.index(FIRST_PREPARED) < events.index(SECOND_FAILED), True)
            for port in (FIRST, SECOND):
                for bank in BANKS:
                    check(events.count(f"Host probe allowed after rejected grant port={port} bank={bank}"), 1)
            print(f"Rejected {phase}; no grants persisted, all four host probes allowed, controller EEPROM writes=0")

        edit(WRITE, 176, also=(SECOND,))
        for port in (FIRST, SECOND):
            check(policy(port), ("read-only", (), (176,)))
            for bank, value in enumerate(VALUES[port]):
                check(rpc(bank, value, port=port), {"status": "success", "post-write-value": value})
        edit(WRITE, None, also=(SECOND,))
        for port in (FIRST, SECOND):
            check(policy(port), ("read-only", (), ()))
            for bank in BANKS:
                check(rpc(bank, port=port), {"data": "AAE="})
        ranges = [(PORTS[port], offset, 2) for port in (FIRST, SECOND) for offset in VENDOR_OFFSETS]
        check(writes(log)[before:], ranges * 2)
        print("Grouped retry delegated both slots and the subsequent return restored all four banks")


if __name__ == "__main__":
    emulator_server.require_container_isolation()
    action, path, *arguments = sys.argv[1:]
    if action == "serve":
        del sys.argv[1:3]
        serve(Path(path))
    elif action == "verify":
        log, administrator, operator = arguments
        verify(Path(path), Path(log), administrator, operator)
    else:
        raise SystemExit("Expected serve or verify")
