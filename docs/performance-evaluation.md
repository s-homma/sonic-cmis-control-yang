# Virtual EEPROM service performance

Measured on 2026-12-13 JST on a Raspberry Pi 5 running Debian 13.7 aarch64 and Python 3.13.5. The benchmark used the pinned SONiC Platform API, Linux tmpfs, an in-process service and artificial delays applied to upstream EEPROM calls. Verified writes include a read-back. Each row is a single run with no daemon, wire protocol or shared I²C simulation.

| Slots | Clients | Offered/s | Delay per I/O | Measurement | Limit | Completed/s | Read p50 / p95 / p99 (ms) | Write p50 / p95 / p99 (ms) |
|---:|---:|---:|---:|---:|---|---:|---|---|
| 1 | 4 | 100 | 5 ms | 60 s | Enabled | 10.0 | 5.38 / 5.49 / 5.62 | 10.62 / 10.75 / 10.95 |
| 1 | 4 | 100 | 5 ms | 60 s | Disabled | 100.0 | 5.77 / 6.37 / 6.72 | 10.53 / 11.07 / 11.35 |
| 8 | 4 | 10 | 1 ms | 5 s | Enabled | 10.0 | 1.30 / 1.56 / 1.56 | 2.53 / 2.70 / 2.72 |
| 32 | 16 | 100 | 5 ms | 5 s | Enabled | 100.0 | 5.25 / 5.36 / 5.55 | 10.41 / 10.58 / 10.72 |
| 64 | 16 | 100 | 20 ms | 5 s | Enabled | 100.0 | 20.27 / 20.46 / 20.69 | 40.45 / 40.72 / 41.09 |

The 60-second runs used 10 seconds of warmup. With limits on, 304 reads and 296 writes succeeded, 2,696 reads hit the rate limit and 2,704 writes returned not-permitted before I/O. Without limits, all 3,000 reads and 3,000 writes succeeded. No timeouts or client-capacity drops were observed. The server used 0.93 and 2.60 CPU seconds including warmup, with peak RSS of 40.8 and 41.3 MiB, respectively. The upstream received 600 reads and 296 writes with limits enabled, and 6,000 reads and 3,000 writes without limits. A successful write consumed two delayed I/O calls.

The 8-, 32- and 64-slot checks used a one-second warmup with 25, 250 and 250 successful samples per operation. These runs exercised slot distribution. The tail values of the shorter runs are exploratory.

An initial one-slot scheduler selected only reads. The correctly mixed tests above used paired, seeded ordering and equal offered counts. The initial files remain in the local evidence directory as separate read-only measurements. These runs preceded the final safety-inhibit check and descriptor-opening hardening.

## Raw evidence

Local JSONL files contain the operation, timing, result and upstream call counts. The table records content identifiers so the measurements can be matched to the local artifacts after transfer.

| File | SHA-256 |
|---|---|
| mixed-limited.jsonl | 30ee884df5d7e9c278f3397da5d579b73dac4fcc42830ba622c3cc764b513755 |
| mixed-unlimited.jsonl | 6bf49ab4d7db95c9445eaba4897fb074eaf0123a22c76a13e9b18572e1f23bb4 |
| slots8.jsonl | d6125ac553cd52ca52e64c0aeacbd3849f93557ea3acc0112fbdd3323ddb5f52 |
| slots32.jsonl | 4f448c9c4ac8253f0728c3e3b50c594bbe1843a1edd39bc5d64fcf31b7d24a6f |
| scale-smoke.jsonl | 25654cdc2918ca2800935a69e227f802735ea3722aa500c8b13c55ba5119d894 |

Use the [benchmark commands](../integration/sonic/README.md#5-run-the-writable-emulator) and set `--slots`, `--clients`, `--rate`, `--delay-ms` and `--seconds` for each condition. The observed limit validates service admission. A rate recommendation for shared hardware requires repeated runs with a shared bus model and actual host load. The follow-up below measures simulated bus contention and virtual DOM timing. Lane and RESTCONF/NETCONF throughput remain unmeasured.

## Simulated shared management bus

Follow-up on the same Pi. The benchmark serialized the delayed upstream operations across eight slots using one in-process lock. Each 60-second run offered 100 mixed requests/s from 16 clients after 10 seconds of warmup, with 20 ms delay per I/O. No physical I²C or xcvrd traffic shared this simulated lock.

| Limit | Completed requests/s | Successful reads / verified writes | Read p50 / p95 / p99 ms | Write p50 / p95 / p99 ms | Bus wait p50 / p99 ms | Slot lock entry p50 / p99 ms |
|---|---:|---:|---|---|---|---|
| Per-slot limit enabled | 41.02 | 2,454 / 7 | 21.42 / 95.41 / 119.93 | 479.59 / 924.35 / 924.35 | 1.01 / 92.48 | 0.051 / 0.104 |
| Limit disabled | 48.58 | 2,867 / 48 | 159.31 / 253.05 / 426.97 | 556.03 / 964.41 / 983.89 | 121.85 / 141.20 | 0.041 / 0.111 |

The enabled run recorded 1,031 rate-limit denials, two timeouts, 49 submissions rejected by the client-capacity bound, 20 revoked responses and 2,437 forbidden responses. The disabled run recorded five timeouts, 233 capacity rejections, 27 revoked responses and 2,820 forbidden responses. Under this workload, timeouts suspended write grants. Success throughput therefore consists primarily of reads. The seven successful writes with limits enabled provide limited evidence about tail latency.

The enabled run issued 2,462 upstream reads and eight writes, used 1.82 CPU seconds including warmup and peaked at 47.4 MiB RSS. The disabled run issued 2,919 reads and 51 writes, used 2.08 CPU seconds and peaked at 46.9 MiB RSS. The lock measurements accumulate time per request. Slot entry includes the descriptor checks, while bus wait tracks the synthetic shared lock.

At 20 ms per simulated call, 100 requests/s exceeds the shared bus capacity with either limit setting. Per-slot limits alone let several slots compete for the same capacity. Use a bus-wide budget for further experiments and include write verification when sizing it. These results do not prescribe limits for physical hardware.

| Raw JSONL file | SHA-256 |
|---|---|
| bus-limited.jsonl | 576dff4d5bba9c5c51353010dec241de1901d34ac9c2b2250ecec3e335f1736e |
| bus-unlimited.jsonl | 1c1e9da7590de6e989b23073cc0357444701c1d3ae4f9c9438e0fd1a8ab3e299 |

Reproduce with `make benchmark BENCHMARK_ARGS='--shared-bus --slots 8 --clients 16 --rate 100 --delay-ms 20 --output bus-limited.jsonl'`. For the second condition add `--without-rate-limit` and choose a new output file. The xcvrd coexistence demo measures temperature propagation separately on the virtual fixture.

### Low-load comparison

Kept the shared bus at 20 ms per upstream call and enabled the per-slot limit. The same Pi ran an eight-slot, four-client mixed workload at 10 requests/s and a one-slot, one-client smoke test at 1 request/s.

| Offered/s | Measurement | Completed / offered | Read p50 / p95 / p99 ms | Write p50 / p95 / p99 ms | Bus wait p99 ms |
|---:|---:|---:|---|---|---:|
| 10 | 30 s | 300 / 300 | 20.36 / 20.54 / 20.80 | 40.89 / 41.46 / 42.33 | 0.0041 |
| 1 | 10 s | 10 / 10 | 20.62 / 20.65 / 20.65 | 41.42 / 41.47 / 41.47 | 0.0032 |

Both runs had zero timeouts and rejections. With 150 writes and 150 reads, the 10 requests/s run issued 450 upstream calls. Ten requests/s across the whole simulated bus is a measured starting point for the next load sweep. The smaller run has only five samples per operation. Neither rate is a capacity recommendation for actual hardware.

The separate xcvrd container reported each injected temperature after approximately 0.902, 1.103 and 1.103 seconds while 19 verified virtual register reads and writes ran. This measures DOM update propagation in the virtual fixture. The xcvrd test did not use the shared bus lock from the service benchmark.

| Raw JSONL file | SHA-256 |
|---|---|
| bus-10rps.jsonl | 9557e99c60bcccce6dfbaa1d8e7a9889746581e4b7f69adc2ebbd7f124399f37 |
| bus-1rps.jsonl | 9195c7d94e62389eebc751942a9aef952981527b6bf02469a42113aeeb3c62bc |
