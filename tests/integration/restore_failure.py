"""Verify return after a pinned virtual Platform API writer reports failure."""

import base64
import logging
import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from cmis_control import CmisError
from cmis_control.backends.sonic_emulator import HOST_DEFAULT
from cmis_control.emulator_service import EmulatorPolicyTransactions
from examples.netconf_demo import check
from integration.sonic import emulator_server
from integration.sonic.emulator_fixture import VENDOR_OFFSETS
from integration.sonic.emulator_platform import EmulatorPlatform
from integration.sonic.fixture import PORTS
from integration.sonic.netconf_client import start_frontend, stop_frontend
from controller_restart import writes
from policy_parity import WRITE, netconf_client, restconf_client

LOG = logging.getLogger(__name__)
PORT = "Ethernet0"
SLOT = PORTS[PORT]
NO_EFFECT = "no-effect"
PARTIAL = "partial"
FAILURE_SEQUENCES = ((NO_EFFECT,), (NO_EFFECT, NO_EFFECT), (PARTIAL,))


def wait_for(predicate, description, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.02)
    raise AssertionError(description)


def serve(marker):
    run_controller = emulator_server.serve
    prepare = EmulatorPolicyTransactions.prepare
    finish = EmulatorPolicyTransactions.finish

    def probe_host(transactions, expected):
        host = EmulatorPlatform(transactions.service.backend.platform.fixture, host=True)
        for bank, offset in enumerate(VENDOR_OFFSETS):
            if expected == "allowed":
                sfp = host.get_sfp(SLOT)
                check(sfp.read_eeprom(offset, len(HOST_DEFAULT)), HOST_DEFAULT)
            try:
                check(host.test_host_probe(SLOT, bank), HOST_DEFAULT)
                result = "allowed"
            except CmisError as error:
                result = error.reason
            check(result, expected)
            LOG.info("Restoration host probe bank=%d result=%s", bank, result)

    def prepare_and_probe(transactions, actor, changes):
        try:
            return prepare(transactions, actor, changes)
        except CmisError as error:
            if PORT in changes and error.reason == "WRITE_UNCERTAIN":
                probe_host(transactions, "FORBIDDEN")
                if marker.with_suffix(".frontend-loss").is_file():
                    marker.with_suffix(".paused").touch()
                    wait_for(marker.with_suffix(".resume").is_file, "Test did not release the failed return")
            raise

    def finish_and_probe(transactions, reservations, *, commit, suspended=False):
        finish(transactions, reservations, commit=commit, suspended=suspended)
        if commit and any(entry.slot.number == SLOT and entry.restored for entry in reservations):
            probe_host(transactions, "allowed")

    def controller(fixture, *args):
        original = fixture.sfp_base.write_eeprom

        def fail_once(sfp, offset, size, data):
            if (sfp.index != SLOT or offset not in VENDOR_OFFSETS or size != 2
                    or data != HOST_DEFAULT or not marker.is_file()):
                return original(sfp, offset, size, data)
            bank = VENDOR_OFFSETS.index(offset)
            target, _, effect = marker.read_text(encoding="ascii").partition(":")
            if target != str(bank) or effect not in (NO_EFFECT, PARTIAL):
                return original(sfp, offset, size, data)
            marker.unlink()
            if effect == PARTIAL:
                check(original(sfp, offset, 1, data[:1]), True)
            LOG.info("Injected Platform API failure bank=%d effect=%s", bank, effect)
            return False

        # The fixture has already fingerprinted the pinned writer in the supervisor.
        with (patch.object(fixture.sfp_base, "write_eeprom", fail_once),
              patch.object(EmulatorPolicyTransactions, "prepare", prepare_and_probe),
              patch.object(EmulatorPolicyTransactions, "finish", finish_and_probe)):
            run_controller(fixture, *args)

    with patch.object(emulator_server, "serve", controller):
        emulator_server.main()


def verify_case(marker, log, mode, client, failing_bank, failures):
    edit, policy, rpc, *_ = client
    ranges = [(SLOT, offset, 2) for offset in VENDOR_OFFSETS]
    values = [b"\x01\x03", b"\x01\x07"]

    def wire(data):
        return base64.b64encode(data).decode("ascii")

    edit(WRITE, 176)
    check(policy(), ("read-only", (), (176,)))
    for bank, value in enumerate(values):
        check(rpc(bank, wire(value)), {"status": "success", "post-write-value": wire(value)})
    prior_lines = len(log.read_text().splitlines())

    for attempt, effect in enumerate(failures):
        before = len(writes(log))
        marker.write_text(f"{failing_bank}:{effect}", encoding="ascii")
        if mode == "netconf":
            edit(WRITE, None, abort=True)
        else:
            edit(WRITE, None, status=502)
        check(marker.exists(), False)
        check(policy(), ("read-only", (), (176,)))
        values[:failing_bank] = [HOST_DEFAULT] * failing_bank
        if effect == PARTIAL:
            values[failing_bank] = HOST_DEFAULT[:1] + values[failing_bank][1:]
        for bank, value in enumerate(values):
            check(rpc(bank), {"data": wire(value)})
            check(rpc(bank, "AgM="), {"status": "not-permitted"})
        first_bank = failing_bank if attempt else 0
        check(writes(log)[before:], ranges[first_bank:failing_bank + 1])
        print(f"{mode} bank {failing_bank}, attempt {attempt + 1}, {effect}: return rejected; "
              f"observed bank bytes={[value.hex() for value in values]}", flush=True)

    before_retry = len(writes(log))
    edit(WRITE, None)
    check(policy(), ("read-only", (), ()))
    for bank in range(len(VENDOR_OFFSETS)):
        check(rpc(bank), {"data": wire(HOST_DEFAULT)})
        check(rpc(bank, "AgM="), {"status": "not-permitted"})
    retry = writes(log)[before_retry:]
    check(retry, ranges[failing_bank:])
    events = "\n".join(log.read_text().splitlines()[prior_lines:])
    for effect in (NO_EFFECT, PARTIAL):
        check(events.count(f"Injected Platform API failure bank={failing_bank} effect={effect}"),
              failures.count(effect))
    for bank in range(len(VENDOR_OFFSETS)):
        check(events.count(f"Restoration host probe bank={bank} result=FORBIDDEN"), len(failures))
        check(events.count(f"Restoration host probe bank={bank} result=allowed"), 1)
    print(f"{mode} bank {failing_bank}: both host and operator banks blocked on each failure; "
          f"retry writes={retry}, both defaults and host writes verified")


def verify(marker, log, mode, client):
    for failures in FAILURE_SEQUENCES:
        for bank in range(len(VENDOR_OFFSETS)):
            verify_case(marker, log, mode, client, bank, failures)
            # Keep the cases independent of the default 10 requests/s slot limit.
            sleep(1.5)


def process_lines(log):
    return [line for line in log.read_text().splitlines()
            if "CMIS controller pid=" in line or "CMIS xcvrd pid=" in line]


def prepare_frontend_failure(marker, log, client):
    edit, _, rpc, *_ = client
    edit(WRITE, 176)
    for bank, data in enumerate(("AQM=", "AQc=")):
        check(rpc(bank, data), {"status": "success", "post-write-value": data})
    processes = process_lines(log)
    check(len(processes), 2)
    before = len(writes(log))
    marker.write_text(f"1:{PARTIAL}", encoding="ascii")
    marker.with_suffix(".frontend-loss").touch()
    return processes, before


def verify_frontend_recovery(log, client, processes, before, replacement_message):
    edit, policy, rpc, *_ = client
    check(policy(), ("read-only", (), (176,)))
    for bank, data in enumerate(("AAE=", "AAc=")):
        check(rpc(bank), {"data": data})
        check(rpc(bank, "AgM="), {"status": "not-permitted"})
    ranges = [(SLOT, offset, 2) for offset in VENDOR_OFFSETS]
    calls = writes(log)
    check(calls[before:], ranges)

    edit(WRITE, None)
    check(policy(), ("read-only", (), ()))
    for bank in range(len(VENDOR_OFFSETS)):
        check(rpc(bank), {"data": "AAE="})
        check(rpc(bank, "AgM="), {"status": "not-permitted"})
    check(writes(log)[len(calls):], ranges[1:])
    check(process_lines(log), processes)
    observed = log.read_text()
    check(observed.count(replacement_message), 1)
    check(observed.count("Injected Platform API failure bank=1 effect=partial"), 1)
    for bank in range(len(VENDOR_OFFSETS)):
        check(observed.count(f"Restoration host probe bank={bank} result=FORBIDDEN"), 1)
        check(observed.count(f"Restoration host probe bank={bank} result=allowed"), 1)


def verify_frontend_failure(marker, log, pidfile, administrator, operator):
    from ncclient.transport.errors import SSHError, TransportError

    with ExitStack() as stack, ExitStack() as original_sessions:
        client = netconf_client(original_sessions, administrator, operator)
        processes, before = prepare_frontend_failure(marker, log, client)
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(client[0], WRITE, None)
            try:
                wait_for(marker.with_suffix(".paused").is_file, "The failed return did not reach the barrier")
                check(result.done(), False)
                old_pid = stop_frontend(pidfile, signal.SIGKILL)
            finally:
                marker.with_suffix(".resume").touch()
            try:
                result.result(timeout=12)
            except TransportError:
                pass
            else:
                raise AssertionError("The interrupted return received a reply")

        # These sessions belonged to the frontend that has already stopped.
        with suppress(TransportError):
            original_sessions.close()

        wait_for(lambda: "CMIS denied request: WRITE_UNCERTAIN" in log.read_text(),
                 "The controller did not report the failed return")
        server = start_frontend(stack, pidfile)
        check(server.pid != old_pid, True)
        deadline = monotonic() + 15
        while monotonic() < deadline and server.poll() is None:
            with ExitStack() as candidate:
                try:
                    client = netconf_client(candidate, administrator, operator)
                except (OSError, SSHError):
                    sleep(0.2)
                    continue
                stack.enter_context(candidate.pop_all())
                break
        else:
            raise AssertionError("The replacement frontend did not accept NETCONF over SSH")
        verify_frontend_recovery(log, client, processes, before,
                                 "NETCONF frontend replaced, active controller grants suspended")
        print("Failed bank-1 return lost its NETCONF frontend before reply; original controller and xcvrd survived")
        print("Replacement retained the suspended grant and partial bank-1 value without replay; retry wrote bank 1 only")


def verify_restconf_frontend_failure(marker, log, cert):
    from redis import Redis

    from integration.sonic.restconf.config_db import REVISION, TRANSACTION, ConfigPolicies

    with ExitStack() as stack, Redis(unix_socket_path="/run/redis/redis.sock", db=4,
                                    decode_responses=True, socket_timeout=1) as db:
        client = restconf_client(stack, cert)
        processes, before = prepare_frontend_failure(marker, log, client)
        key = ConfigPolicies.key(PORT)
        stored = db.hgetall(key)
        run_id = db.info("server")["run_id"]
        check(ConfigPolicies.parse(stored).write_pages, {176})
        try:
            client[0](WRITE, None)
        except ConnectionError:
            check(marker.with_suffix(".paused").is_file(), True)
        else:
            raise AssertionError("The interrupted return received a reply")

        wait_for(marker.with_suffix(".restarted").is_file, "The replacement RESTCONF frontend did not start", 25)
        check(db.info("server")["run_id"], run_id)
        check(db.hgetall(key), stored)
        client = restconf_client(stack, cert)
        verify_frontend_recovery(log, client, processes, before,
                                 "RESTCONF peer replaced, active controller grants suspended")
        returned = db.hgetall(key)
        check(ConfigPolicies.parse(returned).write_pages, set())
        check(int(returned[REVISION]), int(stored[REVISION]) + 1)
        check(returned[TRANSACTION] != stored[TRANSACTION], True)
        print("Failed bank-1 return lost its HTTPS frontend before reply; original controller, xcvrd and Redis survived")
        print("Replacement retained the Redis grant and partial bank-1 value without replay; retry wrote bank 1 only")


if __name__ == "__main__":
    emulator_server.require_container_isolation()
    action, path, *arguments = sys.argv[1:]
    marker = Path(path)
    if action == "serve":
        del sys.argv[1:3]
        serve(marker)
    elif action == "verify":
        mode, log, *connection = arguments
        with ExitStack() as stack:
            connect = {"netconf": netconf_client, "restconf": restconf_client}[mode]
            verify(marker, Path(log), mode, connect(stack, *connection))
    elif action == "verify-frontend":
        log, pidfile, administrator, operator = arguments
        verify_frontend_failure(marker, Path(log), Path(pidfile), administrator, operator)
    elif action == "verify-restconf-frontend":
        log, cert = arguments
        verify_restconf_frontend_failure(marker, Path(log), cert)
    else:
        raise SystemExit("Expected serve or a verification action")
