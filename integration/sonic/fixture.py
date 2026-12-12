"""Initialize the virtual CMIS files or simulate removal and replacement."""

import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .virtual_platform import VIRTUAL_MARKER, VirtualPlatform

PORTS = {"Ethernet0": 1, "Ethernet4": 2}
VENDOR_VALUES = {1: (b"\x00\x01\x00\x2a", b"\x00\x01\x00\x2b"),
                 2: (b"\x00\x01\x00\x3a", b"\x00\x01\x00\x3b")}


def image(index, *, revision=0x50):
    from sonic_platform_base.sonic_xcvr.mem_maps.public.cmis.pages.page import CmisPage

    def linear(page, bank, offset):
        return CmisPage.linear_offset(page, bank, offset)

    memory = bytearray(linear(0xB0, 1, 255) + 1)
    memory[0:3] = bytes((0x18, revision, 0))
    # Bank count advertisement and nonempty serial/vendor fields for SONiC identification.
    memory[linear(1, 0, 142)] = 1
    memory[129:145] = b"CMIS POC        "
    memory[166:182] = f"POC{index:013d}".encode("ascii")
    # Sentinel in the location the alternate bank layout would incorrectly read.
    memory[51456:51460] = b"BAD!"
    for bank, data in enumerate(VENDOR_VALUES.get(index, VENDOR_VALUES[1])):
        start = linear(0xB0, bank, 128)
        memory[start:start + len(data)] = data
    return memory


def replace(platform, index, *, revision=0x50):
    with platform.lock(index):
        path = platform.root / f"{index}.eeprom"
        generation = platform.root / f"{index}.generation"
        next_generation = int(generation.read_text(encoding="ascii")) + 1
        with NamedTemporaryFile(dir=platform.root, delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(image(index, revision=revision))
                file.flush()
                os.chmod(temporary, 0o640)
                os.replace(temporary, path)
                generation.write_text(str(next_generation), encoding="ascii")
            finally:
                if temporary.exists():
                    temporary.unlink()


def initialize(path, ports=None):
    if ports is None:
        ports = PORTS
    path.mkdir(mode=0o750)
    (path / ".cmis-virtual").write_text(VIRTUAL_MARKER)
    (path / "ports.json").write_text(json.dumps(ports) + "\n")
    for index in set(ports.values()):
        (path / f"{index}.lock").touch(mode=0o640, exist_ok=False)
        (path / f"{index}.generation").write_text("0", encoding="ascii")
    platform = VirtualPlatform(path)
    for index in platform.sfps:
        replace(platform, index)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("action", choices=("init", "replace", "remove"))
    parser.add_argument("--port", default="Ethernet0")
    args = parser.parse_args()
    if args.action == "init":
        initialize(args.root)
        return
    platform = VirtualPlatform(args.root)
    index = platform.ports[args.port]
    if args.action == "replace":
        replace(platform, index, revision=0x51)
    else:
        with platform.lock(index):
            (platform.root / f"{index}.eeprom").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
