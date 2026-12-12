"""Run the read-only Platform API scenarios over NETCONF/SSH."""

import argparse
import base64
from contextlib import ExitStack
from xml.etree import ElementTree as ET

from examples.netconf_demo import CONTROL, IF, NC, RPC, check, config, element


def main():
    from ncclient import manager
    from ncclient.operations import RPCError
    from ncclient.xml_ import to_ele

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--admin-key", required=True)
    parser.add_argument("--operator-key", required=True)
    args = parser.parse_args()
    common = dict(host="127.0.0.1", port=830, hostkey_verify=True,
                  allow_agent=False, look_for_keys=False, timeout=10)
    fragment = f'<interfaces xmlns="{IF}"><interface><name>Ethernet0</name></interface></interfaces>'
    subtree = ("subtree", fragment)

    with ExitStack() as stack:
        admin = stack.enter_context(manager.connect(
            username="cmis-admin", key_filename=args.admin_key, **common,
        ))
        operator = stack.enter_context(manager.connect(
            username="cmis-operator", key_filename=args.operator_key, **common,
        ))

        def read_or_write(operation, bank=0):
            field, payload = ("data", "<size>4</size>") if operation == "read" else ("status", "<data>AQ==</data>")
            request = f"""<cmis-{operation} xmlns="{RPC}"><interface-name>Ethernet0</interface-name>
               <page>176</page><bank>{bank}</bank><offset>128</offset>{payload}</cmis-{operation}>"""
            return element(ET.fromstring(operator.dispatch(to_ele(request)).xml), RPC, field)

        def edit(body):
            if body.startswith("<config"):
                document = body
            else:
                document = f"""<config xmlns="{NC}">{fragment.replace("</interface>", f'<cmis-control xmlns="{CONTROL}">{body}</cmis-control></interface>')}</config>"""
            return admin.edit_config(target="running", config=document)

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
