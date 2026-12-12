"""Export the upstream port table name in the minimal swsscommon test build."""

import faulthandler
import os
import signal
from pathlib import Path

from pyang import context, repository


def configure_port_schema():
    from swsscommon import swsscommon

    if hasattr(swsscommon, "CFG_PORT_TABLE_NAME"):
        return
    model = Path(os.environ["CMIS_SONIC_PORT_MODEL"])
    yang = context.Context(repository.FileRepository(str(model.parent)))
    module = yang.add_module(model.name, model.read_text())
    ports = module.search_one("container", arg="sonic-port")
    table = ports.search_one("container", arg="PORT")
    swsscommon.CFG_PORT_TABLE_NAME = table.arg


if __name__ == "__main__":
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    configure_port_schema()
    from xcvrd.xcvrd import main

    main()
