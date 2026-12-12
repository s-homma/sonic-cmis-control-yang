# Level 1 detailed design for the CMIS Control Service and mock

This design covers [Phase 1 of the implementation plan](implementation-plan.md) and [requirements §§6–12 and 17](../prompt.md). The pytest acceptance scenario shows that a Python caller can modify Ethernet0's fictional DSP settings only during delegation and that all banks return to the host settings when control is returned.

## 1. Runtime and responsibilities

Create one service in a single Python process. Callers and the Mock Host Manager share the same module registry. Each test creates a new service and keeps configuration and memory in process. The mock has no device access path.

| Under src/cmis_control/ | Responsibility |
|---|---|
| service.py | Runs authorization, input validation, rate limiting, locking, policy evaluation, transfer, result mapping, and auditing in order. DSP values are opaque. |
| policy.py | Defines immutable Policy values, validates candidates, and determines access from region attributes and allowlists. Performs no I/O. |
| locking.py | Resolves logical names to physical slots and manages per-slot locks, generations, and admission. |
| handover.py | Reconciles policy changes and ownership, suppresses host writes, restores all banks, and keeps access closed after failures. |
| backends/base.py | Defines the Python Protocol for module information, supported regions, and deadline-bound transfers. |
| backends/mock.py | Stores memory, selected pages and banks, insertion and removal state, fault injection, and transfer history. |
| mock_host.py | Implements normal writes, suppression and resumption, storage and restoration of local settings, and safety interventions. |
| rate_limit.py, errors.py | Define rate limiting with a monotonic clock and the mapping from error reasons to write results. |

Level 2 adds authentication, XML/JSON, Base64 validation, and YANG configuration transactions. Level 3 verifies real Platform API addressing and interprocess exclusion. The offsets, time limits, and locks below are for the mock.

## 2. Python interface

The synchronous API is planned as follows. These internal types stay within Python. RPC arguments and defaults follow [Revision 04 §4.4](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04#section-4.4).

```python
class CmisControlService:
    def get_info(self, actor: Actor, interface: str) -> ModuleInfo: ...
    def get_policy(self, actor: Actor, interface: str) -> Policy: ...
    def set_policy(self, actor: Actor, interface: str, policy: Policy) -> None: ...
    def read(self, actor: Actor, interface: str, page: int, bank: int,
             offset: int, size: int = 1) -> bytes: ...
    def write(self, actor: Actor, interface: str, page: int, bank: int,
              offset: int, data: bytes) -> WriteStatus: ...
```

- Actor carries the trusted caller's principal ID and role. Admins can read and change configuration and retrieve module information. Operators can read configuration, retrieve module information, and issue reads and writes. Unknown roles are denied. Host operations and fault injection are restricted to the test environment.
- ModuleInfo contains present, cmis_enabled, and cmis_version. For absent and unsupported modules, enabled is false and version is None. An unknown logical name is an error.
- Policy is an immutable value with default_policy, read_pages, and write_pages. The initial value is read-only with two empty frozensets. set_policy replaces the whole policy for one logical name. Serialize changes by slot and calculate the difference against the current value after taking the lock. Reapplying the effective configuration has no side effects.
- Backend accepts a slot and insertion generation and provides module information, region attributes, read, and write. Pass an absolute deadline to each transfer. Reads must return the requested length and writes must complete in full. A short transfer is an I/O failure. Transfers have no automatic retries or read-back.
- Failed reads, queries, and configuration changes raise CmisError with a reason. Writes return the enum values below. Internal reasons are logged. Uncaught implementation errors fail the tests.

| Condition | WriteStatus | Example internal reasons |
|---|---|---|
| Full transfer completed | success | OK |
| Invalid type, length, or bounds, unknown port, or unsupported page or bank | invalid-params | INVALID_RANGE, UNKNOWN_INTERFACE, UNSUPPORTED_ADDRESS |
| Role, protected area, non-CMIS module, missing delegation, revoked access, or rate limit | not-permitted | FORBIDDEN, NOT_CMIS, REVOKED, RATE_LIMIT |
| Absent module, replacement, deadline, or failed transfer | io-error | ABSENT, STALE_MODULE, TIMEOUT, IO_FAILURE |

## 3. Mock memory layout

Assign Ethernet0 to slot 0 and Ethernet4 to slot 1. Both start inserted, support CMIS, and report test revision “5.0”. Map Ethernet1 to slot 0 only for alias concurrency tests. Each slot has 128 bytes for Lower Memory and 128 bytes for each supported (page, bank) pair. The mock array index for Upper Memory is offset − 128. All values below are fictional test data given in hexadecimal.

| Region | Bank | Absolute offset | Initial values and attributes |
|---|---|---|---|
| Shared Lower Memory | Shared | 00–7F | Defaults to 00 and read-only. Offset 08 is a NOS clear-on-read field initialized to A5. |
| Upper 00 | 0 | 80–FF | Offset 80 is 11. The rest are 00. NOS-managed read-only page. |
| Upper B0 | 0, 1 | 80–81 | DSP enable value and mode. Initially 00 01, read-write. |
| Upper B0 | 0, 1 | 82–83 | Virtual monitoring values. Bank 0 is 00 2A and bank 1 is 00 2B. Read-only. |
| Upper B0 | 0, 1 | 84–FF | Initially 00, read-only. |

The mock stores read-write regions as bytes. After an external read that includes offset 08 is denied, verify that the first host read returns A5 and the next returns 00. Non-destructive inspection for tests leaves transfer history and clear-on-read state intact.

## 4. Input and access evaluation

1. Validate the role and logical name. Page, bank, and offset are integers in 0–255, excluding Python bool. Length is an integer size or the length of bytes, in 1–128. Calculate the exclusive end as offset + length and require end ≤ 128 in Lower Memory and end ≤ 256 in Upper Memory.
2. External reads and writes share a token bucket per interface. Start with capacity 20, replenish 10 per second, and consume one per request. Serialize replenishment and consumption and cap the bucket at capacity. Deny excess requests immediately. Return of control and safety interventions are exempt.
3. Check module presence and support. For Lower Memory, validate the numeric ranges of page and bank without selecting them. Deny external writes and permit reads of safe ranges in read-only mode. In disabled mode, deny Lower Memory reads even with an allowlist entry.
4. For Upper Memory, check the supported page and bank pair and apply the attributes to every byte. Deny the whole write if any byte is read-only. Reject write-list entries for CDB pages 0x9F–0xAF, NOS-managed pages, and undefined pages. Read-list entries also require supported pages. If any candidate validation fails, retain the current policy.
5. Permit Upper Memory reads when the default is read-only or the page appears on either allowlist. A write requires a write-list entry, completed delegation to that logical name, shared mock locking, and a fully writable range. Delegation applies to the whole page across banks. A change to the default policy alone preserves existing delegation.

## 5. Ownership and locking

Policies are keyed by logical name. Ownership is keyed by physical slot and page, with the delegated logical name as owner. Deny a second delegation to an alias of the same physical page. Suppression of normal host writes covers all aliases and banks.

| Current state | Trigger and processing | Next state |
|---|---|---|
| HOST_CONTROLLED | Add B0. Save the host's writable settings for all banks and suppress normal writes. Publish ownership and configuration together after success. | REMOTE_CONTROLLED |
| HOST_CONTROLLED | Suppression failed. Undo partial suppression and retain the policy. | HOST_CONTROLLED, or ERROR if undo fails |
| REMOTE_CONTROLLED | Remove B0. Close admission, invalidate waiting requests, and wait for active transfers. | RESTORING |
| RESTORING | Restore 80–81 in each bank from the host snapshot and resume normal writes. | HOST_CONTROLLED |
| RESTORING | A restore, resumption, or wait fails. | ERROR. Stop external writes and normal host writes. |
| ERROR | An admin reapplies an empty write list. Retry restoration of all banks within the same insertion generation. | HOST_CONTROLLED on success, ERROR on failure |

Remove effective write access at the start of return. If restoration fails, return a configuration error and keep write access revoked. Reject new delegation until recovery. Update the stored local value only after a successful normal host write. For a safety intervention, invalidate external access, wait for active transfers, and prioritize the host safety settings. On success, store those settings as the new host values and return control to the host. On failure, enter ERROR.

### Handling concurrent operations

Each slot has an administration lock to serialize configuration changes, an I/O lock to serialize transfers, and a short-lived state lock. Release the state lock before waiting for another lock or for a delay. When multiple locks are needed, acquire them in the order administration, I/O, state. Normal external transfers take only the I/O and state locks.

1. At admission, record insertion and configuration generations under the state lock. Reject new external requests during changes. After taking the I/O lock, recheck both generations, access, and the deadline. Mark the transfer active under the same state lock. This marks the start of the transfer.
2. Select the page and bank and finish the transfer while holding the I/O lock. The host shares that lock and checks suppression after acquiring it. Clear the active record and release the lock in finally, including on exceptions.
3. Validate the candidate under the administration lock. Then close admission and advance the configuration generation under the state lock before taking the I/O lock. Active transfers can finish. Revalidation rejects older queued requests even if control is delegated again immediately after return. Reopen admission after the change subject to ERROR restrictions.
4. Serialize insertion, removal, and replacement with the administration lock. First advance the insertion generation and close admission under the state lock. The mock checks insertion generation again immediately before transfer side effects and updates memory in the same critical section. After I/O ends, discard old snapshots and owners, and reset the policies for all aliases. Prevent restoration of old settings onto a new module.
5. Initially allow one second from admission for a normal transfer and three seconds for the entire configuration operation. The mock truncates a delay that would exceed the remaining time and fails before side effects. Deadlines apply to the transfer itself, including writes. Tests can replace the clock and deadlines.

For each request, log the principal, role, logical name, physical slot, generation, operation, page, bank, range, result, reason, and elapsed time. Record before and after states for delegation, return, and safety intervention. Leave fields empty when invalid input prevented their resolution. Omit transfer payloads.

## 6. Implementation order and acceptance tests

Map each row to tests under tests/unit/. Use events to control pause points in concurrency tests, with bounded waits. Determine operation order from synchronization events.

| Order | Tests | Acceptance criteria |
|---|---|---|
| 1 | test_mock | Pages 00 and B0, banks 0 and 1, and slots 0 and 1 are independent. Information, insertion and removal, unsupported modules, and clear-on-read match the layout. |
| 2 | test_access | Omitted size, multibyte transfers, and one byte at 127 or 255 succeed. Reject boundary crossings, empty input, negative values, 256, bool, unknown names, and unsupported pairs. A two-byte write starting at 81 leaves the first byte intact. |
| 3 | test_policy | Exercise both defaults and all four allowlist membership combinations on B0. Deny unauthorized configuration, Lower Memory writes, reads covering 08, delegation of all 17 CDB pages, and writes without shared locking. Denied requests produce zero target transfers. |
| 4 | test_handover | Verify the scenario below, identical policy reapplication, suppression failure, second-bank restoration failure, denial during ERROR, restoration retry, and safety intervention. |
| 5 | test_concurrency | Pause after selection and introduce contention through an alias. Verify at most one concurrent transfer per slot and progress on an independent slot. Invalidate waiting requests after return and redelegation, a default policy change, and module replacement. |
| 6 | test_failures | The next request succeeds after an I/O exception, a missed deadline, and a short read. Freeze the clock, reject the 21st request, and admit one after 100 ms. Verify port independence and audit records for success, denial, and failure. |

**End-to-end test.** Read two bytes at B0, bank 0, offset 0x80 on Ethernet0. Verify that writing 01 03 is denied and the initial value 00 01 stays intact. An admin delegates B0 and an operator writes 01 03 and reads it back explicitly. Write a different value to bank 1 and verify that normal host writes are suppressed. Change the default to disabled and verify that delegation continues. After return, verify from the host that both banks are restored to 00 01, external reads and writes are denied, and normal host writes resume.

**Acceptance.** Run every test above, including the end-to-end scenario, on ARM64. Level 1 requires zero failed or unexecuted mandatory checks. The planned command is `python -m pytest tests/unit --cov=cmis_control --cov-report=term-missing`. The coverage target for major backends is at least 80%. Record the environment, commands, test counts, coverage, and open issues in the test results and progress log.
