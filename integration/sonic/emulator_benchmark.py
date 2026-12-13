"""Measure service latency against the isolated SONiC file emulator."""

import argparse
import json
import logging
import resource
from random import Random
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from math import ceil
from pathlib import Path
from threading import BoundedSemaphore, RLock, local
from time import monotonic, process_time, sleep
from unittest.mock import patch

from cmis_control import Actor, CmisError, Policy

from .emulator_fixture import EmulatorFixture
from .emulator_platform import create_emulator_service

IO_COUNTS = ContextVar("cmis_bench_io_counts", default=None)


class BenchmarkAudit(logging.Handler):
    def emit(self, record):
        counts = IO_COUNTS.get()
        fields = getattr(record, "cmis", None)
        if counts is not None and fields:
            counts["reason"] = fields["reason"]


@contextmanager
def capture_audit():
    logger = logging.getLogger("cmis_control.audit")
    level, propagation = logger.level, logger.propagate
    handler = BenchmarkAudit()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
        logger.propagate = propagation


def timed_api(method, operation, delay, bus):
    def invoke(sfp, *arguments):
        counts = IO_COUNTS.get()
        if counts is not None:
            counts["calls"][operation] += 1
        queued = monotonic()
        with bus if bus is not None else nullcontext():
            if counts is not None and bus is not None:
                counts["bus_wait_ms"] += (monotonic() - queued) * 1000
            if delay:
                sleep(delay)
            return method(sfp, *arguments)

    return invoke


def timed_slot_lock(lock):
    current = local()

    @contextmanager
    def acquire(*args, **kwargs):
        if getattr(current, "inside", False):
            with lock(*args, **kwargs):
                yield
            return
        queued = monotonic()
        with lock(*args, **kwargs):
            counts = IO_COUNTS.get()
            if counts is not None:
                counts["slot_wait_ms"] += (monotonic() - queued) * 1000
            current.inside = True
            try:
                yield
            finally:
                current.inside = False

    return acquire


def percentile(values, fraction):
    return values[max(0, ceil(len(values) * fraction) - 1)] if values else None


def benchmark(service, names, *, clients, rate, seconds, warmup, mix):
    capacity = BoundedSemaphore(clients)
    operator = Actor("benchmark", "operator")
    start = monotonic()
    measured = start + warmup
    offered = ceil((seconds + warmup) * rate)
    rng = Random(202605)
    pair_order = [rng.getrandbits(1) for _ in range(ceil(offered / (2 * len(names))))]

    def request(i, scheduled):
        # Offset the target schedule so each slot receives both operation types.
        cycle, index = divmod(i, len(names))
        name = names[index]
        operation = ("write" if mix == "mixed" and (cycle + index + pair_order[cycle // 2]) % 2
                     else "read")
        bank = (cycle // 2) % 2
        begun = monotonic()
        counts = {"calls": {"read": 0, "write": 0}, "bus_wait_ms": 0, "slot_wait_ms": 0}
        token = IO_COUNTS.set(counts)
        try:
            if operation == "read":
                value = service.read(operator, name, 0xB0, bank, 128, 2)
                status = "success" if value == b"\x00\x01" else "mismatch"
            else:
                result = service.write_result(operator, name, 0xB0, bank, 128, b"\x00\x01")
                status = result.status.value
                if status == "success" and result.post_write_value != b"\x00\x01":
                    status = "mismatch"
        except CmisError as error:
            status = error.reason
        finally:
            IO_COUNTS.reset(token)
            capacity.release()
        return {"sequence": i, "interface": name, "bank": bank, "operation": operation,
                "scheduled_s": scheduled - start, "started_s": begun - start,
                "elapsed_ms": (monotonic() - begun) * 1000, "status": status,
                "reason": counts.get("reason"),
                "upstream_calls": counts["calls"], "bus_wait_ms": counts["bus_wait_ms"],
                "slot_wait_ms": counts["slot_wait_ms"]}

    cpu_start = process_time()
    rejected = []
    futures = []
    with ThreadPoolExecutor(max_workers=clients) as workers:
        for i in range(offered):
            scheduled = start + i / rate
            sleep(max(0, scheduled - monotonic()))
            keep = scheduled >= measured
            if capacity.acquire(blocking=False):
                result = workers.submit(request, i, scheduled)
                if keep:
                    futures.append(result)
            elif keep:
                rejected.append({"sequence": i, "scheduled_s": scheduled - start,
                                 "status": "client-capacity"})
    rows = sorted([*rejected, *(future.result() for future in futures)],
                  key=lambda row: row["sequence"])
    if any(row["status"] == "mismatch" for row in rows):
        raise RuntimeError("Unexpected emulator register value")
    statuses = {}
    errors = {}
    calls = {"read": 0, "write": 0}
    for row in rows:
        status = row["status"]
        statuses[status] = statuses.get(status, 0) + 1
        if status != "success":
            reason = row.get("reason") or status
            errors[reason] = errors.get(reason, 0) + 1
        for op, count in row.get("upstream_calls", {}).items():
            calls[op] += count
    quantiles = {}
    for operation in ("read", "write"):
        latencies = sorted(row["elapsed_ms"] for row in rows
                           if row.get("operation") == operation and row["status"] == "success")
        quantiles[operation] = {label: percentile(latencies, q) for label, q in
                                (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))}
        quantiles[operation]["samples"] = len(latencies)
    lock_wait = {}
    for kind in ("bus_wait_ms", "slot_wait_ms"):
        waits = sorted(row[kind] for row in rows if row.get("status") == "success")
        lock_wait[kind] = {"p50": percentile(waits, .5), "p99": percentile(waits, .99)}
    return rows, {"status_counts": statuses, "latency_ms": quantiles, "upstream_calls": calls,
                  "lock_wait": lock_wait, "error_reasons": errors,
                  "throughput_per_s": statuses.get("success", 0) / seconds,
                  "cpu_seconds_including_warmup": process_time() - cpu_start,
                  "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--slots", type=int, choices=(1, 8, 32, 64), required=True)
    cli.add_argument("--clients", type=int, choices=(1, 4, 16), required=True)
    cli.add_argument("--rate", type=int, choices=(1, 10, 100), required=True)
    cli.add_argument("--seconds", type=int, default=60)
    cli.add_argument("--warmup", type=int, default=10)
    cli.add_argument("--delay-ms", type=int, choices=(0, 1, 5, 20), default=5)
    cli.add_argument("--mix", choices=("read", "mixed"), default="mixed")
    cli.add_argument("--without-rate-limit", action="store_true")
    cli.add_argument("--shared-bus", action="store_true",
                     help="serialize simulated upstream I/O across all slots")
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    if not 1 <= args.seconds <= 3600 or not 0 <= args.warmup <= 60:
        cli.error("Invalid measurement period")
    ports = {f"Ethernet{index * 4}": index + 1 for index in range(args.slots)}
    with args.output.open("x") as output, EmulatorFixture(ports) as fixture:
        service = create_emulator_service(fixture)
        try:
            admin = Actor("benchmark", "admin")
            for name in ports:
                service.set_policy(admin, name, Policy(write_pages={0xB0}))
            if args.without_rate_limit:
                service.limiter.capacity = float("inf")
            base = fixture.sfp_base
            delay = args.delay_ms / 1000
            bus = RLock() if args.shared_bus else None
            with patch.object(base, "read_eeprom", timed_api(base.read_eeprom, "read", delay, bus)), \
                    patch.object(base, "write_eeprom", timed_api(base.write_eeprom, "write", delay, bus)), \
                    patch.object(fixture, "lock", timed_slot_lock(fixture.lock)), capture_audit():
                rows, summary = benchmark(service, tuple(ports), clients=args.clients, rate=args.rate,
                                          seconds=args.seconds, warmup=args.warmup, mix=args.mix)
            for row in rows:
                output.write(json.dumps(row) + "\n")
            summary["type"] = "summary"
            summary["settings"] = {key: value for key, value in vars(args).items() if key != "output"}
            output.write(json.dumps(summary) + "\n")
            print(json.dumps(summary, sort_keys=True))
        finally:
            service.close()


if __name__ == "__main__":
    main()
