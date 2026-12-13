# SONiC CMIS Control YANG PoC implementation plan

This original plan covers Levels 1–3. The next [architecture](architecture.md) uses a separate phase sequence. Start with the [Level 4 design](level4-design.md) for Phases 0–4 and the [Level 5 design](level5-design.md) for Phases 5–8. See the [progress log](progress.md) for actual results.

The goal is to show that an external controller can use standard YANG RPCs to control a Vendor Custom Page whose register semantics are opaque to the NOS, and that the NOS can regain control after delegation ends. First make Level 2 reproducible without physical hardware. Then use the same client to evaluate SONiC integration for Level 3. The initial plan left the SONiC commits, runtime image, and shared locking mechanism open.

## 1. Public interface

Pin the specification to Revision 04. The cmis-control container under ietf-interfaces interface exposes cmis-enabled and cmis-version for state, and default-policy and two allowlists for configuration. Each list uses page-num as its key. cmis-read reads one byte when size is omitted. cmis-write returns success, not-permitted, io-error, or invalid-params. Map read failures to protocol errors. Integration tests distinguish type and authentication errors rejected by the server before RPC execution. Encode binary as Base64 on the wire and keep bytes inside the service. [Draft §§4.1 and 4.4](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04)

Direct operations on cmis-page/value are out of scope. Preserve the original YANG and use a supported deviation or an explicit unsupported error, then verify the behavior from the client. Actions, primitives, monitoring, notifications, firmware updates, multi-ASIC, warm reboot, high availability, production performance tuning, and multivendor physical hardware are out of scope.

## 2. Implementation order and acceptance criteria

Phase 1 defines the Python API, mock memory layout, locking, and acceptance tests. [Level 1 detailed design](level1-design.md)

Phase 2 defines the integration paths, configuration commit and abort, RPC examples, and demo acceptance criteria. [Level 2 detailed design](level2-design.md)

Phase 3 defines the real API connection, virtual SFP, xcvrd coexistence, RESTCONF integration, and acceptance. The baseline commits and integration points come from SONiC 202605. [Level 3 detailed design](level3-design.md) · [Upstream analysis](upstream-analysis.md)

| Phase | Implementation and investigation | Deliverables and acceptance |
|---|---|---|
| 0. Specification and integration points | Create docs/progress.md. Extract both modules with license notices and validate them with imports using pyang. Trace compatible commits from the selected buildimage revision. Inspect the platform-common EEPROM API, xcvrd port mapping, writes, and locking in platform-daemons, translib RPCs in mgmt-common, and RESTCONF registration in mgmt-framework. | Record commits, paths, functions, and open questions in docs/upstream-analysis.md. Map specification sections, implementing layers, tests, and acceptance conditions in architecture.md and requirements-matrix.md. Record SONiC environment issues and begin the mock. |
| 1. Shared service and mock | Implement the Python service, policy checks, delegation, physical module locking, per-interface rate limiting, I/O deadlines, and audit records for principal, address range, and result in src/cmis_control/. Connect the mock and Mock Host Manager. | Run pytest on ARM64 and pass the authorization, concurrency, and failure tests below. Keep mock records of reads, writes, delegation, and return as Level 1 evidence. |
| 2. YANG server and client | First try one RPC and one configuration change through SONiC RESTCONF and translib. Follow existing language and registration conventions and pass authenticated identity and request to the shared service. If model registration or build tooling is unavailable, record the blocker and connect the same service to the Sysrepo/Netopeer2 NETCONF adapter. Add existing SONiC NETCONF only if readily available. | Over a real protocol, verify state retrieval, admin allowlist changes, operator RPCs, denial of operator configuration changes, and configuration consistency on failure. Pass all scenarios in section 5 for Level 2. |
| 3. SONiC integration | Add integration/sonic/ and the Platform API adapter. Resolve logical ports to physical modules and trace read_eeprom, write_eeprom, and page and bank selection. Verify address conversion against both the implementation and known test data. Verify write arguments with test doubles. | Verify reads through the real Platform API in SONiC-VS or a compatible emulator. Observe continued xcvrd monitoring and check for value or page-selection mix-ups. Record Management Framework, Platform API, and xcvrd coordination results individually. Verify Level 2, real API access, coexistence, and reproduction steps for Level 3. |
| 4. Reproduction and handoff | Build an isolated local Docker Compose environment. Document pinned dependencies, initial data, admin and operator roles, initialization, the demo, and teardown in README. Include the target commit and application steps for each SONiC patch. | Rerun automated tests and the demo in a clean environment. Record environment, measured results, achieved level, and open issues in docs/test-results.md, limitations.md, and an English implementation-status.md. |

## 3. Access and return of control

| Page configuration | External read | External write |
|---|---|---|
| Absent from both lists | System-approved ranges under read-only | Denied |
| On read list only | Allowed under either default policy | Denied |
| On write list | Allowed under either default policy | Allowed after delegation completes |

This table covers paged Upper Memory. The initial policy is read-only with empty lists. Changing default-policy preserves existing delegation. Examine the whole range and deny Lower Memory writes, write delegation of CDB pages 0x9F–0xAF, and external reads covering NOS clear-on-read fields. Define safe Lower Memory read ranges independently of page permissions. External writes are limited to Vendor Custom Pages defined by a mock or emulator. Deny them on hardware paths. Exclude pages required by xcvrd from delegation. Return post-write-value only when a safe read-back was performed.

- **Delegation.** Validate the configuration in advance and lock the physical module. Enable external writes after suppressing normal NOS writes on the page. Roll back preparatory delegation if the configuration transaction aborts. Give NOS safety interventions priority and stop external operations during them.
- **Return.** Close admission for the page and invalidate queued requests. Wait for active I/O, restore the local configuration or known defaults, and resume normal NOS writes. Audit restoration failures as ERROR and keep external writes closed.
- **Concurrency and replacement.** Share a lock among logical ports for the same physical module. Recheck module generation and delegation after taking the lock. Keep page and bank selection and the full transfer in one operation. Invalidate old requests and delegation on replacement. If I/O can continue after a timeout, block subsequent access until it ends. Deny external writes on backends without verified shared locking and return errors for unsupported banks.

## 4. Test structure

| Area | Acceptance tests |
|---|---|
| Mock memory | Cover multiple ports, insertion and removal, non-CMIS modules, Lower and Upper Memory, multibyte transfers, independence among pages, banks, and modules, and read-only, read-write, and clear-on-read behavior. The fictional 0xB0 page defines a DSP enable bit, a mode, and an observation value. Their meanings are confined to the demo client and mock. |
| Inputs and faults | Exercise unknown ports, absent modules, unsupported pages and banks, invalid offsets, zero size, empty data, boundary crossings, invalid Base64, I/O exceptions, delays, and rate limits. Check responses, I/O counts for denied requests, and memory contents. |
| Delegation and concurrency | Test all policy and list combinations, precedence of mandatory restrictions, successful return, and restoration failures. Use synchronization points to reproduce read and write contention, policy changes, return and replacement while requests are queued, and detect late writes and unreleased locks. |
| YANG and integration | Verify pyang, model loading on a real server, leafref resolution, omitted size, Base64 round trips, standard status values, read failures, unsupported nodes, and role-based operations. Record Platform API mock, standalone server, and SONiC results individually. Target at least 80% coverage for major backends. |

## 5. Automated demo and environment constraints

The demo initializes the fictional 0xB0 page on Ethernet0 and runs five scenarios in one script. Check expected values at each step and report discrepancies via the exit code.

1. Retrieve CMIS support and revision and read a known initial register value.
2. Attempt an initial write and verify not-permitted and the original value.
3. Delegate 0xB0 as admin. As operator, write successfully and read the new value explicitly. Verify that the Mock Host Manager's normal writes are suppressed.
4. Revoke delegation and verify restoration of the host settings and denial of external writes.
5. Verify denial of a Lower Memory write and of write delegation for a CDB page.

Prefer macOS or Linux ARM64 for Python tests. Use an existing x86-64 Linux image when required by SONiC packages. Adopt xcvr-emu if it reproduces the required accesses. If Level 3 is blocked, finish the Level 2 demo and document the target commits, failed operations, and changes and retests required in the next environment.

Update progress.md at each phase boundary with changed files, commands and results, open issues, and next work. The total token budget target is 5 million, with 800,000, 1.2 million, 1 million, 1.5 million, and 500,000 for phases 0 through 4. Record only measured usage.
