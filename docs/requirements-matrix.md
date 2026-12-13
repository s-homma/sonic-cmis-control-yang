# Revision 04 requirements matrix

Working matrix for Phase 7, updated with the 2026-12-13 Pi Docker results. Status applies only to the named environment and requirement. [Draft text](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04) · [YANG originals and deviation](../yang/) · [Recorded evidence](test-results.md) · [Planned acceptance tests](level4-design.md#acceptance-sequence)

VERIFIED means the specified scope has an observed result. IMPLEMENTED_NOT_VERIFIED means code exists without sufficient runtime evidence. PARTIALLY_IMPLEMENTED indicates incomplete coverage. NOT_IMPLEMENTED indicates a gap. NOT_APPLICABLE indicates a condition outside the selected profile. Schema and descriptive entries distinguish model definitions from uppercase normative language. Planned case IDs provide no execution evidence.

| Draft § | ID and requirement | Normative level | Implementation file | Test case | Environment | Status | Limitation |
|---|---|---|---|---|---|---|---|
| 4.1 | C01 cmis-enabled and cmis-version | Schema | integration/yang_server/adapter.py, integration/sonic/restconf/bridge.py | Level 3 NETCONF and HTTPS | Pi virtual SFP | VERIFIED | Tested profile only |
| 4.1 | C02 default-policy, read list and write precedence | Schema | src/cmis_control/policy.py | test_policy_matrix | Mock | VERIFIED | Safe ranges only |
| 4.1 | C03 read policy persistence | Schema | integration/sonic/restconf/config_db.py | test_restconf_policy_persistence | Pi Redis and SONiC | VERIFIED | Read policy only |
| 4.1 | C04 write-list edit and restoration | MUST on return | src/cmis_control/service.py, integration/yang_server/adapter.py | Five scenarios and failure suite | Mock over SSH | VERIFIED | Two fictional banks |
| 4.1 | C05 write-list edits on SONiC | Schema | integration/sonic/restconf/bridge.py, integration/yang_server/adapter.py | netconf-emulator, restconf-emulator | Pi compatibility containers with SSH and HTTPS | VERIFIED | One fictional page. Full fault coverage is tracked separately |
| 4.1 | C06 cmis-page and value descendants | Schema | integration/yang_server/adapter.py, integration/sonic/restconf/bridge.py | netconf-register-data, restconf-register-data and component abort checks | Pi writable fixture over SSH and HTTPS | PARTIALLY_IMPLEMENTED | Verified a two-byte configuration value at offset 128 on each B0h bank. Mock and read-only NETCONF retain the deviation. Other ranges and metadata remain open. [Evidence](test-results.md#direct-datastore-register-edit-checkpoint) |
| 4.4 | R01 cmis-read enforces policy | MUST | src/cmis_control/service.py, src/cmis_control/backends/sonic.py | Level 3 HTTPS and SSH | Pi virtual SFP | VERIFIED | Bounded regions only |
| 4.4 | R02 cmis-write enforces policy | MUST | src/cmis_control/service.py | test_end_to_end, five scenarios | Mock over SSH | VERIFIED | No real platform I/O |
| 4.4 | R03 deny unlisted writes | MUST | src/cmis_control/backends/sonic.py | test_native_api_read_and_mapping | Pi SONiC | VERIFIED | Read-only backend. Writable-mode denial also passed in both protocol demos |
| 4.4 | R04 successful controller writes via SONiC | RPC definition | src/cmis_control/backends/sonic_emulator.py | test_real_api_and_isolation, netconf-emulator, restconf-emulator | Pi SONiC virtual file | VERIFIED | Both banks of B0h |
| 4.4 | R05 status and binary output | Schema | integration/yang_server/adapter.py | test_rpc_encoding_status_and_roles, netconf-emulator, restconf-emulator | Mock adapter and Pi compatibility containers | VERIFIED | Both protocols checked successful post-write-value and not-permitted |
| 5 | H01 no autonomous host changes during delegation | MUST NOT | src/cmis_control/mock_host.py | test_five_scenarios_and_ownership | Mock | VERIFIED | Includes host resumption |
| 5 | H02 host suppression while delegated | MUST NOT | integration/sonic/emulator_platform.py | test_shared_gate_across_processes, xcvrd-handover | Pi SONiC compatibility container | VERIFIED | A probe inside xcvrd exercised the guard. DOM monitoring continued |
| 5 | H03 enforce host settings on return | MUST | src/cmis_control/transactions.py | test_failed_restore_stays_closed_and_can_retry | Mock and SSH | VERIFIED | See H04 for the emulator retry |
| 5 | H04 two-bank host restoration | MUST | src/cmis_control/emulator_service.py | test_restore_failure_requires_successful_retry, xcvrd-handover, netconf-emulator, restconf-emulator | Pi SONiC virtual file and compatibility containers | VERIFIED | Both protocols restored both banks. Bank 1 fault and retry verified in the xcvrd run |
| 5 | H05 reject unapplied queued writes | SHOULD | src/cmis_control/service.py | test_waiting_write_is_invalidated | Mock | VERIFIED | Worker and process races pending on SONiC |
| 5 | H06 notify after safety intervention | SHOULD | No notification producer | S09 planned for audit only | Both profiles | NOT_IMPLEMENTED | Audit is not a standard notification |
| 6 | D01 staged deployment and validated delegation | RECOMMENDED / SHOULD | integration/sonic/virtual_platform.py | Read-only Level 3 demos | Isolated lab | PARTIALLY_IMPLEMENTED | Production deployment excluded |
| 7 | P01 targeted register access | SHOULD for clients | integration/sonic/netconf_client.py | Level 3 SSH | Pi | VERIFIED | Targeted reads only |
| 7 | P02 rate-limit remote operations | SHOULD | src/cmis_control/rate_limit.py | test_rate_limit | Mock | VERIFIED | Per interface, no measured shared-bus recommendation |
| 7 | P03 filtering and bounded datastore retrieval | SHOULD | yang/cmis-control-poc-deviations.yang | Deviation | Both profiles | NOT_APPLICABLE | No direct page subtree |
| 7 | P04 minimum monitor interval | MUST when supported | No monitor engine | Out of scope | Both profiles | NOT_APPLICABLE | Monitor absent |
| 9.1 | S01 Lower writes and CDB delegation prohibited | MUST NOT | src/cmis_control/handover.py, src/cmis_control/service.py | test_forbidden_regions_and_roles | Mock | VERIFIED | Repeat on writable emulator |
| 9.1, 9.2 | S02 host-critical pages and CoR | SHOULD NOT delegate, operator MUST prevent overlap | src/cmis_control/backends/sonic.py | test_native_api_read_and_mapping | Pi SONiC | PARTIALLY_IMPLEMENTED | Read restrictions tested, writable host guard pending |
| 9.2 | S03 restrict configuration and RPC access | SHOULD and local role policy | integration/yang_server/nacm.xml, integration/sonic/restconf/cmis_poc.go | Level 2 SSH, Level 3 HTTPS and restconf-emulator | Pi | VERIFIED | RESTCONF writable mode denied unauthenticated access and operator edits. Writable NETCONF role-negative cases remain open |
| 4.2, 4.3, 4.5 | X01 Primitive, Action and Monitor | Outside profile | No modules loaded | None | Both profiles | NOT_IMPLEMENTED | No equivalence or monitoring claim |

Before Level 5 acceptance split remaining compound entries by data node, protocol and environment, attach run IDs and primary logs, and review every normative statement against the pinned text. Preserve failures and skipped checks. Keep proposals for later revisions separate.
