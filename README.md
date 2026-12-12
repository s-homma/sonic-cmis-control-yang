# SONiC CMIS Control YANG PoC

Level 1 uses a single-process Python service and a mock CMIS module to verify page-level read and write permissions, control delegation, and return of control. Vendor Custom Page 0xB0 on Ethernet0 uses a fictional memory layout for this PoC. [Level 1 detailed design](docs/level1-design.md)

## Automated tests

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

## Python usage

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

## Working repository

The original workspace uses `.git-metadata` as its Git directory because the environment prevented creation of `.git`. Run Git commands from that workspace root as shown below. Standard Git commands work in a GitHub clone.

```sh
git --git-dir=.git-metadata --work-tree=. status
```

See the verification environments and results in the [test results](docs/test-results.md) and the work status in the [progress log](docs/progress.md).

## Level 2 standalone NETCONF path

The [setup and run guide](integration/yang_server/README.md) covers schema extraction, the subscriber service, the isolated Docker environment, and the NETCONF client. Netopeer2 on Raspberry Pi 5 loaded the model and passed all five client scenarios over NETCONF. [Test results](docs/test-results.md)

## Level 3 SONiC path

Level 3 adds a read-only SONiC Platform API backend, a virtual SFP, and integration changes for VS and RESTCONF. See the [SONiC setup](integration/sonic/README.md) for Raspberry Pi reproduction commands and SONiC integration steps.
