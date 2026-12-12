# Level 3 detailed design for SONiC integration

Design revision dated 2026-12-12. Scope is a single ASIC, Revision 04, and a PoC that runs without physical hardware. The design follows [requirements §§6–9, 14, and 17](../prompt.md) and the [implementation plan](implementation-plan.md). Target sources and integration points are pinned in the [upstream analysis](upstream-analysis.md).

## 1. Acceptance and scope

Level 3 demonstrates that an external client can read CMIS data from a virtual module through the actual SONiC Platform API while SONiC continues to monitor and manage that module. Start with NETCONF, which was verified on the Pi. SONiC RESTCONF is also a Phase 3 implementation and evaluation target with its own reported results.

| Criterion | Required evidence |
|---|---|
| Level 2 regression | Rerun the 20 existing local tests, five standalone NETCONF scenarios, and three failure scenarios. Verify both banks, permissions, and return to host control. |
| Platform API | Use one request ID to trace cmis-read from the server, the resolved physical index, the loaded SONiC class and revision, EEPROM arguments, known fixture values, and the RPC response. |
| Environment and coexistence | Run real xcvrd in SONiC-VS or a compatible environment. Observe monitoring and control of the same virtual SFP, concurrent reads, and monitoring recovery after removal and reinsertion. |
| Reproducibility | Pin image digests, commits, patches, initial data, setup, execution, and teardown, then rerun in a fresh environment. |

Passing all four criteria satisfies [Level 3 in requirements §17](../prompt.md). Keep the required external write and control handover demonstrations on the Level 2 mock path. The SONiC path demonstrates verified safe reads. Report the protocol entry point, the boundary between emulation and the real API, and the extent of xcvrd coordination. Report RESTCONF registration, write delegation with real xcvrd, and physical hardware support only when verified.

## 2. Design carried forward from Level 2

In real Sysrepo, subscribing to the augmented ietf-interfaces module delivered change notifications. An injected bank 1 restore failure during return left delegation in running while closing effective permissions on both banks. Retrying deletion restored both banks. Use that behavior as the basis for reconciling configuration and effective access in Level 3. [Test results](test-results.md)

- Keep the two Revision 04 modules and the deviation, the admin and operator roles, Base64 at the protocol boundary, and the RPC names and statuses. Configuration reads return committed values. The service checks generation, range, and permissions again immediately before transfer.
- Each process owns one backend and one configuration path. Select `mock` or `sonic` explicitly at startup. If SONiC startup fails, stop and record the reason so the test reflects the selected backend.
- In addition to Level 2 failure tests, handle a module replacement after multiple ports have been prepared and lost commit notifications. Retain reservation tracking if finalization fails so remaining slots can recover.

## 3. Runtime and rollout order

```mermaid
flowchart LR
    C[External client] --> N[Netopeer2 / Sysrepo]
    C --> R[SONiC RESTCONF / translib]
    N --> A[Python subscriber adapter]
    R --> G[Go integration]
    A --> S[CMIS Control Service]
    G -->|Unix socket| S
    S --> B[SonicBackend]
    B --> P[SONiC Platform API]
    X[xcvrd / pmon] --> P
    P --> V[Shared virtual SFP and EEPROM]
    X --> D[STATE_DB]
```

Select the protocol path per test setup. Prefer running the Python subscriber adapter and service in one process as in Level 2. If SONiC dependencies or ABIs conflict, use the local transport from the Go path. Participating processes use the same physical index, EEPROM, and lock file.

1. **Verify on ARM64 first.** Run Python, pyang, and standalone NETCONF regression tests in an isolated container on the Pi. If the pinned platform-common source loads, test address conversion and reads from a virtual file.
2. **Select SONiC-VS.** Prefer a prebuilt 202605 VS image. Record its source, digest, OS, architecture, Python, installed packages, containers, and daemons. Check CONFIG_DB, STATE_DB, pmon, xcvrd, and the Platform API. Run x86-64 components in isolated Linux. Use test containers and databases dedicated to this work.
3. **Choose a compatibility environment when needed.** If the VS image is unavailable or lacks required services, use matching SONiC packages, swsscommon, standalone Redis, real xcvrd, and a virtual platform. If real xcvrd cannot start, report API-only verification and record missing packages or capabilities.
4. **Management Framework.** Check §8 using an available image. Start with changed Go packages, model generation, and test additions to an existing image. A full build is optional for those initial checks.

## 4. Files and responsibilities

| Target | Implementation |
|---|---|
| src/cmis_control/backends/sonic.py (new) | Implements CmisBackend. Manages handles keyed by physical index and insertion generation, capabilities, safe regions, deadline-bound reads, and error mapping. Loads SONiC dependencies at startup. |
| integration/sonic/ (new) | Gets Platform and Chassis, maps ports and tracks changes, registers virtual SFPs, provides interprocess locking, checks the environment, and supplies test patches. Include the baseline commit and apply and restore procedures for each target. |
| src/cmis_control/service.py and locking.py | Share admission, update flags, generation rechecks, and transfer serialization. Do capability lookup that waits for I/O outside the short state lock. Recheck the startup profile before transfer. |
| src/cmis_control/transactions.py and handover.py | Support prepare, commit, and abort for read-only configuration. Limit mock-specific memory compensation to paths that support delegation. |
| integration/yang_server/adapter.py | Select service at startup, match actual ports to YANG interfaces, manage reservations on notification failure, and propagate authenticated identity. Mock host probes run with the mock only. |
| integration/sonic/restconf/ (new) | Connect Go model registration, RPCs, and configuration. Save upstream changes in patches per target. |
| examples/, tests/integration/, and scripts/ | Provide a read-only client, concurrency and insertion tests, log verification, setup, and teardown. Run the five existing scenarios with the mock. |

### Configuration transaction changes

The existing PolicyTransactions expects a host and calls snapshot with an empty target set. Adapter.change also removes a reservation from pending before finish. Make the following changes before connecting SONiC. [PolicyTransactions](../src/cmis_control/transactions.py) · [Adapter.change](../integration/yang_server/adapter.py)

1. Validate the whole candidate and reject nonempty SONiC write lists during configuration. If running still contains delegation, keep admission closed and require an admin to remove the stale configuration. Allow changes to default-policy and the read list.
2. Reserve the old Policy, insertion generation, and configuration generation per slot. Read-only mode skips register snapshots and restores only the old Policy on ABORT. Make policy compensation independent of `memory is not None`. Deny external reads during a reservation.
3. On DONE, check all target generations and remove pending after every target commits. Process duplicate notifications idempotently. If a deadline or replacement leaves an unknown outcome, close the affected targets and reconcile with running outside the callback. Revalidate committed read settings for the current generation and discard old snapshots and delegation. If reconciliation fails, log target, reason, and request ID. Recovery requires matching state after reinitialization.
4. Keep ERROR on mock restoration failure. Blindly applying older running configuration could reopen external writes. Require the existing recovery test that retries deletion as a regression test.

## 5. Port resolution and Platform API

### 5.1 Identification and capabilities

- Use the CONFIG_DB PORT data consumed by xcvrd's `port_event_helper.get_port_mapping(namespaces)`. Support registered logical front-panel names for one ASIC. Resolve physical indexes through PORT. Return UNKNOWN_INTERFACE for numeric strings and unknown names. Explicitly reject configurations that resolve to multiple physical indexes.
- Pass the unique result of `PortMapping.logical_port_name_to_physical_port_list(name)` to `platform.get_chassis().get_sfp(index)`. For breakout, keep Policy and rate limits per logical name and share locks and insertion generation on the physical connector. Record evidence that the service and xcvrd resolved the same index.
- At insertion, check get_presence, get_xcvr_api, the CMIS API class, and get_cmis_rev. If a supported revision is valid, report cmis-enabled=true and the revision string. Report false and omit revision for absent or unsupported modules. Treat identification I/O failure and initialization in progress as temporary errors and suppress stale revisions.
- Serve info, region, and pages from the capability cache keyed by insertion generation. On replacement, invalidate the cache and SFP reference, call remove_xcvr_api, and reacquire. Safe regions are the intersection of module capabilities and the test profile. Exclude unverified regions, NOS-read clear-on-read fields, selection registers, and CDB from the initial scope.

### 5.2 Read address conversion

External RPC offsets are absolute byte positions from 0 through 255. Use the existing Address type for type, length, the 127/128 boundary, and the upper limit of 255. Transfer only if every requested byte lies in a safe range. [Address](../src/cmis_control/backends/base.py)

| Region | Initial profile | Conversion and handling |
|---|---|---|
| Lower | Identifier and revision at 0–1, limited to approved test ranges. | Normalize page and bank to 0. In disabled mode, page allowlists confer no Lower Memory access. |
| Upper 00h–0Fh | Initially use a known value at offset 142 of 01h. Reserve 00h for side-effect testing. | Bank 0 only. Reject nonzero banks before conversion. |
| Upper 10h and higher | Explicitly configured virtual pages outside CDB. B0h offsets 128–131 are for testing. | Verify bank count and layout. Start with bank 0 and enable bank 1 after isolation testing. |
| Flat Memory | Limit to Lower Memory and verified 00h. | Deny Upper Memory from 01h onward and all nonzero Upper Memory banks. |

In the SONiC optoe path, call the pinned `CmisPage.linear_offset(page, bank, offset)` and pass the result to `sfp.read_eeprom(linear, size)`. Reject unsupported banks in the service before the conversion can normalize them to zero. The table lists expected offsets derived from the source. Region policy determines which addresses are usable. [Conversion analysis](upstream-analysis.md)

| Page | Bank | Offset (decimal) | SONiC linear offset | xcvr-emu to_linear offset |
|---|---:|---:|---:|---:|
| 00h | 0 | 1 | 1 | 1 |
| 00h | 0 | 128 | 128 | 128 |
| 01h | 0 | 142 | 270 | 270 |
| 10h | 0 | 128 | 2176 | 2176 |
| 10h | 1 | 128 | 34944 | 30976 |
| B0h | 0 | 128 | 22656 | 22656 |
| B0h | 1 | 128 | 55424 | 51456 |

**Bank layout.** SONiC uses 256 pages per bank. The xcvr-emu optoe helper uses a different layout. Keep linear offsets specific to each implementation. Pass structured `index, bank, page, offset, length` to xcvr-emu and build SONiC linear images from the tuple values. Before enabling bank 1, put distinct known values in both banks and at the offset an incorrect conversion would select. Match real API responses against independent expectations. Keep bank 1 closed if values diverge.

### 5.3 Transfer results and protected operations

| Event | Service result | Northbound handling |
|---|---|---|
| bytearray or bytes of the expected length | Normalize to bytes | Base64-encode cmis-read data at the boundary |
| Unknown name, invalid length, unsupported page or bank | UNKNOWN_INTERFACE, INVALID_RANGE, UNSUPPORTED_ADDRESS | Type or leafref validation, or an invalid-value equivalent |
| Absent, changed generation, None, short read, exception, or deadline | ABSENT, STALE_MODULE, IO_FAILURE, TIMEOUT | An operation-failed equivalent. Discard partial data. |
| Protected region, unsupported module, or insufficient permissions | FORBIDDEN, NOT_CMIS | Deny reads. Return not-permitted for accepted but prohibited write RPCs. |
| Rate limit | RATE_LIMIT | A resource-denied equivalent for reads. Record actual server responses. |

`writable_regions` is empty. Both service and backend deny external writes. Verify physical write_eeprom arguments and bool return behavior with test doubles only. A read of Upper 00h can call set_page0, so bind the PoC explicitly to virtual SFPs. Treat any write_eeprom call from an external test read as a failure and reevaluate the region. Keep physical sysfs, I²C devices, and unverified SFP implementations out of the test environment.

## 6. Virtual SFP and coexistence tests

### 6.1 Build a virtual SFP

1. Obtain the test port's SFP from the real VS Chassis. If unavailable, register a subclass of `SfpOptoeBase` in the test platform only. Virtualize get_eeprom_path, get_presence, and the insertion and removal event source. Use upstream read_eeprom and log its defining module and path.
2. Create one virtual EEPROM per physical index in a dedicated test directory. If using structured xcvr-emu reads, map the identifier, revision, capabilities, application, and initial DOM data to the SONiC layout. Supply explicit fictional data for undefined B0h and record its provenance. Record whether the image was generated statically or the emulator was connected live.
3. Point pmon and the service at the same virtual EEPROM during coexistence tests. Apply sensor changes and insertion and removal to the shared state and supply responses required by xcvrd transitions. If initial files are insufficient for CMIS initialization, use a virtual driver that connects to the xcvr-emu state machine using tuples. Verify genuine DB propagation from xcvrd.
4. Assign write permissions by role. Give the read service a read-only EEPROM view. Only test host management and scenario control can change virtual state. Use distinct initial monitoring values on B0h banks 0 and 1 and another known value on Ethernet4.

### 6.2 Locking, deadlines, and module events

- Verify the scope of reusable shared locking in the runtime environment. If unavailable, apply common locking to every virtual SFP client. On Linux, consider flock on a per-index file under a shared mount and test matching inodes across containers and waiting under contention. Accept coexistence only when the service and xcvrd both participate in the lock.
- Acquire manage for administrative changes, then in-process slot.io, then the shared lock for the physical index. Use slot.state briefly for generation checks and release it before waiting for locks or communication. Acquire the shared lock once at the outermost transfer in the virtual platform. Reentrant page checks in read_eeprom on the same thread must complete without deadlock. Protect selection, transfer, and any required restoration.
- Start with one second from admission for reads and three seconds for configuration changes, using remaining time from a monotonic clock. Limit each logical name to ten requests per second with burst 20. Synchronous I/O may outlast the deadline, so use one active worker per physical index. After a response deadline, deny new slot transfers until I/O completes and discard the late result. Preserve normal xcvrd control during lock contention.
- On removal, replacement, or port reassignment, close admission and advance insertion or mapping generation. Invalidate waiting requests and configuration reservations. Recheck generation and presence after the transfer. A quick removal and insertion can leave presence unchanged, so share a monotonic generation through the virtual event source. Reopen after reidentifying the module and reconciling configuration.

### 6.3 Observations

Before testing, record the monitoring interval, stable CMIS state, DOM fields, PID, and error counts. Apply known changes to monitored values such as temperature and verify propagation to STATE_DB. Observe at least three completed monitoring cycles during external reads. Use the actual configured period and allow at least three cycles if the default is 60 seconds. Evidence must show actual monitoring updates.

During the test, alternate B0h reads, introduce contention from an alias of the same physical index, run operations on a different index simultaneously, delay after selection, and trigger reinitialization through removal and insertion. Require at most one concurrent transfer under the shared lock, zero incorrect reads, zero externally initiated writes, zero missed monitoring cycles, and zero unexpected restarts. Measure monitoring interruption and recovery separately for intentional removal. Verify xcvrd application configuration and datapath initialization on the virtual module.

## 7. Failure consistency

| Failure | Expected behavior | Verification |
|---|---|---|
| A later subscriber rejects preparation of a two-port change | Restore both policies and invalidate older queued requests. | Send one edit-config and reject from the other subscriber. Reread configuration and both ports. |
| One module is replaced after prepare | Reject commit for the stale generation. Track remaining reservations and recover by reconciliation with committed configuration. | Replace at a synchronization point. Verify zero writes of old values to the replacement and admission recovery for both ports. |
| DONE notification is lost | Close affected targets while the outcome is unknown and reconcile with running. | Suppress notifications in the test and verify retry, duplication, and restart. |
| DB disconnection, SFP lookup failure, or worker delay | Return a reasoned error and suppress stale values. Recover after successful reacquisition. | Inject faults in isolation. Check other ports and confirm locks are released. |

## 8. SONiC RESTCONF and translib

- Resolve imports against the bundled ietf-interfaces revision 2018-02-20 and the two extracted modules. Generate with the deviation. Use the existing protocol examples to test the operations listing, state GET, allowlist PUT and DELETE with rereads, and POST for both RPCs. [Level 2 protocol examples](level2-design.md)
- Use the existing ACTION path for POST to operations. Trace CommonApp to CallRpcMethod and use existing transformer registration if it works. Otherwise register a Go app for only the two CMIS RPC paths. Keep parent ietf-interfaces dispatch intact.
- Propagate authenticated user and role from HTTP through translib to the service. Limit changes where identity is lost to CMIS processing. Reject user-supplied permissions in bodies or headers. Test unauthenticated denial, operator configuration denial, and admin external write denial.
- Use a dedicated Unix socket between Go and Python. Validate file ownership and peer credentials and send request ID, authenticated identity, operation, deadline, and typed input. Decode RPC binary at the boundary and use bytes within the service. Avoid synchronous calls from Python back to translib while writeMutex is held.
- Evaluate a dedicated CONFIG_DB table as the RESTCONF configuration source of truth. Key it by logical name and store the default policy, both page sets, and configuration revision. Participate in existing validation and DB transactions. After service prepare, call finish(commit=True) on DB success and abort on failure. Identify where actual commit completion can be reported. If it cannot be reported, close admission until the committed revision is reconciled. Configuration integration is accepted after this is verified.
- Correlate success, denial, and timeout by request ID. Match the effective permissions and transfer results for identical inputs under HTTP and NETCONF using each protocol's error representation. Keep JSON binary and full RPC bodies out of audit logs and check upstream payload logging.

## 9. Implementation order and acceptance tests

| Order | Test ID | Steps and acceptance criteria |
|---|---|---|
| 1 | L3-ENV | Check versions, dependencies, PORT mapping, SFP access, and xcvrd startup. Record the runtime and reproduce the five Level 2 scenarios and three failure tests. |
| 2 | L3-TXN | Prepare, commit, and abort without a host. Verify write-list denial, both policies, multiple ports, insertion and removal, and lost notifications as in §7. |
| 3 | L3-API | Compare the pinned converter to the table. Check incorrect offset detection, unsupported bank, short reads, None, exceptions, deadlines, protected regions, and zero external write calls. |
| 4 | L3-NC | Get the real port's revision and known values over NETCONF. Verify denial in disabled mode, permission after adding a read-list entry, and denial after deletion. Correlate with actual Platform API calls. |
| 5 | L3-COEX | Run §6 concurrency tests with real xcvrd. Verify monitoring updates, host control, reidentification after removal and reinsertion, and correct values on the same virtual SFP. |
| 6 | L3-REST | Evaluate model generation, authentication, state, configuration, RPCs, and DB failure recovery individually as in §8. Record target revisions and failure points if blocked. |
| 7 | L3-REPRO | Rerun startup through teardown in a new environment. Add commands, dependencies, measurements, logs, patches, and open checks to the test results and progress log. |

For each test, save inputs, expected and observed results, environment, and verdict. Verdicts are pass, fail, or unexecuted, with blockers recorded. Align the final report to the §1 criteria and RESTCONF results and identify outstanding paths.
