# Progress

## 2026-12-12 — Level 1

- Initialized the working repository with `main` as the initial branch. The workspace stores Git metadata in `.git-metadata`.
- Implemented Python reads and writes, policy enforcement, the Mock Host Manager, page delegation and return, module insertion and removal, rate limits, deadlines, and audit logging in `src/cmis_control/`. The README describes the layout and provides examples.
- All 12 tests in `tests/unit/test_level1.py` passed on ARM64. After a PyPI DNS failure, the tests ran using the standard library's unittest and trace modules. [Test results](test-results.md)
- The next stage covers Revision 04 schema extraction and validation, selection of SONiC integration points and target commits, and the YANG adapter. Physical hardware, SONiC integration, and YANG protocol testing had yet to begin.

## 2026-12-12 — Level 2 detailed design

- Documented the criteria for choosing an integration path, preparing, committing, and aborting configuration changes, and accepting RPCs and the automated demo. Linked the design from the implementation plan. [Detailed design](level2-design.md)
- Reran `PYTHONPATH=src python3 -m unittest discover -s tests/unit`. All 12 tests passed.
- The environment had no docker, go, pyang, sysrepoctl, or netopeer2-server on PATH. Compatible SONiC commits, schema loading, and protocol testing remained open. The next steps were schema extraction and validation and checking RESTCONF feasibility.

## 2026-12-12 — Level 2 implementation

- Added prepare, commit, and abort to mock configuration and implemented the Sysrepo configuration, state, and RPC adapter. Preparation closes external transfers on affected slots. Abort restores writable regions for the same insertion generation and keeps pages with failed restoration closed.
- Added Revision 04 draft extraction, a deviation for unsupported nodes, model registration, NACM, a standalone NETCONF client, and an isolated Compose setup.
- All 12 Level 1 tests, six adapter tests, and two draft extraction tests passed. Draft retrieval and pyang validation, image selection, the five Netopeer2 scenarios, and the SONiC RESTCONF path remained open. Required tools were unavailable and the draft URL failed to resolve. Protocol acceptance was pending.
- If the commit notification is lost, admission stays closed for the slot. Automatic reconciliation and reservation release were still open. Recovery uses the demo initialization procedure.

## Revision 04 retrieval and Raspberry Pi 5 connectivity

- Retrieved the IETF draft and extracted the two modules into `yang/`. Verified the generated files' SHA-256 digests against the [source manifest](../yang/cmis-source.json). pyang validation was pending at this point.
- The SSH alias `raspi5` resolved, but the environment denied connections to TCP port 22. The Pi architecture and Docker status were still unverified.

## Level 2 verification on Raspberry Pi 5

- Retried SSH and confirmed aarch64, Docker Engine 29.9.3, and Compose v5.7.1. Built an ARM64 container and tested without publishing host ports.
- pyang validation of Revision 04 and its dependencies, loading into Sysrepo, all five Netopeer2 scenarios, and host write suppression and resumption passed. The standalone NETCONF path satisfied the Level 2 demo criteria. [Test results](test-results.md)
- Registered Sysrepo change subscriptions on the augmented ietf-interfaces module after verifying actual server behavior. The test server generates an ECDSA host key for each run and the client verifies it over isolated loopback.
- The SONiC RESTCONF path and additional failure injection against the running server remained open.

## NETCONF failure tests before Level 3

- Added `container-demo.sh --failures` for disposable containers. It checks aborting delegation additions and removals and retrying after a bank 1 restoration failure over standalone NETCONF.
- The 20 existing local tests passed. All three failure scenarios passed in an isolated Raspberry Pi 5 container. The logs on the Pi were verified over SSH. This completed the pre-Level 3 configuration abort and restoration failure checks. [Test results](test-results.md)

## 2026-12-12 — Level 3 detailed design

- Created the [Level 3 detailed design](level3-design.md) and [upstream source analysis](upstream-analysis.md) and linked them from the plan. Pinned four component commits based on SONiC 202605 buildimage.
- SONiC and xcvr-emu use different linear offsets for bank 1. Checked seven expected offsets against the source formulas. Locally, `PYTHONPATH=src python3 -m unittest discover -s tests/unit` passed 12 tests and the same command with `-s tests/integration` passed eight.
- The next steps were L3-ENV for VS image and SFP availability and L3-TXN to remove the Mock Host dependency. Real Platform API reads, shared locking and coexistence with xcvrd, and RESTCONF propagation of authenticated identity and committed configuration remained open.

## Level 3 read-only backend and integration changes

- Implemented the backend for the real SONiC EEPROM API on virtual SFPs, shared locking, deadline and insertion generation checks, read-only configuration transactions, and a NETCONF demo mode.
- Added a VS patch to register virtual SFPs and RESTCONF RPC patches to propagate the authenticated identity from translib to Python. [Reproduction and application instructions](../integration/sonic/README.md)
- The 20 existing tests and six new tests passed on the Pi. The Go RPC integration read through the real API. An isolated Netopeer2 container on the Pi passed SONiC Platform API reads over NETCONF and the five standard and three failure scenarios from Level 2. xcvrd coexistence in a SONiC image, the complete RESTCONF build, and datastore integration remained open. [Test results](test-results.md)

## Level 3 remaining verification

- **xcvrd coexistence.** Ran pinned xcvrd and swsscommon in an ARM64 compatibility container on the Pi. Monitoring mode propagated three temperatures to STATE_DB, completed 44 concurrent reads, and detected removal and reinsertion. The Pi log is `xcvrd-monitor-ready.log`. The image ID was `sha256:12c66b09b8004d079ad5488d28326f31cbdb5d51dc1cf9fd5c718e4f78f0f928`. CMIS Manager and full VS verification were separate follow-up tests.
- **SONiC RESTCONF.** Integrated CONFIG_DB WATCH/EXEC with service prepare and commit. Two Python tests and two Go tests passed with dedicated Redis. Upstream tooling generated OpenAPI, the full Management Framework built on ARM64, and HTTPS authentication, configuration, and reads passed. CVL used libyang 3.12.2 with the SONiC NOEXTDEPS patch, matching 202605. [Test results](test-results.md)
- **Final xcvrd coexistence test.** With CMIS Manager enabled, all three temperature updates, 45 concurrent reads, and REMOVED → READY on removal and reinsertion passed. The compatibility container connects real xcvrd and swsscommon to test-only virtual SFPs and Redis. Full SONiC-VS and lane-level datapath control remain unverified. [Test results](test-results.md)
- **Final RESTCONF test.** Over HTTPS, unauthenticated requests and role violations were denied. Configuration commit, configuration retrieval, and a bank 1 read passed. External writes returned `not-permitted`. Reads were denied after the read-list entry was deleted. Explicitly mapped Go authorization errors to HTTP 401 and 403 to correct a 500 response for role violations.
- **Acceptance.** Verified the Level 2 regressions, the real Platform API, coexistence with real xcvrd in a SONiC compatibility environment on the Pi, and reproduction steps. The read-only Level 3 PoC met its criteria. Both test containers were stopped and removed. [Reproduction instructions](../integration/sonic/README.md) · [Test results](test-results.md)

## English documentation

- Translated 11 documents and verified that the existing link targets, command examples, and recorded hashes were preserved.
- Reran the local Python suites. All 12 unit tests passed. Of 16 integration tests, eight passed and eight were skipped because their runtime dependencies were unavailable.

## Five-level roadmap

- Updated the README to describe the reference implementation goal and the objectives of Levels 1–5. The original plan and designs cover Levels 1–3. Levels 4 and 5 are planned.
- Verified the README Python example and internal links. All 12 local unit tests passed.
