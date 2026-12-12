"""Install test-only Sysrepo subscribers in the disposable NETCONF container."""

import logging
import os
from pathlib import Path

from .adapter import CONTAINER, INTERFACES, main

LOG = logging.getLogger(__name__)


def configure(session, adapter):
    from sysrepo import SysrepoValidationFailedError

    marker = Path(os.environ["CMIS_TEST_FAULT_FILE"])

    def consume(fault):
        try:
            selected = marker.read_text(encoding="ascii")
        except FileNotFoundError:
            return False
        if selected != fault:
            return False
        marker.unlink()
        return True

    def arm_restore_failure(event, request_id, changes, private_data):
        if event == "change" and consume("restore-bank-1"):
            slot = adapter.service.slots.resolve("Ethernet0")
            adapter.service.backend.faults["write", slot.number, 1] = "error"
            LOG.info("request=%s injected write failure for Ethernet0 bank=1", request_id)

    def reject_prepared_edit(event, request_id, changes, private_data):
        if event == "change" and consume("abort"):
            LOG.info("request=%s rejected prepared edit", request_id)
            raise SysrepoValidationFailedError("forced test abort")

    subtree = INTERFACES + "/" + CONTAINER
    session.subscribe_module_change(
        "ietf-interfaces", subtree, arm_restore_failure, priority=2,
    )
    session.subscribe_module_change(
        "ietf-interfaces", subtree, reject_prepared_edit, priority=0,
    )


if __name__ == "__main__":
    main(configure_test_subscriptions=configure)
