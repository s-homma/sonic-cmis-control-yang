"""Inject HTTPS client disconnects inside the writable RESTCONF test container."""

import base64
import http.client
import json
import ssl
import sys
from pathlib import Path
from time import monotonic, sleep, time
from unittest.mock import patch

from cmis_control import CmisError
from integration.sonic import emulator_server
from integration.sonic.restconf.bridge import Bridge

WRITES = {"before": (0, "P6E="), "after": (1, "P6I=")}


def wait_for_file(path):
    deadline = monotonic() + 4
    while not path.is_file():
        if monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for {path.name}")
        sleep(0.01)


def serve(fault_dir):
    emulator_server.require_container_isolation()
    original = Bridge.dispatch

    def await_peer_close(phase, message, check_connection):
        # Leave half a second before the normal Go deadline so expiry cannot pass this test.
        remaining = message["deadline_ms"] / 1000 - time()
        deadline = monotonic() + min(0.75, remaining - 0.5)
        (fault_dir / f"{phase}.ready").touch()
        while monotonic() < deadline:
            try:
                check_connection()
            except CmisError as error:
                if error.reason != "IO_FAILURE":
                    raise
                (fault_dir / f"{phase}.closed").touch()
                return
            sleep(0.01)
        raise RuntimeError("HTTPS disconnect did not close the bridge before its deadline")

    def dispatch(bridge, message, *, check_connection=None, management=False):
        if message.get("operation") == "cmis-write":
            data = message.get("input", {}).get("data")
            if data == WRITES["before"][1]:
                await_peer_close("before", message, check_connection)
            elif data == WRITES["after"][1]:
                result = original(bridge, message, check_connection=check_connection, management=management)
                if result.get("status") != "success":
                    raise RuntimeError("Write did not complete before the injected disconnect")
                await_peer_close("after", message, check_connection)
                return result
        return original(bridge, message, check_connection=check_connection, management=management)

    with patch.object(Bridge, "dispatch", dispatch):
        emulator_server.main()


def disconnect(fault_dir, ca_file, credentials, phase):
    bank, data = WRITES[phase]
    body = json.dumps({"ietf-cmis-control-rpc:input": {"interface-name": "Ethernet0",
                      "page": 176, "bank": bank, "offset": 128, "data": data}})
    auth = base64.b64encode(credentials.encode()).decode("ascii")
    conn = http.client.HTTPSConnection("127.0.0.1", 8443, timeout=4,
                                       context=ssl.create_default_context(cafile=ca_file))
    try:
        conn.request("POST", "/restconf/operations/ietf-cmis-control-rpc:cmis-write", body,
                     {"Content-Type": "application/yang-data+json", "Authorization": f"Basic {auth}"})
        wait_for_file(fault_dir / f"{phase}.ready")
    finally:
        conn.close()
    wait_for_file(fault_dir / f"{phase}.closed")


if __name__ == "__main__":
    mode, directory = sys.argv[1:3]
    if mode == "serve":
        del sys.argv[1:3]
        serve(Path(directory))
    elif mode == "disconnect":
        disconnect(Path(directory), *sys.argv[3:])
    else:
        raise SystemExit("Expected serve or disconnect")
