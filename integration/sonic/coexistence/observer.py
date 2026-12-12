"""Assert actual xcvrd publishes sensor values while CMIS RPC reads are running."""

import argparse
import os
import signal
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import redis

from cmis_control import Actor, CmisError
from integration.sonic.coexistence.port_schema import configure_port_schema
from integration.sonic.fixture import replace
from integration.sonic.virtual_platform import VirtualPlatform, create_sonic_service

SOCKET = "/run/redis/redis.sock"
PORT = "Ethernet0"


def wait_until(check, predicate, pid, label, timeout=20):
    deadline = monotonic() + timeout
    last = None
    while monotonic() < deadline:
        os.kill(pid, 0)
        last = check()
        if predicate(last):
            return last
        sleep(0.1)
    os.kill(pid, signal.SIGUSR1)
    sleep(0.2)
    raise AssertionError(f"{label}: last observed value {last!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xcvrd_pid", type=int)
    args = parser.parse_args()
    configure_port_schema()
    root = Path(os.environ["CMIS_VIRTUAL_ROOT"])
    platform = VirtualPlatform(root, allow_host_write=True)
    service = create_sonic_service(root, use_config_db=True)
    operator = Actor("coexistence-test", "operator")
    appl = redis.Redis(unix_socket_path=SOCKET, db=0, decode_responses=True)
    state = redis.Redis(unix_socket_path=SOCKET, db=6, decode_responses=True)
    info_key = f"TRANSCEIVER_INFO|{PORT}"
    dom_key = f"TRANSCEIVER_DOM_SENSOR|{PORT}"
    manager_state_key = f"TRANSCEIVER_STATUS_SW|{PORT}"
    check_manager = os.environ.get("CMIS_REQUIRE_MANAGER_READY") == "1"

    def manager_state():
        return state.hget(manager_state_key, "cmis_state")

    def start_ports():
        appl.hset("PORT_TABLE:PortInitDone", "lanes", str(int(monotonic() * 1000)))
        return bool(state.exists(info_key))

    wait_until(start_ports, bool, args.xcvrd_pid, "xcvrd transceiver inventory")
    stopped = Event()

    def alternate_reads():
        count = 0
        while not stopped.is_set():
            bank = count % 2
            try:
                received = service.read(operator, PORT, 0xB0, bank, 128, 4)
            except CmisError as error:
                if error.reason not in {"ABSENT", "STALE_MODULE"}:
                    raise
            else:
                if received != bytes((0, 1, 0, 0x2a + bank)):
                    raise AssertionError(f"Unexpected bank {bank} data")
                count += 1
            sleep(0.14)
        return count

    with ThreadPoolExecutor(max_workers=1) as worker:
        reads = worker.submit(alternate_reads)
        try:
            for value in (31, 32, 33):
                sfp = platform.get_sfp(1)
                if not sfp.write_eeprom(14, 2, (value * 256).to_bytes(2, "big")):
                    raise AssertionError("could not update virtual temperature")
                temperature = wait_until(lambda: state.hget(dom_key, "temperature"),
                                         lambda observed: observed is not None and float(observed) == value,
                                         args.xcvrd_pid, f"xcvrd DOM temperature {value}")
                print(f"xcvrd STATE_DB temperature={temperature}")
            with platform.lock(1):
                (root / "1.eeprom").unlink()
            wait_until(lambda: state.exists(info_key), lambda count: count == 0,
                       args.xcvrd_pid, "xcvrd inventory removed")
            if check_manager:
                wait_until(manager_state, lambda value: value == "REMOVED",
                           args.xcvrd_pid, "xcvrd CMIS state removed")
            replace(platform, 1, revision=0x51)
            wait_until(lambda: state.hget(info_key, "cmis_rev"), lambda version: version == "5.1",
                       args.xcvrd_pid, "xcvrd inventory restored")
            if check_manager:
                wait_until(manager_state, lambda value: value == "READY",
                           args.xcvrd_pid, "xcvrd CMIS state ready")
                print("xcvrd CMIS manager state after hotplug: REMOVED -> READY")
        finally:
            stopped.set()
        count = reads.result()
    if count < 6:
        raise AssertionError(f"Expected at least six alternating reads, got {count}")
    print(f"xcvrd coexistence: {count} CMIS reads, three DOM updates, inventory removed and restored")


if __name__ == "__main__":
    main()
