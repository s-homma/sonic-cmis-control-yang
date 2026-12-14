"""Check northbound return under bounded traffic on two virtual slots and a shared alias."""

import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from threading import Barrier, Event
from time import monotonic, sleep

from examples.netconf_demo import check
from integration.sonic.emulator_fixture import VENDOR_OFFSETS
from integration.sonic.emulator_server import require_container_isolation
from controller_restart import writes
from policy_parity import ALIAS, PORTS, WRITE, netconf_client, netconf_operator_rpc, netconf_session, restconf_client

BANKS = (0, 1)
DEFAULT = "AAE="
RETURN_VALUES = ("AQM=", "AQc=")
PEER_VALUES = ("AgM=", "Agc=")


def exercise(open_worker, edit, log, owner, alias, peer):
    started = Barrier(4, timeout=5)
    returning = Event()
    returned = Event()
    stop = Event()

    def operate(port, values):
        outcomes = Counter()
        with ExitStack() as stack:
            rpc = open_worker(stack)
            started.wait()
            for ordinal in range(80):
                if stop.is_set():
                    break
                bank = ordinal // 2 % 2
                write = ordinal % 2 == 1
                phase = "after" if returned.is_set() else "during" if returning.is_set() else "before"
                reply = rpc(bank, values[bank] if write else None, port=port)
                if reply is None:
                    outcome = "rate-limit"
                elif not write:
                    check("data" in reply, True)
                    outcome = "success"
                else:
                    outcome = reply["status"]
                    if outcome == "success":
                        check(port == peer or (port == owner and phase != "after"), True)
                        check(reply["post-write-value"], values[bank])
                    elif outcome != "not-permitted" or port == peer:
                        raise AssertionError(f"{port} bank {bank} {phase} return: unexpected write status {outcome}")
                outcomes[phase, bank, "write" if write else "read", outcome] += 1
                # Each client submits fewer than four requests per second.
                stop.wait(0.26)
        return outcomes

    with ThreadPoolExecutor(max_workers=3) as executor:
        tasks = {port: executor.submit(operate, port, values)
                 for port, values in ((owner, RETURN_VALUES), (alias, RETURN_VALUES), (peer, PEER_VALUES))}
        try:
            started.wait()
            sleep(7)
            returning.set()
            began = monotonic()
            edit(WRITE, None, port=owner)
            elapsed = monotonic() - began
            returned.set()
            calls_at_return = len(writes(log))
            sleep(4)
        finally:
            stop.set()
        results = {port: task.result(timeout=7) for port, task in tasks.items()}

    for port, outcomes in results.items():
        for bank in BANKS:
            for phase in ("before", "after"):
                expected = "success" if port == peer or (port == owner and phase == "before") else "not-permitted"
                check(outcomes[phase, bank, "write", expected] > 0, True)
                check(outcomes[phase, bank, "read", "success"] > 0, True)
    subsequent = writes(log)[calls_at_return:]
    check({(slot, offset, size) for slot, offset, size in subsequent},
          {(2, offset, 2) for offset in VENDOR_OFFSETS})
    return elapsed, results, len(subsequent)


def verify(mode, log, connection):
    require_container_isolation()
    first, peer = PORTS
    connect = {"netconf": netconf_client, "restconf": restconf_client}[mode]

    def open_worker(stack):
        if mode == "netconf":
            _, operator_key = connection
            return netconf_operator_rpc(netconf_session(stack, "cmis-operator", operator_key))
        return partial(connect(stack, *connection)[2], allow_rate_limit=True)

    with ExitStack() as stack:
        edit, policy, rpc, *_ = connect(stack, *connection)
        for trial, (owner, alias) in enumerate(((first, ALIAS), (ALIAS, first), (first, ALIAS)), 1):
            edit(WRITE, 176, port=owner)
            edit(WRITE, 176, port=peer)
            check(policy(alias), ("read-only", (), ()))
            for bank in BANKS:
                check(rpc(bank, "AAI=", port=owner), {"status": "success", "post-write-value": "AAI="})
                check(rpc(bank, port=alias), {"data": "AAI="})

            elapsed, results, peer_writes = exercise(open_worker, edit, log, owner, alias, peer)
            check(policy(owner), ("read-only", (), ()))
            check(policy(alias), ("read-only", (), ()))
            check(policy(peer), ("read-only", (), (176,)))
            for bank in BANKS:
                check(rpc(bank, port=owner), {"data": DEFAULT})
                check(rpc(bank, port=alias), {"data": DEFAULT})
                check(rpc(bank, port=peer), {"data": PEER_VALUES[bank]})
            edit(WRITE, None, port=peer)
            check(policy(peer), ("read-only", (), ()))
            for bank in BANKS:
                check(rpc(bank, port=peer), {"data": DEFAULT})

            def total(port, phase, operation, outcome):
                return sum(results[port][phase, bank, operation, outcome] for bank in BANKS)

            print(f"Trial {trial}: revoked owner={owner}, alias={alias}, return_ms={elapsed * 1000:.1f}, "
                  f"owner_denied_after={total(owner, 'after', 'write', 'not-permitted')}, "
                  f"alias_denied_after={total(alias, 'after', 'write', 'not-permitted')}, "
                  f"peer_success_after={total(peer, 'after', 'write', 'success')}, "
                  f"target_api_writes_after=0, peer_api_writes_after={peer_writes}", flush=True)
            sleep(0.6)
    if mode == "netconf":
        # A NETCONF write rate limit shares the not-permitted RPC status.
        check('"reason":"RATE_LIMIT"' in log.read_text(), False)


if __name__ == "__main__":
    mode, log, *connection = sys.argv[1:]
    verify(mode, Path(log), connection)
