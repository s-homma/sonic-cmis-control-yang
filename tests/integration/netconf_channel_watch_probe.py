"""Observe real channel-close delivery while an isolated read-only RPC is waiting."""

import os
import sys
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from paramiko import SSHClient

from examples.netconf_demo import RPC as RPC_NAMESPACE
from integration.sonic.emulator_server import require_container_isolation
from integration.yang_server import adapter
from netconf_channel_read import open_netconf, read_interface, wait_for_session_end, xml_message
from netconf_receive_limit import END_10, NS


def wait_for(condition, message):
    deadline = monotonic() + 3
    while not condition():
        if monotonic() >= deadline:
            raise RuntimeError(message)
        sleep(0.01)


def serve(directory):
    original = adapter.Adapter.rpc

    def read_with_barrier(self, xpath, inputs, event, private, **details):
        if xpath == f"/{adapter.RPC}:cmis-read" and event == "rpc":
            (directory / "ready").touch()
            wait_for((directory / "resume").is_file, "The test client did not release the read barrier")
        return original(self, xpath, inputs, event, private, **details)

    with patch.object(adapter.Adapter, "rpc", read_with_barrier):
        adapter.main()


def verify(directory, key, server_log, pid):
    with SSHClient() as client:
        client.load_system_host_keys()
        client.connect("127.0.0.1", 830, username="cmis-operator", key_filename=key,
                       allow_agent=False, look_for_keys=False, timeout=5)
        transport = client.get_transport()
        endpoints = (transport.sock.getsockname(), transport.sock.getpeername())
        first, first_id = open_netconf(transport)
        sibling, _ = open_netconf(transport)
        request = (f'<rpc xmlns="{NS}" message-id="1">'
                   f'<cmis-read xmlns="{RPC_NAMESPACE}"><interface-name>Ethernet0</interface-name>'
                   '<page>176</page><bank>0</bank><offset>128</offset><size>2</size>'
                   '</cmis-read></rpc>')
        first.sendall(request.encode() + END_10)

        def read_reached_barrier():
            if (directory / "ready").is_file():
                return True
            if first.recv_ready():
                reply = xml_message(first)
                message = reply.findtext(f"{{{NS}}}rpc-error/{{{NS}}}error-message")
                raise RuntimeError(f"The read returned before the test barrier: {message or reply.tag}")
            return False

        try:
            wait_for(read_reached_barrier, "The read did not reach the test barrier")
            marker = Path(os.environ["CMIS_NETCONF_CHANNEL_DIR"]) / f"{pid}-{first_id}"
            if not marker.is_file():
                raise RuntimeError("The server did not register the in-flight read")
            first.close()
            wait_for(lambda: not marker.exists(), "The server did not observe the channel close during the read")
        finally:
            (directory / "resume").touch()
        wait_for_session_end(Path(server_log), first_id)
        read_interface(sibling)
        if not transport.is_active() or (transport.sock.getsockname(), transport.sock.getpeername()) != endpoints:
            raise RuntimeError("The sibling read did not stay on the same SSH/TCP connection")
    print("PASS: observed SSH channel close during a read while its TCP connection stayed open")


if __name__ == "__main__":
    require_container_isolation()
    directory = Path(os.environ["CMIS_NETCONF_CHANNEL_READ_TEST"])
    if sys.argv[1] == "serve":
        serve(directory)
    elif sys.argv[1] == "verify":
        verify(directory, *sys.argv[2:])
    else:
        raise SystemExit("Expected serve or verify")
