# Reference implementation release checklist

Current state, 2026-12-13. This document tracks the evidence required before external publication.

| Item | Status |
|---|---|
| English README, architecture, installation, demonstrations | Available. [README](../README.md) · [Integration instructions](../integration/sonic/README.md) |
| Source and dependency pins, original YANG notices, patch targets | Documented. [Source analysis](upstream-analysis.md) · [YANG manifest](../yang/cmis-source.json) |
| Unit and component integration results | Recorded. [Test results](test-results.md#level-4-implementation-verification) |
| Live xcvrd and authenticated write protocols | Passed on the Pi ARM64 compatibility environment. Captured image IDs, output and guard evidence. A clean third-party reproduction is still required. |
| Security and recovery | Level 4 is partially achieved. The reviewed Pi snapshot passed the Docker baseline and core Level 4 checks. Remaining work includes the fault combinations and independent isolation and audit review listed in the acceptance review. [Acceptance review](level4-acceptance.md) |
| Transport and topology | Verified HTTPS and NETCONF TCP loss during an operation, local bridge loss, reinsertion and virtual topology races. The SSH channel watcher withdrew an active read's marker, and a simulated close exercised write cancellation. The combined real channel close during a write and full SONiC-VS topology remain open. [Channel watcher results](test-results.md#in-flight-ssh-channel-monitoring-during-a-read) · [In-flight topology results](test-results.md#in-flight-port-topology-changes) |
| Benchmark | Service and shared-bus measurements with raw data are available. The daemon demo measures DOM propagation. Repeated wire-protocol throughput remains open. |
| Specification review | Review requirement classifications, limitations, future YANG experiments and draft status. |
| Reproduction | Run from a clean checkout on ARM64. Record AMD64 and full VS separately where available. |
| Licensing and publication | Confirm project license, contributor notices, organization and contact. Review the intended public file list for private prompts, personal data, host details, credentials and local test logs. Obtain publication approval. |
