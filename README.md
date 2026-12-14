# SONiC CMIS Control YANG

This project aims to develop a reference implementation of [IETF Internet-Draft draft-hi-ccamp-cmis-control-yang-04](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04) and evaluate whether its control model works in practice on SONiC. Development proceeds in five levels, from a mock transceiver to a reproducible reference implementation.

This proof of concept was implemented with OpenAI Codex.

The Common Management Interface Specification (CMIS) defines how a host manages a pluggable optical transceiver. A vendor can expose additional features through custom memory pages. The question this project tests is whether an external controller can use YANG to operate those features while SONiC manages access without having to interpret each vendor's registers. When delegation ends, SONiC must regain control and restore its settings.

## Roadmap

| Level | Objective | Status |
|---|---|---|
| 1 — Functional Prototype | Use a mock CMIS module to verify page-level read and write permissions, delegation to a controller, and restoration of host settings when control returns. | Verified with Python unit tests |
| 2 — YANG PoC | Verify that an authenticated client can configure access through the draft's YANG model and call `cmis-read` and `cmis-write` over a management protocol. | Verified over NETCONF with the mock |
| 3 — SONiC Integrated PoC | Verify that an external client can read a virtual transceiver through the SONiC Platform API while SONiC's transceiver daemon (`xcvrd`) continues to monitor it. | Verified in a read-only SONiC compatibility environment |
| 4 — Full Control PoC | Demonstrate the full control cycle on a virtual transceiver with SONiC. Delegate a vendor page, coordinate host and controller writes, verify changes, then revoke access and restore host settings. Test recovery when restoration fails. | Partially achieved. Raspberry Pi 5 trials verified the control cycle, direct register edits, multiport policy handling and selected recovery cases. [Acceptance review](docs/level4-acceptance.md) |
| 5 — Reference Implementation | Give other implementers a reproducible way to evaluate the draft. Map supported requirements to code and tests, provide example client exchanges, and document deviations and limitations so others can compare behavior. | [Detailed design](docs/level5-design.md) |

## What works today

The writable Level 4 emulator uses verified virtual EEPROM in isolated Linux containers. Raspberry Pi 5 trials showed that an authenticated controller can operate a delegated vendor page while `xcvrd` continues monitoring. When delegation ends, the emulator restores the host defaults on both banks and returns write access to the host. [Pi Docker results](docs/test-results.md#level-4-pi-docker-checks)

- **Register access.** Both NETCONF and RESTCONF exercise `cmis-read` and `cmis-write` and direct configuration of `cmis-page/value/value-data` under `ietf-interfaces`. The direct edit covers page B0h on banks 0 and 1, with offset 128 and size 2. [Direct register edit results](docs/test-results.md#direct-datastore-register-edit-checkpoint)
- **Two-slot policy changes.** NETCONF verified a grouped edit and rejected the whole edit when the second slot failed preparation. RESTCONF verified that committing or aborting an edit on one port left the other slot's grant intact. Both protocols rejected a competing grant through a shared alias. [Grouped preparation results](docs/test-results.md#netconf-grouped-grant-eligibility-and-host-readiness) · [Two-slot results](docs/test-results.md#two-port-alias-and-platform-api-range-checkpoint)
- **Fault recovery.** Both protocols exercised controller interruption during a direct register edit and frontend loss after a partial restoration. Recovery suspended the retained grant. An explicit retry after the failed return restored only the pending bank. [Direct edit restart results](docs/test-results.md#netconf-direct-register-edit-during-controller-restart) · [NETCONF frontend loss](docs/test-results.md#netconf-frontend-loss-during-a-failed-return) · [RESTCONF frontend loss](docs/test-results.md#restconf-frontend-loss-during-a-failed-return)
- **Return under load.** In three bounded RESTCONF trials, writes through both names sharing the returned slot were denied after return, while a separately delegated slot continued to accept writes. The matching NETCONF trial is implemented and awaits wire verification. [RESTCONF load results](docs/test-results.md#restconf-return-under-load-across-aliases-and-slots) · [Progress log](docs/progress.md#netconf-return-under-load-across-aliases-and-slots)

The Level 1 and 2 demos use a mock. Level 3 verified read-only virtual transceiver access alongside `xcvrd` monitoring, including removal and reinsertion. Writes to physical transceivers are prohibited. Full SONiC-VS startup, lane-level datapath control and the remaining Level 4 acceptance checks are open. [Level 3 results](docs/test-results.md#level-3-implementation-verification) · [Acceptance review](docs/level4-acceptance.md#remaining-acceptance-work)

## Design and verification

The writable emulator uses one configuration authority per run and checks the page, bank and byte range before calling the SONiC Platform API. It coordinates access with the host through the shared fixture. The design documents cover handover, datastore commit, recovery and isolation. [Architecture](docs/architecture.md) · [Requirements matrix](docs/requirements-matrix.md) · [Handover](docs/control-handover-design.md) · [Recovery](docs/failure-recovery-design.md) · [Security review](docs/security-review.md)

## Try Level 1 locally

Run these commands from the repository root. The demo uses a fictional vendor page (`0xB0`) on the mock interface `Ethernet0`. It requires Python 3.9 or later and no hardware. [Level 1 design](docs/level1-design.md)

### Run the tests

All unit tests run on Python 3.9 or later using only the standard library.

```sh
PYTHONPATH=src python3 -m unittest discover -s tests/unit -v
```

Run just the end-to-end test with this command.

```sh
PYTHONPATH=src:tests/unit python3 -m unittest -v test_level1.Level1Tests.test_end_to_end
```

You can also run the same tests with pytest and measure coverage with pytest-cov.

```sh
python3 -m pip install -e '.[test]'
python3 -m pytest --cov=cmis_control --cov-report=term-missing
```

### Try the Python API

Run this example with `PYTHONPATH=src` from the repository root. The operator first attempts a write before delegation. The administrator then delegates the page, the operator writes and reads back two bytes, and the administrator revokes delegation. The final read checks that the host's original bytes have been restored.

```python
from cmis_control import Actor, Policy, WriteStatus, create_mock_service

service = create_mock_service()
admin = Actor("admin", "admin")
operator = Actor("controller", "operator")
port, page = "Ethernet0", 0xB0

assert service.read(operator, port, page, 0, 0x80, 2) == b"\x00\x01"
assert service.write(operator, port, page, 0, 0x80, b"\x01\x03") == WriteStatus.NOT_PERMITTED

service.set_policy(admin, port, Policy(write_pages={page}))
assert service.write(operator, port, page, 0, 0x80, b"\x01\x03") == WriteStatus.SUCCESS
assert service.read(operator, port, page, 0, 0x80, 2) == b"\x01\x03"

service.set_policy(admin, port, Policy())
assert service.read(operator, port, page, 0, 0x80, 2) == b"\x00\x01"
```

## Run the integration demos

- **Level 2 — NETCONF.** Run the five controller scenarios and three failure scenarios with Sysrepo and Netopeer2 in an isolated container. [Setup and commands](integration/yang_server/README.md) · [Level 2 design](docs/level2-design.md)
- **Level 3 — SONiC.** Set up the virtual transceiver and run the Platform API, NETCONF, RESTCONF, and `xcvrd` coexistence checks. [Setup and commands](integration/sonic/README.md) · [Level 3 design](docs/level3-design.md)
- **Level 4 — Writable emulator.** Run delegation and return on the isolated virtual fixture or reproduce the register-edit, multiport and recovery checks. [Setup and commands](integration/sonic/README.md#5-run-the-writable-emulator) · [Acceptance review](docs/level4-acceptance.md)
