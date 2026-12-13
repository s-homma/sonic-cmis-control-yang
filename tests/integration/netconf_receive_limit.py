"""Check the PoC NETCONF receive budget with ordinary read requests."""

import sys

from paramiko import SSHClient

from integration.sonic.emulator_server import require_container_isolation

END_10 = b"]]>]]>"
END_11 = b"\n##\n"
LIMIT = 64 * 1024
BASE = "urn:ietf:params:netconf:base:"
NS = "urn:ietf:params:xml:ns:netconf:base:1.0"


def read_frame(channel, end):
    reply = bytearray()
    while not reply.endswith(end):
        block = channel.recv(4096)
        if not block:
            return bytes(reply)
        reply.extend(block)
        if len(reply) > 256 * 1024:
            raise RuntimeError("Unexpectedly large NETCONF test response")
    return bytes(reply)


def request(key, version, size):
    prefix = f'<rpc xmlns="{NS}" message-id="1"><get/>'.encode()
    suffix = b"</rpc>"
    xml = prefix + b" " * (size - len(prefix) - len(suffix)) + suffix
    with SSHClient() as client:
        client.load_system_host_keys()
        client.connect("127.0.0.1", 830, username="cmis-operator", key_filename=key,
                       allow_agent=False, look_for_keys=False, timeout=5)
        # The SSH connection owns this channel. At the limit the server closes it first.
        channel = client.get_transport().open_session(timeout=5)
        channel.settimeout(5)
        channel.invoke_subsystem("netconf")
        if not read_frame(channel, END_10).endswith(END_10):
            raise RuntimeError("NETCONF hello was incomplete")
        hello = f'<hello xmlns="{NS}"><capabilities><capability>{BASE}{version}</capability></capabilities></hello>'
        channel.sendall(hello.encode() + END_10)
        end = END_10
        frame = xml + end
        if version == "1.1":
            end = END_11
            chunks = []
            for index in range(0, len(xml), 16 * 1024):
                chunk = xml[index:index + 16 * 1024]
                chunks.append(f"\n#{len(chunk)}\n".encode() + chunk)
            frame = b"".join(chunks) + end
        try:
            channel.sendall(frame)
        except (EOFError, BrokenPipeError, ConnectionResetError):
            if size <= LIMIT:
                raise
        reply = read_frame(channel, end)
        if size <= LIMIT and not reply.endswith(end):
            raise RuntimeError(f"NETCONF {version} returned an incomplete read response")
        return reply


if __name__ == "__main__":
    require_container_isolation()
    for version in ("1.0", "1.1"):
        for size in (LIMIT, LIMIT + 1, 256):
            reply = request(sys.argv[1], version, size)
            if size > LIMIT:
                if reply:
                    raise RuntimeError(f"NETCONF {version} returned data for an over-budget request")
            elif b"<rpc-reply" not in reply or b"<rpc-error" in reply:
                raise RuntimeError(f"NETCONF {version} rejected an in-budget read of {size} bytes")
        print(f"NETCONF {version} accepted 65536 bytes, closed at 65537 bytes and accepted a fresh session")
