"""Run the isolated SONiC write, handover and recovery demo."""

import argparse
import logging
import multiprocessing
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from multiprocessing.connection import wait
from threading import Event, Lock, Thread
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from cmis_control import Actor, CmisError, Policy, WriteStatus
from cmis_control.locking import locked

from .emulator_fixture import EmulatorFixture, VENDOR_OFFSETS
from .emulator_platform import EmulatorPlatform, create_emulator_service

PORT = "Ethernet0"
PAGE = 0xB0
DEFAULT = b"\x00\x01"


def run_xcvrd(fixture, parent, pipe, host_link=None):
    """Run the pinned daemon with the fixture's actual chassis object."""
    parent.close()
    fixture._host_view = True
    chassis = EmulatorPlatform(fixture, host=True)
    import sonic_platform.platform

    from .coexistence.port_schema import configure_port_schema

    configure_port_schema()
    from xcvrd import xcvrd
    from xcvrd.xcvrd_utilities.port_event_helper import get_port_mapping

    class Platform:
        def get_chassis(self):
            return chassis

    sonic_platform.platform.Platform = Platform

    def reply(operation, index, bank=0):
        if xcvrd.platform_chassis is not chassis:
            return "not-ready", None
        try:
            if operation == "check":
                mapping = get_port_mapping([""])
                if any(not mapping.is_logical_port(name)
                       or mapping.logical_port_name_to_physical_port_list(name) != [number]
                       for name, number in fixture.ports.items()):
                    raise CmisError("STALE_MODULE")
                with chassis.lock(index):
                    sfp = chassis.get_sfp(index)
                    if not sfp.get_presence():
                        raise CmisError("ABSENT")
                    return "ready", (sfp.insertion, fixture._locks[index])
            chassis.test_host_probe(index, bank)
            return "allowed", os.getpid()
        except CmisError as error:
            return error.reason, os.getpid()
        except Exception:
            logging.exception("Host readiness check failed")
            return "IO_FAILURE", os.getpid()

    def answer():
        while True:
            try:
                request, operation, index, bank = pipe.recv()
            except EOFError:
                return
            pipe.send((request, reply(operation, index, bank)))

    Thread(target=answer, name="cmis-test-host-probe", daemon=True).start()
    if host_link is not None:
        Thread(target=host_link.serve, args=(lambda index: reply("check", index),),
               name="cmis-test-host-health", daemon=True).start()
    sys.argv = [sys.argv[0], "--dom_update_interval", "1"]
    xcvrd.main()


@contextmanager
def host_session(fixture, host_link=None):
    """Fork the host before constructing the service or starting its workers."""
    context = multiprocessing.get_context("fork")
    parent, pipe = context.Pipe()
    process = context.Process(target=run_xcvrd, args=(fixture, parent, pipe, host_link))
    process.start()
    pipe.close()
    session_lock = Lock()
    connection_usable = True

    def exchange(operation, index, deadline, bank=0):
        nonlocal connection_usable
        with locked(session_lock, deadline, monotonic):
            if wait([process.sentinel], timeout=0) or not connection_usable:
                raise CmisError("IO_FAILURE")
            try:
                request = uuid4().hex
                parent.send((request, operation, index, bank))
                while True:
                    ready = wait([parent, process.sentinel], timeout=max(0, deadline - monotonic()))
                    if process.sentinel in ready or parent not in ready or monotonic() >= deadline:
                        raise CmisError("TIMEOUT")
                    reply_id, reply = parent.recv()
                    if reply_id == request:
                        return reply
            except (EOFError, OSError, CmisError):
                connection_usable = False
                raise CmisError("IO_FAILURE") from None

    def check(index, deadline):
        result, identity = exchange("check", index, deadline)
        if (result != "ready" or identity != (fixture.identity(index), fixture._locks[index])):
            raise CmisError("REVOKED")

    check.is_alive = lambda: not wait([process.sentinel], timeout=0)

    def probe(index, bank):
        result, pid = exchange("probe", index, monotonic() + 2, bank)
        if pid != process.pid:
            raise CmisError("IO_FAILURE")
        return result

    try:
        yield process, check, probe
    finally:
        parent.close()
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        if process.is_alive():
            process.kill()
        process.join()


def wait_xcvrd(process, check, fixture):
    from redis import Redis

    appl = Redis(unix_socket_path="/run/redis/redis.sock", db=0, socket_timeout=1)
    state = Redis(unix_socket_path="/run/redis/redis.sock", db=6,
                  decode_responses=True, socket_timeout=1)
    index = fixture.ports[PORT]
    deadline = monotonic() + 20
    while monotonic() < deadline and process.is_alive():
        appl.hset("PORT_TABLE:PortInitDone", "lanes", str(int(monotonic() * 1000)))
        info = state.hgetall(f"TRANSCEIVER_INFO|{PORT}")
        if info.get("cmis_rev"):
            try:
                check(index, deadline)
            except CmisError as error:
                if error.reason != "REVOKED":
                    raise
            else:
                return state
        sleep(0.1)
    raise RuntimeError("xcvrd did not publish CMIS information")


def check_monitoring(fixture, state, timeout=8):
    index = fixture.ports[PORT]
    host = EmulatorPlatform(fixture, host=True).get_sfp(index)
    for temperature in (31, 32, 33):
        started = monotonic()
        if host.write_eeprom(14, 2, (temperature * 256).to_bytes(2, "big")) is not True:
            raise RuntimeError("Test temperature injection failed")
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            value = state.hget(f"TRANSCEIVER_DOM_SENSOR|{PORT}", "temperature")
            if value is not None and float(value) == temperature:
                print(f"xcvrd STATE_DB temperature={value} delay_s={monotonic() - started:.3f}", flush=True)
                break
            sleep(0.1)
        else:
            raise RuntimeError("xcvrd did not report the virtual temperature")


def observe_with_traffic(fixture, service, state):
    """Exercise both banks throughout the three live DOM observations."""
    stop = Event()
    operator = Actor("demo-controller", "operator")

    def exercise():
        operations = 0
        while not stop.is_set():
            bank = operations % 2
            expected = (b"\x01\x03", b"\x01\x07")[bank]
            if operations % 4 < 2:
                result = service.write_result(operator, PORT, PAGE, bank, 128, expected)
                if result.status != WriteStatus.SUCCESS or result.post_write_value != expected:
                    raise RuntimeError("Concurrent verified write failed")
            elif service.read(operator, PORT, PAGE, bank, 128, 2) != expected:
                raise RuntimeError("Concurrent read did not match the delegated bank")
            operations += 1
            stop.wait(.17)
        return operations

    with ThreadPoolExecutor(max_workers=1) as executor:
        traffic = executor.submit(exercise)
        try:
            check_monitoring(fixture, state)
        finally:
            stop.set()
        operations = traffic.result()
    if operations < 4:
        raise RuntimeError("Insufficient simultaneous register traffic")
    print(f"xcvrd reported three temperatures during {operations} virtual reads and writes", flush=True)


def run_demo(fixture, service, probe, *, during_delegation=None):
    admin = Actor("demo-admin", "admin")
    operator = Actor("demo-controller", "operator")
    index = fixture.ports[PORT]
    delegated = Policy(write_pages={PAGE})

    def verify(condition, reason):
        if not condition:
            raise RuntimeError(reason)

    def read_banks():
        return tuple(service.read(operator, PORT, PAGE, bank, 128, 2) for bank in (0, 1))

    def write_banks():
        for bank, data in enumerate((b"\x01\x03", b"\x01\x07")):
            result = service.write_result(operator, PORT, PAGE, bank, 128, data)
            verify(result.status == WriteStatus.SUCCESS and result.post_write_value == data,
                   f"Verified write failed on bank {bank}")

    print(f"Fixture {fixture.run_id}, CMIS {service.get_info(operator, PORT).cmis_version}", flush=True)
    verify(read_banks() == (DEFAULT,) * 2, "Unexpected initial settings")
    verify(service.write(operator, PORT, PAGE, 0, 128, b"\xff") == WriteStatus.NOT_PERMITTED,
           "Undelegated write was not rejected")
    verify(read_banks() == (DEFAULT,) * 2, "Undelegated write changed the image")
    print("PASS initial state and unauthorized write", flush=True)

    verify(all(probe(index, bank) == "allowed" for bank in (0, 1)), "Host probe failed")
    service.set_policy(admin, PORT, delegated)
    verify(all(probe(index, bank) == "FORBIDDEN" for bank in (0, 1)), "Host probe bypassed delegation")
    print("PASS delegated page and host suppression", flush=True)

    write_banks()
    verify(read_banks() == (b"\x01\x03", b"\x01\x07"), "Bank isolation failed")
    if during_delegation is not None:
        during_delegation()
    print("PASS independent bank writes for the fictional DSP", flush=True)

    service.set_policy(admin, PORT, Policy())
    verify(read_banks() == (DEFAULT,) * 2, "Both host settings were not restored")
    verify(service.write(operator, PORT, PAGE, 0, 128, b"\xff") == WriteStatus.NOT_PERMITTED,
           "Revoked write was not rejected")
    verify(all(probe(index, bank) == "allowed" for bank in (0, 1)), "Host writes did not resume")
    print("PASS return and host resumption", flush=True)

    service.set_policy(admin, PORT, delegated)
    write_banks()
    actual = fixture.sfp_base.write_eeprom

    def fail_bank_one(sfp, offset, size, data):
        if offset == VENDOR_OFFSETS[1]:
            return False
        return actual(sfp, offset, size, data)

    with patch.object(fixture.sfp_base, "write_eeprom", fail_bank_one):
        try:
            service.set_policy(admin, PORT, Policy())
        except CmisError as error:
            verify(error.reason == "WRITE_UNCERTAIN", "Unexpected restoration error")
        else:
            raise RuntimeError("Injected bank 1 failure was not reported")
    for bank in (0, 1):
        verify(service.write(operator, PORT, PAGE, bank, 128, b"\xff") == WriteStatus.NOT_PERMITTED,
               "Remote writes remained enabled after restoration failure")
        verify(probe(index, bank) == "FORBIDDEN", "Host writes resumed before full restoration")
    service.set_policy(admin, PORT, Policy())
    verify(read_banks() == (DEFAULT,) * 2, "Administrative retry did not restore both banks")
    verify(all(probe(index, bank) == "allowed" for bank in (0, 1)), "Host probe failed after retry")
    print("PASS bank 1 failure, quarantine and retry", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xcvrd", action="store_true", help="use xcvrd in the compatibility container")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.xcvrd:
        from .emulator_server import require_container_isolation

        require_container_isolation()
    with EmulatorFixture() as fixture:
        if args.xcvrd:
            with host_session(fixture) as (process, check, probe):
                state = wait_xcvrd(process, check, fixture)
                service = create_emulator_service(fixture, check_host=check)
                try:
                    run_demo(fixture, service, probe,
                             during_delegation=lambda: observe_with_traffic(fixture, service, state))
                finally:
                    service.close()
        else:
            service = create_emulator_service(fixture)
            platform = EmulatorPlatform(fixture, host=True)

            def probe(index, bank):
                try:
                    platform.test_host_probe(index, bank)
                except CmisError as error:
                    return error.reason
                return "allowed"

            try:
                run_demo(fixture, service, probe)
            finally:
                service.close()


if __name__ == "__main__":
    main()
