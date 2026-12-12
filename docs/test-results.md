# Level 1 test results

2026-12-12, macOS ARM64, Python 3.9.6.

| Check | Result |
|---|---|
| `PYTHONPATH=src python3 -m unittest discover -s tests/unit -v` | 12 passed. Subtests covered eight policy combinations, all 17 CDB pages, and three conditions that invalidate a queued write. |
| Standard library trace module on test discovery and execution | 96% line coverage for Mock Backend and 95% for Control Service. |
| `PYTHONPYCACHEPREFIX="$PWD/.venv/pycache" python3 -m compileall -q src tests` | Passed. |

A PyPI DNS failure prevented verification with pytest and pytest-cov. The coverage figures are line coverage from trace. Branch coverage was unmeasured.

# Level 2 implementation verification

| Check | Result |
|---|---|
| `PYTHONPATH=src python3 -m unittest discover -s tests/unit -v` | All 12 existing tests passed. |
| `PYTHONPATH=src python3 -m unittest discover -s tests/integration -v` | Eight passed, including six adapter tests with simulated Sysrepo notifications and two draft extraction tests. |
| pyang, model loading into Sysrepo, and Netopeer2 protocol traffic | Pending at this stage. The tools were absent from PATH and DNS resolution failed for the IETF draft download. |
| SONiC RESTCONF | Pending at this stage. Image and runtime selection were still open. |

## Verification on Raspberry Pi 5

Debian 13.7, aarch64, Docker Engine 29.9.3, Docker Compose v5.7.1.

- pyang 2.7.1 ran `pyang -p deps:yang deps/*.yang yang/*.yang` and validated both Revision 04 modules, the deviation, and their dependencies.
- The dependency schemas came from YangModels at `96d24d44daa1dc61760b5f352487c1bd5d90a6f1`. The SHA-256 digests for ietf-interfaces@2018-02-20.yang and iana-if-type@2021-06-21.yang were `f6faea9938f0341ed48fda93dba9a69aa32ee7142c463342efec3d38f4eb3621` and `4d9177e117a485b23f93287b51ddf21eeec96618a2d6b926851eabbedccea536`, respectively.

| Dependency | Version | Tagged revision |
|---|---|---|
| libyang | v4.2.2 | `3d07c3a71534a580c3960907da17568eff7e5c64` |
| Sysrepo | v4.2.10 | `1a9e66c60e53333f8443188a5e5c9d13153f3de2` |
| libnetconf2 | v4.1.2 | `84c60d815a10a4f9a99f6c003f7232808eb8ac7a` |
| Netopeer2 | v2.7.0 | `e934dbf51a3ebaf89544e6c69d5cebcb210719d9` |
| sysrepo-python | 1.2026.10.22 | `d5c775e3166540c4981b98057f96d01b8f8c6d47` |

- The `cmis-level2-poc:pi` image ID was `sha256:d0852fa5bc94191deaac1edb55b43b2227949bdbefa7b0c4e853e3e3e4391d6b`. It ran with `--network none` and used the container loopback to reach Netopeer2 over NETCONF and SSH.
- The container test exited with code 0. It verified a basic read, write denial without delegation, successful writes after delegation, restoration and write denial after return of control, and Lower Memory and CDB restrictions. An operator's attempt to update an allowlist was denied. [Container test](../integration/yang_server/container-demo.sh)
- The Mock Host Manager in the same service returned `FORBIDDEN` for a normal write during delegation and `allowed` after return.
- Local adapter tests covered multiport compensation and module removal and insertion. Those cases remained unverified on the real server, along with the SONiC RESTCONF path at this stage.

### NETCONF failure tests before Level 3

Ran `container-demo.sh --failures` in the same isolated Netopeer2 container on Raspberry Pi 5. The logs saved on the Pi were retrieved over SSH and confirmed all three results and the injected failure.

| Case | Result over NETCONF |
|---|---|
| Abort delegation addition | The running datastore gained no allowlist entry and both banks retained their values. External writes were denied on both banks. |
| Abort delegation removal | The running datastore retained the allowlist entry and both banks regained their modified values and external write permissions. |
| Bank 1 restoration failure | Observed `IO_FAILURE`. External writes were denied on both banks even while the entry remained in running. Retrying the removal restored both banks and kept external writes denied. |

Normal Mock Host Manager writes returned `FORBIDDEN` during delegation and `allowed` after the retry returned control.

## Level 3 implementation verification

Raspberry Pi 5, Debian 13.7, aarch64. See the [upstream analysis](upstream-analysis.md) for the SONiC baseline commits.

| Test | Result |
|---|---|
| Existing Python unit and adapter tests | 20 passed on the Pi. |
| Real Platform API and local bridge | Six passed on the Pi. The pinned `SfpOptoeBase.read_eeprom()` returned known values at 22656 for bank 0 and 55424 for bank 1. Tests covered unsupported banks, write denial, removal and insertion, locks held by another process, deadlines, and configuration reconciliation. |
| Go-to-Python RPC | Compiled the integration with Go 1.24.13 and minimal translib type definitions. Unauthenticated callers and the admin role were denied. The operator could read bank 1 through the Unix socket and real Platform API. |
| SONiC patch validation | All three patches passed `git apply --check` against upstream files at the corresponding commits. |
| Level 3 NETCONF path | Passed in the isolated Netopeer2 container on the Pi. Verified the CMIS revision, both B0h banks, read policy, unsupported bank denial, and external write denial. Logged the actual SONiC module path and linear offsets 22656 and 55424. |
| Real xcvrd and SONiC RESTCONF | Both passed in the Pi's ARM64 compatibility environment, as detailed below. Confirmed from the public build listing that VS build 1300588 matched the baseline revision. Booting the complete VS image remains open. |

The same Pi test script reran all five standard and three failure scenarios from Level 2 successfully. The saved logs for all three modes were checked over SSH.

### RESTCONF configuration integration tests

Raspberry Pi 5 ran Redis 8.0.2 with TCP disabled and a dedicated Unix socket, together with the pinned SONiC Platform API.

| Test | Result |
|---|---|
| Python CONFIG_DB tests | Two passed. Covered data and state retrieval, read-list changes, denial of operator configuration and write delegation, reload at startup, and reconciliation after a WATCH conflict closed admission. |
| Go RPC and data integration tests | Two passed. Covered CMIS path detection, authenticated identity, adding and deleting Redis configuration, reading bank 1 through the real Platform API, and denial after deletion. Go built with minimal translib type definitions. |
| SONiC OpenAPI generation | Ran the pinned mgmt-framework pyang plugin on the Pi and generated specifications and Go routes for cmis-read, cmis-write, and CMIS data operations under ietf-interfaces. |
| Full SONiC Management Framework | Built the pinned revision for ARM64 on the Pi and passed the HTTPS integration test. Verified unauthenticated denial, CMIS state, role enforcement, adding a read-list entry, a bank 1 RPC, `not-permitted` for external writes, and denial after deleting the entry. |

CVL used libyang 3.12.2 and the upstream NOEXTDEPS patch, matching SONiC 202605. The test contacted the real SONiC `rest_server` over loopback with `--network none` and verified the generated certificate. The final image ID was `sha256:1716bbbb25df42f9c4074a82f84bfe064f199ea51c8ee45147e1fc0c09f54ab0`. The success log is `restconf-https-auth.log` on the Pi.

### Monitoring coexistence with real xcvrd

The Pi's ARM64 compatibility container connected pinned upstream xcvrd and swsscommon to dedicated Redis. While monitoring mode (`--skip_cmis_mgr`) reported virtual SFP temperatures of 31, 32, and 33°C in STATE_DB, the CMIS service performed 44 alternating reads from banks 0 and 1. Every response matched. Removal cleared TRANSCEIVER_INFO, and reinsertion reported the new CMIS revision 5.1. This monitoring test covered xcvrd independently of full pmon startup and CMIS Manager datapath control.

The final test enabled CMIS Manager and verified all three temperature updates, 45 concurrent reads, removal, and reinsertion. `TRANSCEIVER_STATUS_SW` showed REMOVED after removal and READY after reinsertion. The Pi log is `xcvrd-manager-state.log`. The final image ID was `sha256:ee7c0c971c8c104e57295e890461da46b8aaffa69f7d327a16996e0b5ab9a1b9`. Lane-level datapath control and booting a full SONiC-VS image remain unverified.
