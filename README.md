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
| 4 — Full Control PoC | Demonstrate the full control cycle on a virtual transceiver with SONiC. Delegate a vendor page, coordinate host and controller writes, verify changes, then revoke access and restore host settings. Test recovery when restoration fails. | Partially achieved. Both protocols and xcvrd handover passed on the Pi. [Acceptance review](docs/level4-acceptance.md) |
| 5 — Reference Implementation | Give other implementers a reproducible way to evaluate the draft. Map supported requirements to code and tests, provide example client exchanges, and document deviations and limitations so others can compare behavior. | [Detailed design](docs/level5-design.md) |

## What works today

**Level 3 is the latest verified milestone.** On Raspberry Pi 5, the project verified reads through the SONiC Platform API over NETCONF and RESTCONF. Concurrent reads and `xcvrd` monitoring were tested against the same virtual transceiver, including removal and reinsertion. Full SONiC-VS startup and lane-level datapath control remain unverified. [Test results](docs/test-results.md) · [Progress log](docs/progress.md)

The Level 1 and 2 demos exercise writes and handover on a mock. The Level 3 SONiC backend rejects external writes and write delegation. Writes to physical transceivers are prohibited.

## Design and verification

The [architecture](docs/architecture.md) describes the proposed emulator-only write path and the choice of one configuration authority per run. See the [Level 4 baseline](docs/test-results.md#level-4-design-baseline) for the direct API experiment and the [requirements matrix](docs/requirements-matrix.md) for current coverage. The [handover](docs/control-handover-design.md), [recovery](docs/failure-recovery-design.md) and [security](docs/security-review.md) documents define the tests required before enabling this path.

On Raspberry Pi 5, the writable emulator passed delegation, both bank writes and restoration over NETCONF and RESTCONF. A separate run verified xcvrd write suppression, ongoing monitoring and recovery from a bank 1 restoration fault. A follow-up with a retained virtual fixture verified that restarting the controller suspends both banks until administrative return. Level 4 is partially achieved. [Emulator commands](integration/sonic/README.md#5-run-the-writable-emulator) · [Acceptance review](docs/level4-acceptance.md)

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

The operator first attempts a write before delegation. The administrator then delegates the page, the operator writes and reads back two bytes, and the administrator revokes delegation. The final read checks that the host's original bytes have been restored.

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
