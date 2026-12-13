# Revision 05 feedback candidates

Discussion draft, 2026-12-13. The starting points are [Revision 04](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04), [IETF 127 slide 5](https://datatracker.ietf.org/meeting/127/materials/slides-127-ccamp-04-a-yang-data-model-for-cmis-access-and-control-00) and the [implementation observations](implementation-experience.md).

| Issue | Classification | Candidate clarification |
|---|---|---|
| CDB exclusion and Lower writes | Interoperability concern | Express exclusions in the applicable schema where possible and require runtime region and capability checks. Verify negative cases across datastore, RPC and Action. |
| Transfer size and page boundary | Specification ambiguity | Define offsets as absolute within a 256-byte view. Specify that one transfer cannot cross Lower/Upper or the end of Upper Memory. Describe decoded binary length handling. |
| Page and bank ownership | Specification ambiguity | Confirm one page allowlist entry applies to every supported bank and document the result when required bank capabilities are unknown. |
| Hotplug and restart | Operational consideration | Describe what guarantees can be carried across insertion identity and host restart. Explain how a retained configured entry relates to effective permission. |
| Transaction and partial restoration failures | Interoperability concern | Describe observable conditions for an incomplete return, including whether authority should remain suspended until all required settings are verified. Avoid prescribing a platform journal implementation. |
| Missing local configuration | Specification ambiguity | Explain when documented safe defaults are suitable and when the page cannot be delegated because restoration is undefined. |
| Safety intervention | Operational consideration | Provide a recovery and notification example, including effective write eligibility following an intervention or a failed notification. |
| RPC/Action responses and binary output | Interoperability concern | Define which failures are request errors versus RPC status, when verified post-write-value may be included, and how equivalent results map to protocol errors. |
| Bool write return and late synchronous completion | Implementation-specific issue | Use these as implementation examples of unknown effect. Neither is an independent YANG defect. |
| Capability and rate limits | Operational consideration | Discuss implementation-dependent safe address ranges, shared resource limits, and how a client learns whether to retry later. |

The proposals need peer review and instance-level schema validation before submission. No proposal changes the two extracted Revision 04 files.
