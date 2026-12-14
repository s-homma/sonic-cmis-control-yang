# Level 3 SONiC integration

See the [upstream analysis](../../docs/upstream-analysis.md) for pinned commits and source findings, and the [Level 3 detailed design](../../docs/level3-design.md) for the design. The SONiC backend targets a virtual EEPROM initialized for testing. It rejects external writes and write delegation.

## 1. Verify the Platform API on ARM64 Linux

Run these commands from the project root. The fetch script retrieves the pinned source revisions.

```sh
scripts/fetch_sonic_platform.sh /tmp/cmis-sonic-deps
export PYTHONPATH="src:.:/tmp/cmis-sonic-deps/platform-common:/tmp/cmis-sonic-deps/buildimage/src/sonic-py-common"
python3 -m unittest discover -s tests/unit -v
python3 -m unittest discover -s tests/integration -v
```

The Platform API tests call the actual `SfpOptoeBase.read_eeprom()`. The fixture stores a distinct value at the offset that an incorrect bank 1 conversion would select. Tests also cover a second process holding the physical slot lock, short reads during a transfer, delays, removal and insertion, configuration abort, and reconciliation.

## 2. Verify the Platform API over NETCONF

Reuse the Level 2 image if you already have it. See the [standalone NETCONF setup](../yang_server/README.md) to build it. The container needs no host ports.

```sh
docker run --rm --network none \
  -v "$PWD:/workspace:ro" \
  -v /tmp/cmis-sonic-deps/platform-common:/sonic/platform-common:ro \
  -v /tmp/cmis-sonic-deps/buildimage/src/sonic-py-common:/sonic/py-common:ro \
  -e CMIS_PLATFORM_COMMON=/sonic/platform-common -e CMIS_PY_COMMON=/sonic/py-common \
  cmis-level2-poc:pi /workspace/integration/yang_server/container-demo.sh --sonic
```

This mode creates virtual SFPs for Ethernet0 and Ethernet4 at startup. The tests check the CMIS revision, both B0h banks, an unsupported bank, the disabled policy, adding and removing read-list entries, and rejection of writes and write delegation. The output includes the API source path and linear offsets with request IDs.

## 3. Connect SONiC-VS and xcvrd

The [Azure build 1300588](https://dev.azure.com/mssonic/build/_build/results?buildId=1300588&view=artifacts&type=publishedArtifacts) VS artifacts match the baseline commit under study. Prepare an isolated x86-64 environment that can boot VS. Record the image and checksum, together with the pmon, xcvrd, Redis, and swsscommon configuration.

1. In an isolated VS source checkout, validate `patches/0001-vs-virtual-sfp.patch` with `git apply --check` and apply it to the pinned buildimage revision. Install the changed Python modules in the test VS environment and retain the originals.
2. Make `integration.sonic.virtual_platform` and `cmis_control` importable by the test platform. Run `python3 -m integration.sonic.fixture /tmp/sonic-virtual init` to create the virtual EEPROM. Check that the indexes in `ports.json` match the CONFIG_DB PORT entries. Use validated test CMIS memory to supply the initial values and responses needed for datapath transitions.
3. Mount the same fixture directory in pmon and the service. Verify that both see the same lock file inode. Set `CMIS_VIRTUAL_ROOT` for the test process in pmon. Set `CMIS_POC_BACKEND=sonic`, `CMIS_VIRTUAL_ROOT`, and `CMIS_VERIFY_CONFIG_DB=1` for NETCONF so it uses the same PORT table. Register the YANG interfaces before server startup.
4. Use the fixture's `remove` and `replace` commands to generate events. Verify xcvrd configuration and monitoring using the logs for the same SFP and the updated monitoring values in STATE_DB. Stop the test processes and environment at teardown and restore the original files.

The current file fixture supports read tests through the actual Platform API. Dynamic responses for the full xcvrd CMIS state machine and live integration with xcvr-emu remain open.

### Verify monitoring in the Raspberry Pi compatibility environment

`integration/sonic/coexistence/Dockerfile` builds the pinned swsscommon for ARM64. `run.sh` starts a dedicated Redis instance, upstream xcvrd, virtual SFPs, and the read service. It checks three monitoring updates in STATE_DB, concurrent reads of both banks, virtual SFP removal and reinsertion, and the CMIS Manager transition from REMOVED to READY. Use `--skip_cmis_mgr` for a monitoring-only run.

Prepare `sonic-xcvrd` and the two Python source trees from the preceding sections at the pinned revisions. Mount them read-only in the isolated container. Set the bind mount paths for your environment.

```sh
docker build -t cmis-sonic-coexistence:pi integration/sonic/coexistence
docker run --rm --network none -v "$PWD:/workspace:ro" \
  -v "$PLATFORM_COMMON:/sonic/platform-common:ro" \
  -v "$SONIC_PY_COMMON:/sonic/py-common:ro" \
  -v "$SONIC_XCVRD:/sonic/xcvrd:ro" \
  -e CMIS_PLATFORM_COMMON=/sonic/platform-common -e CMIS_PY_COMMON=/sonic/py-common \
  -e CMIS_XCVRD=/sonic/xcvrd cmis-sonic-coexistence:pi \
  /workspace/integration/sonic/coexistence/run.sh
```

## 4. Connect RESTCONF RPCs and configuration

`scripts/install_sonic_restconf_overlay.sh <mgmt-common> <mgmt-framework>` adds the Revision 04 model, translib dispatch for the two RPCs, and authenticated identity propagation to pinned source copies. Generate the RESTCONF bindings and build the server to confirm that existing model generation exposes both RPCs.

Create a Unix socket in a directory with restricted access on the same isolated Linux system. Set `CMIS_POC_RPC_SOCKET` to that path on the Go side. Run `python3 -m integration.sonic.restconf.bridge --socket <path> --peer-uid <rest-server-uid> --virtual-root <fixture>` on the Python side. Python verifies the peer using Linux SO_PEERCRED. Roles come from authentication.

Point `--config-db-socket` to the isolated SONiC Redis Unix socket to use `CMIS_CONTROL|<interface>` in a single-ASIC CONFIG_DB. The initial scope covers GET on the CMIS container, updating or deleting default-policy, PUT, PATCH, and DELETE on individual read-list entries, and both RPCs. External writes and write-list edits are denied. The bridge coordinates Redis WATCH/EXEC with service reservations. On conflict or an unknown transaction outcome, it closes request admission for the affected slot and reconciles the committed CONFIG_DB value before reopening it. Route all writes to this table through the CMIS integration.

On the Raspberry Pi, the Go integration tests with real Redis, OpenAPI generation with upstream tools, the Management Framework build, and the HTTPS integration test passed. The test container uses loopback SSH authentication and HTTPS, and generates test credentials and certificates at every startup.

```sh
docker build -t cmis-sonic-restconf:pi -f integration/sonic/restconf/Dockerfile .
docker run --rm --network none -v "$PWD:/workspace:ro" \
  -v "$PLATFORM_COMMON:/sonic/platform-common:ro" \
  -v "$SONIC_PY_COMMON:/sonic/py-common:ro" \
  -e CMIS_PLATFORM_COMMON=/sonic/platform-common -e CMIS_PY_COMMON=/sonic/py-common \
  cmis-sonic-restconf:pi /workspace/integration/sonic/restconf/run.sh
```

## 5. Run the writable emulator

The writable runner allocates a fresh fixture on Linux tmpfs, verifies the Platform API source hashes and confines controller writes to two settings bytes per bank on the fictional B0h page. The service and host use the same lock files. The level 3 commands above continue to use the existing read-only service.

Run the API-only demo with the pinned Python paths from section 1. It checks unauthorized write denial, independent writes to both banks, host suppression and resumption, and recovery from a bank 1 restoration failure.

```sh
python3 -m integration.sonic.emulator_demo
```

Use the compatibility container and mounts in section 3 to launch the same demo with actual xcvrd. Replace the command's last argument with `/workspace/integration/sonic/coexistence/run.sh --handover`. For the Netopeer2 emulator test use `--netconf-emulator` instead. Both launchers wait for the daemon to publish CMIS inventory and check the guarded chassis and physical lock from within the xcvrd process before delegating.

For RESTCONF, build the Management Framework image as in section 4 and use it as the base for a combined compatibility image.

```sh
docker build -t cmis-sonic-compat-restconf:pi \
  --build-arg CMIS_BASE_IMAGE=cmis-sonic-restconf:pi integration/sonic/coexistence
```

Use that image with the mounts from section 3, and pass `--restconf-emulator` to the coexistence launcher. Run the modes in separate disposable containers with no hardware mappings or published ports. Both protocol clients assert successful writes and read-back on both banks and verify restoration after return. See the [test record](../../docs/test-results.md#level-4-implementation-verification) for which modes have runtime evidence.

With the same images and mounts, pass `--netconf-policy-parity` or `--restconf-policy-parity` to the coexistence launcher to repeat the real protocol commit and abort checks. They check the persisted policy, both bank values, operator access and Platform API call counts. The NETCONF check uses a test-only Sysrepo subscriber, and RESTCONF uses a transaction conflict on the private Redis instance. [Parity results](../../docs/test-results.md#netconf-and-restconf-policy-commit-and-abort)

The `--netconf-guard-audit` and `--restconf-guard-audit` modes check allowed and protected ranges, the protocol error response for an unadvertised bank, and correlation between structured service records and Platform API calls. [Guard and audit results](../../docs/test-results.md#write-guard-error-responses-and-audit-correlation)

The `--netconf-multiport-policy` and `--restconf-multiport-policy` modes use two virtual slots. `Ethernet0` and `Ethernet1` share the first slot. They check denial of a conflicting alias grant and restoration on both banks of both slots. The NETCONF mode sends a grouped edit, and the RESTCONF mode checks isolation between per-port edits. [Multiport checkpoint](../../docs/test-results.md#two-port-alias-and-platform-range-checkpoint)

The `--netconf-grouped-prepare-failure` mode checks grouped rejection during second-slot eligibility, host readiness and delegation recording, and when the edit combines B0h and a protected CDB page. The client checks the running policy, host gate transitions, all four banks and a fresh grouped retry. [Grouped admission results](../../docs/test-results.md#netconf-grouped-grant-eligibility-and-host-readiness)

The `--restconf-revoke-under-load` mode checks administrative return during a bounded eight-second mix of ordinary read and write requests from two authenticated clients to one virtual slot. It checks that writes issued after return are denied, that no further Platform API write occurs and that both banks hold their host defaults. [Continuous-load results](../../docs/test-results.md#return-under-continuous-operator-load)

The `--restconf-multiport-revoke-under-load` mode runs three bounded trials with independent HTTPS clients on `Ethernet0`, `Ethernet1` and `Ethernet4`. It alternates the grant owner between the two names sharing a slot, revokes that grant while traffic continues, and checks that further Platform API writes are confined to the still-delegated second slot. [Alias and multiport load results](../../docs/test-results.md#restconf-return-under-load-across-aliases-and-slots)

The `--netconf-multiport-revoke-under-load` mode uses the same schedule over authenticated SSH and checks the running configuration after each return.

The `--netconf-restore-restart` mode checks recovery after the test controller exits during a real NETCONF return. It verifies the running policy, both banks, write denial and the number of calls made on administrative retry. [NETCONF restoration recovery](../../docs/test-results.md#netconf-recovery-during-bank-restoration)

The `--netconf-multiport-restore-restart` mode removes the delegations for `Ethernet0` and `Ethernet4` in one edit. It stops the test controller after the first slot has restored both banks, after the second slot has restored bank 0, and after Sysrepo commits removal. The client checks all four bank values and the exact slot and offset of each write during return and administrative retry. [Grouped restart results](../../docs/test-results.md#grouped-netconf-return-during-controller-restart)

The `--netconf-restore-failure` and `--restconf-restore-failure` modes make the virtual Platform API writer return `False` during administrative return. Each mode checks a single failure, two consecutive failures and a failure after a one-byte effect at each bank. It observes the host and operator write gates and verifies the restoration ranges on each attempt. [Bank restoration failure results](../../docs/test-results.md#bank-restoration-failure-over-netconf-and-restconf) · [Repeated failures and partial writes](../../docs/test-results.md#repeated-failures-and-partial-writes-during-bank-restoration)

The `--netconf-restore-frontend-failure` mode stops Netopeer2 after a bank 1 partial write fails and before the pending return replies. It reconnects to a replacement frontend, checks the retained policy and both virtual bank values, and verifies the write counts during administrative retry. [Combined fault results](../../docs/test-results.md#netconf-frontend-loss-during-a-failed-return)

The `--restconf-restore-frontend-failure` mode stops the disposable HTTPS frontend at the same boundary. It confirms the Redis row is unchanged after reconnection and checks the new transaction and exact EEPROM write on retry. [RESTCONF combined fault results](../../docs/test-results.md#restconf-frontend-loss-during-a-failed-return)

### Edit a register through configuration

The writable emulator exposes a `cmis-page` entry for configuration edits on each bank of vendor page B0h. The supported `value` key is offset 128, with `size` 2. An administrator first adds page 176 to the interface's write allowlist. The authenticated operator can then create or edit the entry. The server prepares the edit under a closed slot gate, verifies the bytes and reopens the grant after commit. On a confirmed abort it restores the previous bytes. A failed or uncertain restoration keeps the grant suspended.

The `--netconf-register-restart` coexistence mode stops the test controller during a direct edit before the Platform API call, after verified read-back and after Sysrepo commit. It compares the configured value with the virtual EEPROM, checks write denial on both banks and verifies administrative return. [Direct edit restart results](../../docs/test-results.md#netconf-direct-register-edit-during-controller-restart)

The `--restconf-register-restart` mode applies the same checks over HTTPS. Its final stop follows a successful Redis EXEC, before the bridge finalizes the edit or sends the reply. The client checks HTTP 502, then reads the saved register value and the virtual EEPROM separately. [RESTCONF direct edit restart results](../../docs/test-results.md#restconf-direct-register-edit-during-controller-restart)

Over NETCONF, use `edit-config` targeting `running` to create a `cmis-page` with `page-num` 176 and the chosen `bank`. Include a `value` entry with `offset` 128, `size` 2 and the Base64 `value-data`. Use `get-config` to read the committed configuration value. The NETCONF launcher applies the register deviation in mock and read-only modes.

Over RESTCONF, create the bank entry with `PUT` to the following path. The example configures bank 0 with the two fictional bytes `01 07`.

```text
/restconf/data/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control/cmis-page=176,0
```

```json
{"ietf-cmis-control:cmis-page":[{"page-num":176,"bank":0,"value":[{"offset":128,"size":2,"value-data":"AQc="}]}]}
```

After creation, `GET` or `PATCH` the `/value=128/value-data` suffix. For `PATCH`, use `{"ietf-cmis-control:value-data":"AQM="}`. The configured value remains a datastore record. Use `cmis-read` to check the current EEPROM bytes after an RPC write, revocation or recovery. Deleting the `cmis-page` entry removes its configuration record without issuing a write. Administrative revocation still restores both host defaults. Startup reconciles delegation without replaying saved register values.

Run `--netconf-register-data` and `--restconf-register-data` with the corresponding compatibility images and read-only mounts. The RESTCONF image needs the updated translib overlay and Management Framework patch. Both launchers verify the configured value and the independent RPC read-back, then revoke the grant and confirm host restoration. [Datastore edit checks](../../docs/test-results.md#direct-datastore-register-edit-checkpoint)

The emulator bench command uses the same pinned Python paths. It writes one JSONL row per offered request after warmup and a final summary. For example, offer 100 requests per second with four clients on one slot.

```sh
python3 -m integration.sonic.emulator_benchmark --slots 1 --clients 4 --rate 100 \
  --output limited.jsonl
python3 -m integration.sonic.emulator_benchmark --slots 1 --clients 4 --rate 100 \
  --without-rate-limit --output unlimited.jsonl
```

### Reproduce the handover and restart checks

From an ARM64 Linux checkout, `make dependencies` fetches the pinned sources into a new build directory. `make build` builds the images. Those two steps may need network access. The following demo targets run in separate disposable containers with no network and read-only source mounts.

```sh
make demo-handover
make demo-netconf
make demo-restconf
make test-failures
```

Reuse existing source trees with `PLATFORM_COMMON`, `SONIC_PY_COMMON` and `SONIC_XCVRD`. Existing images can be selected with `NETCONF_IMAGE` and `RESTCONF_COEX_IMAGE`. Set `DOCKER='sudo docker'` if Docker needs interactive authentication. Run `make test` for Python discovery.

The restart scenarios keep the private virtual EEPROM alive while replacing the control process. They check the bank values before administrative release and the verified defaults after it. The RESTCONF variants also exercise frontend and xcvrd replacement. The xcvrd loss scenario pauses supervision during fault injection so the original worker can demonstrate write denial while xcvrd is down. Resuming supervision triggers the normal recovery of both processes and the DOM freshness checks. A committed allowlist remains visible after recovery while its write permission is suspended. A subsequent delegation requires an explicit administrator operation.
