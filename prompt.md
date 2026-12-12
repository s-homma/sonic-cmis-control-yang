# SONiC CMIS YANG Control PoC implementation requirements

## 1. Project objective

Implement a proof of concept that lets an external controller control CMIS-capable pluggable optical transceivers on SONiC, based on IETF Internet-Draft draft-hi-ccamp-cmis-control-yang-04. [Target specification](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04)

The project is a feasibility prototype. Commercial deployment and formal SONiC upstream integration are outside its scope.

Demonstrate the following capabilities.

- YANG-based CMIS register access
- Generic control of vendor custom pages whose register semantics are opaque to the NOS
- Page-level access management
- Control handover between the NOS and an external controller
- Coexistence with existing SONiC CMIS management

Deliver working source code, automated tests, and a reproducible demo environment.

## 2. Design principles

- Reuse existing SONiC implementations where possible.
- Pin the specification to Internet-Draft Revision 04.
- Limit implementation to the PoC scope.
- Build a development and test environment that needs no physical transceivers.
- Evaluate Python first for the CMIS control backend.
- Follow the existing language and design conventions when integrating with SONiC Management Framework.
- Design a common backend independent of NETCONF and RESTCONF.
- Minimize changes to existing SONiC functions.
- Document implementation decisions, specification interpretations, and unsupported features.

## 3. Relevant repositories

Consult these repositories as needed.

- [sonic-platform-common](https://github.com/sonic-net/sonic-platform-common)
- [sonic-platform-daemons](https://github.com/sonic-net/sonic-platform-daemons)
- [sonic-mgmt-common](https://github.com/sonic-net/sonic-mgmt-common)
- [sonic-mgmt-framework](https://github.com/sonic-net/sonic-mgmt-framework)
- [sonic-buildimage](https://github.com/sonic-net/sonic-buildimage)
- [sonic-netconf-server](https://github.com/sonic-net/sonic-netconf-server)
- [xcvr-emu](https://github.com/ishidawataru/xcvr-emu)

Retrieve repositories as the current work requires them. If the existing environment specifies no branch, choose compatible SONiC branches and record the commit SHAs. For large repositories, use shallow clone, partial clone, or sparse checkout where possible. Preserve existing local changes.

## 4. YANG modules in scope

### 4.1 ietf-cmis-control

Implement these data nodes as an augment to interface in ietf-interfaces.

- cmis-enabled
- cmis-version
- default-policy
- remote-read-allowed-pages
- remote-write-allowed-pages

Direct datastore-based register access through cmis-page/value is out of scope. Preserve the published YANG schema and handle unsupported nodes through a deviation or explicit operation-not-supported error, as appropriate for the chosen server. Document the unsupported scope.

### 4.2 ietf-cmis-control-rpc

Implement both RPCs using the standard names, namespaces, and data types.

#### cmis-read

Inputs

- interface-name
- page
- bank
- offset
- size

Output

- data

#### cmis-write

Inputs

- interface-name
- page
- bank
- offset
- data

Outputs

- status
- post-write-value, when applicable

Use the status values defined in the draft.

- success
- not-permitted
- io-error
- invalid-params

Encode YANG binary data as Base64 according to the NETCONF/XML and RESTCONF/JSON specifications.

### 4.3 Out of scope

- ietf-cmis-control-action
- ietf-cmis-control-primitive
- ietf-cmis-monitor
- Notifications
- CMIS firmware updates
- Multi-ASIC support
- Warm reboot
- High availability
- Production performance optimization
- Physical hardware from multiple vendors

## 5. Architecture

Separate the implementation into these logical components.

### A. Northbound interface

Accept YANG-based configuration and RPCs from external controllers. Follow this order of preference.

1. Use existing SONiC Management Framework RESTCONF.
2. Investigate and reuse existing translib RPC dispatch.
3. Support NETCONF when an existing NETCONF server is readily available.

If environment constraints block SONiC integration, use a standalone Sysrepo/Netopeer2 YANG server as a temporary test environment. Report standalone server verification and SONiC Management Framework integration as distinct milestones. Reserve the term RESTCONF for implementation of the protocol.

### B. CMIS Control Service

Implement a shared backend that provides these functions.

- CMIS reads and writes
- Input validation
- Governance policy
- Control handover
- Mutual exclusion
- Rate limiting
- Error handling
- Audit logging

Keep it independent of the YANG server and suitable for unit testing.

### C. CMIS backend adapter

Implement interchangeable backends.

1. Mock Backend
2. SONiC Platform API Backend

Connect xcvr-emu as an additional test backend if available. The following illustrates the common interface.

```python
class CmisBackend:
    def is_present(self, interface):
        ...
    def is_cmis_supported(self, interface):
        ...
    def get_cmis_version(self, interface):
        ...
    def read(self, interface, page, bank, offset, size):
        ...
    def write(self, interface, page, bank, offset, data):
        ...
```

Choose concrete types and exception handling after reviewing the existing SONiC code.

## 6. CMIS access

Map the external controller's inputs to the existing SONiC Platform API.

- interface-name
- page
- bank
- offset
- size or data

Review these paths in the existing code.

- read_eeprom
- write_eeprom
- CMIS memory map
- Page selection
- Bank selection
- Logical port to physical transceiver mapping

Verify conversion from page, bank, and offset to Platform API addresses before using a formula. Return an explicit error if the target platform lacks bank access.

Detect these invalid or failed operations.

- Unknown interface
- Absent transceiver
- Non-CMIS module
- Unsupported page or bank
- Invalid offset
- Zero size
- Empty write data
- Page boundary crossing
- Invalid Base64
- Backend I/O failure

Keep each PoC access within one page.

## 7. Governance policy

Manage these values per interface.

- default-policy
- remote-read-allowed-pages
- remote-write-allowed-pages

### 7.1 Default behavior

Set the initial default to read-only.

Under read-only, permit reads of system-approved pages and writes only to pages in the write allowlist. Under disabled, permit reads only from pages on either allowlist and writes only to pages on the write allowlist.

A write allowlist entry also grants read permission. Both allowlists are page-based across banks. Changing default-policy alone preserves existing delegation from the write allowlist.

### 7.2 Mandatory restrictions

These rules take precedence over allowlists.

- Deny external writes to Lower Memory.
- Deny write delegation for CDB pages 0x9F–0xAF.
- Restrict external reads of clear-on-read registers used by the NOS.
- Disable automatic read-back of unverified registers.

Limit PoC writes to explicitly defined vendor custom pages in the mock or emulator. Start with all external writes disabled. Writes to physical transceivers are prohibited. Unit-test write implementation for a hardware backend using mocks only.

## 8. Control handover

Implement delegation of control at page granularity. Example states are internal to the implementation and stay outside the standard YANG model.

- HOST_CONTROLLED
- REMOTE_CONTROLLED
- RESTORING
- ERROR

### 8.1 Delegation

When a page is added to remote-write-allowed-pages, complete these steps in order.

1. Verify that the page can be delegated.
2. Acquire exclusive access to the page.
3. Suppress autonomous NOS writes.
4. Enable external writes.

### 8.2 During delegation

- Let the external controller read and write permitted pages.
- Suppress normal NOS writes.
- Preserve NOS intervention when required for safety.
- Exclude pages required by existing xcvrd operations from delegation.

### 8.3 Return of control

When a page is removed from remote-write-allowed-pages, complete these steps in order.

1. Block new external writes.
2. Reject queued external writes.
3. Restore the NOS local settings or defined initial values.
4. Return control to the NOS.

Record failed restoration as ERROR and keep external writes disabled.

The PoC requires control handover tests using a Mock Host Manager. If full coordination with xcvrd is impractical, identify available integration points and document the unimplemented scope. Verify xcvrd integration independently of the Mock Host Manager.

## 9. Mutual exclusion and safety

Prevent these races.

- Concurrent reads and writes to a single module
- Other accesses during page and bank selection
- Writes during governance policy changes
- Writes during control handover
- Access during transceiver removal or replacement

Lock at the physical module level and make selection and data transfer indivisible. Examine existing SONiC locking because Python threading.Lock is local to a process and xcvrd runs separately. Deny external writes on backends without shared locking.

Implement per-interface rate limiting, backend access deadlines, lock release on exceptions, access logging, and separate administrator and external operator privileges.

Run the demo YANG server in an isolated local environment without exposing it to external networks.

## 10. Mock CMIS module

Provide a mock backend for testing without a physical transceiver. Include these capabilities.

- Multiple interfaces
- Switching between CMIS and non-CMIS modules
- Module insertion and removal
- Lower Memory
- Upper Memory
- Independent data per page and bank
- Read-only regions
- Read-write regions
- Clear-on-read regions
- A vendor custom page
- I/O failure injection
- Delay injection

Use fictional DSP registers in the vendor custom page. Possible fields include enable/disable, operating mode, and a virtual performance monitor value. Label the page as fictional to distinguish it from CMIS standard registers. Demonstrate that an external controller can control these functions through generic reads and writes while the NOS treats their semantics as opaque.

## 11. Demo scenarios

Build an external-controller demo for Ethernet0, using mock Vendor Custom Page 0xB0.

### Scenario 1. Basic read

- Retrieve CMIS support and revision.
- Read the target register and display its value.

### Scenario 2. Unauthorized write

- Attempt a write in the initial state.
- Verify not-permitted and confirm the register value stayed the same.

### Scenario 3. Control delegation

- An administrator adds the page to the write allowlist.
- The external controller updates the register and verifies success.
- Read back explicitly to verify the changed value.
- Verify that normal NOS writes are suppressed.

### Scenario 4. Control revocation

- Remove the page from the write allowlist.
- Verify restoration of the NOS configuration and denial of external writes.

### Scenario 5. Protected regions

- Attempt a Lower Memory write and write delegation of a CDB page.
- Verify both are denied.

Provide a script to run every scenario automatically.

## 12. Test requirements

Write automated tests using a runner such as pytest. The minimum coverage includes the following cases.

- Successful reads
- Successful writes
- Multibyte reads and writes
- Page and bank isolation
- Interface isolation
- read-only policy
- disabled policy
- Read allowlist
- Write allowlist
- Allowlist precedence
- Lower Memory write denial
- CDB page delegation denial
- Clear-on-read protection
- Control delegation
- Control revocation
- Configuration restoration failure
- Invalid parameters
- Backend I/O errors
- Timeout
- Rate limit
- Concurrent access
- Races between policy changes and writes
- Module removal and replacement
- YANG schema validation
- Northbound integration tests

Aim for at least 80% test coverage of the main backend code where possible. Report a test as passed only after execution.

## 13. Directory structure

Example initial layout.

```text
sonic-cmis-yang-poc/
├── AGENTS.md
├── README.md
├── LICENSE
├── pyproject.toml
├── yang/
├── src/
│   └── cmis_control/
│       ├── service.py
│       ├── policy.py
│       ├── handover.py
│       ├── locking.py
│       ├── rate_limit.py
│       ├── errors.py
│       └── backends/
│           ├── base.py
│           ├── mock.py
│           └── sonic.py
├── integration/
│   ├── sonic/
│   └── yang_server/
├── tests/
│   ├── unit/
│   └── integration/
├── examples/
├── scripts/
├── docker/
├── compose.yaml
└── docs/
    ├── architecture.md
    ├── upstream-analysis.md
    ├── requirements-matrix.md
    ├── limitations.md
    ├── test-results.md
    ├── implementation-status.md
    └── progress.md
```

Adjust paths to fit established SONiC repository conventions. For SONiC changes, record the target repository, commit SHA, patch, and application procedure.

## 14. Implementation phases

### Phase 0. Research and design

- Extract YANG from the Internet-Draft and retain license notices.
- Validate the schemas with pyang.
- Inspect relevant SONiC code and identify existing APIs and implementation points.
- Create a traceability matrix from specification requirements to implementation scope.
- Decide the implementation architecture.

After research, move to Phase 1 unless a concrete blocker prevents it.

### Phase 1. Core backend

- Mock Backend
- CMIS Control Service
- Policy engine
- Reads and writes
- Control handover
- Unit tests

### Phase 2. YANG interface

- YANG schema integration
- Governance policy configuration
- RPC handlers
- Northbound interface
- Client
- Protocol integration tests

### Phase 3. SONiC integration

- SONiC Platform API adapter
- Required Management Framework changes
- xcvrd coexistence verification
- SONiC-VS or xcvr-emu integration
- Checks for effects on existing SONiC functions

### Phase 4. Demo and documentation

- Reproducible Docker-based test environment
- Demo script
- Complete test run
- README
- Known limitations
- Draft IETF Implementation Status text

## 15. Development environment

Prefer a setup that works on macOS ARM64 or Linux ARM64. Ensure Python unit tests run on ARM64. If SONiC-VS or existing SONiC packages require x86-64, run those parts separately on x86-64 Linux.

A full ARM64 port of SONiC and development of a new whole-SONiC build environment are outside the PoC scope. Prefer existing prebuilt images when available.

## 16. Token budget

The cumulative processing budget target is five million tokens.

| Phase | Target |
|---|---:|
| 0 | 800,000 |
| 1 | 1,200,000 |
| 2 | 1,000,000 |
| 3 | 1,500,000 |
| 4 | 500,000 |

Report measured usage only when available. To manage the budget, follow these practices.

- Limit source reads to the relevant SONiC code and reuse prior findings.
- Record inspected paths, functions, and design decisions.
- Extract relevant errors from large build logs.
- Bound retries for recurring failures.
- Prefer unit tests before full builds.
- Keep progress.md current so another session can resume.

If a recurring environment setup blocker persists, document it and continue work that can run against the mock.

## 17. Completion criteria

Report achievement against each level.

### Level 1. Functional prototype

- Successful reads and writes against a mock CMIS module
- Verified governance policy
- Verified control handover
- Passing automated tests

### Level 2. YANG PoC

- All Level 1 criteria
- Draft YANG schema in use
- Successful RPCs over RESTCONF or NETCONF
- Successful configuration of access rights through the YANG datastore
- Every scenario passes in the demo script

### Level 3. SONiC-integrated PoC

- All Level 2 criteria
- Successful CMIS access through an actual SONiC Platform API implementation
- Verified operation on SONiC-VS or a compatible emulator
- Verified coexistence with existing SONiC management
- Reproducible setup instructions

Aim for Level 3. If the environment blocks it, complete Level 2 and document the blockers and changes required to reach Level 3.

## 18. Final deliverables

- Working source code
- Extracted and validated YANG modules
- SONiC integration code or patches
- A test environment such as Docker Compose
- Demo using a Python client or curl
- Automated tests
- README
- Architecture document
- Requirements traceability matrix
- Test results
- Known limitations
- Draft IETF Implementation Status text

Write the proposed IETF Implementation Status in English and include only verified features.

## 19. Startup instructions

Inspect the development environment and existing files first. Create AGENTS.md and docs/progress.md, then begin with Phase 0 and proceed in order.

At the end of each phase, record the work performed, changed files, test results, open issues, next steps, and token usage if known.

Continue implementation and testing autonomously. Consult the user for major design issues or decisions that change the external environment. Require explicit authorization before pushing to a remote repository, opening a pull request, writing to physical hardware, or making destructive changes to the host.

Begin PoC development under these requirements.
