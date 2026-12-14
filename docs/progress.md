# Progress

## 2026-12-12 — Level 1

- Initialized the working repository with `main` as the initial branch. The workspace stores Git metadata in `.git-metadata`.
- Implemented Python reads and writes, policy enforcement, the Mock Host Manager, page delegation and return, module insertion and removal, rate limits, deadlines, and audit logging in `src/cmis_control/`. The README describes the layout and provides examples.
- All 12 tests in `tests/unit/test_level1.py` passed on ARM64. After a PyPI DNS failure, the tests ran using the standard library's unittest and trace modules. [Test results](test-results.md)
- The next stage covers Revision 04 schema extraction and validation, selection of SONiC integration points and target commits, and the YANG adapter. Physical hardware, SONiC integration, and YANG protocol testing had yet to begin.

## 2026-12-12 — Level 2 detailed design

- Documented the criteria for choosing an integration path, preparing, committing, and aborting configuration changes, and accepting RPCs and the automated demo. Linked the design from the implementation plan. [Detailed design](level2-design.md)
- Reran `PYTHONPATH=src python3 -m unittest discover -s tests/unit`. All 12 tests passed.
- The environment had no docker, go, pyang, sysrepoctl, or netopeer2-server on PATH. Compatible SONiC commits, schema loading, and protocol testing remained open. The next steps were schema extraction and validation and checking RESTCONF feasibility.

## 2026-12-12 — Level 2 implementation

- Added prepare, commit, and abort to mock configuration and implemented the Sysrepo configuration, state, and RPC adapter. Preparation closes external transfers on affected slots. Abort restores writable regions for the same insertion generation and keeps pages with failed restoration closed.
- Added Revision 04 draft extraction, a deviation for unsupported nodes, model registration, NACM, a standalone NETCONF client, and an isolated Compose setup.
- All 12 Level 1 tests, six adapter tests, and two draft extraction tests passed. Draft retrieval and pyang validation, image selection, the five Netopeer2 scenarios, and the SONiC RESTCONF path remained open. Required tools were unavailable and the draft URL failed to resolve. Protocol acceptance was pending.
- If the commit notification is lost, admission stays closed for the slot. Automatic reconciliation and reservation release were still open. Recovery uses the demo initialization procedure.

## Revision 04 retrieval and Raspberry Pi 5 connectivity

- Retrieved the IETF draft and extracted the two modules into `yang/`. Verified the generated files' SHA-256 digests against the [source manifest](../yang/cmis-source.json). pyang validation was pending at this point.
- The SSH alias `raspi5` resolved, but the environment denied connections to TCP port 22. The Pi architecture and Docker status were still unverified.

## Level 2 verification on Raspberry Pi 5

- Retried SSH and confirmed aarch64, Docker Engine 29.9.3, and Compose v5.7.1. Built an ARM64 container and tested without publishing host ports.
- pyang validation of Revision 04 and its dependencies, loading into Sysrepo, all five Netopeer2 scenarios, and host write suppression and resumption passed. The standalone NETCONF path satisfied the Level 2 demo criteria. [Test results](test-results.md)
- Registered Sysrepo change subscriptions on the augmented ietf-interfaces module after verifying actual server behavior. The test server generates an ECDSA host key for each run and the client verifies it over isolated loopback.
- The SONiC RESTCONF path and additional failure injection against the running server remained open.

## NETCONF failure tests before Level 3

- Added `container-demo.sh --failures` for disposable containers. It checks aborting delegation additions and removals and retrying after a bank 1 restoration failure over standalone NETCONF.
- The 20 existing local tests passed. All three failure scenarios passed in an isolated Raspberry Pi 5 container. The logs on the Pi were verified over SSH. This completed the pre-Level 3 configuration abort and restoration failure checks. [Test results](test-results.md)

## 2026-12-12 — Level 3 detailed design

- Created the [Level 3 detailed design](level3-design.md) and [upstream source analysis](upstream-analysis.md) and linked them from the plan. Pinned four component commits based on SONiC 202605 buildimage.
- SONiC and xcvr-emu use different linear offsets for bank 1. Checked seven expected offsets against the source formulas. Locally, `PYTHONPATH=src python3 -m unittest discover -s tests/unit` passed 12 tests and the same command with `-s tests/integration` passed eight.
- The next steps were L3-ENV for VS image and SFP availability and L3-TXN to remove the Mock Host dependency. Real Platform API reads, shared locking and coexistence with xcvrd, and RESTCONF propagation of authenticated identity and committed configuration remained open.

## Level 3 read-only backend and integration changes

- Implemented the backend for the real SONiC EEPROM API on virtual SFPs, shared locking, deadline and insertion generation checks, read-only configuration transactions, and a NETCONF demo mode.
- Added a VS patch to register virtual SFPs and RESTCONF RPC patches to propagate the authenticated identity from translib to Python. [Reproduction and application instructions](../integration/sonic/README.md)
- The 20 existing tests and six new tests passed on the Pi. The Go RPC integration read through the real API. An isolated Netopeer2 container on the Pi passed SONiC Platform API reads over NETCONF and the five standard and three failure scenarios from Level 2. xcvrd coexistence in a SONiC image, the complete RESTCONF build, and datastore integration remained open. [Test results](test-results.md)

## Level 3 remaining verification

- **xcvrd coexistence.** Ran pinned xcvrd and swsscommon in an ARM64 compatibility container on the Pi. Monitoring mode propagated three temperatures to STATE_DB, completed 44 concurrent reads, and detected removal and reinsertion. The Pi log is `xcvrd-monitor-ready.log`. The image ID was `sha256:12c66b09b8004d079ad5488d28326f31cbdb5d51dc1cf9fd5c718e4f78f0f928`. CMIS Manager and full VS verification were separate follow-up tests.
- **SONiC RESTCONF.** Integrated CONFIG_DB WATCH/EXEC with service prepare and commit. Two Python tests and two Go tests passed with dedicated Redis. Upstream tooling generated OpenAPI, the full Management Framework built on ARM64, and HTTPS authentication, configuration, and reads passed. CVL used libyang 3.12.2 with the SONiC NOEXTDEPS patch, matching 202605. [Test results](test-results.md)
- **Final xcvrd coexistence test.** With CMIS Manager enabled, all three temperature updates, 45 concurrent reads, and REMOVED → READY on removal and reinsertion passed. The compatibility container connects real xcvrd and swsscommon to test-only virtual SFPs and Redis. Full SONiC-VS and lane-level datapath control remain unverified. [Test results](test-results.md)
- **Final RESTCONF test.** Over HTTPS, unauthenticated requests and role violations were denied. Configuration commit, configuration retrieval, and a bank 1 read passed. External writes returned `not-permitted`. Reads were denied after the read-list entry was deleted. Explicitly mapped Go authorization errors to HTTP 401 and 403 to correct a 500 response for role violations.
- **Acceptance.** Verified the Level 2 regressions, the real Platform API, coexistence with real xcvrd in a SONiC compatibility environment on the Pi, and reproduction steps. The read-only Level 3 PoC met its criteria. Both test containers were stopped and removed. [Reproduction instructions](../integration/sonic/README.md) · [Test results](test-results.md)

## English documentation

- Translated 11 documents and verified that the existing link targets, command examples, and recorded hashes were preserved.
- Reran the local Python suites. All 12 unit tests passed. Of 16 integration tests, eight passed and eight were skipped because their runtime dependencies were unavailable.

## Five-level roadmap

- Updated the README to describe the reference implementation goal and the objectives of Levels 1–5. The original plan and designs cover Levels 1–3. Levels 4 and 5 are planned.
- Verified the README Python example and internal links. All 12 local unit tests passed.

## 2026-12-12–13 — Level 4 design, checkpoint 1 of 4

- Phase 0 audit and baseline recorded in [test results](test-results.md#level-4-design-baseline). Traced RESTCONF, NETCONF and host calls, including the scope of flock. Added [architecture](architecture.md), [Level 4 contracts](level4-design.md), [xcvrd analysis](xcvrd-access-analysis.md) and [handover design](control-handover-design.md). No implementation or YANG changes.
- Ran `python3 -m unittest discover -s tests/unit -v` and `python3 -m unittest discover -s tests/integration -v` with appropriate source paths. Mac 12 + 8 passed, eight skipped. Pi 12 + 16 passed with no skips. Pi pyang validation and three local git apply --check runs passed. A temporary virtual-file API probe verified both bank offsets and exposed a true return for an undersized buffer.
- Docker required interactive authentication on the Pi. Container, protocol and daemon reruns remain open. Level 3 is still the last verified milestone. Next design checkpoint covers recovery and security, followed by Level 5 planning and documentation validation.

## 2026-12-13 — Level 4 design, checkpoint 2 of 4

- Added [failure recovery](failure-recovery-design.md) and [security review](security-review.md). Defined restart records, authority-specific reconciliation, two-bank compensation, eleven fault groups and nine security checks. A stale desired grant never suffices to reopen access.
- Reviewed against the Phase 0 API result and existing transaction callbacks. No new fault or security scenario was executed. These are design targets for Phases 2–4. Next checkpoint covers Level 5 and the initial Revision 04 matrix.

## 2026-12-13 — Level 4–5 design, checkpoint 3 of 4

- Added [Level 5 design](level5-design.md), [initial requirements matrix](requirements-matrix.md) and [future hardware plan](hardware-validation-plan.md). Mapped representative load conditions, lane and VS evidence, Revision 04 coverage, future revision topics and the six-step demo. Compared the pinned draft with the existing modules and IETF 127 slide 5.
- Performance measurements, lane emulation, a full VS run, final specification review, release artifacts and hardware tests were not performed. The matrix distinguishes mock verification from SONiC gaps. Next checkpoint verifies navigation, links, hashes, tests and scope.

## 2026-12-13 — Design checkpoint 4 of 4

- Linked the design from README.md and implementation-plan.md. Added a [restart sequence](level4-design.md#implementation-increments-and-restart-points) by file and test boundary. The design scope is complete. Level 4 implementation and acceptance remain open.
- Reran local unittest discovery on macOS arm64. Unit 12 passed. Integration eight passed and eight skipped for Linux Redis and SONiC dependencies. No failures. Checked local Markdown links and anchors, new table widths, matrix paths and status vocabulary, both original module hashes and git diff --check. The working changes are documentation only.
- Next implementation increment is 1a. Create a separate versioned virtual profile and test refusal of unverified targets before enabling any writer. Repeat the container regressions when Docker authentication is available. Keep the existing read-only integration and mock suites intact.

## Level 4 implementation checkpoint 1 — verified fixture and Platform API

- Added a Linux tmpfs fixture with a new run identity, pinned SONiC writer and converter hashes, and descriptor-scoped virtual SFP access. Direct unscoped writes and optoe sysfs helpers are denied. The backend restricts the two B0h setting bytes in each bank and requires an exact read-back after a true upstream return.
- On the authorized Pi, ran both Python discovery commands with the pinned SONiC sources and a private Redis socket. Unit 12 passed, integration 22 passed, no skips. Six new cases covered both banks and two slots, invalid ranges, replacement, symlink/hard link/inode substitution, unexpected API results, partial effects and an unverified platform source. A prior test transfer omitted the scripts directory, which prevented importing the draft extraction tests. The complete rerun included it.
- Starting implementation of the service lease and configuration preparation, abort and return paths. The standalone API tests use no external server or xcvrd.

## Level 4 implementation checkpoint 2 — handover, host gate and adapters

- Added the emulator service, two-bank restore and abort compensation, shared slot gate and group decision records. Connected the Unix-socket bridge to Redis policy edits and exercised the Sysrepo adapter using simulated change, done and abort notifications. An actual host-side SFP in a separate test process saw the same gate as the service.
- Pi device-free runs passed 12 unit and 30 integration cases with no skips. The standalone emulator demo passed initial denial, host suppression, two bank writes, return, bank 1 failure and administrative retry. The existing Pi Docker daemon still requires interactive authentication.
- The compatibility launcher now has an xcvrd handover demo option. Its real daemon path and the complete HTTPS and SSH stacks remain unexecuted. Phase 4 failure coverage is in progress. The default public launchers still use the existing mock and read-only service modes.

## Level 4–5 implementation checkpoint 3 — validation and acceptance gaps

- Added the guarded xcvrd launcher, separate HTTPS and SSH emulator test commands, safety inhibit coverage, delayed-write containment and Redis lost-commit-response recovery. Added a service benchmark, preliminary performance results, IETF status and feedback drafts, a YANG constraint syntax experiment and the release checklist.
- On the Pi, passed 12 unit and 32 integration cases, the standalone emulator demo and two Go checks against the read-only bridge with minimal translib declarations. Validated both original modules, the deviation and the isolated proposal copies with pyang 2.7.1. Mac regression discovery passed 12 unit and eight integration cases, with 24 integration skips due to Linux and SONiC dependencies. Python compilation and shell syntax checks passed.
- Ran single-slot 60-second mixed measurements and short 8-, 32- and 64-slot checks. Transferred the raw files into an ignored local report directory and verified the hashes. [Performance results](performance-evaluation.md)
- Implemented executable container paths for real xcvrd and authenticated emulator write demos. They remain unexecuted because Pi Docker access requires interactive authentication. Also open are complete restart and topology recovery, the remaining failure and security cases, full lane and VS behavior, shared-bus and wire-protocol benchmarks, and clean release reproduction. Level 4 and Level 5 acceptance remains open.
- Final rerun after descriptor hardening used Linux O_PATH to inspect type and identity before reopening the file. Pi discovery passed all 12 unit tests in 0.075 s and all 32 integration tests in 1.194 s at unittest timer precision. The standalone demo passed again. No new tests were skipped on the Pi.


## 2026-12-13 — Pi Docker verification and regression

- The operator ran the prepared Level 4 script. Both ARM64 image builds and all three runtime scenarios passed. Retrieved and verified the primary logs and matched all 63 source inputs to the local snapshot. Recorded results, timings, image IDs and evidence hashes in the [Pi Docker test record](test-results.md#level-4-pi-docker-checks).
- Reran five isolated Docker regressions while the recent sudo authorization was available. Mock NETCONF, mock failures, read-only NETCONF, read-only HTTPS and read-only xcvrd all passed with no skips. Retrieved the [regression evidence](test-results.md#level-2-and-3-docker-regression-on-the-level-4-snapshot).
- Updated the [README](../README.md), [coverage matrix](requirements-matrix.md), implementation experience and release documents. The basic write and return cycle is now verified over both wire protocols. The actual host probe, monitoring continuity and bank 1 fault recovery were verified in the separate xcvrd run. Level 4 acceptance review still includes the remaining fault and security cases and persistent-state restart recovery. Full SONiC-VS and lane validation are tracked separately.

## Level 4 follow-up — restart containment

- Added controller supervision within the fixture-owning process. The physical lock remains stable across worker replacement. A restart suspends write permissions before loading committed policy. A retained grant becomes an error lease until an administrator removes it. Restore authority is tied to the recorded insertion. A stale grant on a replacement can be cleared after checking its own default values.
- Persisted the active delegation and last mutation phase on private tmpfs. Recorded intent precedes the upstream call, and verified status follows read-back. A new controller never replays the journalled request.
- The first Pi follow-up passed 12 unit and 34 integration tests plus the xcvrd demo and controller SIGKILL cases over NETCONF and RESTCONF. Both protocols verified that EEPROM values survived the restart and that both banks remained nonwritable until administrative restoration. The integration suite also killed the worker while it held the EEPROM lock after applying a write and before read-back. A second Pi run passed 38 integration tests and repeated the NETCONF restart and xcvrd demo.
- This first run preceded the RESTCONF frontend and xcvrd replacement checks. Later runs also exercised Redis incarnation changes and input and transport boundaries.

## Level 4 follow-up — security, topology and resumed verification

- The hardened Raspberry Pi RESTCONF build passed the HTTPS controller restart and frontend replacement cases. It verified a dedicated frontend UID, Unix peer credentials, TLS trust, Base64 rejection and request-size limits for fixed and chunked bodies. The xcvrd replacement run verified fail-closed recovery with the retained fixture. A separate test remapped the logical port in CONFIG_DB and verified write denial during and after the remap.
- Added an independently restartable Netopeer2 frontend and a DOM freshness check after xcvrd replacement. The restart client checks container isolation and uses a PID descriptor for the old Netopeer2 process. The latest Pi snapshot passed 12 unit and 40 integration checks. The Go suite passed three checks, including rejection of a mismatching bridge UID. See the [restart and security results](test-results.md#level-4-restart-and-security-follow-up).
- Ran the shared-bus benchmark and the low-load comparison at 1 and 10 requests/s. The 10 requests/s run completed 300 of 300 operations without timeout or rejection. At 100 requests/s, shared-bus contention caused timeouts and grant suspension. Saved and verified the raw JSONL. The xcvrd demo measured DOM propagation during 19 verified concurrent transfers. [Performance evaluation](performance-evaluation.md)
- Prepared a fresh Pi snapshot and checked its three SONiC pins for the Docker rerun. The snapshot content digest is `a5d770e2dcda051a9df9bedb2ac5cc04fedae99213d8f573698b95b5b1ebe3e7`.

## 2026-12-13 — Pi restart verification

- All seven isolated Docker checks passed on the prepared snapshot. Independent Netopeer2 and RESTCONF frontend replacement suspended the original grant on both banks. Controller restart over both protocols preserved EEPROM values and required administrative return. After xcvrd and controller replacement, three fresh temperatures reached STATE_DB in 1.002, 1.103 and 1.103 seconds. The port remap and xcvrd handover reruns also passed. Recovered the logs and compared their checksums. [Pi restart results](test-results.md#pi-restart-verification-2026-12-13)
- The Mac unit suite passed all 12 tests. Eight integration tests passed and 32 Linux-dependent cases skipped. The same snapshot's recorded Pi component run passed all 40 integration cases without skips.
- Reran the five Level 2 and 3 Docker regressions on the same snapshot. All five passed. Recovered and verified the logs. [Regression results](test-results.md#level-2-and-3-regression-after-restart-changes)
- Full Level 4 acceptance remains open for the remaining fault and security coverage, including transport disconnects with actions in flight, broader topology failures and sustained bridge load. The restart tests used a surviving private tmpfs fixture. Full SONiC-VS, lane datapath behavior and clean third-party reproduction are tracked separately.

## 2026-12-13 — xcvrd-only fault injection

- Added a case to `make test-failures` that kills xcvrd while keeping the original RESTCONF controller available during the outage. On the Pi both writes failed with `io-error`, and the Platform API write count stayed unchanged. Normal supervision subsequently replaced both processes. Fresh DOM updates, retained EEPROM values, grant suspension and verified return all passed. The two existing RESTCONF restart cases also passed. Recovered the three logs and verified the changed source checksums. [xcvrd loss results](test-results.md#xcvrd-loss-with-the-original-controller)
- Shell and Python syntax checks passed. Mac Python discovery passed all 12 unit and eight integration cases, with 32 Linux-dependent cases skipped. Recovery with the original worker kept in service through xcvrd restart and the in-flight transport fault cases remain open.

## 2026-12-13 — Bridge disconnect, transaction faults and breakout

- Added RESTCONF Unix peer checks before dispatch and at the write gate. The controller suspends the affected physical slot if the bridge loses the response to a successful mutation. Before- and after-write disconnect tests observed zero and one Platform API calls, respectively, with no replay. A second slot remained available. A lost policy acknowledgment also left the committed grant ineffective. [Bridge and insertion results](test-results.md#unix-bridge-disconnect-and-insertion-isolation)
- Verified permission and ownership changes, lock replacement, same-serial and same-revision reinsertion, and a two-port virtual breakout. Disallowed operations did not reach the Platform API. The restored port mapping kept the original grant suspended, and administrative return restored both banks. [Virtual breakout results](test-results.md#virtual-breakout-topology-change)
- Fixed recovery after an unexpected Redis EXEC reply. A committed entry stays suspended when the original edit could not be acknowledged. The real Redis WATCH conflict test verified that a port change before EXEC does not publish an authority grant. The Pi passed 12 unit, 42 integration and six wire scenarios, with no skips in Python discovery. The first NETCONF launch omitted the `examples/` dependency from its temporary snapshot. The corrected reruns passed. Checked recovered logs and the changed source checksums. [Final results](test-results.md#redis-commit-and-final-regression)
- Full Level 4 acceptance remains open for the remaining fault and security permutations. The next transport checks are external HTTPS and NETCONF disconnects with an operation in flight. Reserved bridge capacity under sustained traffic, the NETCONF framing bound, and recovery while preserving the original worker across xcvrd restart are also open.

## 2026-12-13 — HTTPS cancellation and NETCONF receive limit

- Connected the HTTP request context to Unix bridge I/O. The rebuilt ARM64 RESTCONF image closed the bridge on client disconnect before the normal deadline. The Pi observed zero Platform API calls before mutation, one after mutation, and grant suspension until administrative return. The prior image failed the cancellation assertion as expected. Three RESTCONF regressions and 12 unit and 42 integration checks passed. [HTTPS results](test-results.md#external-https-disconnect)
- Added a 64 KiB inbound message budget to the PoC NETCONF server build. The overlay covers both framing versions and checks the cumulative XML length before allocating the next chunk. The operator built the ARM64 image. The initial client stopped during SSH channel cleanup after the expected server-side rejection. The corrected client verified both framing versions on the same image. The mock flow, mock fault cases and pinned read-only flow also passed. Recovered and checked the logs and source digests. [NETCONF receive-limit results](test-results.md#netconf-64-kib-receive-limit) · [Pinned libnetconf2 source](https://github.com/CESNET/libnetconf2/tree/v4.1.2)
- External NETCONF disconnects during operations, management capacity under sustained load, and recovery with the original worker kept through xcvrd restart remain open.

## 2026-12-13 — Reserved RESTCONF management and independent recovery

- Added a dedicated bounded Unix receive queue for authenticated RESTCONF edits. Dispatch remains serial and serves a waiting administrative edit ahead of queued ordinary operations. The Linux pressure test verified administrative return and zero upstream calls from queued operators after return. The Go route check passed.
- Made the xcvrd readiness link replaceable independently of the controller. The ARM64 wire test retained PID 59, kept the previous grant suspended, recovered three fresh DOM values and restored both banks by administrative return. The operator's build and seven wire checks passed.
- Added write admission and completion checks for an authenticated NETCONF TCP connection. A real SSH client disconnect before the call produced zero Platform API writes. A disconnect after verified read-back left one applied write and suspended the grant. Administrative return verified both defaults. Four NETCONF regressions also passed.
- Exercised a missing Sysrepo DONE, a missing or corrupt physical gate, a fixture on the wrong mount, and controller death before publishing a two-slot decision. The final Pi component run passed all 12 unit and 49 integration cases. Eight final regressions, including the Level 2 and 3 baseline and the real xcvrd handover, also passed. [Test evidence](test-results.md#independent-host-recovery-and-netconf-tcp-disconnect)
- These runs complete the previously open management-queue, individual TCP disconnect and same-controller xcvrd replacement checks on the emulator. The TCP guard covers the isolated SSH connection and has no independent indication of a subsystem-only close on an open TCP socket. Wider combinations of topology changes with operations in flight, alternate drivers and release isolation review are tracked in the fault and security records. [Fault plan](failure-recovery-design.md) · [Security review](security-review.md)

## Manual SSH channel verification

- Prepared a read-only NETCONF channel test and a separate component test that supplies a synthetic channel-close signal to the write guard. The first operator attempt mounted the earlier receive-limit snapshot. The corrected transfer procedure refuses outdated inputs and requires both expected test results.
- The operator's updated run passed the simulated-close test. The read test reached its first read and then hit SSH EOF when it closed the last NETCONF channel. Updated the test to establish a sibling channel before closing the first and to wait for Netopeer2's session termination log. The same Pi image passed both tests on rerun. Checked the log and source digests. Live notification of a closed SSH channel to a write already in progress has no test evidence. [SSH channel results](test-results.md#ssh-channel-closure-with-an-established-sibling)

## SSH channel monitor overlay

- Added a PoC-only Netopeer2 watcher for in-flight CMIS writes. It checks the libnetconf2 SSH channel under the session I/O lock and withdraws a private per-RPC marker if the channel closes or cannot be checked. The controller checks the same marker identity and TCP socket at write admission and completion.
- Prepared a separate read-only wire test of the actual channel watcher and component checks of the marker and simulated write cancellation. The local tests and patch applicability can be checked without a Pi build. The ARM64 build and wire run await manual execution. This evidence does not cover the combined live SSH-close-during-write case.
- The first ARM64 build stopped in libnetconf2 because the new probe reused the name of an existing internal SSH channel function. Renamed the probe to a distinct CMIS-specific symbol and checked both overlay patches against the pinned sources. The corrected build and the two runtime checks await rerun.
- The operator's rerun built the corrected ARM64 image and passed both component cases. The read-only wire test used the module name as its XML namespace, so Netopeer2 rejected the RPC before the observer could start. Reused the YANG namespace constant from the existing client and made the probe report an early RPC error. The wire rerun is pending and can reuse the built image `sha256:ecf1626df48e83c8d0043187f4a93bf2990f68cbfdcf1f17fdbf842ada4b8274`.
- The rerun on that image passed. Netopeer2 withdrew the channel marker while the read RPC was still waiting, and the sibling channel served a read on the same TCP connection. Both component checks passed again. Archived the logs and compared source and log digests. A real channel close occurring during a live write remains outside the verified coverage. [Channel monitor results](test-results.md#in-flight-ssh-channel-monitoring-during-a-read)

## In-flight port topology changes

- Both writable frontends use the same CONFIG_DB mapping baseline across worker replacement. The emulator rechecks that baseline before the Platform API call and after read-back. Redis WATCH detects edits to existing baseline rows that are reverted while the rows are watched.
- Five isolated Redis and virtual EEPROM interleavings passed on the Pi. Three pre-write cases made zero Platform API calls. Two after-write cases reported an uncertain outcome and each left one applied write on the original insertion. All cases suspended writes to both banks of the earlier grant until administrative return and left the other slot unchanged.
- The first two component runs reproduced a race in the lock timeout test. The test now waits for the timed-out worker before reading again. The rerun passed 12 unit and 52 integration checks with no skips. Six NETCONF and RESTCONF wire regressions passed. Archived the logs and verified their digests and the transferred source digests. [Pi topology results](test-results.md#in-flight-port-topology-changes)
- Both the Redis check and the EEPROM write have independent commit points. Full SONiC-VS breakout and lane datapath checks remain open. The next Level 4 fault is process death during verified two-bank restoration and subsequent recovery on the retained fixture. [Fault plan](failure-recovery-design.md)

## Controller death during bank restoration

- Added real process termination at three restoration checkpoints using the existing CONFIG_DB coordinator and a private Redis instance. The process died after verifying bank 0, after verifying bank 1, and after Redis committed deletion but before fixture gate publication.
- The existing recovery logic passed all three cases without a production code change. The two pre-commit cases kept host and remote writes blocked until an administrative retry. Only the incomplete bank needed a Platform API write. A committed deletion recovered host access with no further EEPROM mutation.
- The Pi passed 12 unit and 53 integration tests with no skips. RESTCONF and NETCONF restart and xcvrd handover also passed in the isolated container. The fault was injected through the real Redis policy path. The equivalent interruption inside a live NETCONF configuration edit remains unverified. The next Level 4 item is to compare policy commit and abort behavior over NETCONF and RESTCONF. [Pi restoration results](test-results.md#controller-death-during-bank-restoration)

## NETCONF and RESTCONF policy commit and abort

- Ran the same policy sequence through Netopeer2 and SONiC Management Framework on the ARM64 Pi. The sequence checked `read-only` and `disabled`, a read allowlist and the write grant's precedence for the owning port.
- A late Sysrepo subscriber rejected each prepared NETCONF edit and caused an ABORT. Redis rejected each prepared RESTCONF EXEC through WATCH. Both protocols kept the committed policy unchanged after either rejection. The aborted addition made no Platform API writes. The aborted removal issued two provisional restoration writes and two compensation writes. Successful removal issued two writes and restored both host defaults.
- Both parity checks, the normal NETCONF and RESTCONF handover regressions, and the Python suite passed on the Pi. This comparison used a single logical interface and two banks. The next Level 4 item is to review guard coverage, protocol error mapping and audit evidence. [Parity results](test-results.md#netconf-and-restconf-policy-commit-and-abort)

## Write guard, error responses and audit correlation

- Printed structured service audit fields in the normal logs and reused the same request ID in the Platform API wrapper. The service records an insertion only after lookup. The wire test matched each accepted write with its audit ID and exact virtual offset.
- Both Pi protocol checks denied eight writes with no Platform API call and verified four allowed single-byte writes. Confirmed the NETCONF and RESTCONF error forms for an unadvertised bank read, verified return on both banks, and checked that test register data and generated credentials were absent from the examined logs.
- Added an assertion for the virtual host safety-intervention record. The Pi passed the two guard checks, the two parity regressions, 12 unit tests and 53 integration tests. The remaining Level 4 item is the final acceptance review and inventory of open coverage. [Guard and audit results](test-results.md#write-guard-error-responses-and-audit-correlation)

## Level 4 acceptance review

- Completed the review against all six design criteria and mapped the available evidence to F01–F11. Level 4 is partially achieved. The core emulator write and restore cycle works over both protocols, and the actual xcvrd probe and DOM monitoring are verified for the compatibility environment.
- The Pi rerun passed 12 unit tests, 53 integration tests, four Go checks and YANG validation without skips. The operator then ran the staged Docker suite, and all 12 baseline and core Level 4 scenarios passed. Matched all 14 Docker result files and 79 input files against their recorded checksums. L4-REG passed on the reviewed snapshot. [Current results](test-results.md#level-4-acceptance-checkpoint)
- The review records the remaining live SSH channel cancellation, multiport parity, recovery, range, load and isolation evidence. The release checklist tracks clean reproduction and publication separately. [Acceptance review](level4-acceptance.md) · [Release checklist](release-checklist.md)

## Direct datastore register editing check

- Compared the pinned Revision 04 schema and the effective PoC schema with pyang on the Pi. The base schema exposes `cmis-page/value/value-data` as configuration data. The installed deviation removes the entire `cmis-page` subtree from the effective schema.
- A standalone Go check on the Pi matched the policy URI and rejected the `value-data` URI as an invalid PoC data path. A local Python bridge check returned `UNSUPPORTED_ADDRESS` for a direct edit. These checks covered schema and dispatch. Direct datastore-to-EEPROM editing requires an implementation that connects configuration edits to the existing write guard and transaction handling. [Requirements matrix](requirements-matrix.md)

## Direct datastore register editing in the writable emulator

- Added canonical `cmis-page/value/value-data` edits for the two-byte range at offset 128 in both banks of B0h. An existing delegation and the operator role are required for a write. Preparation closes the slot gate. Commit verifies the prepared bytes, and confirmed abort restores the previous bytes on the same insertion. Uncertain outcomes keep the grant suspended.
- The Pi passed 12 unit, 55 integration, five Go and YANG checks. The NETCONF adapter test confirmed commit, abort and record deletion. The RESTCONF bridge test used real isolated Redis and the pinned Platform API and confirmed commit, compensation after a WATCH conflict, and both-bank return. [Test results](test-results.md#direct-datastore-register-edit-checkpoint)
- The operator rebuilt the RESTCONF images on the Pi and passed both live datastore checks and both writable RPC regressions. Each wire client created and updated both configured bank values, confirmed the separate EEPROM read-back, and observed restoration and edit denial after revocation. Matched all seven Docker files and the executable source checksums. [Wire results](test-results.md#direct-datastore-register-edit-checkpoint)

## Two-port alias and Platform API range checkpoint

- The Pi verified the whole-image write matrix for both slots and both banks and rejected five altered synthetic profiles before the pinned writer. All 12 unit, 57 integration and five Go checks passed, along with YANG validation.
- Verified the NETCONF adapter's two-slot rollback with a shared alias. A confirmed abort restored all four prior values and kept both grants. Committed return restored all four defaults.
- Both isolated wire checks passed. NETCONF verified a grouped two-slot transaction and RESTCONF verified isolation between the per-port edits after an abort and a committed return. Both denied a conflicting alias grant and its writes, and restored all four bank values. [Test evidence](test-results.md#two-port-alias-and-platform-range-checkpoint)

## Return under continuous operator load

- Two clients continued ordinary reads and writes to a verified virtual slot on the Pi while the administrator revoked the grant. The reserved Unix socket completed return in 3.0, 4.3 and 4.5 ms across three trials. Each trial denied 24 writes started after return, issued zero subsequent Platform API writes and verified both restored banks.
- All three component runs passed 12 unit tests, 58 integration tests, five Go checks and YANG validation. The combined Docker run passed all seven cases. The HTTPS return took 137.4 ms. All 14 writes started after return were denied, 16 reads succeeded and the Platform API saw zero further writes. The recovery and security gaps remain in the acceptance review. [Test evidence](test-results.md#return-under-continuous-operator-load) · [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## NETCONF recovery during bank restoration

- Exercised real NETCONF policy removal on the Pi with test-only controller termination after verified restoration of bank 0, after bank 1 and immediately after the Sysrepo commit. The supervisor reopened the same virtual fixture in all three cases.
- Before commit, `running` retained the grant and the replacement suspended it. The retry after bank 0 wrote only bank 1. The retry after bank 1 made no write. A committed removal stayed committed, and startup verified both defaults without replay. [NETCONF recovery results](test-results.md#netconf-recovery-during-bank-restoration)
- The restoration restart and four NETCONF and RESTCONF restart and direct-edit Docker checks passed. Pi component verification passed 12 unit tests, 58 integration tests, five Go checks and YANG validation. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## Grouped NETCONF return during controller restart

- Added a two-slot variant of the authenticated NETCONF restoration check for `Ethernet0` and `Ethernet4`. The client compares both `running` entries and all four banks, and checks the slot and offset of every restoration write. The three interruption points are after both banks of slot 1, after bank 0 of slot 2, and in the Sysrepo DONE callback before publication.
- The Pi passed all three interruption cases. Both slots denied writes after restart. The two pre-commit retries touched only the pending banks of the second slot, with two writes and one write respectively. The committed removal stayed in effect with zero additional writes. All four banks finished at the host defaults. [Grouped restart results](test-results.md#grouped-netconf-return-during-controller-restart)
- The Pi passed the grouped restart and all three wire regressions, 12 unit tests, 58 integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the reported checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## NETCONF direct register edit during controller restart

- The Pi passed three controller exits during a direct B0h bank 0 edit. `running` kept the previous value until Sysrepo committed. The EEPROM kept the value already applied when the worker exited. Start-up issued no write and the retained grant was suspended for direct edits and RPC writes on both banks. Administrative return restored both defaults. [Direct edit recovery](test-results.md#netconf-direct-register-edit-during-controller-restart)
- Three wire regressions, 12 unit tests, 58 integration tests, five Go checks and YANG validation passed. All six wire artifacts matched the Pi checksums.

## RESTCONF direct register edit during controller restart

- Added the HTTPS restart check for a direct B0h bank 0 edit. It exercises controller exit before the Platform API call, after verified read-back, and after Redis EXEC before the bridge reply. The client checks the HTTP response, the saved register values, the virtual EEPROM, and administrative return.
- All three interruptions returned HTTP 502. The read-back stop left the prior CONFIG_DB value and the requested EEPROM value. After EXEC both held the requested value. Startup issued no write, both banks denied direct edits and RPC writes, and administrative return restored both defaults. [RESTCONF recovery results](test-results.md#restconf-direct-register-edit-during-controller-restart)
- The new HTTPS check and three wire regressions passed. The Pi also passed 12 unit tests, 58 integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the reported checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## Bank restoration failure over NETCONF and RESTCONF

- The Pi passed both failure positions over each protocol. The test forced the verified virtual writer to return `False` once without changing the selected bank. NETCONF returned an RPC error and RESTCONF returned HTTP 502. The retained grant stayed suspended and both banks denied operator and guarded host writes.
- Administrative retry wrote both banks after a bank 0 failure and only bank 1 after a bank 1 failure. Both banks held their defaults before guarded host writes resumed. [Bank restoration failure results](test-results.md#bank-restoration-failure-over-netconf-and-restconf)
- Both failure suites and the three Docker regressions passed, along with 12 unit tests, 58 integration tests, five Go checks and YANG validation. All seven wire artifacts matched the recorded checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## Repeated failures and partial writes during bank restoration

- Both wire protocols passed two consecutive returns with a no-effect writer failure, and a return that wrote the first byte before reporting failure, at each of the two banks. After every failed edit the retained grant stayed suspended and writes to both banks were denied. The successful retry restored only the banks still different from their defaults. [Repeated failures and partial writes](test-results.md#repeated-failures-and-partial-writes-during-bank-restoration)
- Both expanded checks and three Docker regressions passed, along with 12 unit tests, 58 integration tests, five Go checks and YANG validation. All seven wire artifacts matched the recorded checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## NETCONF frontend loss during a failed return

- Added an isolated wire test that stops Netopeer2 after a one-byte effect and failure on bank 1, before the control worker returns the edit error. The test reconnects and checks the retained grant, denied writes, unchanged controller and xcvrd processes, and the exact bank restored on retry.
- The first wire run reached the recovery assertions and failed when the client tried to close the interrupted sessions. Fixed the test teardown and reran on the Pi. Reconnection retained the suspended grant and partial bank value without another write. The administrator restored bank 1 with one call, and both guarded host probes succeeded. [Combined fault results](test-results.md#netconf-frontend-loss-during-a-failed-return)
- The corrected check and all three wire regressions passed. The Pi also passed 12 unit tests, 58 integration tests, five Go checks and YANG validation. All six wire artifacts from each run matched their checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## RESTCONF frontend loss during a failed return

- The Pi stopped the disposable HTTPS frontend after a partial bank 1 restoration failed and before the management reply. The replacement retained the Redis row and the partial EEPROM value, denied writes to both banks, and issued no Platform API writes on reconnect. The explicit retry advanced the revision once, removed the grant and restored bank 1 with one call. Controller, xcvrd and Redis identities were retained. [RESTCONF combined fault results](test-results.md#restconf-frontend-loss-during-a-failed-return)
- The new check and all three wire regressions passed. The Pi also passed 12 unit tests, 58 integration tests, five Go checks and YANG validation. All six wire artifacts matched their checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## NETCONF grouped grant with a second-slot preparation failure

- The Pi passed F01 with one authenticated grouped NETCONF edit. The first slot recorded its prospective owner, then the test hook failed the second slot's record while both host gates were closed. Neither grant reached `running`. Both host gates recovered, the four bank values stayed at their defaults, and the controller issued zero Platform API writes during the failed addition and operator denials. A fresh grouped addition and return succeeded. [Grouped preparation failure results](test-results.md#netconf-grouped-grant-with-a-second-slot-preparation-failure)
- The new check and all three multiport wire regressions passed. The Pi also passed 12 unit tests, 58 integration tests, five Go checks and YANG validation. All six wire artifacts matched their checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## NETCONF grouped grant eligibility and host readiness

- Extended the grouped addition test to simulate ineligibility and host readiness failure on the second virtual slot, and to send a mixed B0h and CDB 9Fh candidate. The checks record the host gate transitions, running policy, both banks on both slots and controller write counts. The existing delegation record failure remains in the wire run.
- The expanded check passed all four rejections over authenticated NETCONF. Ineligibility and the CDB candidate left both host gates unchanged. The readiness failure closed and restored only the first gate. Neither grant persisted in any case. Controller writes were zero, all host probes succeeded and the valid grouped retry and return passed. [Grouped admission results](test-results.md#netconf-grouped-grant-eligibility-and-host-readiness)
- All three wire regressions and 12 unit tests, 58 integration tests, five Go checks and YANG validation passed. All six wire artifacts matched the reported checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## RESTCONF return under load across aliases and slots

- Added three bounded HTTPS trials with the same-slot names `Ethernet0` and `Ethernet1` and the separate `Ethernet4` slot, using both banks on each. The test alternates which name owns the revoked grant and checks the physical writer's slot records after return.
- All three Pi trials passed. Administrative return took 120.7–122.1 ms. In each trial, both names for the returned slot denied five writes each, with zero additional Platform API writes to that slot. The still-delegated slot accepted five writes and reached both banks. [Multiport load results](test-results.md#restconf-return-under-load-across-aliases-and-slots)
- The three wire regressions passed, along with 12 unit tests, 58 integration tests, five Go checks and YANG validation. All six wire artifacts matched the recorded checksums. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)

## NETCONF return under load across aliases and slots

- Reused the two-slot RESTCONF schedule for NETCONF over authenticated SSH. Three operator sessions alternate reads and writes on `Ethernet0`, `Ethernet1` and `Ethernet4`. The check compares both names for the returned slot, both banks of the still-delegated peer and Platform API writes after the acknowledgement.
- The staged Pi source passed 12 unit tests, 58 integration tests, five Go checks and YANG validation without skips. The NETCONF load case and three wire regressions await an interactive Docker run. [Remaining acceptance work](level4-acceptance.md#remaining-acceptance-work)
