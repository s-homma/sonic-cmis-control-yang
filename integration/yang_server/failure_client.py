"""Verify transaction abort and a failed bank restoration over NETCONF/SSH."""

import argparse
import os
from contextlib import ExitStack
from pathlib import Path
from xml.etree import ElementTree as ET

from examples.netconf_demo import CONTROL, IF, RPC, check, config, element


def main():
    from ncclient import manager
    from ncclient.operations import RPCError
    from ncclient.xml_ import to_ele

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--admin-key", required=True)
    parser.add_argument("--operator-key", required=True)
    args = parser.parse_args()
    marker = Path(os.environ["CMIS_TEST_FAULT_FILE"])
    common = dict(host="127.0.0.1", port=830, hostkey_verify=True,
                  allow_agent=False, look_for_keys=False, timeout=10)
    subtree = ("subtree", f'<interfaces xmlns="{IF}"><interface><name>Ethernet0</name></interface></interfaces>')

    with ExitStack() as stack:
        admin = stack.enter_context(manager.connect(
            username="cmis-admin", key_filename=args.admin_key, **common,
        ))
        operator = stack.enter_context(manager.connect(
            username="cmis-operator", key_filename=args.operator_key, **common,
        ))

        def edit(delete=False):
            return admin.edit_config(target="running", config=config(176, delete))

        def rejected_edit(fault, *, delete):
            marker.write_text(fault, encoding="ascii")
            try:
                edit(delete)
            except RPCError:
                if marker.exists():
                    raise AssertionError(f"fault was not consumed: {fault}")
            else:
                raise AssertionError(f"expected rpc-error for {fault}")

        def pages():
            root = ET.fromstring(admin.get_config("running", subtree).xml)
            return [row.findtext(f"{{{CONTROL}}}page-num")
                    for row in root.iter(f"{{{CONTROL}}}remote-write-allowed-pages")]

        def rpc(operation, bank, value=None):
            body = "<size>2</size>" if value is None else f"<data>{value}</data>"
            request = f"""<cmis-{operation} xmlns="{RPC}">
              <interface-name>Ethernet0</interface-name><page>176</page>
              <bank>{bank}</bank><offset>128</offset>{body}
            </cmis-{operation}>"""
            field = "data" if value is None else "status"
            return element(ET.fromstring(operator.dispatch(to_ele(request)).xml), RPC, field)

        def values():
            return [rpc("read", bank) for bank in (0, 1)]

        initial = ["AAE=", "AAE="]
        delegated = ["AQM=", "AQc="]

        rejected_edit("abort", delete=False)
        check(pages(), [])
        check(values(), initial)
        for bank, value in enumerate(delegated):
            check(rpc("write", bank, value), "not-permitted")
        print("NETCONF abort-add: running unchanged, both banks unchanged, write denied")

        edit()
        for bank, value in enumerate(delegated):
            check(rpc("write", bank, value), "success")
        rejected_edit("abort", delete=True)
        check(pages(), ["176"])
        check(values(), delegated)
        for bank, value in enumerate(delegated):
            check(rpc("write", bank, value), "success")
        print("NETCONF abort-remove: delegation and both modified banks restored")

        rejected_edit("restore-bank-1", delete=True)
        check(pages(), ["176"])
        check(values(), [initial[0], delegated[1]])
        for bank, value in enumerate(delegated):
            check(rpc("write", bank, value), "not-permitted")
        check(values(), [initial[0], delegated[1]])
        edit(delete=True)
        check(pages(), [])
        check(values(), initial)
        for bank, value in enumerate(delegated):
            check(rpc("write", bank, value), "not-permitted")
        print("NETCONF restore-failure: write denied across both banks; retry restored both")


if __name__ == "__main__":
    main()
