# Architecture for Levels 4 and 5

Design, 2026-12-12. [Level 3](level3-design.md) remains the verified runtime. The [baseline](test-results.md#level-4-design-baseline) and [source audit](xcvrd-access-analysis.md) distinguish existing code from the proposed changes. The target is one SONiC 202605 ASIC, one administrative domain, and a disposable Linux emulator. Keep the [component pins](upstream-analysis.md), [Revision 04 originals](../yang/cmis-source.json) and existing deviation.

## One owner per fixture

```mermaid
flowchart TD
  C[Administrator or controller] -->|HTTPS| R[rest_server and translib]
  C -->|SSH| N[Netopeer2 and Sysrepo]
  R -->|Unix socket| B[Python bridge and CONFIG_DB adapter]
  N --> A[Python subscriber and running datastore]
  B --> S[One CMIS Control Service per fixture]
  A --> S
  S --> T[PolicyTransactions and page leases]
  S --> E[Emulator backend]
  T --> G[Host write gate and recovery record]
  X[xcvrd CMIS Manager and DOM] --> H[Host virtual SFP]
  X --> D[STATE_DB]
  H --> G
  E --> G
  G --> L[Shared physical slot lock and identity check]
  L --> P[SONiC SfpOptoeBase]
  P --> F[Private virtual EEPROM]
```

The diagram shows two alternative launches. A RESTCONF run uses CONFIG_DB 4 for policy and embeds the service in the bridge. A NETCONF run uses Sysrepo running for policy and embeds the service in the subscriber. Both can use Redis PORT for topology and STATE_DB for observation. The NETCONF run ignores CMIS_CONTROL in Redis. Neither mode mirrors writable policy to the other.

Acquire a lifetime exclusive nonblocking lock on one pre-created `controller.lock` in the fixture before loading policy or registering callbacks. Hold it through shutdown and worker drain. Refuse a second instance, including the same mode. Bind the chosen mode and fixture UUID at initialization. A mode switch requires a clean return to host ownership and a fresh isolated fixture and datastore. Never use a new control directory to manage old EEPROM files. Mount the same lock inodes in every participant. Use close-on-exec descriptors and start children before taking locks. Verify contention in a separate process.

| Data | Authority | Lifetime and consumers |
|---|---|---|
| Logical names, physical index and mapping epoch | Test topology controller, checked against CONFIG_DB PORT and xcvrd port mapping | Immutable per epoch. Reconfigure through a fenced topology change. |
| Desired policy per interface | Committed datastore of the selected mode | Administrator edits only. GET returns committed data even when effective writes are suspended. |
| Effective access | One service, keyed by physical slot, insertion and page | Requires matching policy, lease, identity, health and revision. The shared host gate can further restrict access. |
| Restorable settings | Versioned fixture profile and approved host configuration | Two static bytes per bank. Captured remote values exist only for transaction abort. |
| EEPROM and insertion identity | Fixture controller | Fresh regular file on every insertion. Removal, replacement and host access use the same slot lock as service I/O. |
| Recovery record | Service, with a separate safety inhibit owned by the trusted host | Survives process restart within a run. A missing record never grants a lease. No warm reboot or HA guarantee. |

## Delivery order

| Phase | Engineering decision and exit evidence |
|---|---|
| 0 | Compare sources and executable tests against [the baseline](test-results.md#level-4-design-baseline). Record unavailable container checks separately. |
| 1 | [Platform writes](level4-design.md) against a closed test fixture. Exercise API return semantics, two banks, two slots and refusals before enabling a protocol path. |
| 2 | [Shared access](xcvrd-access-analysis.md) and [handover](control-handover-design.md) with live xcvrd. Require process contention, gate decisions and restoration evidence. |
| 3 | [Northbound contracts](level4-design.md#protocol-contracts) through real HTTPS and SSH in separate runs. |
| 4 | [Failure injection](failure-recovery-design.md) and [security tests](security-review.md). Review all Level 4 criteria together. |
| 5–8 | [Reference implementation design](level5-design.md) covers load, CMIS Manager, VS, specification review, clean builds and the demo. Track [coverage](requirements-matrix.md) separately from planned tests. |

A Level 4 result requires the whole control cycle on both protocols with the actual Platform API and common xcvrd access path. A direct API experiment or a mock test establishes only its own layer. Physical access remains outside this design. See the [future validation plan](hardware-validation-plan.md).
