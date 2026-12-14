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

## Level 4 design baseline

Measured 2026-12-12 before implementation changes at cce3080. The Pi used a pre-existing source copy. The combined SHA-256 of sorted per-file SHA-256 lines for Python, Go and patch files under src, tests and integration matched the Mac at `5583e6925828a4e673d2570d3b9590674b6ffe5434b711020f7b536200605768`. The two extracted modules and cached draft matched the [manifest](../yang/cmis-source.json). The deviation matched across machines. No sources were deployed for this run.

| Environment | Check | Passed | Failed | Skipped | Wall time |
|---|---|---:|---:|---:|---:|
| macOS 26.2 arm64, Python 3.9.6 | unit | 12 | 0 | 0 | 0.13 s |
| Same Mac | integration | 8 | 0 | 8 | 0.08 s |
| Raspberry Pi 5, Debian 13.7 aarch64, Python 3.13.5 | unit | 12 | 0 | 0 | 0.196 s |
| Same Pi, pinned SONiC sources and isolated Redis 8.0.2 | integration | 16 | 0 | 0 | 0.664 s |
| Same Pi, pyang 2.7.1 | Both original modules, deviation and two pinned imports in one invocation | 1 | 0 | 0 | 0.271 s |
| Mac, cached upstream target files | git apply --check on each of the three existing patches | 3 | 0 | 0 | 0.00 s each at timer precision |

Run the two discovery commands below on each machine. On the Pi first set PYTHONPATH as in the [SONiC instructions](../integration/sonic/README.md), add the Redis client package directory and set CMIS_TEST_REDIS_SOCKET to a fresh private Redis Unix socket. Start Redis with TCP disabled, socket mode 700, snapshots and AOF disabled, then stop that instance after testing. The six Platform API and two CONFIG_DB tests skipped on macOS all ran on Linux. The discovery timings include interpreter startup.

```sh
# Mac only
export PYTHONPATH=src
# Both environments, with their respective paths
python3 -m unittest discover -s tests/unit -v
python3 -m unittest discover -s tests/integration -v
# Pi, with the schema dependency directory named deps
pyang -p deps:yang deps/*.yang yang/*.yang
```

Rechecked buildimage b675801, platform-common 910b38b and platform-daemons d1411ff on the Pi. See [full SONiC 202605 revisions](upstream-analysis.md) for the source and management pins. Checked [0001 VS](../integration/sonic/patches/0001-vs-virtual-sfp.patch), [0002 translib](../integration/sonic/patches/0002-mgmt-common-cmis-action.patch) and [0003 authentication](../integration/sonic/patches/0003-mgmt-framework-cmis-auth.patch) against the cached Level 3 files. Patch applicability does not establish a successful build.

### Isolated API experiment

One 0.135 s Python process on the Pi used a temporary 55,552-byte fixture.image(1) file. It verified a new, single-link regular file owned by the test user, opened with O_NOFOLLOW, and exposed the descriptor via /proc/self/fd to a test subclass overriding only get_eeprom_path. Loaded `sonic_platform_base/sonic_xcvr/sfp_optoe_base.py` from the pinned platform-common checkout. Used CmisPage.linear_offset, SfpOptoeBase.write_eeprom and read_eeprom. Values are hexadecimal.

| B0h bank, offset | Linear | Before | Buffer and requested length | Return | Read-back |
|---|---:|---|---|---|---|
| 0, 128 | 22656 | 00 01 | 01 03, 2 | True | 01 03 |
| 1, 128 | 55424 | 00 01 | 01 07, 2 | True | 01 07 |
| 0, 128, intentionally undersized buffer | 22656 | 01 03 | 00, 2 | True | 00 03 |

Full image comparison after each valid write found only the expected changes. The final case demonstrates that an undersized caller buffer can produce partial modification with a true response. It does not simulate an OS short write. This was a direct API experiment without service, RPC, delegation or xcvrd. The read-only backend remains unchanged.

### Checks not repeated

No container ran during this baseline. Docker was absent on the Mac. On the Pi the Docker CLI reported 29.9.3 and Compose v5.7.1. The daemon socket denied access and sudo required interactive authentication. Current image availability and IDs could not be confirmed. The historical IDs above for NETCONF (d0852fa5bc94), RESTCONF (1716bbbb25df) and Manager-enabled coexistence (ee7c0c971c8c) are prior evidence only. Real SSH, HTTPS, Go builds/tests, xcvrd and full VS were not rerun. Repeat the [server](../integration/yang_server/README.md) and [SONiC](../integration/sonic/README.md) procedures on an authorized Docker host before accepting Level 4.

## Level 4 implementation verification

The emulator uses the pinned SONiC implementation on newly created regular files in Linux tmpfs. The Pi ran Debian 13.7 with Python 3.13.5 and local Redis 8.0.2 over a private Unix socket. The direct demo was run through the CMIS Control Service. No physical device was accessed.

| Check | Result |
|---|---|
| Unit discovery on the Pi | 12 passed, zero skipped |
| Integration discovery on the Pi | 32 passed, zero skipped |
| Go component checks on the Pi | Two passed with minimal translib declarations and an actual read-only Unix bridge, Redis and Platform API. |
| Standalone emulator demo on the Pi | Passed the initial denial, shared host gate, both banks, return and bank 1 restoration retry |
| Shared gate across processes | Host SFP called the common writer in a second process. Both banks were blocked during delegation and returned to host access after verified restoration. |
| Redis and protocol adapter | Verified both policy lists and write-back using isolated Redis and bridge dispatch. Injected transport loss after committing EXEC and verified the retained entry did not grant write access. Sysrepo change, abort and done were simulated in process. |
| Delayed I/O | Observed a write complete after a timeout and verified that the lease stayed closed until administrative return restored both banks. |
| Live xcvrd and writable RESTCONF/NETCONF | All three container runs passed. See the Docker checks below for the exercised cases and remaining acceptance work. |
| Fixture safety intervention | Verified that both writers stay blocked and host settings stay untouched until clearance and administrative return. |
| Full process restart, security, hardware and VS | Acceptance pending. A new writer starts with a fresh fixture. Recovery of an old fixture and complete topology and process fault scenarios have no passing evidence. |

Follow the [writable emulator commands](../integration/sonic/README.md#5-run-the-writable-emulator). Docker-free replay runs both Python discovery commands with the pinned Platform API on PYTHONPATH and a private Redis socket with TCP, snapshots and AOF disabled. The Docker checks below extend these component results.

### Level 4 Pi Docker checks

Run on 2026-12-13 JST by the operator on Raspberry Pi 5 with Debian 13.7 aarch64 and Docker Engine 29.9.3. All three runs used `--network none`, read-only source mounts, and virtual EEPROM on tmpfs. The [pinned SONiC source revisions](upstream-analysis.md) were checked before execution. SHA-256 checks matched all 63 input files under src, integration, tests, scripts, yang and examples with the local source. The digest of the sorted per-file checksums was `8b5d7dd546b96151321c8ef622274d486aaf604e933ce22db2b1445c6944cad8`. The comparison excluded archive metadata sidecars and bytecode caches.

| Named check | Result | Duration | Observed behavior |
|---|---|---:|---|
| xcvrd-handover | Pass | 5 s | A probe inside xcvrd was denied at both B0h bank offsets during delegation and allowed before delegation and after return. STATE_DB published 31, 32 and 33 °C during delegation. A bank 1 restoration fault blocked both writers on both banks. Retrying restoration recovered both host values and resumed the probe. |
| netconf-emulator | Pass | 7 s | Netopeer2 over SSH accepted delegation, wrote and independently read both banks, checked both post-write values and verified restoration to `00 01` and write denial after revocation. |
| build-restconf | Pass | 88 s | Built the pinned SONiC Management Framework overlay on ARM64 using the cached Level 2 base. |
| build-restconf-coexistence | Pass | 210 s | Built the combined RESTCONF and xcvrd image with pinned swsscommon. |
| restconf-emulator | Pass | 14 s | The real SONiC HTTPS RESTCONF server returned 401 for unauthenticated access, 403 for operator delegation, 201 for admin delegation and 204 for revocation. Write replies verified `01 03` and `01 07`. Both banks returned `00 01` after revocation and further writes were denied. |

The xcvrd and NETCONF runs reused compatibility image ID `sha256:ee7c0c971c8c104e57295e890461da46b8aaffa69f7d327a16996e0b5ab9a1b9`. RESTCONF ran with combined image ID `sha256:56a37989fb342f9e87e7a988b2c8c6a95f8f75281c47c8d3f1389feca0cacb8b`. The RESTCONF build reused the Level 2 image ID `sha256:d0852fa5bc94191deaac1edb55b43b2227949bdbefa7b0c4e853e3e3e4391d6b`. Build and runtime logs were copied to the private local report directory and checked against the Pi SHA-256 values.

| Runtime log | SHA-256 |
|---|---|
| xcvrd-handover.log | b21f462643dcab07b55e77ab60fdb45be368fb120a78f673dccff31112b9d008 |
| netconf-emulator.log | c1483c7cf0110886c69dbdfbf97cecafdf67372f622f4b8d09510063103234e3 |
| restconf-emulator.log | 33410b42da1b668cea6ded89f033e0236c327dfe8fa4e1a70c97cd10a5d41492 |

The daemon test exercises a synthetic B0h probe in the actual xcvrd process. The wire tests cover successful handover and revocation. Full fault and security acceptance, persistent-state recovery after process restart, lane-level datapath control and full SONiC-VS remain open.

### Level 2 and 3 Docker regression on the Level 4 snapshot

Reran the established Docker scenarios in fresh isolated containers using the same source snapshot. RESTCONF used the freshly rebuilt Management Framework image ID `sha256:52f4e1ac801441146e098b19f228438d0b572eff820918836d55e0c94d91b1d0`. All five runs passed with zero failures and zero skips.

| Named check | Duration | Observed behavior |
|---|---:|---|
| mock-netconf | 6 s | Five scenarios passed with Netopeer2 and the mock. Host probes were denied during delegation and allowed after return. |
| mock-netconf-failures | 7 s | Three scenarios passed covering both abort directions and retry after the bank 1 fault. |
| readonly-netconf | 5 s | The pinned API exposed both banks for reading, enforced read policy and rejected writes. |
| readonly-restconf | 10 s | HTTPS authentication, policy updates, read access, write rejection and revocation passed. |
| readonly-xcvrd | 8 s | Three temperature updates, 44 CMIS reads and the hotplug transition from REMOVED to READY passed. |

The regression summary SHA-256 was `6d83e75585390e0094342d2b6a93e891287fb6cdbba51f2aafe40461703b4ac0`. Together with the Python and Go results above, these runs cover the planned Level 2 and Level 3 regression checks for this source snapshot.

### Level 4 restart and security follow-up

The Pi reused the pinned ARM64 compatibility environment with network isolation. The supervisor retained the verified virtual insertion and stable locks. The control worker was killed and restarted over both NETCONF and RESTCONF. These were new runtime checks after the three original container passes.

| Check | Observed behavior |
|---|---|
| Control worker death while applying a Platform API write | A test killed the worker after the bytes changed and before read-back. The mutation record was still applying. The original flock was acquirable after process exit. Recovery retained the value and rejected both host and remote writes until the administrator revoked the grant and verified both banks. |
| NETCONF control worker replacement | Netopeer2 over SSH observed the same values in both banks after worker SIGKILL. The retained write allowlist granted no write access. Administrative deletion restored both banks. The client also rejected a mismatching SSH host key and checked role separation. |
| RESTCONF control worker replacement | The real Management Framework process stayed running. It reconnected to the new bridge, observed retained values, rejected new writes to either bank and restored both after the admin deleted the entry. |
| RESTCONF frontend replacement | The privileged backend rejected other UIDs. The dedicated frontend user reconnected from a new process, which caused the bridge to suspend the active grant on both banks. Administrative deletion restored the host settings. |
| xcvrd and control worker replacement | The RESTCONF run replaced xcvrd and the worker while retaining the fixture. The next worker verified the host identity, kept both banks closed to remote writes and restored both after administrative return. The subsequent rerun verified three fresh DOM updates after replacement. |
| Port remapping | The RESTCONF test remapped the logical port to a different fixture slot in CONFIG_DB. Writes were denied while remapped and after reverting the mapping. Administrative return restored both banks. |
| Concurrent DOM observation | The xcvrd handover demo reported three virtual temperatures during 19 verified reads and writes. Propagation after each injection took 0.902, 1.103 and 1.103 seconds. |
| Request validation | The real HTTPS demo rejected an untrusted certificate, bodies over 4096 bytes with and without Content-Length, invalid Base64 and RPC use by the configuration role. Linux bridge checks also rejected incorrect peer identity, duplicate JSON keys, incomplete and oversized frames and expired requests. |

The first RESTCONF frontend replacement run used a readiness timeout shorter than the server startup. The corrected harness waits for a successful HTTPS request and checks the replacement message in the bridge log. A separate runner selected the NETCONF-only image by using a shell variable overwritten by its runner function. That run failed to start the RESTCONF dependency and is excluded from runtime coverage. The corrected runner used the named combined image for all HTTPS tests.

Full fault coverage still requires additional cases. This supervisor recovers a retained private tmpfs fixture. Recovery after volume loss and use on physical hardware are outside this verified scope.


The follow-up RESTCONF image ID was `sha256:59733b938591353718ec7f296751405b62ad392ed2079c2cc5a11c20ff55babb`. The retained-fixture run passed five Docker paths including NETCONF and RESTCONF control worker replacement, RESTCONF frontend and xcvrd replacement, and the xcvrd handover. Three Go checks passed with a real Unix bridge and Linux peer credentials, including rejection of a mismatching bridge UID. Another Pi run passed all 12 unit and 40 integration tests and the RESTCONF port remapping case. The ordinary NETCONF demo passed through `make demo-netconf`.

#### Pi restart verification, 2026-12-13

Seven checks passed on the ARM64 Pi in fresh containers with `--network none`, read-only source mounts and a private virtual EEPROM. The source snapshot SHA-256 was `a5d770e2dcda051a9df9bedb2ac5cc04fedae99213d8f573698b95b5b1ebe3e7`. The coexistence image ID was `sha256:ee7c0c971c8c104e57295e890461da46b8aaffa69f7d327a16996e0b5ab9a1b9`. The RESTCONF runs reused the follow-up image above.

| Check | Result | Duration | Observed behavior |
|---|---|---:|---|
| `netconf-frontend-restart` | Pass | 7 s | Replacing the live Netopeer2 daemon suspended the existing grant on both banks. The write and administrative return cycle passed. |
| `restconf-host-restart` | Pass | 19 s | Replacing xcvrd and the control worker suspended the retained grant. The new xcvrd published 31.0, 32.0 and 33.0°C to STATE_DB after replacement in 1.002, 1.103 and 1.103 s, respectively. Both banks passed write-denial and return checks. |
| `netconf-restart` | Pass | 7 s | The new worker retained the EEPROM values and kept both banks closed until administrative return. |
| `restconf-restart` | Pass | 14 s | The new worker reopened the private fixture, retained EEPROM values and suspended both banks until administrative return. |
| `restconf-frontend-restart` | Pass | 21 s | Replacing the dedicated HTTPS process caused the bridge to suspend both banks on peer replacement. Administrative return passed. |
| `restconf-topology-change` | Pass | 13 s | A CONFIG_DB port remap denied writes and left the original grant suspended after the mapping reverted. Administrative return passed. |
| `handover` | Pass | 6 s | The real xcvrd probe and both-bank handover passed, including quarantine and retry after the bank 1 fault. |

The recovered logs matched the Pi's SHA-256 digests. The summary digest was `fe8b8c17302f120b8f655d55ebbeeef2d4b4857a4579fc133557fe5f3f00f685`. The `netconf-frontend-restart.log` digest was `0e50eb2270bd6041c8c87e0ee50991465d50798634e55dbe49c25b74aed36a92`. The `restconf-host-restart.log` digest was `70849a8f0b84b5ab1b2d94f4cc07f2de68e189781605ef4bf084c66bef0ef478`.

#### Level 2 and 3 regression after restart changes

The same snapshot passed all five earlier Docker regression checks. The read-only xcvrd run completed 45 CMIS reads, three DOM updates and the hotplug transition from REMOVED to READY. The NETCONF runs used image ID `sha256:d0852fa5bc94191deaac1edb55b43b2227949bdbefa7b0c4e853e3e3e4391d6b`. The RESTCONF and xcvrd runs used the images recorded above. All recovered logs matched the Pi's SHA-256 digests. The summary digest was `2cb3eb70b1d509fc064bbbf6ae3336154bb832d9a850ebe3a7894272f9f5548b`.

| Check | Result | Duration |
|---|---|---:|
| `mock-netconf` | Pass | 5 s |
| `mock-netconf-failures` | Pass | 7 s |
| `readonly-netconf` | Pass | 5 s |
| `readonly-restconf` | Pass | 10 s |
| `readonly-xcvrd` | Pass | 8 s |

#### xcvrd loss with the original controller

The Pi ran three isolated checks with the same pinned SONiC dependencies and RESTCONF image. The new scenario paused the supervisor, sent SIGKILL only to its xcvrd child and waited for process exit. The original RESTCONF controller returned `io-error` for writes to both banks while xcvrd was down. The count of Platform API write calls did not increase. After the test resumed the supervisor, it replaced both processes. The replacement xcvrd published fresh temperatures of 31.0, 32.0 and 33.0°C to STATE_DB in 1.002, 1.002 and 1.108 seconds, respectively. The retained EEPROM values matched in both banks. The old grant stayed suspended until administrative return restored both defaults.

| Check | Result | Duration |
|---|---|---:|
| `restconf-host-loss` | Pass | 18 s |
| `restconf-host-restart` | Pass | 18 s |
| `restconf-restart` | Pass | 14 s |

The summary SHA-256 was `1183bf2c2284b0cbc0517ff291e401f8836a29bb246df852a708fc8048ad2c46`. The `restconf-host-loss.log` digest was `be08661994134f090adbddcf6baef2e820fe5e72d0f6bcbe9f3cbb0350e48251`. Both matched the recovered logs.

#### Unix bridge disconnect and insertion isolation

The ARM64 Pi ran 12 unit tests and 42 integration tests without skips in a disposable container using the pinned Platform API, a private Redis socket and a writable virtual EEPROM. The new tests used a real Unix stream and deterministic barriers around the write. They checked the write call count, both bank values and the committed CONFIG_DB policy independently.

| Fault | Observed behavior |
|---|---|
| Truncated frame or fully buffered frame whose peer closed before dispatch | The controller made zero Platform API writes. |
| Connection loss after write admission and before the Platform API call | Neither bank changed. The caller's slot stayed closed to subsequent writes until administrative return. |
| Connection loss after writing bank 1 and before replying | Exactly one Platform API write occurred. Bank 0 retained its original bytes and bank 1 retained the applied bytes. The old grant stayed visible in CONFIG_DB, both banks denied subsequent writes and a second slot could still write. An administrator revoked the grant and both banks returned to their verified defaults. |
| EEPROM or fixture directory permission change, wrong EEPROM owner, or a replacement lock inode | Each case failed before a Platform API write. The entire EEPROM image remained unchanged. The ownership case ran in the root test container. |
| Removal during delegation and reinsertion with the same serial and CMIS revision | The new insertion inherited neither the grant nor its restoration data. Denied writes and removal of the stale entry made zero Platform API writes to the replacement. Both banks retained their defaults. |

Four wire scenarios also passed on the same Python snapshot: writable RESTCONF (13 s), xcvrd loss (18 s), read-only RESTCONF (10 s), and writable NETCONF (6 s). The first NETCONF invocation stopped at a Python import because the transferred workspace omitted `examples/`. The rerun included the directory and completed the write and return cycle. The recovered rerun summary SHA-256 was `6b3795e194b5d7e608f6c09e315c515516f7a41aba4196d844f17d9147e9c4c5` and the Python log digest was `0a85d21d9e134c2b639f1e93ba584ce78ec315b5597d00e64590be3394cd5811`.

The disconnect tests cover the local bridge between the HTTPS frontend and the service. The framing protocol has no client receipt acknowledgment after a successful socket send. In-flight disconnects on the external HTTPS and NETCONF sessions are tracked separately.

#### Virtual breakout topology change

The RESTCONF runner replaced `Ethernet0` in the isolated CONFIG_DB with `Ethernet1` and `Ethernet2`, both pointing to the same virtual insertion. Writes to the old port and to the new names were denied on both banks. Restoring the original port map left the old grant suspended and preserved the two previously written bank values. The Platform API write count stayed unchanged until the administrator returned control and both defaults were verified.

The breakout case passed in 14 seconds. The existing port remap and xcvrd loss cases also passed in 13 and 18 seconds. The summary SHA-256 was `45abc3e33705a95d4607fed0e1d714b04def9242e286d24b0073b6d47f382d10`. This scenario changes the logical topology of the virtual fixture. SONiC-VS breakout execution and lane datapath behavior remain separate.

#### Redis commit and final regression

An isolated Redis test changed the watched port mapping immediately before EXEC. Redis rejected the transaction, the write allowlist stayed empty and the service kept writes closed while the committed topology differed. Once the test restored the original topology, the failed transaction reconciled with zero grants. Another case supplied an unexpected EXEC reply after a real commit. The administrator received an I/O error, the committed allowlist entry stayed visible, and it granted no write access. The local bridge also suspended the slot when the peer disconnected after a policy addition committed and before the response could be delivered. In both commit cases, an administrator removed the entry before normal use resumed.

The final Pi regression passed the Python step and six wire scenarios, including writable NETCONF, writable and read-only RESTCONF, xcvrd loss, port remap and virtual breakout. Its summary SHA-256 was `1e02bade77cb8a5a6a073e13a2b8c56ac1c9fcd67025e0532fd827a6ae92b9e3`. The subsequent component rerun with the added WATCH conflict passed all 12 unit tests and all 42 integration tests without skips. Its Python log digest was `2a205305efeb9613a4d2e9beeabe13751013c5a5375b79f2dd2d976e7d4b115a`. The transferred source files matched the local checksums.

#### External HTTPS disconnect

The ARM64 Pi rebuilt the pinned RESTCONF binary from the vendored dependencies with build networking disabled. The first build invocation treated a bare local image ID in `FROM` as a repository reference and stopped before compilation. The corrected invocation selected the local tag after checking its image ID. The rebuilt image ID was `sha256:bfca3113bfaa7109aa6a85fc0df91ce300e739d5ae26529ca310e82204d3a375`.

The new test closed a real HTTPS client before an emulator write and again after a verified write but before the response. It required the Unix peer to close at least 500 ms before the normal bridge deadline. The controller issued zero Platform API writes in the first phase and exactly one in the second. After each phase both banks denied further writes. The second phase retained the verified bank 1 value until the administrator restored both defaults. The same test on the previous image failed at the early-close assertion as expected.

The HTTPS disconnect scenario passed in 16 seconds. Writable RESTCONF, RESTCONF frontend restart and read-only RESTCONF passed in 13, 21 and 11 seconds. Python discovery passed 12 unit and 42 integration tests without skips. The summary SHA-256 was `af634763507976d378cc8d8ff07e111b984d3fe3974a706232f601c639a291f2`. The HTTPS disconnect log digest was `f761aceb7834dc14ef9163fd8abffb43ab990d9c8668648cdde7a1a46000daa2`.

#### NETCONF 64 KiB receive limit

The operator built the patched ARM64 Netopeer2 image in 88.2 seconds. The image ID was `sha256:df07e469ea0512c23512231dd12de81b626c10f2d2b2a62537d28b8f5d0595ef`. In the first run the server accepted the in-budget NETCONF 1.0 read and logged the receive-limit rejection for the next session. Paramiko raised `EOFError` while the test tried to close the channel that the server had already terminated. The rerun used the same image and the corrected client, which lets its SSH connection own channel cleanup and requires a complete reply for in-budget reads.

| Check | Result | Duration |
|---|---|---:|
| NETCONF 1.0 and 1.1 receive limit | Pass | 4 s |
| Mock NETCONF | Pass | 6 s |
| Mock NETCONF fault cases | Pass | 7 s |
| Read-only NETCONF with the pinned Platform API | Pass | 5 s |

Both framing versions accepted a 65,536-byte XML read request, ended the session at 65,537 bytes and served a read on a new SSH connection. The NETCONF 1.1 case divided the XML into chunks to check the cumulative limit. The runner asserted two server-side receive-limit rejections. The summary SHA-256 was `e6137a6002d80af03b6d41fc9992f89f1d0b0ccb196f42d8fd7f85dfd44ff4dd`. The boundary log digest was `b525742ba39dd5ec9477ba3a566a817acc360ecafe4bf522d0a52893f32d5e11`. The recovered logs and source checksums matched the Pi's record.

#### Independent host recovery and NETCONF TCP disconnect

| Check | Observed result on ARM64 Pi |
|---|---|
| RESTCONF management under load | A Linux integration test filled the ordinary Unix receive queue behind an idle connection. The reserved queue accepted administrative deletion and completed it ahead of the queued writes. Both banks were restored. Subsequent queued writes made zero Platform API calls. Role and queue mismatches were denied. A Go check confirmed the selection of the reserved socket. |
| xcvrd replacement with the same controller | In the real ARM64 compatibility container the original RESTCONF controller denied writes on both banks while xcvrd was down. After replacement it stayed at PID 59 and the new xcvrd published 31.0, 32.0 and 33.0°C to STATE_DB in 1.002, 1.103 and 1.003 s. Both banks remained closed until administrative return. The separate combined restart regression also passed. |
| External NETCONF TCP disconnect | The real Netopeer2 client shut down the authenticated TCP connection before the write and immediately after verified read-back in a second run. The Platform API write counts were zero and one, respectively. Reconnecting as the operator did not reactivate either bank. Administrative return verified both defaults. The SSH transport identity is limited to the isolated loopback TCP connection. |
| Missing DONE and gate or mount changes | A missing Sysrepo DONE left a partial snapshot pending and a later fully committed snapshot suspended. A late DONE did not resume writes. A corrupted or missing gate blocked both writers for that slot while the other slot could still write. A fixture on a different mount was rejected. |
| Controller death before group publication | A child stopped after preparing two remote gates and was killed before the common decision record. Neither host could write while the unpublished gates existed. Restart with both grants recorded left both host and operator blocked on both banks until explicit administrative return. |

The operator rebuilt Management Framework and ran seven wire scenarios. All passed. The management image ID was `sha256:905770e3125911d7fb94a5e5bb52bfae0edaad9de5c9b9e2e28d7ac9a1e59bd4`. The NETCONF image with authenticated peer-port metadata was `sha256:cb9be72e53b8c9b8df6633462e11373a1924c0a7ec716d46046e4f7c6d119b18`. Its disconnect, writable handover, worker restart, frontend restart and framing regressions all passed. The NETCONF summary SHA-256 was `266d589b5b6342b59f839176fc7c77ff7898ab094edc74da2c25b9a548dc2a79`.

The final Linux component run passed all 12 unit and 49 integration tests. The isolated Go run passed three checks and skipped the case requiring a live CONFIG_DB bridge. The operator's wire runs verified the real Management Framework and Redis path. The final Python log digest was `6881c58757ad0cf12ca2177072c8c8dfb66a2e27daccf22e4f52088669ac9131`.

The final snapshot passed eight further Docker runs. Mock NETCONF, mock NETCONF fault handling, read-only NETCONF and read-only RESTCONF took 6, 7, 5 and 11 seconds. Read-only xcvrd monitoring and writable xcvrd handover took 8 and 5 seconds. Independent xcvrd replacement and external HTTPS disconnect took 18 and 15 seconds. The regression summary SHA-256 was `34cf8530b652df1fd726a8b7cadf7aa73969497298736bab2406be2ac0907204`. The archived Pi digests matched the recovered logs.

#### SSH channel closure with an established sibling

The ARM64 Pi used the existing NETCONF image `sha256:cb9be72e53b8c9b8df6633462e11373a1924c0a7ec716d46046e4f7c6d119b18`. The first read test closed the only NETCONF channel. Opening another channel then failed with SSH EOF. The independent simulated-close test passed in that run.

The corrected read test established two distinct NETCONF sessions on one SSH transport before closing the first channel. It waited for Netopeer2 to report termination of the first NETCONF session and then successfully read `Ethernet0` on the sibling session. The TCP endpoints stayed the same. The simulated-close test also passed on rerun. It checks zero Platform API calls before mutation and one after verified read-back, suspension on both banks, and administrative restoration of both defaults. The simulation supplies the close signal directly to the controller. Delivery of a real SSH channel close signal to a write already in progress remains unverified.

The rerun exited with code 0. The recovered read log SHA-256 was `a5150f2a110f797b9785d987e35f7d4f66346136f81f28568945e775a20b32c5`. The simulated-close log digest was `030a3b40f3529d7106c5b8e1f8eb420c8ca11a5fd0f1ffee0f0b169284896a4e`. Both matched the Pi's checksums.

#### In-flight SSH channel monitoring during a read

The ARM64 Pi built the Netopeer2 and libnetconf2 channel monitor overlay as `sha256:ecf1626df48e83c8d0043187f4a93bf2990f68cbfdcf1f17fdbf842ada4b8274`. After the client corrected its XML namespace, it reran with the same image. While a CMIS read was still held at the test barrier, the client closed its NETCONF channel. Netopeer2 withdrew the operation's private channel marker before the test released the read. A sibling NETCONF channel completed a read on the original SSH/TCP connection.

Both component tests passed. Removing or replacing a channel marker invalidated its previous write guard. With a simulated closure notification, the virtual write issued zero Platform API calls before mutation and one after verified read-back. Both phases suspended the grant, and an administrative return restored both banks. The live transport test used a read and the cancellation test supplied a simulated event. The combined live SSH-close-during-write case remains unverified.

The rerun exited with code 0. The read log SHA-256 was `8fcc96ece07f7c32944451c0e27fc6587baf4a8e7dd1053959aea2d569160507`. The component log SHA-256 was `e957badb6899051e3fb958f8efcac6d10c0a655b78a93003931723818da77d37`. The recovered log and patched-source checksums matched the Pi's records.

#### In-flight port topology changes

On the ARM64 Pi, the writable emulator checked the original CONFIG_DB port mapping and the pinned virtual EEPROM insertion at write admission. The component test used a private Redis instance and injected changes at two points in the shared write path. It counted calls to the pinned SONiC Platform API and independently read both banks of both virtual slots.

| Change and timing | Response | Platform API writes | EEPROM result before administrative return |
|---|---|---:|---|
| Persistent port remap, persistent port split, or remap and reversal before the final admission check | `not-permitted` | 0 in each case | Both banks of both slots kept their original values. |
| Persistent remap or split and reversal after the upstream write, before read-back | `io-error` with an uncertain write outcome | 1 in each case | The addressed bank changed on the original insertion. Its other bank and both banks of the other slot kept their original values. |

Every case denied further writes to both banks of the earlier grant after the topology was restored. Administrative return restored both host defaults on the affected slot. The rejected responses contained no post-write bytes, and the audit reasons were `REVOKED` before the API call and `WRITE_UNCERTAIN` afterward. The implementation observes persistent changes to the complete port table and reverted changes to baseline rows during the Redis WATCH windows. CONFIG_DB and the Platform API have independent commit points. An edit observed at completion can leave a single write applied on the original insertion. Short-lived changes affecting only unwatched rows between observations, live SONiC-VS breakout, and lane datapath behavior remain unverified.

The first two component runs reproduced a pre-existing lock-test timing race. The test tried to read again before the timed-out worker had finished. After the test waited for the worker and verified its timeout, the Pi passed all 12 unit and 52 integration tests without skips. The final Python log SHA-256 was `08061e92555795ac0ad130fd876693ad05292300bed42561d9b10f56eb8df875`.

Six wire regressions passed with the updated repository source mounted read-only in containers with networking disabled. RESTCONF remap, breakout, normal operation and host loss took 13, 14, 13 and 17 seconds. NETCONF normal operation and restart took 6 and 7 seconds. The images were `sha256:905770e3125911d7fb94a5e5bb52bfae0edaad9de5c9b9e2e28d7ac9a1e59bd4` for RESTCONF and `sha256:cb9be72e53b8c9b8df6633462e11373a1924c0a7ec716d46046e4f7c6d119b18` for NETCONF. The two in-flight fault points were exercised at the shared service layer. The wire summary SHA-256 was `2e7016a261b859bf282dfdfba62698ced6a59092ee400c9205b4a92a42ff5670`. The archived logs and transferred source files matched the Pi checksums.

#### Controller death during bank restoration

The ARM64 Pi used the real RESTCONF CONFIG_DB policy coordinator against a private Redis instance, the pinned SONiC Platform API and a surviving tmpfs fixture. The test stopped a child controller at each barrier with SIGKILL and checked the observed bank bytes through the fixture file descriptor. At the two barriers inside restoration, another process could not acquire the slot lock. It could acquire the same lock after the child exited.

| Stop point | Committed CONFIG_DB policy at restart | Writes during startup | Recovery result |
|---|---|---:|---|
| After bank 0 verified, before bank 1 | Delegation retained | 0 | Both writers stayed blocked. The administrator retried deletion and the Platform API restored only bank 1. |
| After bank 1 verified, before commit | Delegation retained | 0 | Both writers stayed blocked. The administrator retried deletion and verified both defaults with zero Platform API writes. |
| After Redis committed policy deletion, before return publication | Delegation removed | 0 | Startup verified both defaults and returned host access. |

Every case kept the same insertion and denied remote writes to both banks on restart. The final host probes succeeded on both banks. The two retained grants never reactivated, and their previous remote writes were not replayed. The fault injection covered the shared restoration logic and the actual Redis transaction. The NETCONF running datastore and physical hardware were outside the fault-injection run.

All 12 unit and 53 integration tests passed on the Pi without skips. The Python log SHA-256 was `f3ef70dfe842abf09a5e67cfe3afefd602bac6c87b9841d41190f67370448bc7`.

The isolated container regressions for RESTCONF restart, NETCONF restart and xcvrd handover passed in 14, 7 and 5 seconds. The initial xcvrd invocation used `--xcvrd-handover` and exited before the handover test. The corrected invocation with `--handover` passed. The summary SHA-256 was `89e274cb2c383f54c13c71581d69a972f4feaae529c3f4f6493a93cafb5cda82` for the initial run and `8c72378f856dfc6b8d33f71f645a7205043c136ea706d317bee8882e0a210ce1` for the xcvrd rerun. The archived log and transferred source checksums matched the Pi records.

#### NETCONF and RESTCONF policy commit and abort

The ARM64 Pi ran one assertion sequence over SSH to Netopeer2 and over HTTPS to SONiC Management Framework. Both used the writable virtual fixture with the pinned SONiC Platform API. The NETCONF test subscriber rejected an edit after preparation and Sysrepo sent ABORT, which produced `rpc-error` for the client. On the RESTCONF path a private Redis transaction changed and removed a test field on the watched policy key. Redis rejected the prepared EXEC, the client received HTTP 409, and the next request reconciled the unchanged committed policy. The final bank values and write access matched across both paths.

| Edit | Committed policy and bank result on both protocols | Platform API writes during edit and reconciliation |
|---|---|---:|
| Abort write allowlist addition | The entry stayed absent. Both banks retained the host defaults and operator writes were denied. | 0 |
| Commit write allowlist addition | The entry was present and permitted both bank writes under the `disabled` default. Each response included the independently checked post-write value. | 0 for the edit |
| Abort write allowlist removal | The entry remained present. The prior modified values were restored and writes succeeded on both banks. | 4 |
| Commit write allowlist removal | The entry was removed. Both banks returned to the host defaults and operator writes were denied. | 2 |

The sequence also checked both defaults and an explicit read allowlist. It used one logical interface, page B0h and both banks. Ambiguous commit acknowledgments and alias or multiport edits were outside this parity run. The separate [Redis and Sysrepo fault results](#redis-commit-and-final-regression) document covered cases.

The final NETCONF and RESTCONF parity runs passed in 7 and 15 seconds. Their four outcome lines matched. The parity summary SHA-256 was `51b39e620f9d7f9c30036764f4959619d2f8ca421e304a21bb0aef729dfaf4b7`. The Pi also passed all 12 unit and 53 integration tests without skips. The Python log SHA-256 was `6252fd3bbca0927cdd8b93cf9a5747f8bd74a7cfac940639d47aa44cc361ef6e`. The archived logs and transferred test sources matched the Pi checksums.

The normal NETCONF and RESTCONF handover regressions passed in 6 and 13 seconds. The regression summary SHA-256 was `97f288d43c6cdc1405a025753140743ae0c35cddf70c4970aa84487e5fe33bd4`.

#### Write guard, error responses and audit correlation

The ARM64 Pi ran the same protected-range checks against Netopeer2 and the SONiC HTTPS server in isolated containers. Each run denied eight writes with zero Platform API calls. Four single-byte writes at offsets 128 and 129 reached the pinned writer on banks 0 and 1. Each returned verified bytes. The writer log matched the audit request IDs, slot, insertion generation, sizes and linear offsets 22656, 22657, 55424 and 55425. Administrative return restored both host defaults.

| Case | NETCONF and RESTCONF write result | Controller audit reason |
|---|---|---|
| Vendor write with no grant, Lower Memory, standard management byte, and two writes touching protected bytes on the vendor page | `not-permitted` without a post-write value | `FORBIDDEN` |
| CDB page or unadvertised bank | `invalid-params` without a post-write value | `UNSUPPORTED_ADDRESS` |
| Write crossing the upper-page boundary | `invalid-params` without a post-write value | `INVALID_RANGE` |

Reading an unadvertised bank returned a NETCONF `rpc-error` with `application` and `operation-failed`. RESTCONF returned HTTP 400 with `invalid-value`. Both audit records carried `UNSUPPORTED_ADDRESS`.

The controller now emits structured audit fields in its normal logs. Resolved operations include the authenticated actor and role, request ID, interface, slot, insertion generation, policy revision, address range, outcome and duration. An address rejected before insertion lookup has no insertion value. The wire checks searched the controller and frontend logs for the exact test register values and generated SSH private key or HTTPS credential strings. None appeared. The existing component test also checked the virtual host safety-intervention record. Frontend failures before Python service dispatch and framework log settings outside this lab configuration have separate coverage.

The NETCONF and RESTCONF guard checks passed in 7 and 13 seconds. The policy parity reruns passed in 7 and 15 seconds. The Pi also passed 12 unit and 53 integration tests without skips. The wire summary SHA-256 was `74689093f6207e6d0051caee365647bc8f387ecd40ed820bd95f2084f9788299`. The Python log SHA-256 was `0a4f1985bd68259a6c3307520158526ba890d6bb062f7b19cf8c0f05c8a4ebba`. The recovered logs and transferred source checksums matched Pi records.

### Level 4 acceptance checkpoint

The reviewed snapshot ran on ARM64 Debian with Python 3.13.5, Go 1.24.13, Redis 8.0.2 and pyang 2.7.1. The checked out SONiC revisions matched the pinned platform-common, buildimage and platform-daemons sources. All 79 source checksums matched the working copy after macOS metadata sidecars were excluded from the test snapshot. The manifest SHA-256 was `9b6c675425aea604e5a5b7ed516298ea796fb4737d8d8a1fee0b6d2ccd11b68b`.

| Check | Result | Scope |
|---|---|---|
| Python unit | 12 passed, zero skips | Mock Level 1 suite |
| Python integration | 53 passed, zero skips | Pinned Platform API, writable fixture, fault tests and private Redis with TCP disabled |
| Go component and bridge | Four passed, zero skips | Current overlay compiled with minimal translib type declarations. The bridge test used an actual Unix socket, peer credentials, private Redis and the pinned read-only backend. |
| YANG validation | Passed | Both pinned modules and the PoC deviation with the existing imported modules |
| Docker baseline and core Level 4 rerun | 12 passed, zero skips | The operator ran the reviewed snapshot in isolated ARM64 containers. The baseline covered mock NETCONF and its fault suite, read-only NETCONF and RESTCONF, and read-only xcvrd. All seven Level 4 checks passed, covering xcvrd handover, writable NETCONF and RESTCONF, policy parity and guard/audit for both protocols. |

The Docker runs used `sha256:cb9be72e53b8c9b8df6633462e11373a1924c0a7ec716d46046e4f7c6d119b18` for NETCONF and xcvrd and `sha256:905770e3125911d7fb94a5e5bb52bfae0edaad9de5c9b9e2e28d7ac9a1e59bd4` for RESTCONF. Read-only xcvrd recorded 44 CMIS reads and three DOM updates and confirmed that inventory was removed and restored. Writable xcvrd passed write suppression, both-bank return and recovery from a bank 1 restoration fault.

The component summary SHA-256 was `8ec44a9dc9e6e59f4eeea2a5716377d31a995242a7dfc9522b1465b9597172bd`. The Docker summary SHA-256 was `5ca9fc38983d7ad2e9864dc2f0866e2f244321e4cfb78abb3a9d7203d2403880`. The 14 recovered Docker files matched the operator's checksums, and all 79 test input hashes still matched the Pi snapshot and local source. [Acceptance review](level4-acceptance.md)

### Direct datastore register edit checkpoint

The ARM64 Pi passed 12 unit tests, 55 integration tests, five Go checks and YANG validation without skips. The new tests exercised the NETCONF subscriber with a simulated Sysrepo session and the RESTCONF bridge with real private Redis. Both used the pinned SONiC Platform API on virtual EEPROM. The NETCONF test edited both banks, verified that access was closed during preparation, then checked commit, abort, deletion without EEPROM I/O, and return. The RESTCONF test verified policy and role enforcement, committed register records, read-back, compensation after a real WATCH conflict, subsequent edits, deletion and return. The Go path check accepted the list and leaf route forms and kept operator register edits distinct from administrator policy edits.

The recovered component logs and executable source matched the Pi checksums. The Management Framework patch applied to its pinned source. The operator then ran the direct edit checks in isolated ARM64 containers over NETCONF/SSH and RESTCONF/HTTPS.

| Check | Result | Duration |
|---|---|---:|
| NETCONF datastore register edits | Pass | 7 s |
| NETCONF emulator RPC regression | Pass | 6 s |
| RESTCONF Management Framework rebuild | Pass | 94 s |
| RESTCONF coexistence image rebuild | Pass | 218 s |
| RESTCONF datastore register edits | Pass | 22 s |
| RESTCONF emulator RPC regression | Pass | 13 s |

Both clients verified that an operator edit was denied before delegation. After delegation, each created and updated `cmis-page/value/value-data` for both B0h banks at offset 128 with size 2. Each checked the configured value through the datastore and independently verified the virtual EEPROM through `cmis-read`. Revocation restored both defaults and denied subsequent edits. The operator could delete the configured entries after revocation. The component results above cover abort and compensation for this path.

All seven recovered Docker files matched the operator's checksums, and the executable source matched the recorded Pi snapshot. The Docker summary SHA-256 was `f551ee044c9df523efc4c7a95aae72e32702cad4aeb8a054bf83745dd26881ee`. The rebuilt RESTCONF coexistence image manifest list digest was `sha256:6d16d783311d69e13a1f6eb5d39b548c80f6e486b1c579c301356f20d2783a74`.

### Two-port alias and Platform API range checkpoint

The ARM64 Pi passed 12 unit tests, 57 integration tests, five Go checks and YANG validation without skips. The range test issued all 12 combinations of slot, bank and write shape on B0h. The shapes were a one-byte write at offset 128, a one-byte write at offset 129 and a two-byte write at offsets 128–129. Each write returned verified bytes and both complete fixture images matched the expected contents. This includes the sentinel at offset 51456 and the inactive slot. A separate alias transfer selected the same physical slot.

The fixture rejected five deliberately altered profiles before the Platform API writer. These covered a non-CMIS identifier, flat memory and one-bank, four-bank or unsupported bank advertisements. The first test attempt tried to read the altered fixture through its checked opener and received the expected profile refusal before reaching the write assertion. The corrected test compared the contents of the private synthetic file directly, while the write attempt continued to use the unmodified production guard. All rejected attempts left the file unchanged.

The NETCONF adapter component test used simulated Sysrepo notifications and the pinned Platform API. A two-slot addition aborted with no effective grants. A conflicting alias grant was rejected. Preparing removal made four provisional restores and blocked writes on both slots. Confirmed abort made four compensation writes and preserved all four bank values. A later committed return restored all four defaults.

The operator ran both isolated ARM64 protocol cases. In both, `Ethernet0` and `Ethernet1` shared one virtual slot, and `Ethernet4` used the other. The alias read the shared value. A competing grant and alias writes were rejected without a Platform API write. Committed return restored the four host defaults.

The NETCONF case passed in 7 seconds. One `edit-config` grouped the two grants. A confirmed Sysrepo abort of grouped return preserved both grants and all four values after four provisional restores and four compensation writes. The RESTCONF case passed in 15 seconds. Each edit addressed one port. The rejected return on the first port issued four Platform API writes for restore and compensation, and the other port kept its grant and values. Returning the first port successfully also left the second port unchanged until its own return.

The executable source and recovered logs matched the Pi checksums. The first component snapshot manifest SHA-256 was `78abd490b386dbe35f4da1bf46bc19ea8cbeb1befd3e1c46520e80af8cef7ffd`. [Final wire-run evidence](#return-under-continuous-operator-load)

### Return under continuous operator load

Two Unix-socket clients submitted ordinary reads and writes to both banks of the same B0h virtual slot on the Pi. They issued up to eight requests per second each, alternating read and write. After five seconds the administrator used the reserved management socket to revoke the grant. The clients continued for three seconds after the acknowledged return. The bridge used private Redis and the pinned SONiC Platform API on the verified fixture.

| Trial | Administrator return time | Successful writes before return | Denied writes started after return | Successful reads after return | Platform API writes after return |
|---|---:|---:|---:|---:|---:|
| 1 | 3.0 ms | 36 | 24 | 18 | 0 |
| 2 | 4.3 ms | 35 | 24 | 16 | 0 |
| 3 | 4.5 ms | 34 | 24 | 15 | 0 |

Every trial verified that the committed allowlist was empty and both banks contained their original host defaults after the load. Some ordinary reads hit the shared per-slot rate limit while others continued to succeed. These are Unix bridge observations for one virtual slot under the bounded test schedule.

The authenticated HTTPS case passed in 21 seconds. Administrative return took 137.4 ms while the two clients continued their requests. Before return, 24 writes succeeded. After return, 14 writes were denied, 16 reads succeeded, and the Platform API saw zero further writes. The committed allowlist was empty and both banks held their original defaults.

All three component runs passed 12 unit tests, 58 integration tests, five Go checks and YANG validation without skips. All seven Docker cases passed, including both multiport scenarios and four policy and direct-edit regressions. The nine recovered wire files matched the operator's checksums, and the executable source matched the Pi snapshot. The Docker summary SHA-256 was `f71831bedfc91007abd606e17534f236eda6d680c13cecaf503a1cf7f77df7a4`. The NETCONF and RESTCONF image IDs were `sha256:cb9be72e53b8c9b8df6633462e11373a1924c0a7ec716d46046e4f7c6d119b18` and `sha256:6d16d783311d69e13a1f6eb5d39b548c80f6e486b1c579c301356f20d2783a74`.

### NETCONF recovery during bank restoration

The isolated ARM64 Pi test removed a page delegation through the actual authenticated Netopeer2 and Sysrepo path. A test-only hook terminated the controller after verified restoration of either bank or after Sysrepo committed the removal. Netopeer2 remained available, and the supervisor recovered the same virtual EEPROM fixture after each exit.

| Interruption point | `running` after restart | Bank values after restart | Additional Platform API writes on administrative retry |
|---|---|---|---:|
| Bank 0 verified, before bank 1 | Delegation retained and suspended | Bank 0 default, bank 1 retained its modified value | 1, to bank 1 |
| Bank 1 verified, before commit | Delegation retained and suspended | Both defaults | 0 |
| Sysrepo DONE, before return publication | Delegation removed | Both defaults | 0, no retry required |

The pre-commit edits returned a NETCONF error. All three cases rejected operator writes to both banks after replacement. The Platform API call counts showed no additional writes at startup. A successful retry or confirmed committed removal left both banks at their defaults and the write list empty. This run exercised policy removal on one virtual slot.

| Pi Docker check | Result | Time |
|---|---|---:|
| NETCONF restoration restart, three checkpoints | PASS | 24 s |
| NETCONF restart | PASS | 7 s |
| NETCONF direct register edit | PASS | 7 s |
| RESTCONF restart | PASS | 13 s |
| RESTCONF direct register edit | PASS | 13 s |

The Pi also passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All 18 recovered files matched the Pi checksums, and all 81 executable and fixture inputs matched the verified snapshot. The Docker summary SHA-256 was `b2736346c33ae43fd17a3ae12c1dd3fe6bb36df27ad15e0711cad25da82aa6f2`.

### Grouped NETCONF return during controller restart

One authenticated NETCONF edit removed the page B0h delegations for `Ethernet0` and `Ethernet4` on two distinct virtual EEPROM slots. A test-only hook stopped the controller at three checkpoints. Netopeer2, the supervisor and the private fixture remained available across each controller restart.

| Interruption point | `running` after restart | Values after restart | Additional Platform API writes on administrative retry |
|---|---|---|---|
| Both banks of `Ethernet0` restored | Both delegations retained and suspended | `Ethernet0` at defaults, both banks of `Ethernet4` still modified | 2, both banks of `Ethernet4` |
| Bank 0 of `Ethernet4` restored | Both delegations retained and suspended | Only bank 1 of `Ethernet4` still modified | 1, bank 1 of `Ethernet4` |
| Sysrepo DONE before return publication | Both delegations removed | All four banks at defaults | 0, no retry required |

The two pre-commit edits returned a NETCONF error and kept both `running` entries. After each restart, all four operator write attempts were denied without a Platform API call. Startup made no additional write and the retry used only the expected two-byte ranges. After retry or confirmed removal, both write allowlists were empty and all four bank values matched the host defaults. The case covers a grouped policy edit and observes operator access. A direct register edit or frontend replacement during the interruption remains untested in this sequence.

| Pi Docker check | Result | Time |
|---|---|---:|
| NETCONF two-slot restoration restart | PASS | 28 s |
| NETCONF single-slot restoration restart | PASS | 23 s |
| NETCONF grouped multiport policy | PASS | 8 s |
| RESTCONF per-port multiport policy | PASS | 15 s |

The Pi passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the reported SHA-256 checksums. The verified Docker summary SHA-256 was `e2d87dfafb8da2efdbdc87f8cead12af5e7b7911261729830a1c5b804c22ab50`.

### NETCONF direct register edit during controller restart

The isolated ARM64 Pi test updated `cmis-page/value/value-data` over authenticated NETCONF on the delegated B0h bank 0 of `Ethernet0`, at offset 128 with size 2. The test set a distinct value in bank 1 and checked that the interruption left it in place. The supervisor retained the same private virtual EEPROM across all three stops.

| Interruption point | Bank 0 in `running` after restart | Bank 0 in virtual EEPROM after restart | Platform API calls for the interrupted edit |
|---|---|---|---:|
| Write intent recorded before Platform API entry | Prior value | Prior value | 0 |
| Platform API write and read-back verified, before Sysrepo commit | Prior value | Requested value | 1 |
| Sysrepo DONE before the slot reopens | Requested value | Requested value | 1 |

Both pre-commit edits returned a NETCONF error. The retained delegation was suspended in all three cases, and both direct edits and RPC writes were denied on both banks. Startup issued no EEPROM writes. An explicit administrative return removed the grant and restored the two host defaults using one write per bank. The saved configuration entries remained readable until explicit deletion. Deletion issued no further write. This case uses NETCONF on one slot with the supervisor and fixture retained.

| Pi Docker check | Result | Time |
|---|---|---:|
| NETCONF direct register edit restart | PASS | 28 s |
| NETCONF direct register edit | PASS | 6 s |
| NETCONF grouped two-slot restoration restart | PASS | 28 s |
| RESTCONF direct register edit | PASS | 13 s |

The Pi passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts and the component logs matched their SHA-256 checksums. The verified Docker summary SHA-256 was `62b37ba66dcbbc4f4d2d073b4ca5b087654117a14aa7ea6157019e2db34c3e9c`.

### RESTCONF direct register edit during controller restart

The isolated ARM64 Pi test used an authenticated HTTPS PATCH to update `cmis-page/value/value-data` on the delegated B0h bank 0 of `Ethernet0`, at offset 128 with size 2. The supervisor retained the virtual EEPROM and the same Redis instance across all three controller exits. The test checked the stored CONFIG_DB value through a RESTCONF configuration GET and read back the EEPROM separately through `cmis-read`. The bank 1 value stayed at its prior value until administrative return.

| Interruption point | Bank 0 in CONFIG_DB after restart | Bank 0 in virtual EEPROM after restart | Platform API calls for the interrupted edit |
|---|---|---|---:|
| Write intent recorded before Platform API entry | Prior value | Prior value | 0 |
| Verified read-back before Redis EXEC | Prior value | Requested value | 1 |
| Successful Redis EXEC before bridge finalization and reply | Requested value | Requested value | 1 |

All three interrupted PATCH requests returned HTTP 502. The committed edit also returned 502 because the bridge exited before sending the reply. Startup made zero EEPROM writes. The retained grant was suspended, and later direct edits and RPC writes were denied on both banks. Administrative return removed the grant and restored each bank with one write. The saved configuration values remained readable until explicit deletion, which made no further EEPROM write.

| Pi Docker check | Result | Time |
|---|---|---:|
| RESTCONF direct register edit restart | PASS | 19 s |
| NETCONF direct register edit restart | PASS | 27 s |
| RESTCONF direct register edit | PASS | 14 s |
| RESTCONF controller restart | PASS | 13 s |

The Pi passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the operator's SHA-256 checksums. The verified Docker summary SHA-256 was `f05e63e5c554deebf5afc85bbc2dfff4aad70098b3c1c6ccd1dd1eb57e97d767`.

### Bank restoration failure over NETCONF and RESTCONF

In separate isolated ARM64 Pi containers, an authenticated administrator removed the B0h write grant on `Ethernet0` over NETCONF and RESTCONF. The test first modified both virtual banks, then caused the pinned virtual writer to return `False` once at the selected bank without changing that bank. The two-byte restoration ranges were offset 128 on each bank.

| Failed bank | Virtual EEPROM after the rejected return | Restoration attempts before rejection | Restoration calls on administrative retry |
|---|---|---|---|
| Bank 0 | Both modified values retained | Bank 0 | 2, to banks 0 and 1 |
| Bank 1 | Bank 0 at its default, bank 1 still modified | Banks 0 and 1 | 1, to bank 1 |

NETCONF returned an RPC error and RESTCONF returned HTTP 502. With either protocol, the configured grant remained present and the operator could read both banks. Both operator writes and guarded host probes were denied. The administrator retried deletion, which removed the configured grant and restored the pending ranges. The harness verified both defaults before the guarded host probes succeeded. The table counts the controller's restoration calls separately from the host probes.

| Pi Docker check | Result | Time |
|---|---|---:|
| NETCONF restoration failure at both bank positions | PASS | 7 s |
| RESTCONF restoration failure at both bank positions | PASS | 14 s |
| xcvrd handover | PASS | 6 s |
| NETCONF policy commit and abort | PASS | 8 s |
| RESTCONF policy commit and abort | PASS | 15 s |

The Pi passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All seven wire artifacts matched the recorded checksums. The verified Docker summary SHA-256 was `201800699a03364c1a23a3e9ff3e91283fcbfdc12ca2263329aa844e868223c4`.

### Repeated failures and partial writes during bank restoration

Both authenticated protocols passed the expanded restoration check on one virtual slot in separate ARM64 Pi containers. Each protocol reran the two single failures and added four cases: two consecutive no-effect failures at either bank, and a one-byte write followed by `False` at either bank. Each case started with `0103` on bank 0 and `0107` on bank 1. The host default was `0001` on both banks.

| Injection | Bank 0 after the failed return | Bank 1 after the failed return | Successful administrative retry |
|---|---|---|---|
| Bank 0 fails twice without writing | `0103` | `0107` | One write per bank |
| Bank 1 fails twice without writing | `0001` | `0107` | One write to bank 1 |
| Bank 0 writes its first byte, then fails | `0003` | `0107` | One write per bank |
| Bank 1 writes its first byte, then fails | `0001` | `0007` | One write to bank 1 |

Each failure returned a NETCONF RPC error or HTTP 502. Both banks denied writes from the operator and the guarded host probe after each rejected return. The configured grant remained present until the successful retry. After the first bank 1 failure had restored bank 0, the second failed attempt and the successful retry each addressed bank 1 alone. Both banks held their defaults before guarded host writes resumed. The partial-write injection changes the first byte of the two-byte range and leaves the second byte intentionally different from the host default.

| Pi Docker check | Result | Time |
|---|---|---:|
| Expanded NETCONF restoration failure | PASS | 23 s |
| Expanded RESTCONF restoration failure | PASS | 31 s |
| xcvrd handover | PASS | 5 s |
| NETCONF policy commit and abort | PASS | 8 s |
| RESTCONF policy commit and abort | PASS | 14 s |

The Pi passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All seven wire artifacts matched the recorded checksums. The verified Docker summary SHA-256 was `c1e3e136c397f478f3fffb7e358a78b99c646fb855e616ceea73bc63d20be749`.

### NETCONF frontend loss during a failed return

An authenticated NETCONF return on virtual `Ethernet0` restored B0h bank 0. The virtual writer applied the first byte of bank 1, then returned `False`. At that point the test verified that guarded host writes were blocked on both banks. It stopped the disposable Netopeer2 process before the failed edit could reply. The old client observed transport loss, and the controller and xcvrd processes stayed running.

After reconnecting to the replacement, `running` still contained the suspended delegation. Bank 0 read `0001` and bank 1 read `0007`. Both banks denied operator writes. No Platform API write occurred during frontend replacement or reconnection. An explicit administrative retry issued one restoration call to bank 1, removed the delegation, and left both banks at `0001`. The guarded host probes then succeeded. This combined fault used one virtual slot and retained the same Sysrepo datastore.

The initial run reached every recovery assertion. Its exit status was a failure because client teardown attempted `close-session` on the intentionally disconnected sessions and raised `TransportError`. The corrected harness closes those original sessions separately after confirmed frontend loss and scopes the expected transport exception to that cleanup. The rerun passed.

| Pi Docker check | Result | Time |
|---|---|---:|
| NETCONF frontend loss during failed return | PASS | 7 s |
| NETCONF frontend restart | PASS | 7 s |
| NETCONF bank restoration failures | PASS | 23 s |
| NETCONF controller restart | PASS | 7 s |

The corrected Pi snapshot passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the recorded checksums for each run. The verified rerun summary SHA-256 was `d94a19e189caad67a281cc016e72552f0d5cdf3bdd808e852160b1484f6562c6`.

### RESTCONF frontend loss during a failed return

An authenticated HTTPS DELETE attempted to remove the B0h grant on virtual `Ethernet0`. Bank 0 reached its host default, and the virtual writer wrote one byte to bank 1 before returning `False`. The test observed the guarded host write denials, then stopped the disposable HTTPS frontend while the failed return was held before its reply. The client observed a connection loss. The controller, xcvrd and Redis stayed running.

The replacement frontend preserved the Redis row, including the grant, revision and transaction ID. The virtual EEPROM held `0001` on bank 0 and `0007` on bank 1. The bridge observed the replacement peer, denied writes to both banks and made zero Platform API writes during reconnection. The administrator retried the DELETE. It advanced the Redis revision once, recorded a new transaction ID and removed the delegation. Only bank 1 required a restoration call. Both banks held `0001` before the guarded host probes succeeded. This case covered one virtual slot with an unchanged Redis instance and controller.

| Pi Docker check | Result | Time |
|---|---|---:|
| RESTCONF frontend loss during failed return | PASS | 21 s |
| NETCONF frontend loss during failed return | PASS | 7 s |
| RESTCONF frontend restart | PASS | 21 s |
| RESTCONF bank restoration failures | PASS | 31 s |

The Pi snapshot passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the recorded SHA-256 checksums. The verified Docker summary SHA-256 was `c52bb51a0415c5b9fd4fdfef8cb15b42e50ebeff02d2f3dd2bce5c48ba311f09`.

### NETCONF grouped grant with a second-slot preparation failure

The isolated ARM64 Pi test submitted one authenticated NETCONF `edit-config` to delegate page B0h for `Ethernet0` and `Ethernet4`. The first slot recorded its prospective owner with the host gate still blocked. The second slot verified its host defaults and reached the point where it would record its prospective owner. A test-only hook failed that record with `IO_FAILURE` while the second gate was still blocked.

The edit returned a NETCONF error. The `running` datastore contained no grant on either port, and all four operator write attempts were denied. No controller Platform API write occurred during the failed addition or the subsequent operator checks. The rollback cleared the first slot's provisional delegation record and restored both host gates. The harness verified that both records were empty and all four bank values were at their defaults before the guarded host write probes succeeded on both slots.

A fresh grouped edit then granted both ports. One operator write to each bank succeeded. A grouped return removed both grants and restored all four defaults. The accepted edit and return used four operator writes and four restoration writes at the expected offsets. The test covers failure while recording the second slot's delegation during addition.

| Pi Docker check | Result | Time |
|---|---|---:|
| NETCONF grouped grant preparation failure | PASS | 6 s |
| NETCONF multiport policy | PASS | 8 s |
| NETCONF grouped restoration restart | PASS | 27 s |
| RESTCONF multiport policy | PASS | 15 s |

The Pi snapshot passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the recorded SHA-256 checksums. The verified Docker summary SHA-256 was `c51c8dd3e5379e508d25d19dd71e93c7a51a11e5fb2d25269b9f6327e40e103a`.

### NETCONF grouped grant eligibility and host readiness

One authenticated NETCONF `edit-config` per case requested delegation on two virtual slots. The extra cases injected ineligibility or a host readiness error on `Ethernet4`, or combined a B0h request on `Ethernet0` with a protected CDB 9Fh request on `Ethernet4`. The previous delegation record failure ran again in the same suite.

| Rejected case | Host gate on `Ethernet0` | Host gate on `Ethernet4` |
|---|---|---|
| Second-slot ineligibility | Stayed with host | Stayed with host |
| Second-slot host readiness failure | Closed, then returned to host | Stayed with host |
| Mixed B0h and CDB 9Fh candidate | Stayed with host | Stayed with host |
| Second-slot delegation record failure | Closed, then returned to host | Closed, then returned to host |

Each edit returned a NETCONF error. Both grants were absent from `running` and from the fixture records. All four banks held their defaults and rejected operator writes. The controller made zero Platform API writes, and the guarded host probes succeeded on all four banks. A new valid grouped edit granted both ports. Operator writes to the four delegated banks succeeded and a subsequent grouped return restored all four defaults.

| Pi Docker check | Result | Time |
|---|---|---:|
| NETCONF grouped grant rejection, four cases | PASS | 10 s |
| NETCONF multiport policy | PASS | 7 s |
| NETCONF grouped restoration restart | PASS | 27 s |
| RESTCONF multiport policy | PASS | 15 s |

The Pi passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the operator's SHA-256 checksums. The verified Docker summary SHA-256 was `7c506cf667313ab06f2097740a2d3fa18a7f1bbd599fd3c8a578c1182e2a767a`.

### RESTCONF return under load across aliases and slots

Three authenticated HTTPS clients used `Ethernet0`, `Ethernet1` and `Ethernet4` on the isolated ARM64 Pi. The first two names shared one virtual slot. The third name used a separate slot. One same-slot name held the B0h grant and the other could read both banks. The separate slot held its own grant throughout the measured period. Each client alternated read and write requests on both banks at fewer than four requests per second. The administrator started return after seven seconds, and traffic continued for four seconds after the acknowledgement.

| Trial | Revoked port | Return time | Former owner writes denied after return | Other alias writes denied after return | Platform API writes to returned slot after return | Platform API writes to still-delegated slot after return |
|---|---|---:|---:|---:|---:|---:|
| 1 | `Ethernet0` | 121.3 ms | 5 | 5 | 0 | 5 |
| 2 | `Ethernet1` | 120.7 ms | 5 | 5 | 0 | 5 |
| 3 | `Ethernet0` | 122.1 ms | 5 | 5 | 0 | 5 |

Each trial verified successful reads of both banks through all three names after return. Both names for the returned slot read the host defaults, and both write allowlists were empty. `Ethernet4` retained its grant and accepted writes on both banks during the four-second observation window. A separate return then restored its defaults before the next trial. The measured return time covers the authenticated HTTPS operation under this bounded schedule.

| Pi Docker check | Result | Time |
|---|---|---:|
| RESTCONF return under load across aliases and slots | PASS | 53 s |
| RESTCONF single-slot return under load | PASS | 20 s |
| RESTCONF multiport policy | PASS | 15 s |
| NETCONF multiport policy | PASS | 8 s |

The Pi passed 12 Python unit tests, 58 Python integration tests, five Go checks and YANG validation without skips. All six wire artifacts matched the recorded SHA-256 checksums. The verified Docker summary SHA-256 was `d27b1ce6bee33c8c4678522ce2ee981704264af93d0300128a87a5254439ef07`.
