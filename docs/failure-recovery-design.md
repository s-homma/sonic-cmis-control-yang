# Failure recovery for the Level 4 emulator

Design checkpoint, 2026-12-13. This extends the [handover state machine](control-handover-design.md). The table lists the target fault coverage. See the implemented follow-up and the test results for exercised cases. The unit of recovery is the physical insertion and the entire delegated page, including both banks.

## What survives a process failure

Keep a versioned record per transaction and per affected slot on the private shared run volume. Store the participant set, source mode, old and candidate policy digests, operation ID, insertion identity, revision, host plan, protected compensation bytes, intent, bank progress and decision. Exclude register bytes from general logs. Write a temporary file, sync it, atomically replace the record and sync the directory. Keep the flock inode separate. Write failure closes admission. A lost volume requires a new test environment.

| Durable point | Action permitted next | Meaning after a crash |
|---|---|---|
| RESERVED with gate closed | Capture validated preimages and record the plan | No new ordinary host or remote write. Inspect the participant set. |
| APPLYING with purpose, address and intended bytes | Issue one upstream call | Effect unknown even if no progress bit was set. |
| VERIFIED for a range | Advance to next range or complete transfer | Re-read before relying on it after restart. |
| PREPARED with prior and candidate digests | Await the authoritative transaction decision | Hold both writers closed. A timeout is no decision. |
| Final group decision with matching slot records | Publish effective access after all checks | Recheck identity, source and safety state. Never load an old remote permit into a new process. |

For a normal remote RPC record APPLYING before the final permission check and VERIFIED after safe read-back. A cancelled, provably unissued request can be marked cancelled. If the worker is still running, set a separate in-memory inhibit and retain its pending record. A timeout handler must not race the worker to replace a record. A late success cannot clear the inhibit. After process death, an incomplete record or a new process epoch forces recovery.

## Reconciliation procedure

1. Start with external transfers closed. Acquire the fixture controller lock, generate a service epoch and invalidate all old tickets. Check that the old worker has terminated or released the physical lock. Do not break locks or delete lock files. If any participant is missing, leave the transaction suspended.
2. Read the selected datastore outside the physical lock. For Redis compare every affected alias, PORT mapping, revision, transaction ID and full policy. On WATCH conflict discard the proposed edit and inspect the winner. On a connection loss around EXEC inspect the stored transaction ID before choosing a branch. A stale cached policy never proves commit.
3. For Sysrepo obtain running from a separate session with the interfaces module locked outside notification callbacks. Compare all participants to the old and candidate digests. Reuse the five-second pending threshold to start reconciliation. A lost DONE or ABORT requires an unambiguous decision. An unrelated later edit, identical digests with ambiguous effects or a partial match leaves the transaction closed. Never wait for the module lock from CHANGE.
4. Under the slot lock re-probe identity, topology, host participation, safety inhibit and the approved two-bank ranges. Compare actual bytes with prior, intended and host values. Discard old permits and compensation for a different insertion. Never write an old value to a new module. Record discrepancies without publishing grants.
5. Apply the decision table. Verify both banks under the same lock. Recheck that policy and identity did not change before final publication. Clear a pending record only after the whole group finishes. A duplicate completion for an already finalized transaction is harmless. A stale completion cannot release a later reservation.

| Evidence | Recovery decision |
|---|---|
| Explicit ABORT, same live epoch, unchanged insertion and clean provisional effects | Undo only prepared effects as specified in [handover](control-handover-design.md). Reopen a prior lease only after both banks and the unchanged committed policy are confirmed. |
| Confirmed removal, same insertion, verified host plan | Verify both banks, finish any missing host restoration under a recovery permit and release the host after group commit. |
| ERROR during return, original delegation still configured | Reject both writers. Permit an administrator to retry deletion. Compare both banks, repair only differing approved bytes, verify both and commit. Never restore remote access on the failed edit's ABORT. |
| Unknown remote write, restart with retained grant, or communication failure during a write | Record observed bytes and outcome, quarantine the lease and require administrative return. Do not replay the RPC. Delete the stale entry, verify host settings and require a fresh addition. |
| Missing or changed insertion, incompatible profile or mapping | Retire old data. Remove stale desired entries without EEPROM I/O. Establish a new identity and independently verified host state before allowing fresh delegation. |
| Missing journal with existing fixture, unsafe values, contradictory evidence or failed compensation | Keep ERROR. Allow diagnostic inspection by the harness. Reinitialize a disposable fixture if a trusted recovery plan cannot be established. |

Retain the read-only startup behavior in Level 3. In emulator mode expose a restricted recovery path for authenticated policy inspection and deletion even when normal admission is closed. A policy GET shows desired state. Report effective closure in the audit and test harness. There is no extra Revision 04 leaf.

## Fault injection and acceptance

Use deterministic barriers at enqueue, final check, upstream entry, return, each bank verification, EXEC and notification delivery. Use a second process for flock and crash tests. Save the event sequence, request IDs, insertion, policy digest, gate decisions, upstream call counts and independent bank observations for every run.

| ID | Injection | Required observation |
|---|---|---|
| F01 | Fail eligibility, suppression or preparation of the second slot | No partial grants. Release only confirmed unchanged host gates. Reject a mixed B0h/CDB candidate before mutation. |
| F02 | Queue writes on an alias and the owner, revoke and immediately re-add | Every old ticket is rejected without an upstream write. Drain a previously claimed write before restoration. |
| F03 | Abort addition or removal, duplicate ABORT, lose DONE, fail compensation | Confirm running and both values. Compensate once or stay closed across all affected slots. |
| F04 | Fail bank 0, then in a separate run fail bank 1 after bank 0 succeeds | Both writers blocked on both banks. Retry deletion only after inspection. Verify both defaults and host resumption. |
| F05 | False, None, unexpected count, partial file effect, exception, delayed return or timeout | Never report success. Distinguish pre-call denial from possible effect. No automatic remote retry. |
| F06 | Kill service after intent, during a write, after either bank or while holding flock | New process can eventually acquire the same lock. No automatic delegation from running or Redis. Verify unknown-effect recovery. |
| F07 | Restart xcvrd, rest_server and Netopeer2 independently | Detect lost readiness, invalidate pending tickets, reject writes until reauthenticated, reconnected and reconciled. Verify xcvrd gate and monitoring again. |
| F08 | Lose Redis before and after EXEC, force WATCH conflict, break the bridge before dispatch and after mutation | No false commit acknowledgment or replay. Check authoritative state and isolate affected slots. |
| F09 | Remove while delegated, replace while queued or prepared, fast same-serial reinsertion, change breakout aliases | Old API objects, permits, gates and restore data fail identity checks. Zero writes to the replacement from stale work. |
| F10 | Hold the slot lock past deadline, terminate a holder, remove or corrupt the gate, inject safety action | No unsynchronized fallback, no automatic safety undo. Other slots continue where healthy. |
| F11 | Second authority, altered topology, participant crash during group publication | Reject second owner. No grant from a partial decision. A fresh run cannot adopt an old fixture. |

A failure test passes only when both containment and the specified recovery or persistent denial are observed. Check blocked writes by value **and** invocation count. Keep injected failures separate from unexpected failures.

## Implemented follow-up

The supervisor retains the tmpfs fixture and insertion inventory across control-worker replacement. It keeps the fixture directory private. The next worker takes the original controller flock, checks the recorded authority, blocks the slot gates and reads committed Redis or Sysrepo policy. A controller from another protocol cannot take over the same fixture.

Per-slot delegation records identify which unchanged insertion can be restored. The mutation record captures the latest addressed bytes and whether the writer reached verified read-back. These records live on the private fixture and contain no credentials. Recovery never replays any recorded request. It uses only the fixed two-bank host restore plan. With a retained grant the controller constructs an error lease and keeps both writers closed. After authoritative removal it restores and verifies the same insertion. A stale grant without matching provenance can be removed without writing to a replacement whose host settings verify. Missing or unsafe evidence keeps access closed.

For F03 the ARM64 emulator rejected prepared additions and removals over both authenticated protocols. A late Sysrepo subscriber forced ABORT after NETCONF preparation. A Redis WATCH conflict rejected the corresponding RESTCONF edit before commit. Each confirmed rejection kept the running policy unchanged. Aborted removal used two writes to prepare the host return and two writes to compensate it. Both banks retained their earlier values and the original grant remained usable. [Protocol parity results](test-results.md#netconf-and-restconf-policy-commit-and-abort)

The Pi exercised controller kill and recovery over both protocols and killed a process between the Platform API write and read-back while it held the slot lock. Process exit released the original lock. The recovered controller observed the applied value and blocked new writes until the administrator returned control. Restart recovery is scoped to a surviving supervisor and tmpfs. It depends on the verified fixture identity and does not recover a destroyed volume. See the [follow-up results](test-results.md#level-4-restart-and-security-follow-up).

The F06 restoration follow-up stopped the controller after verified bank 0 and verified bank 1, while the physical slot remained locked. Both stops preceded the CONFIG_DB policy deletion. Each restart reacquired the lock, kept the prior configured grant suspended and issued no write during startup. The administrator retried deletion. The retry wrote only the remaining dirty bank after the bank 0 stop and issued no EEPROM write after the bank 1 stop. A third stop followed a committed policy deletion and preceded host gate publication. Recovery verified the two already restored banks and returned host access without an additional EEPROM write. [Bank restoration results](test-results.md#controller-death-during-bank-restoration)

The F07 runtime checks exercised independent Netopeer2 and RESTCONF frontend replacement and combined xcvrd and controller replacement. Both frontend replacements suspended writes on both banks until administrative return. A separate run killed only xcvrd and held the original controller alive long enough for it to reject writes to both banks without a Platform API write. After the test released the supervisor, regular recovery replaced xcvrd and the controller, and three fresh DOM values reached STATE_DB. Recovery with the original controller kept in service and transport and topology interleavings remain open. [Pi restart results](test-results.md#pi-restart-verification-2026-12-13) · [xcvrd loss results](test-results.md#xcvrd-loss-with-the-original-controller)

For F08 the writable RESTCONF requester checks the Unix peer before dispatch and again at the final software gate before the Platform API write. If the bridge cannot deliver a success response after a write or policy edit, it suspends the affected slot. The request is never replayed by the controller. The Pi verified zero writes before the final gate and one applied write after a response was lost. Both banks closed while another slot remained available. The F09 reinsertion test also verified that the same serial and revision cannot revive stale authority or cause a restoration write to a replacement insertion. [Bridge and insertion results](test-results.md#unix-bridge-disconnect-and-insertion-isolation)

For F09 the RESTCONF breakout scenario changed CONFIG_DB to replace one logical name with two names sharing the same virtual physical index. The original name and both new names denied writes. Reverting the mapping kept the earlier grant suspended until administrative return. The test observed zero extra Platform API writes and verified both unchanged values before return. [Virtual breakout results](test-results.md#virtual-breakout-topology-change)

The in-flight test changed the mapping or lane split before the last Platform API admission check and after the writer reached the pinned virtual insertion. The final guard compares the complete isolated CONFIG_DB port mapping with the fixture baseline. Redis WATCH also detects edits to the baseline rows that are reverted while those rows are watched. A detected change before the call denies the write. A change detected at completion yields an uncertain result and suspends the grant. Both banks require administrative return after the topology is restored. Redis and EEPROM operations have independent commit points, so a change after the final check can leave one write applied to the original insertion. Full SONiC-VS topology and lane behavior remain open. [In-flight port topology results](test-results.md#in-flight-port-topology-changes)

In the later F07 test the supervisor replaced xcvrd and preserved the existing controller PID. Before any mutation the controller verifies the private readiness socket, the new host identity and the physical slot lock. The first observed replacement suspends all previously active grants. The check at the final write gate remains tied to the host that admitted the operation. The NETCONF TCP and RESTCONF HTTPS checks separately observed no mutation after an early disconnect and one mutation if disconnect followed verified read-back. Recovery kept the controller in service and required an explicit administrative return. [Independent recovery results](test-results.md#independent-host-recovery-and-netconf-tcp-disconnect)
