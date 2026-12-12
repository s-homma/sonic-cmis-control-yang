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
