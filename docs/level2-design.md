# Level 2 detailed design for CMIS control over YANG

Design revision dated 2026-12-12. This covers Phase 2 of the [implementation plan](implementation-plan.md). To pass Level 2, load the Revision 04 model on a real server and complete the five scenarios in [requirements §11](../prompt.md) by editing the datastore and calling both RPCs from an authenticated external client. Use the Level 1 mock as the transfer target.

## 1. Choose an integration path

Start with a small integration test using SONiC Management Framework RESTCONF. The published translib provides `Action(ActionRequest)`, which checks authorization and selects an app by path. Evaluate it for top-level RPCs. Action takes the shared writeMutex during processing. Avoid synchronous calls back from Python into translib and bound the response wait. [translib.go](https://github.com/sonic-net/sonic-mgmt-common/blob/master/translib/translib.go#L476-L510)

| Order | What to check | Selection criteria |
|---|---|---|
| A. SONiC RESTCONF | Record compatible mgmt-framework and mgmt-common commits from the selected buildimage revision. In a real environment, check model generation and registration, resolution of existing interfaces, GET, allowlist update and retrieval, POST to cmis-read, and propagation of authenticated identity. | Choose it as the primary path if all checks pass and configuration commit and failure can follow §4. Apply the same criteria to existing SONiC NETCONF if readily available. |
| B. Standalone NETCONF | If the necessary image, model registration, RPC route, or configuration integration is unavailable for A, record the blocker and use Sysrepo/Netopeer2. | Run the same five scenarios over NETCONF and SSH and mark the result as standalone NETCONF. |

At design time, the macOS ARM64 environment lacked docker, go, pyang, sysrepoctl, and netopeer2-server on PATH. Path A was still unevaluated. Include a Linux container setup for path B. The master branch served as a research reference. Record the chosen commit, dependency versions, image digest, and commands during implementation. Level 2 requires one real protocol.

## 2. YANG schemas and datastore

Extract these modules with their license notices into yang/ from the CODE blocks in [draft §4.1](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04#section-4.1) and [§4.4](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04#section-4.4).

- `ietf-cmis-control@2026-07-12.yang`
- `ietf-cmis-control-rpc@2026-07-12.yang`

The extraction script checks the source URL, SHA-256, module names, revisions, and namespaces. Pin ietf-interfaces, its imports, and iana-if-type for testing. Validate with pyang and check the schema listing and behavior on the real server. Prefer a separate deviation module with `deviate not-supported` for the entire original cmis-page list. If the server cannot apply it, explicitly deny direct operations. Record how the server advertises unsupported nodes and what errors it returns.

In the standalone environment, create Ethernet0 and Ethernet4 under `/ietf-interfaces:interfaces/interface` with iana-if-type ethernetCsmacd. The RPC's interface-name is a leafref to that name. For SONiC, verify that it maps to the existing port name. Deny creation, deletion, and renaming of parent interfaces by demo users.

| ietf-cmis-control:cmis-control under interface | Source | Handling |
|---|---|---|
| cmis-enabled, cmis-version | get_info() | Retrieve as operational data. Report false and omit the revision for absent or unsupported modules. Deny edits. |
| default-policy | running | Defaults to read-only on omission or deletion. Switching to disabled preserves existing delegation. |
| remote-read-allowed-pages | running | Convert page-num to a set of integers. Use the empty set when absent. |
| remote-write-allowed-pages | running | Convert as above. Additions delegate and deletions return control. Apply to all supported B0 banks. |

The running datastore is authoritative for configuration. The service determines effective permissions from Policy and ownership. NETCONF get-config retrieves configuration and get includes state. If candidate is used, delegate only when commit updates running. The client checks advertised capabilities and prefers writable-running. Normalize omitted defaults and explicit defaults before comparison.

## 3. Implementation boundaries

| Planned path | Implementation |
|---|---|
| integration/sonic/ | Connect RESTCONF data operations and RPCs using existing Go application registration rules. Keep required changes in patches for the corresponding commits. |
| integration/yang_server/ | Sysrepo change subscriptions, operational data, RPC subscriptions, NACM, and initial standalone data. |
| integration/adapter/ | Convert authenticated identity to Actor, adapt types, manage configuration transactions, and map errors. Own one Python service instance. |
| src/cmis_control/service.py and handover.py | Reuse validation, generation management, suppression, and restoration for prepare, commit, and abort. Keep set_policy as an immediate-commit entry point. |
| examples/, tests/integration/, and scripts/ | Protocol clients, scenarios, test host operations, result collection, initialization, and teardown. |

Path B hosts the service in the Python subscriber process. If path A crosses a process boundary between Go and Python, use a Unix domain socket restricted to a dedicated user. Pass the request ID, authenticated identity, operation, deadline, and typed arguments. If an existing conversion layer has decoded binary, pass the bytes through once. Avoid automatic retries of timed-out writes.

**Authorization.** Admins can read and change configuration and retrieve state. Operators can read configuration and state and run RPCs. Resolve the principal and role from the authenticated session. Reject role assertions in the request body. Apply server NACM or existing authorization and Level 1 authorization. The subscriber's OS user confers no blanket management role. Defer paths that cannot recover the authenticated identity.

## 4. Configuration commit and ownership consistency

The existing set_policy takes effect immediately. On failed return, it revokes write permission and enters ERROR. If the datastore aborts an edit, configuration and effective permissions can diverge. Add the processing below in Level 2. [set_policy](../src/cmis_control/service.py) · [Sysrepo change events](https://netopeer.liberouter.org/doc/sysrepo/master/html/d7/d33/group__subs__api.html)

| Stage | Service processing | External result |
|---|---|---|
| Validation | Identify the change by session and request ID. Build Policy from the complete candidate after applying the diff and validate every target. Deny unknown pages, CDB delegation, and double delegation through an alias. | Failure leaves configuration, ownership, and transfer counts intact. |
| Prepare (CHANGE) | Reserve affected slots in numeric order. Advance the configuration generation, close admission, and wait for active I/O. Save the old Policy, insertion generation, owner, host snapshots, and current writable mock values for all banks. Finish operations that can fail, including suppression and restoration on return. | Invalidate queued requests. Stop new external reads and writes and normal host writes. Keep new permissions unpublished. |
| Commit (DONE) | Verify reservation ID and insertion generation, publish the prepared Policy and ownership, and release the reservation. Perform no new device I/O. | Requests after commit can use the new permissions. |
| Abort (ABORT) | For the same insertion generation only, restore pre-prepare writable values, host snapshots, ownership, and Policy in reverse order. Keep the advanced configuration generation. | Aborting addition resumes normal host writes. Aborting removal restores the previous external values and delegation. |

- Handle a prepare failure immediately without depending on a later ABORT callback. Distinguish normal abort from host restoration failure. On restoration or compensation failure, mark affected pages ERROR and close external writes and normal host writes. Old delegation in running confers no automatic access. Have the admin delete the entry and delegate again only after restoring all banks.
- Add a side-effect-free mock snapshot for known writable regions. Exclude clear-on-read and unverified areas. For multi-interface edits, reserve every target before changing state. Compensate all prepared targets on partial failure.
- Retain reservation records across callbacks and release thread locks. Reject overlapping edits. Handle duplicate notifications without restoring twice. Use the existing three-second prepare and one-second transfer deadlines. If commit notification is lost, keep admission closed and reconcile with running before releasing the reservation.
- Removal, replacement, and safety intervention invalidate reservations. Prevent transfer of old snapshots to a new module. Close the affected page until old delegation is removed from running. On service restart, clear stale write-list entries through isolated demo initialization, check configuration consistency, and then open admission.
- Audit session, request ID, identity, target, generation, transition, failure reason, and elapsed time. Record server-side denials. Omit credentials and transfer contents.

## 5. RPCs and protocol examples

RESTCONF uses `application/yang-data+json`. The example reads two bytes from Ethernet0, bank 0, offset 128. Encode YANG uint8 in decimal and binary in Base64. [RFC 8040](https://www.rfc-editor.org/rfc/rfc8040.html) · [RFC 7951](https://www.rfc-editor.org/rfc/rfc7951.html)

```http
POST /restconf/operations/ietf-cmis-control-rpc:cmis-read
Content-Type: application/yang-data+json

{"ietf-cmis-control-rpc:input":{"interface-name":"Ethernet0","page":176,"bank":0,"offset":128,"size":2}}
```

The initial response is `{"ietf-cmis-control-rpc:output":{"data":"AAE="}}`. Omitted size defaults to one. Add the allowlist entry with the following PUT and return control with DELETE on the same URI.

```http
PUT /restconf/data/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control/remote-write-allowed-pages=176
Content-Type: application/yang-data+json

{"ietf-cmis-control:remote-write-allowed-pages":[{"page-num":176}]}
```

NETCONF adds the same list entry with edit-config. To return control, set the list element's NETCONF operation attribute to delete. After delegation, the write request and response look as follows. [RFC 6241](https://www.rfc-editor.org/rfc/rfc6241.html)

```xml
<rpc xmlns="urn:ietf:params:xml:ns:netconf:base:1.0" message-id="31">
  <cmis-write xmlns="urn:ietf:params:xml:ns:yang:ietf-cmis-control-rpc">
    <interface-name>Ethernet0</interface-name>
    <page>176</page><bank>0</bank><offset>128</offset><data>AQM=</data>
  </cmis-write>
</rpc>
```

```xml
<rpc-reply xmlns="urn:ietf:params:xml:ns:netconf:base:1.0" message-id="31">
  <status xmlns="urn:ietf:params:xml:ns:yang:ietf-cmis-control-rpc">success</status>
</rpc-reply>
```

| Failure or result | Client response |
|---|---|
| Authorization denied, unresolved leafref, type violation, invalid Base64 | Server rpc-error or RESTCONF errors. Verify that the service records no additional transfers. |
| Accepted cmis-write | Return Level 1 WriteStatus.value as status, one of success, not-permitted, invalid-params, and io-error. Omit post-write-value. |
| cmis-read or configuration | Use server error APIs to map invalid input to invalid-value, authorization to access-denied, contention to in-use, throttling to resource-denied, and I/O failure, deadlines, and restore failure to operation-failed where possible. |

Reject size=0, empty binary, and page boundary crossings in the service even if schema validation accepts them. Check server rejections before dispatch and status in RPC output individually. Record observed implementation-specific error tags.

## 6. Automated demo and acceptance

Run the server and client on an isolated Compose network with no published host ports. Generate dedicated test credentials at startup and verify SSH host keys or TLS certificates. Initialize, wait for server readiness, establish distinct admin and operator sessions, and then run these scenarios.

| Scenario | Operation | Acceptance criteria |
|---|---|---|
| 1. Basic read | Retrieve Ethernet0 state and read two bytes at B0, bank 0, offset 128. | true, version 5.0, AAE= (00 01). |
| 2. Write without delegation | As operator, write AQM= (01 03) and read again. | not-permitted and AAE= is retained. |
| 3. Delegate | As admin, add 176 and reread running. As operator, write and explicitly read back. Attempt a normal host write. | Entry exists, success, AQM=, and the host write is denied. |
| 4. Return | As admin, remove 176 and reread configuration. Perform an explicit read, another write, and a normal host write. | Entry is absent, AAE= is restored, external write returns not-permitted, and host write succeeds. |
| 5. Protected ranges | Attempt a Lower Memory write and delegate 0x9F. In an additional test, request Lower Memory while B0 is delegated. | External writes denied, CDB configuration error, configuration and memory retained. |

Run host probes in the process that owns the same mock and collect results with request IDs. Controller-side configuration and RPCs always go over the protocol. Exit nonzero on failure. On cleanup, release delegation and discard the isolated environment.

**Additional required tests.** Cover policy and allowlist combinations, default deletion, denial of state edits, denial of operator self-delegation, unsupported nodes, omitted size, all status values, read failure, incorrect namespace, and invalid Base64. Trigger an abort from another subscriber after CHANGE and verify restoration for additions and removals. Test partial multiport failure, restoration failure and retry, lost commit notifications, queued writes, insertion and removal, and restart.

**Implementation order.** First extract and validate the source modules and test path A. Then split Level 1 configuration processing and test aborts. Implement state, configuration, and authorization on the chosen server, followed by RPCs and the client. Finally rerun the complete suite and five scenarios in isolation. Rerun the 12 existing tests at each step. Record path, commits, environment, commands, counts, and failures in docs/test-results.md. Evaluate Level 3 Platform API and xcvrd coexistence independently.
