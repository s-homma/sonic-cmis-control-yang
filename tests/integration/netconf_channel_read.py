"""Verify that NETCONF reads work on a fresh channel of the same SSH connection."""

import sys
from pathlib import Path
from time import monotonic, sleep
from xml.etree import ElementTree as ET

from paramiko import SSHClient

from integration.sonic.emulator_server import require_container_isolation
from netconf_receive_limit import BASE, END_10, NS, read_frame

INTERFACES = "urn:ietf:params:xml:ns:yang:ietf-interfaces"


def xml_message(channel):
    frame = read_frame(channel, END_10)
    if not frame.endswith(END_10):
        raise RuntimeError("Incomplete NETCONF reply")
    return ET.fromstring(frame[:-len(END_10)])


def open_netconf(transport):
    channel = transport.open_session(timeout=5)
    channel.settimeout(5)
    channel.invoke_subsystem("netconf")
    session = xml_message(channel).findtext(f"{{{NS}}}session-id")
    if not session:
        raise RuntimeError("Netopeer2 did not supply a session ID")
    hello = f'<hello xmlns="{NS}"><capabilities><capability>{BASE}1.0</capability></capabilities></hello>'
    channel.sendall(hello.encode() + END_10)
    return channel, session


def read_interface(channel):
    request = (f'<rpc xmlns="{NS}" message-id="1"><get><filter type="subtree">'
               f'<interfaces xmlns="{INTERFACES}"><interface><name>Ethernet0</name></interface></interfaces>'
               '</filter></get></rpc>')
    channel.sendall(request.encode() + END_10)
    reply = xml_message(channel)
    name = reply.findtext(f"./{{{NS}}}data/{{{INTERFACES}}}interfaces/{{{INTERFACES}}}interface/{{{INTERFACES}}}name")
    if reply.tag != f"{{{NS}}}rpc-reply" or reply.get("message-id") != "1" or name != "Ethernet0":
        raise RuntimeError("NETCONF did not return the expected interface")


def wait_for_session_end(server_log, session):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        if any(f"Session {session}:" in line and "event session terminated" in line
               for line in server_log.read_text().splitlines()):
            return
        sleep(0.05)
    raise RuntimeError(f"Netopeer2 did not report the end of session {session}")


if __name__ == "__main__":
    require_container_isolation()
    with SSHClient() as client:
        client.load_system_host_keys()
        client.connect("127.0.0.1", 830, username="cmis-operator", key_filename=sys.argv[1],
                       allow_agent=False, look_for_keys=False, timeout=5)
        transport = client.get_transport()
        connection = (transport.sock.getsockname(), transport.sock.getpeername())
        first, first_id = open_netconf(transport)
        read_interface(first)
        # Keep a sibling NETCONF channel established before closing the first one.
        second, second_id = open_netconf(transport)
        first.close()
        wait_for_session_end(Path(sys.argv[2]), first_id)
        if not transport.is_active():
            raise RuntimeError("Closing the NETCONF channel closed its SSH connection")
        read_interface(second)
        if first_id == second_id or (transport.sock.getsockname(), transport.sock.getpeername()) != connection:
            raise RuntimeError("Expected distinct NETCONF sessions over the same TCP connection")
    print("PASS: two NETCONF read sessions on one SSH/TCP connection")
