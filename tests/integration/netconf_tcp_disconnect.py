"""Pause a NETCONF test write immediately before or after its Platform API call."""

import os
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from integration.sonic import emulator_server
from integration.sonic.emulator_platform import EmulatorPlatform


def main():
    emulator_server.require_container_isolation()
    fault = Path(os.environ["CMIS_NETCONF_DISCONNECT_DIR"])
    original = EmulatorPlatform._write_verified

    def pause(phase):
        (fault / f"{phase}.ready").touch()
        deadline = monotonic() + 0.75
        while not (fault / f"{phase}.resume").is_file():
            if monotonic() >= deadline:
                raise RuntimeError("NETCONF test did not close its client in time")
            sleep(0.01)

    def write(platform, token, index, insertion, offset, data, deadline, claim, **options):
        if data == b"\x3f\xa1":
            pause("before")
        result = original(platform, token, index, insertion, offset, data, deadline, claim, **options)
        if data == b"\x3f\xa2":
            pause("after")
        return result

    with patch.object(EmulatorPlatform, "_write_verified", write):
        emulator_server.main()


if __name__ == "__main__":
    main()
