# Future hardware validation plan

Level 6 is outside the current work. No physical device is required or authorized for the Level 4–5 tests. The physical backend remains read-only. A future write evaluation would require separate explicit authorization and a separate design review.

| Future stage | Evidence required before advancing |
|---|---|
| Desk review | Exact platform, driver and module revisions, vendor permission, documented page semantics, side effects, critical controls and applicable safety procedures. Never transfer the fictional B0h assumptions to a real device. |
| Isolated lab readiness | Approved lab inventory, out-of-service equipment, named owner, containment and rollback plan, independent monitoring and stop criteria. Exclude production paths. |
| Read-only qualification | Verify that discovery, page handling and reads cause no implicit writes. Qualify only documented safe, non-CoR fields. Establish host activity, real bus latency and contention under normal supervision. |
| Coexistence review | Map all platform, driver, daemon, pin and out-of-band paths. Establish shared exclusion, identity across replacement, host intervention and validated local recovery. Record any uncovered path as a blocker. |
| Separate decision | Review the evidence and residual risks. Treat any proposed physical mutation as a new scope requiring approval. No emulator switch may enable it. |

Stop on unexpected access, identity ambiguity, monitoring degradation, an unverified side effect or loss of host control. Report hardware evidence separately from file, compatibility-container and VS results.
