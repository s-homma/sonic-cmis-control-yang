# Level 5 detailed design — reproducible reference implementation

Design dated 2026-12-13. [Level 4 acceptance](level4-design.md#acceptance-sequence) is a prerequisite for claiming Level 5. These are planned experiments and deliverables. No benchmark numbers, full VS run or clean-room demo are claimed.

## Phase 5 — management load

Extend the existing virtual SFP with a test-only delay per upstream operation under the physical lock, including read-back and restoration. Simulate a shared bus separately with one serialized queue per configured group of slots. Acquire bus access after the slot lock and never request a slot while holding the bus. Record delay and contention separately. Do not count fixture initialization as traffic.

| Run | Slots | Clients | Offered requests/s, total | I/O delay per call | Purpose |
|---|---:|---:|---:|---|---|
| A | 1 | 1 | 1 | 0 and 5 ms | Idle overhead and verification cost |
| B | 1 | 4 | 100 | 5 ms | Admission, alias contention and host progress |
| C | 8 | 4 | 10 | 1 and 5 ms | Independent slots versus one shared bus |
| D | 32 | 16 | 100 | 5 ms | Distribution and queue saturation |
| E | 64 | 16 | 100 | 5 and 20 ms | Resource limits, hot slot and slow I/O |

Use fixed seeds and an open-loop schedule. Rotate among slots and repeat the stressed cases with 80% of requests targeting one slot. Run reads alone, then a 1:1 mix of reads and verified writes. Separate service-only measurements from end-to-end HTTPS and SSH measurements. Repeat with rate limits enabled and disabled only inside the isolated benchmark. Hold all safety checks and deadlines constant. Begin with an xcvrd-only control, warm up for 10 s, then measure for at least 60 s and three observed monitoring periods. Repeat three times. Record missed submissions and sample sizes. Extend sparse runs or label unstable tail estimates.

Write one JSONL row per request with run ID, mode, slot, operation, scheduled/start/end times, lock and bus waits, result, backend call counts and timeout stage. Sample CPU, peak RSS, queue depth, DOM update times and Manager transitions. Redact identity and payloads. Report successful read and write p50/p95/p99 separately, rejection and timeout counts by cause, offered and completed throughput, and monitoring gaps relative to control. Reconcile offered requests with all dispositions. Stop on a wrong byte, unsafe grant, missed host deadline or unexpected restart.

Produce `docs/performance-evaluation.md` with raw artifact references, environment, settings, distributions, bottlenecks and a rate recommendation based on the highest repeatable load preserving host progress. The starting limit is a test parameter. Synthetic delays cannot establish physical I²C performance or safety.

## Phase 6 — management coexistence and VS

Extend [fixture.py](../integration/sonic/fixture.py) with an optional stateful module model. Advertise one compatible application and specify host/media lane mapping and timing in the profile. Consume actual Manager writes to 10h and generate the corresponding module, configuration and per-lane status on Lower and 11h. Drive responses from observed input and elapsed time. Never populate the expected STATE_DB results directly.

1. Record baseline application, module state, port status and selected/unselected lane masks. Trigger an application change using ordinary host port configuration. Correlate AP_CONF, staged selection and apply, pending/configuration results, deinit, init, TX enable and activation with actual API calls and independent state samples.
2. Run concurrent B0h traffic on both banks. Compare standard control bytes, lane transitions, errors, temperature cycles and timing against the control. Inject one delayed lane and a rejected application. Verify timeout handling and unaffected siblings. Revoke, check both banks, remove and reinsert, then verify stale-ticket denial and reinitialization.
3. Report individual capabilities as passed, failed or unexecuted. A READY state alone cannot establish a lane transition. Report the test-only xcvrd B0h probe separately from naturally occurring standard-page writes.

For x86-64 Linux follow the [VS procedure](../integration/sonic/README.md#3-connect-sonic-vs-and-xcvrd). Check the prebuilt 202605 artifact against buildimage and its checksum first. Prefer replacing just pmon or management packages, then targeted rebuilds. Reserve a full build for a demonstrated need. Check the VS patch, both management patches and the new virtual guard against the pinned sources. Verify chassis enumeration, PORT mapping, fixture UUID and a shared lock challenge from pmon and the service before RPC testing. Record image boot, emulator connectivity and end-to-end outcomes separately. If unavailable, retain the setup and patch manifest and continue on ARM64.

## Phase 7 — specification evidence

Maintain the [requirements matrix](requirements-matrix.md) by environment. Record observed server responses and project restrictions against the [original draft](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04). The [IETF 127 presentation, slide 5](https://datatracker.ietf.org/meeting/127/materials/slides-127-ccamp-04-a-yang-data-model-for-cmis-access-and-control-00) proposes tighter schema constraints, monitor semantics and consistent RPC/action errors. Treat them as discussion topics for a future revision.

| Planned English artifact | Required analysis |
|---|---|
| docs/implementation-experience.md | Reproducible observation, source paths, client exchange, expected versus observed result, tested environment and remaining uncertainty. Include the boolean write experiment and distinguish API behavior from draft issues. |
| docs/draft-05-feedback.md | For each issue give a draft reference, reproducer, impact, alternatives and classification. Use Specification defect, Specification ambiguity, Interoperability concern, Implementation-specific issue or Operational consideration. |
| docs/proposed-yang-changes.md | Isolate experimental schemas. Test CDB exclusion, Lower addressing, size 1–128, binary length and boundary checks with pyang plus positive and negative instance validation. Check decoded byte counts in the service. Compare old clients' accepted inputs, error stage and RPC/action equivalence. |

Also examine page versus bank ownership, hotplug, restart, transaction abort, partial restoration, missing local settings, safety notification, capability discovery, protocol consistency and rate limiting. Keep protocol assumptions separate from local design choices. Never edit the original modules. Action and Primitive remain excluded. Optional Monitor work follows the mandatory scope only, with explicit threshold versus delta-rate, scale, encoding, hysteresis, minimum interval, handover suspension and CoR tests.

## Phase 8 — reproducibility and demonstration

Reuse the [standalone server](../integration/yang_server/README.md), [SONiC recipes](../integration/sonic/README.md) and existing scripts. Build dependencies online, pin checksums, base and derived image IDs, architecture, Go and Python versions, ABI and patch order. Keep Sysrepo's libyang 4 and SONiC CVL's patched libyang 3 in their respective environments. Run offline on private mounts, no published ports. Use one fixture initializer and one selected authority. Generate credentials per run. Verify ARM64 first and record AMD64 separately.

| Proposed make target | Contract |
|---|---|
| build | Fetch pinned dependencies, check patches and hashes, build and save a manifest. |
| test | Run regression suites, pyang and platform checks. Fail missing mandatory dependencies in acceptance mode. |
| demo-netconf / demo-restconf | Launch one authenticated stack and xcvrd, wait for shared readiness and run the same client assertions. |
| demo-handover | Execute all six steps below for the selected mode and save redacted evidence. |
| test-failures / benchmark | Run the [fault matrix](failure-recovery-design.md) or Phase 5 in a fresh run. |
| clean | Stop only resources owned by the run, preserve selected results and verify teardown. |

**Six-step demonstration.** Print operation, expected and observed results, run ID and verdict at every step. Exit nonzero on failed assertions or missing mandatory evidence.

1. Display live xcvrd temperature, CMIS revision, module state and both banks' initial settings.
2. Attempt operator write before delegation. Show not-permitted and unchanged bytes.
3. Add page 176 as admin, verify committed policy, effective lease and blocked xcvrd host probe.
4. Set 01 03 and 01 07 on banks 0 and 1. Show read-back, independent explicit reads and ongoing monitoring. Only the client interprets the fictional DSP fields. There is no optical signal processing.
5. Delete the entry. Confirm operator denial, both host defaults and a successful host probe.
6. Delegate again, modify both banks, inject bank 1 restoration failure and prove both gates closed. Reconcile, retry deletion, verify both defaults and show host recovery.

Produce `docs/ietf-implementation-status.md` following [RFC 7942](https://www.rfc-editor.org/rfc/rfc7942.html) and draft §8. Record organization, name, description, Prototype or Research maturity, verified coverage, compatibility, licensing, experience, contact, last update and limitations. Use TBD for unverified organization, contact, license or public URL.

Complete `docs/release-checklist.md` with the English README, architecture, quick start, installation, tests, demo, security and limitations, patch and dependency lists, license review, retained notices, clean reproduction evidence and secret scan. Require an independent clean run from the proposed public files alone. Exclude private instructions, internal addresses, personal details, test credentials and unsanitized logs. External publication requires separate approval.
