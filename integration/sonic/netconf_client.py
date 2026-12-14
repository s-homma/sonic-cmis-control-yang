"""Run the Platform API scenarios over NETCONF/SSH."""

import argparse
import base64
import os
import signal
import socket
import subprocess
from contextlib import ExitStack
from pathlib import Path
from select import poll
from time import monotonic, sleep
from xml.etree import ElementTree as ET

from examples.netconf_demo import CONTROL, IF, NC, RPC, check, config, element


def stop_frontend(path, signum=signal.SIGTERM):
    old_pid = int(path.read_text())
    if old_pid < 2:
        raise ValueError("Unexpected Netopeer2 PID")
    previous = os.pidfd_open(old_pid)
    try:
        executable = Path(os.readlink(f"/proc/{old_pid}/exe"))
        if executable.name != "netopeer2-server":
            raise RuntimeError("The test PID file does not name Netopeer2")
        signal.pidfd_send_signal(previous, signum)
        waiter = poll()
        waiter.register(previous)
        if not waiter.poll(10_000):
            raise RuntimeError("Previous Netopeer2 process did not stop")
    finally:
        os.close(previous)
    return old_pid


def start_frontend(stack, path):
    with path.with_name("netopeer-restarted.log").open("wb") as log:
        server = subprocess.Popen(["netopeer2-server", "-d", "-v", "2"], stdout=log, stderr=log)

    def stop_server():
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=4)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=2)

    stack.callback(stop_server)
    replacement = path.with_suffix(".new")
    replacement.write_text(f"{server.pid}\n")
    replacement.chmod(0o600)
    replacement.replace(path)
    return server


def main():
    from ncclient import manager
    from ncclient.operations import RPCError
    from ncclient.transport.errors import SSHError
    from ncclient.xml_ import to_ele

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--admin-key", required=True)
    parser.add_argument("--operator-key", required=True)
    parser.add_argument("--emulator", action="store_true")
    parser.add_argument("--restart-pid", type=int)
    parser.add_argument("--restart-log", type=Path)
    parser.add_argument("--frontend-pidfile", type=Path)
    parser.add_argument("--disconnect-dir", type=Path)
    args = parser.parse_args()
    if (args.restart_pid is None) != (args.restart_log is None):
        parser.error("Supply both the test supervisor PID and log")
    if args.restart_pid is not None or args.frontend_pidfile is not None or args.disconnect_dir is not None:
        if not args.emulator:
            parser.error("Restart scenarios require the writable emulator")
        from .emulator_server import require_container_isolation

        require_container_isolation()
    common = dict(host="127.0.0.1", port=830, hostkey_verify=True,
                  allow_agent=False, look_for_keys=False, timeout=10)
    fragment = f'<interfaces xmlns="{IF}"><interface><name>Ethernet0</name></interface></interfaces>'
    subtree = ("subtree", fragment)

    def connect(stack, user, key):
        session = manager.connect(username=user, key_filename=key, **common)

        def close():
            if session.connected:
                session.close_session()

        stack.callback(close)
        return session

    def restart_frontend(stack, path):
        stop_frontend(path)
        server = start_frontend(stack, path)
        deadline = monotonic() + 15
        while monotonic() < deadline and server.poll() is None:
            try:
                administrator = connect(stack, "cmis-admin", args.admin_key)
                break
            except (OSError, SSHError):
                sleep(.2)
        else:
            raise RuntimeError("Replacement Netopeer2 did not accept SSH")
        return administrator, connect(stack, "cmis-operator", args.operator_key)

    with ExitStack() as stack:
        admin = connect(stack, "cmis-admin", args.admin_key)
        operator = connect(stack, "cmis-operator", args.operator_key)

        def rpc(operation, bank, payload, session=None):
            if session is None:
                session = operator
            request = f"""<cmis-{operation} xmlns="{RPC}"><interface-name>Ethernet0</interface-name>
               <page>176</page><bank>{bank}</bank><offset>128</offset>{payload}</cmis-{operation}>"""
            return ET.fromstring(session.dispatch(to_ele(request)).xml)

        def read_or_write(operation, bank=0):
            field, payload = ("data", "<size>4</size>") if operation == "read" else ("status", "<data>AQ==</data>")
            return element(rpc(operation, bank, payload), RPC, field)

        def edit(body, session=None):
            if session is None:
                session = admin
            if body.startswith("<config"):
                document = body
            else:
                document = f"""<config xmlns="{NC}">{fragment.replace("</interface>", f'<cmis-control xmlns="{CONTROL}">{body}</cmis-control></interface>')}</config>"""
            return session.edit_config(target="running", config=document)

        def rejected(action):
            try:
                action()
            except RPCError:
                return
            raise AssertionError("expected NETCONF rpc-error")

        state = ET.fromstring(operator.get(filter=subtree).xml)
        check(element(state, CONTROL, "cmis-enabled"), "true")
        check(element(state, CONTROL, "cmis-version"), "5.0")
        for bank, last_byte in enumerate((0x2A, 0x2B)):
            check(base64.b64decode(read_or_write("read", bank), validate=True), bytes((0, 1, 0, last_byte)))
        rejected(lambda: read_or_write("read", 2))
        if args.emulator:
            check(read_or_write("write"), "not-permitted")
            entry = "<remote-write-allowed-pages><page-num>176</page-num></remote-write-allowed-pages>"
            rejected(lambda: edit(entry, session=operator))
            rejected(lambda: rpc("write", 0, "<data>AQM=</data>", session=admin))
            edit(entry)

            def seed_banks():
                for bank, data in enumerate(("AQM=", "AQc=")):
                    result = rpc("write", bank, f"<data>{data}</data>")
                    check(element(result, RPC, "status"), "success")
                    check(element(result, RPC, "post-write-value"), data)
                    check(base64.b64decode(read_or_write("read", bank))[:2], base64.b64decode(data))

            seed_banks()
            if args.disconnect_dir is not None:
                from cmis_control import CmisError
                from .netconf_transport import session_inode

                server_pid = int(Path(os.environ["CMIS_NETCONF_PIDFILE"]).read_text())
                adapter_log = args.disconnect_dir.parent / "adapter.log"
                for phase, bank, data in (("before", 0, "P6E="), ("after", 1, "P6I=")):
                    previous = adapter_log.read_text().count("Platform API write request=")
                    transport = operator._session.transport
                    peer_port = transport.sock.getsockname()[1]
                    operator.async_mode = True
                    request = f'<cmis-write xmlns="{RPC}"><interface-name>Ethernet0</interface-name><page>176</page>' \
                              f'<bank>{bank}</bank><offset>128</offset><data>{data}</data></cmis-write>'
                    operator.dispatch(to_ele(request))
                    deadline = monotonic() + 0.6
                    while not (args.disconnect_dir / f"{phase}.ready").is_file():
                        if monotonic() >= deadline:
                            raise RuntimeError("NETCONF write did not reach the test barrier")
                        sleep(.01)
                    transport.sock.shutdown(socket.SHUT_RDWR)
                    transport.close()
                    deadline = monotonic() + 0.3
                    while monotonic() < deadline:
                        try:
                            session_inode(server_pid, peer_port)
                        except CmisError:
                            break
                        sleep(.01)
                    else:
                        raise RuntimeError("NETCONF TCP session remained established")
                    (args.disconnect_dir / f"{phase}.resume").touch()
                    operator = connect(stack, "cmis-operator", args.operator_key)
                    for index, expected in enumerate(("AQM=", data if phase == "after" else "AQc=")):
                        check(read_or_write("write", index), "not-permitted")
                        check(base64.b64decode(read_or_write("read", index))[:2], base64.b64decode(expected))
                    observed = adapter_log.read_text().count("Platform API write request=") - previous
                    check(observed, int(phase == "after"))
                    print(f"NETCONF TCP disconnect {phase} write: {observed} Platform API writes, old grant suspended")
                    if phase == "before":
                        edit(f'<remote-write-allowed-pages xmlns:nc="{NC}" nc:operation="delete">'
                             '<page-num>176</page-num></remote-write-allowed-pages>')
                        edit(entry)
                        seed_banks()
            if args.restart_pid is not None:
                os.kill(args.restart_pid, signal.SIGHUP)
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    log = args.restart_log.read_text()
                    if (log.count("CMIS subscriptions ready") >= 2
                            and "retained grant suspended=True" in log
                            and "Reopening controller with retained fixture after exit -9" in log):
                        break
                    sleep(.1)
                else:
                    raise RuntimeError("Controller recovery did not complete")
                for bank, data in enumerate(("AQM=", "AQc=")):
                    check(element(rpc("write", bank, "<data>/w==</data>"), RPC, "status"), "not-permitted")
                    check(base64.b64decode(read_or_write("read", bank))[:2], base64.b64decode(data))
                print("NETCONF controller restart retained EEPROM and suspended the grant on both banks")
            if args.frontend_pidfile:
                operator.close_session()
                admin.close_session()
                admin, operator = restart_frontend(stack, args.frontend_pidfile)
                for bank, data in enumerate(("AQM=", "AQc=")):
                    check(element(rpc("write", bank, "<data>/w==</data>"), RPC, "status"), "not-permitted")
                    check(base64.b64decode(read_or_write("read", bank))[:2], base64.b64decode(data))
                print("Netopeer2 frontend restart suspended the grant on both banks")
            edit(f'<remote-write-allowed-pages xmlns:nc="{NC}" nc:operation="delete">'
                 '<page-num>176</page-num></remote-write-allowed-pages>')
            for bank in (0, 1):
                check(base64.b64decode(read_or_write("read", bank))[:2], b"\x00\x01")
                check(read_or_write("write", bank), "not-permitted")
            print("NETCONF emulator delegation, both bank writes and return passed")
            return
        edit("<default-policy>disabled</default-policy>")
        rejected(lambda: read_or_write("read"))
        edit("<remote-read-allowed-pages><page-num>176</page-num></remote-read-allowed-pages>")
        running = ET.fromstring(admin.get_config("running", subtree).xml)
        check(element(running, CONTROL, "page-num"), "176")
        check(base64.b64decode(read_or_write("read", 1)), b"\x00\x01\x00\x2b")
        rejected(lambda: admin.edit_config(target="running", config=config(176)))
        check(read_or_write("write"), "not-permitted")
        edit(f'<remote-read-allowed-pages xmlns:nc="{NC}" nc:operation="delete"><page-num>176</page-num></remote-read-allowed-pages>')
        rejected(lambda: read_or_write("read"))
        print("NETCONF Platform API: CMIS revision, both banks, read policy, unsupported bank and write rejection passed")


if __name__ == "__main__":
    main()
