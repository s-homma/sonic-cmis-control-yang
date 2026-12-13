# Control handover and configuration transactions

Proposed Level 4 behavior for [Revision 04 §5](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04#section-5). The new states and records below are internal. The standard YANG tree stays unchanged.

## Invariants

- One page lease per physical insertion covers every bank. Per-interface policy and the granting logical name remain distinct. Ethernet0 and Ethernet1 may resolve to slot 1. Delegation via Ethernet0 suppresses host changes through either name. Ethernet1 gains no remote write permission. Reject a second owner, including a same-edit transfer between aliases. Require a completed revocation first.
- Remote writes require the intersection of a current committed write entry, matching effective lease, verified emulator capability, safe range, valid topology, healthy host and control path, and an open service. Host writes require a positive HOST record for that insertion. Default-policy changes never revoke a listed page. A write entry also permits safe reads under disabled. No list extends to Lower Memory.
- Restore the approved host settings across **both** banks before allowing normal host writes again. While either bank is unresolved, block the entire page. Standard management on other pages continues under the slot I/O lock.
- A failed or interrupted operation can reduce permissions independently of the desired datastore. Only a checked transition can enlarge them.

## Records and lock scope

Extend [Slot](../src/cmis_control/locking.py), [Lease](../src/cmis_control/handover.py) and [Reservation](../src/cmis_control/transactions.py) with the following data.

| Record | Required fields |
|---|---|
| Insertion | Fixture UUID, physical index, controller generation, EEPROM device and inode, mapping epoch, profile version. Keep the service generation monotonic too. |
| Lease | Insertion, page, granting name, owner, lease ID, configuration revision, approved host settings by bank, inhibit reason. |
| Ticket | Request ID, service epoch, name, insertion, slot revision, lease ID, admission time and absolute monotonic deadline. Immutable after capture. |
| Reservation | Transaction ID, source mode, participant set, old and candidate policies, prior leases, per-slot revisions, changed regions, provisional values needed for compensation and verified-bank bitmap. |
| Shared gate | Pre-created slot lock plus a separate atomically replaced record containing insertion, owner, service epoch, revision, transaction ID and decision reference. Only the service publishes grants. A host safety inhibit can only remove permission. |

Use Linux [flock](https://man7.org/linux/man-pages/man2/flock.2.html) on stable local files. Each independent entrant opens its own descriptor. Keep only same-thread, same-slot nesting for a single operation. Never replace a lock inode when updating a record. Release in finally. Verify the inode and observed contention from both processes before delegation. Inherited descriptors and a mount with different lock files invalidate this proof.

1. A configuration operation acquires slot.manage in ascending physical index order with one deadline. Validate the whole candidate, all aliases, capabilities and all restore regions before any mutation. Reject any protected page in a batch. Validate again after locking the target.
2. Under brief slot.state sections close admission, increment revision and mark the pending transaction on every participant **before** waiting for slot.io. Capture tickets at the first trusted dispatch, before scheduling, refresh or lock waits. Reject requests arriving while closed. Never reissue an old ticket after a revoke/add cycle. Bound queues and reserve capacity for management. The acceptance boundary is authenticated service ingress. Network bytes awaiting parsing have no lease.
3. Take slot.io, then perform the operation under VirtualPlatform.lock in the worker. In a batch, process one slot at a time in sorted order with all participants reserved. Never wait on another slot while holding a physical flock. Host and fixture operations take only their physical lock. No datastore I/O, callback waits or thread joins under flock or slot.state.
4. Recheck ticket, identity, inhibit, gate and deadline inside the worker immediately before applying data. A short slot.state critical section arbitrates cancellation versus claiming the transfer for the upstream call. A job still waiting for the worker or flock loses to closure. Once claimed, treat it as possibly applied, drain it and verify the actual value before restoration. Never equate a future timeout with cancellation. If the worker outlives slot.io, the pending record and the worker's flock still prevent reuse.
5. Leave no Python mutex or physical lock held between prepare and finish callbacks. Persist inhibition under flock before returning from prepare. Use the transaction ID and revision to reject overlapping edits and stale completions. Use deadline-bound acquisition in finish as well as prepare. On expiry preserve closure and schedule reconciliation.

## State transitions

The host gate is checked inside the final SFP writer under flock. Only ordinary B0h access is described here. The coordinator's restricted restore and compensation operations have separate permits.

| State | Ordinary host write | Remote write | Transition |
|---|---|---|---|
| HOST_CONTROLLED | Allowed within the profile | Denied | Valid addition freezes the gate and enters DELEGATING after earlier host I/O completes. |
| DELEGATING | Denied | Denied | Confirmed add enters REMOTE_CONTROLLED. Definite abort returns HOST after identity checks. |
| REMOTE_CONTROLLED | Denied | Granting name only | Deletion closes ingress and enters RESTORING. A policy-only edit freezes tickets while preserving the lease. |
| RESTORING | Denied | Denied | Confirmed return with all banks verified enters HOST. Clean abort can restore the previous remote values and lease. |
| ERROR or missing state | Denied | Denied | Reconcile from trusted records. Never infer ownership from presence or allowlist alone. |

### Delegation

1. Verify that B0h is present in the approved test profile, unused by ordinary xcvrd, noncritical and fully restorable. Require the live host handshake and shared lock proof. In the isolated API-only test use a dedicated fixture with no xcvrd and no external listener. Mark its evidence API-only.
2. Freeze host writes under the physical lock. Earlier host operations complete before the freeze. Later ones recheck the gate after waiting. Revalidate the fixed ranges. The initial local configuration is **00 01 at offsets 128–129 on each bank**. Allow an explicit host configuration per bank only if versioned for this insertion and validated against the profile. During delegation freeze changes to this host configuration. Reject missing values or a mismatch between current host settings and the approved values.
3. Record the complete restoration plan. Neither observation bytes 130–131 nor a whole-page snapshot can become the restore source. Release the lock with the host still blocked. Return prepared to the selected datastore.
4. On confirmed commit, verify every participating insertion, gate, candidate and revision. Publish the decision and lease, then reopen external admission. A successful datastore write alone grants nothing.

### Return and abort

```mermaid
sequenceDiagram
    participant D as Datastore adapter
    participant S as Service
    participant P as Locked virtual SFP
    participant H as xcvrd
    D->>S: Prepare deletion
    S->>S: Close ingress and invalidate old tickets
    S->>P: Drain, verify identity and save remote RW bytes
    H->>P: Normal B0h write
    P-->>H: Denied
    S->>P: Restore and verify banks 0 and 1
    alt Both verified
        S-->>D: Prepared, both writers still blocked
        alt Confirmed commit
            D->>S: Finish commit
            S->>P: Publish host ownership
        else Confirmed abort
            D->>S: Finish abort
            S->>P: Compensate and verify both remote values
            S->>S: Reopen prior lease with a new revision
        end
    else Any uncertain result
        S->>S: Keep ERROR for the whole page
        S-->>D: Fail and reconcile
    end
```

- Save pre-prepare **remote** bytes only to undo a successful provisional return. Keep these distinct from the **host** restore plan. In bank order read the two bytes, apply any necessary host value, read back exactly and record the verified result. Verify both banks again at finalization. A failed restore cannot be turned into an ordinary ABORT that reopens remote control.
- On definite abort of addition, remove the provisional lease without replaying EEPROM values. On definite abort of a successfully prepared deletion, compensate changed regions in reverse order on the original insertion, verify both banks and restore the old lease under a fresh revision. On mixed changes undo only prepared effects. If compensation, admission health or identity is uncertain, keep affected participants closed. Retry through [recovery](failure-recovery-design.md).
- For multiple slots, freeze every affected gate before provisional EEPROM changes. Persist prepared per-slot records and a single transaction decision in the private run directory. A host grant for a pending return is valid only when its referenced decision is final and committed. Similarly require a final abort for a reverted addition. Stage all per-slot records before atomically publishing the decision. Keep external admission closed until the entire set is checked. Any insertion change invalidates its record independently. Never roll back the slot revision.
- Validate all pages before preparing any. B0h is the only delegable page. Test B0h plus a protected page as a rejected batch, and two B0h slots for partial preparation. Use a synthetic multi-page unit double for rollback across pages without enabling another emulator page.

## Safety and topology

Allow trusted NOS emergency actions on protected standard controls independently of B0h ownership. A fixture-only intervention affecting B0h must first publish a persistent inhibit under the slot lock. A safety request preempts queued normal work, waits only for an indivisible transfer and bypasses ordinary policy. Record actor, reason, generation, prior lease, action and outcome. Keep remote access revoked even on failure. Never undo a safety setting automatically. Require safety clearance, reconciliation of approved local values, deletion of stale configuration and a fresh delegation. A blocked lock cannot justify unsynchronized EEPROM access. Report a failed safety operation immediately. No real emergency hardware action is part of this test. The standard intervention notification remains unimplemented.

For replacement, removal, port reassignment or breakout, the fixture controller closes admission and advances generation or mapping epoch under the shared protocol before publishing the event. Block affected slots in both the old and new maps. Invalidate cached APIs, pending work and leases. Recheck PORT membership and all aliases before reopening. A replacement gets its own profile and host settings. An old entry can be cleaned up without copying a single byte onto the new module. Uncoordinated topology changes suspend writes until reconciliation.
