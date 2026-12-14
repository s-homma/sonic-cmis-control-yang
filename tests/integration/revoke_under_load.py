"""Run a bounded mix of legitimate requests around virtual EEPROM return."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic, sleep


def verify_revoke_under_load(open_client, revoke):
    """Use two clients on one virtual slot and keep issuing requests after return."""
    started = Barrier(3, timeout=3)
    completed = Event()
    stop = Event()

    def operate(bank):
        outcomes = Counter()
        with open_client() as request:
            started.wait()
            # At most eight ordinary requests per second per client and at most 96 requests.
            for ordinal in range(96):
                if stop.is_set():
                    break
                write = ordinal % 2 != 0
                phase = "after" if completed.is_set() else "before"
                outcome = request(bank, write)
                allowed = {"success", "not-permitted", "rate-limit"} if write else {"success", "rate-limit"}
                if outcome not in allowed:
                    raise AssertionError(f"Unexpected load result for bank {bank}: {outcome}")
                if phase == "after" and write and outcome == "success":
                    raise AssertionError(f"Write started after return succeeded on bank {bank}")
                outcomes[phase, "write" if write else "read", outcome] += 1
                stop.wait(0.125)
        return outcomes

    with ThreadPoolExecutor(2) as clients:
        workers = [clients.submit(operate, bank) for bank in (0, 1)]
        try:
            started.wait()
            sleep(5)
            start = monotonic()
            revoke()
            elapsed = monotonic() - start
            completed.set()
            sleep(3)
        finally:
            stop.set()
        by_bank = [worker.result(timeout=5) for worker in workers]
    for bank, outcomes in enumerate(by_bank):
        if not outcomes["before", "write", "success"] or not outcomes["after", "write", "not-permitted"]:
            raise AssertionError(f"No verified write before return or no denied write after return on bank {bank}")
    return elapsed, by_bank


def report(elapsed, by_bank):
    print(f"Administrator return completed in {elapsed * 1000:.1f} ms", flush=True)
    for bank, outcomes in enumerate(by_bank):
        for phase in ("before", "after"):
            count = ", ".join(f"{operation} {outcome}={total}"
                              for (when, operation, outcome), total in sorted(outcomes.items()) if when == phase)
            print(f"Bank {bank} {phase} return: {count}", flush=True)
