#!/usr/bin/env python3
"""Exercise the five Level 2 scenarios against an isolated Netopeer2."""
import argparse
from contextlib import ExitStack
from xml.etree import ElementTree as ET

NC = "urn:ietf:params:xml:ns:netconf:base:1.0"
IF = "urn:ietf:params:xml:ns:yang:ietf-interfaces"
CONTROL = "urn:ietf:params:xml:ns:yang:ietf-cmis-control"
RPC = "urn:ietf:params:xml:ns:yang:ietf-cmis-control-rpc"


def config(page, delete=False):
    operation = f' xmlns:nc="{NC}" nc:operation="delete"' if delete else ""
    return f"""<config xmlns="{NC}"><interfaces xmlns="{IF}"><interface>
    <name>Ethernet0</name><cmis-control xmlns="{CONTROL}">
      <remote-write-allowed-pages{operation}><page-num>{page}</page-num>
      </remote-write-allowed-pages>
    </cmis-control></interface></interfaces></config>"""


def check(actual, expected):
    if actual != expected:
        raise AssertionError(f"expected {expected!r}, got {actual!r}")


def element(root, namespace, tag):
    return root.findtext(f".//{{{namespace}}}{tag}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--port", type=int, default=830)
    parser.add_argument("--admin-key", required=True)
    parser.add_argument("--operator-key", required=True)
    args = parser.parse_args()

    from ncclient import manager
    from ncclient.operations import RPCError
    from ncclient.xml_ import to_ele

    common = dict(host=args.host, port=args.port, hostkey_verify=True,
                  allow_agent=False, look_for_keys=False, timeout=10)
    fragment = f'<interfaces xmlns="{IF}"><interface><name>Ethernet0</name></interface></interfaces>'
    subtree = ("subtree", fragment)

    with ExitStack() as stack:
        admin = stack.enter_context(manager.connect(
            username="cmis-admin", key_filename=args.admin_key, **common
        ))
        operator = stack.enter_context(manager.connect(
            username="cmis-operator", key_filename=args.operator_key, **common
        ))

        def rpc(operation, field, offset=128):
            body = "<size>2</size>" if operation == "read" else "<data>AQM=</data>"
            request = f"""<cmis-{operation} xmlns="{RPC}"><interface-name>Ethernet0</interface-name>
            <page>176</page><bank>0</bank><offset>{offset}</offset>{body}</cmis-{operation}>"""
            return element(ET.fromstring(operator.dispatch(to_ele(request)).xml), RPC, field)

        def rejected(action):
            try:
                action()
            except RPCError:
                return
            raise AssertionError("expected NETCONF rpc-error")

        def edit(page, delete=False):
            admin.edit_config(target="running", config=config(page, delete))

        def pages():
            root = ET.fromstring(admin.get_config("running", subtree).xml)
            return [row.findtext(f"{{{CONTROL}}}page-num")
                    for row in root.iter(f"{{{CONTROL}}}remote-write-allowed-pages")]

        state = ET.fromstring(operator.get(filter=subtree).xml)
        check(element(state, CONTROL, "cmis-enabled"), "true")
        check(element(state, CONTROL, "cmis-version"), "5.0")
        check(rpc("read", "data"), "AAE=")
        check(rpc("write", "status"), "not-permitted")
        check(rpc("read", "data"), "AAE=")
        rejected(lambda: operator.edit_config(target="running", config=config(176)))
        edit(176)
        try:
            check(pages(), ["176"])
            check(rpc("write", "status"), "success")
            check(rpc("read", "data"), "AQM=")
            check(rpc("write", "status", offset=0), "not-permitted")
        finally:
            edit(176, delete=True)
        check(pages(), [])
        check(rpc("read", "data"), "AAE=")
        check(rpc("write", "status"), "not-permitted")
        rejected(lambda: edit(159))
        check(pages(), [])
        print("Five NETCONF client scenarios passed")


if __name__ == "__main__":
    main()
