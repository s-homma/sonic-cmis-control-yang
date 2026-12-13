# Level 4 detailed design — Full Control PoC

2026-12-12 • Design for implementation • [Architecture](architecture.md) · [Baseline and API experiment](test-results.md#level-4-design-baseline)

The target is reversible delegation of the fictional vendor page B0h on a shared virtual module. Preserve the existing mock and read-only modes, the two [Revision 04](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04) schemas, and their public operations. The requirements below describe proposed behavior. See the [implementation results](test-results.md#level-4-implementation-verification) for executed cases and open acceptance checks.

## 1. Existing paths and change points

| Entry | Existing call chain | Required change |
|---|---|---|
| HTTPS RPC | [0003](../integration/sonic/patches/0003-mgmt-framework-cmis-auth.patch) pamAuth → handler.invokeTranslib → [0002](../integration/sonic/patches/0002-mgmt-common-cmis-action.patch) Action → [cmisPocAction → callCmisBridge](../integration/sonic/restconf/cmis_poc.go) → Unix socket → [Bridge.dispatch](../integration/sonic/restconf/bridge.py) → Adapter.rpc | CMIS dispatch returns before the normal Action mutex. Carry request identity, deadline and authenticated user end to end. Bound input before buffering. |
| HTTPS configuration | invokeTranslib → CmisPocData → same socket → Bridge.data → [ConfigPolicies.edit](../integration/sonic/restconf/config_db.py) → WATCH → prepare → EXEC → finish | Read and persist both lists. Remove the unconditional write-list denial only in the verified mode. Preserve untouched fields on every edit. |
| SSH RPC | Netopeer2 → NACM → Sysrepo subscription with extra_info → [Adapter.rpc](../integration/yang_server/adapter.py) → service.read/write | Retain user checks, use the common result with optional verified bytes and set REQUEST_ID for writes. |
| SSH configuration | ietf-interfaces subscription → Adapter.change → policies → [PolicyTransactions.prepare / finish](../src/cmis_control/transactions.py) | Replace the assumption that every writable backend supports mock snapshot and restore_snapshot. Extend reconciliation beyond read-only changes. |
| Service | [CmisControlService._transfer](../src/cmis_control/service.py) → _check_access → _read / _write → [SonicBackend](../src/cmis_control/backends/sonic.py) → VirtualSfp → SfpOptoeBase | Today only reads refresh capabilities, a missing mock host denies writes, writable_regions is empty and write raises FORBIDDEN. Preserve these denials in the base backend. |
| Host | xcvrd → CMIS Manager / DOM → chassis SFP → CMIS API → EEPROM callbacks → VirtualSfp | [Audit and intervention points](xcvrd-access-analysis.md). Replace the unrestricted host Boolean in the writable fixture with a gate shared by all host paths. |

## 2. Backend and service contracts

| Profile | Construction | Write capability |
|---|---|---|
| mock | Existing create_mock_service and MockHostManager | Preserve deterministic tests and safe region snapshots. |
| sonic | Existing create_sonic_service and SonicBackend | Read-only, including any future physical provider. No writer token, no write regions, no delegation. Reject calls directly at the backend too. |
| sonic-emulator | New create_emulator_service in integration/sonic/virtual_platform.py creates a verified fixture, host coordinator and SonicEmulatorBackend | Conditional on all checks below. Failure stops this mode. No fallback to a mock or a generic chassis. |

- Keep [Address and Region](../src/cmis_control/backends/base.py), [Policy](../src/cmis_control/policy.py), Slots and the existing lease map. Introduce an explicit handover coordinator with prepare_add, prepare_remove, commit, compensate and reconcile operations. Supply separate mock and emulator implementations. A missing coordinator always rejects delegation. Keep replace_module and mock probes exclusive to the mock. Replace host-is-None mode tests in service, transactions and adapter startup with explicit capabilities.
- Add a service `write_result(actor, interface, page, bank, offset, data: bytes, *, deadline=None)` returning immutable `WriteResult(status: WriteStatus, post_write_value: Optional[bytes])`. Keep `write(...)` as a wrapper returning only status. Preserve legacy mock responses. The emulator's verified transfer returns the actual bytes read in the same critical section. Share the transfer path with restoration but require a private purpose-specific permit for each mutation. Keep the existing backend integer count contract for legacy calls. Never pass an upstream bool as a byte count.
- A permit binds run, slot, identity, epoch, operation, transaction or lease ID, exact address and length. Construct only inside the coordinator or after operator authorization. Host, restore, compensation, safety and sensor injection cannot be requested via the RPC. Validate again at the virtual SFP. Reject an unscoped write and fail any service read that attempts an implicit write.
- Reuse the per-slot worker in SonicBackend._submit. Run the entire locked transfer in one worker. A callback holding a flock must never submit a second job that reacquires it. Use non-submitting locked primitives for multiple bank operations. Reconcile unfinished workers as specified in [failure recovery](failure-recovery-design.md).

### Proving the destination

1. Build the emulator only in the isolated Linux test launcher with the pinned upstream module and the exact test SFP factory. Verify the loaded writer's module path and build manifest digest. Do not accept a supplied SFP object, raw pathname, RPC flag or environment variable as proof.
2. Initialize a fresh private local tmpfs with a new fixture UUID and a versioned profile. The launcher records trusted directory, lock and image device/inode pairs, creator UID, mapping, insertion generation, image size and profile digest outside the writable image. Only the fixture controller may replace directory entries. Require the same mount and lock identity for the controller, service and host. Reject legacy marker-only fixtures in writable mode.
3. Open relative to the trusted directory descriptor using fixed numeric names, no symlink traversal and O_NOFOLLOW. Reject unexpected mounts, devices, links, owners, modes, sizes, stale generations and unknown files. Require a single-link regular EEPROM of 55,552 bytes for this profile. Check file metadata with fstat and compare to the controller record under flock. Check identifier, revision, paged memory, bank advertisement and profile markers. Abort on any mismatch.
4. Give SfpOptoeBase.get_eeprom_path a thread-local `/proc/self/fd/<fd>` for this scoped, pinned descriptor. Verify that reopening resolves to the same inode, keep the descriptor live through verification, then clear the binding and close it in finally. Disable set_optoe_write_max, set_optoe_write_timeout and set_optoe_max_bank_size in this subclass. Their path substitution could otherwise reopen the EEPROM itself for a sysfs update. Prohibit mounts of hardware devices, writable sysfs and host control sockets. See [security checks](security-review.md).
5. Revalidate presence, generation and topology on each use. Serialize fixture mutation with the same lock. The file is a test artifact. None of these checks qualifies a physical device for writes.

## 3. Address and transfer algorithm

Use [CmisPage.linear_offset](https://github.com/sonic-net/sonic-platform-common/blob/910b38bc5d94eb3475cd670a42a0f95250bdc184/sonic_platform_base/sonic_xcvr/mem_maps/public/cmis/pages/page.py#L32-L56) from the pinned build. For B0h the expected value is `(256 * bank + 176) * 128 + offset`. Reject invalid banks before conversion. Require exactly two advertised banks in this profile. A future profile must define restoration for **every** bank before delegation.

| Region | Remote read | Remote write and verification |
|---|---|---|
| Lower 0–1 | Under read-only only, normalize page and bank to zero | Always deny all Lower writes, including selectors. |
| 01h, bank 0, offset 142 | One byte under policy | Deny. |
| B0h, bank 0, 128–129 | Under policy, linear 22656–22657 | One or two bytes contained in range. Default 00 01. |
| B0h, bank 1, 128–129 | Under policy, linear 55424–55425 | Same rules and default. |
| B0h, 130–131 | Readable, including as part of 128–131 | Never write or restore. Port 1 ends in 2a/2b and port 2 in 3a/3b. |
| Other bytes including CDB 9Fh–AFh, CoR, unknown and host-critical fields | No external access | Never delegate or write. Keep the sentinel at 51456 intact. |

1. Authorize the authenticated operator, validate a registered name and strict uint8 page, bank and offset (exclude bool). Require bytes, size 1–128 and no crossing 127/128 or 255/256. Read size defaults to one. Reject an empty buffer and require len(data) == address.size again at the backend. Apply per-interface and aggregate per-slot token buckets once each, atomically. Start at 10/s, burst 20, using a monotonic clock.
2. Capture the request epoch **before** any queue or refresh. Check current lease and region before scheduling a write. Refresh the target on writes as well as reads. A changed identity invalidates the old request. Complete admission under the [handover rules](control-handover-design.md). The default one-second I/O budget includes waiting and read-back.
3. With the physical lock held, recheck the complete range, identity, policy revision, gate, deadline and permit. Call `sfp.write_eeprom(linear, len(data), bytearray(data))` once. Require `result is True`. False, None, integers, short counts, exceptions or timeouts cannot produce success. The upstream implementation ignores the return count from file.write. The [baseline probe](test-results.md#level-4-design-baseline) illustrates the resulting risk.
4. Read the exact requested range with _read_exact under the same lock. Require exact byte equality, unchanged identity and remaining time. This establishes the resulting value, even if a byte already held that value. It cannot prove the number of bytes physically transferred. Treat every uncertain effect as a recovery event. No read-back on protected registers or on denied calls.
5. Return success with verified bytes only after the operation record is complete. Log the loaded API path, function, request, slot, generation, linear address, lock wait and outcome. Record before/after values only for the fictional fixture in restricted test traces. Measure those extra reads separately.

## Protocol contracts

### Common rules

The admin edits governance and reads state. The operator reads governance/state and executes the two RPCs. Deny unknown principals, admin RPCs and operator edits before dispatch. Decode Base64 in Adapter.rpc at the boundary. Bound inputs first, validate alphabet, padding and canonical re-encoding, allow only XML lexical whitespace where applicable, and reject unknown or duplicate fields. The Python service receives bytes. Encode actual read-back as post-write-value only for a successful verified write. No request echo or second unlocked read.

| Condition | Accepted cmis-write status | Read or configuration handling |
|---|---|---|
| Range, unsupported bank, unknown interface | invalid-params if validation reaches service | invalid-value or data-missing, HTTP 400 or 404 |
| Governance, closed lease, protected byte, non-CMIS | not-permitted | access-denied or operation-failed for a reservation, HTTP 403 or 409 |
| Rate limit | not-permitted with RATE_LIMIT audit reason | resource-denied, HTTP 503 |
| Absent or stale insertion, lock timeout, I/O failure | io-error | operation-failed, HTTP 409 for stale identity, 503 for timeout or unavailable service, 502 for backend failure |
| Verified transfer | success | Normal data response |

Malformed payload, failed authentication, denied role or schema rejection before invocation produce protocol errors, without a fabricated write status. Record actual Netopeer2 error tags and RESTCONF error bodies. HTTP 200 on an executed RPC carries the YANG status even for not-permitted. A lost response is an unknown client result.

### RESTCONF over HTTPS

- GET `/restconf/data/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control` including both lists and default, respecting content filters. PUT `remote-write-allowed-pages=176` beneath it with `{"ietf-cmis-control:remote-write-allowed-pages":[{"page-num":176}]}`. Require an identical URI and body key. Return 201 with Location for creation and 204 for replacement. PATCH existing entries only. DELETE removes exactly one entry, returns 204, or 404 when absent.
- Store each `CMIS_CONTROL|<name>` hash with default-policy, both lists as sorted JSON integer arrays, revision and transaction ID. Missing legacy write list means empty. Fail closed on malformed data. WATCH all alias keys and PORT rows, read the whole candidate, compare to the service revision, prepare, MULTI/HSET/EXEC, check every result and verify committed data before finish. Use immutable replacement of the edited field. A no-op cannot clear ERROR. Route every policy mutation through this writer.
- POST `/restconf/operations/ietf-cmis-control-rpc:cmis-write` with `{"ietf-cmis-control-rpc:input":{"interface-name":"Ethernet0","page":176,"bank":0,"offset":128,"data":"AQM="}}`. Expected delegated output is `{"ietf-cmis-control-rpc:output":{"status":"success","post-write-value":"AQM="}}`. Follow with explicit cmis-read size 2.
- Adjust the Go 1.5 s round trip for **edits** to 4 s around the 3 s prepare budget. Pass remaining time into service calls, with a bounded response margin. Preserve 4 KiB JSON and 8 KiB framed bridge limits. Give authenticated edits a separate bounded Unix receive queue, with priority after the current request. Keep policy dispatch serial so a revocation and an ordinary operation cannot race datastore publication. An idle ordinary connection uses at most 250 ms to send its frame. Keep slow requests out of state locks.

### NETCONF over SSH

- Reuse [NACM](../integration/yang_server/nacm.xml), the [XML examples](level2-design.md) and the subscription on the augmented ietf-interfaces tree. Require authenticated session metadata. Use running edit-config with the list key 176 for merge and delete. Resolve changes against committed desired configuration, including stale entries needing deletion. Reject unknown target names instead of silently dropping edits.
- CHANGE prepares the complete candidate keyed by service epoch, NETCONF session, request ID and user. DONE finalizes, ABORT compensates. A callback failure must perform its own cleanup. Keep pending records until all affected slots are resolved. Reconcile from an independent running session outside callbacks. A failed DONE can leave running committed and access disabled.
- Run the identical two-bank cases through actual Netopeer2. The isolated server passes the authenticated loopback SSH client port as Sysrepo originator data. The subscriber binds each CMIS write to the corresponding socket inode of the verified frontend process and checks it before mutation and after read-back. This detects TCP connection loss in the test container. Keep the original mock and read-only suites intact.

## Implementation increments and restart points

Each increment leaves the read-only factory unchanged. Run the original suites before and after each change. Save the source revision, commands, observed result, remaining blockers and next test in the progress log. A partial increment must leave the new listener disabled.

| Order | File and method boundary | First independently runnable check |
|---|---|---|
| 1a | integration/sonic/fixture.py initialize and replace, virtual_platform.py load_ports and VirtualSfp | Add a separate versioned fixture profile. Prove identity pinning and negative destination tests in tests/integration/test_sonic_emulator.py. |
| 1b | src/cmis_control/backends/sonic.py shared probe and worker helpers, new backends/sonic_emulator.py verified transfer | Convert the recorded file probe into automated two-slot tests. Require exact read-back and no mutation on invalid data. Keep the API-only harness disconnected from management servers. |
| 2a | locking.py, handover.py, service.py and transactions.py | Add deterministic ticket and compensation tests with the mock. Then verify process-shared gates and the recovery record on the emulator. |
| 2b | integration/sonic/coexistence/sonic_platform/platform.py, port_schema.py, observer.py and the VS registration patch | Attach the real host probe and prove matching lock inodes, blocked host calls and continued monitoring in the compatibility container. |
| 3a | restconf/cmis_poc.go, bridge.py, config_db.py, run.sh and management patches | Test Redis conflicts using the isolated socket, then repeat the protocol contract over real HTTPS. |
| 3b | integration/yang_server/adapter.py, failure_harness.py and integration/sonic/netconf_client.py | Reuse the mock cases with a separate emulator launch. Compare SSH results to the HTTPS run. |
| 4 | tests/integration and isolated process harness | Execute F01–F11 and S01–S09. Attach case-level results and unresolved limitations before reviewing Level 4. |

## Acceptance sequence

| ID | Required observation |
|---|---|
| L4-REG | Repeat the baseline, five mock NETCONF scenarios, three failure cases, read-only NETCONF and HTTPS, Go tests and xcvrd monitoring. No new regression or silent skips. |
| L4-API | Real upstream write and read calls for 128, 129 and 128–129, both banks, two ports. Compare the entire fixture outside the allowed delta, including 51456. Reject bank 2, unknown profile, absent, flat, replacement, invalid lengths, boundary crossing and all protected ranges. |
| L4-HOST | Actual xcvrd process probe before, during and after delegation. Same slot and inode, blocked calls never reach the writer. Retain monitoring and standard-page traffic. |
| L4-RC / L4-NC | Compare committed configuration, both RPC results, alias behavior and restored values over real HTTPS and SSH. Exercise both defaults, read-only entries, write precedence, role failures and restart separately. |
| L4-TXN / L4-FAULT | Run the [fault matrix](failure-recovery-design.md) with barriers. Require safe recovery on both banks, no stale write or premature host resumption and no replay of ambiguous remote requests. |
| L4-SEC | Complete [negative tests](security-review.md) with zero physical writer calls. Attach run manifests, redacted logs and source paths for each case. |

Level 4 remains open until every row has evidence. See the [acceptance review](level4-acceptance.md) for the latest decision and [test results](test-results.md) for observed outcomes and skipped checks.
