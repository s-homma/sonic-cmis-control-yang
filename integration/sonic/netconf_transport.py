"""Track the authenticated loopback TCP socket for one PoC NETCONF operation."""

import os
from pathlib import Path

from cmis_control import CmisError


def session_inode(pid, peer_port, server_port=830):
    if type(peer_port) is not int or not 1 <= peer_port <= 65535:
        raise CmisError("IO_FAILURE")
    proc = Path(f"/proc/{pid}")
    source = f"0100007F:{server_port:04X}"
    remote = f"0100007F:{peer_port:04X}"
    try:
        with (proc / "net/tcp").open() as table:
            next(table, None)
            candidates = {fields[9] for line in table if len(fields := line.split()) >= 10
                          and fields[1:4] == [source, remote, "01"] and fields[9] != "0"}
        if len(candidates) == 1:
            inode = candidates.pop()
            with os.scandir(proc / "fd") as descriptors:
                for entry in descriptors:
                    try:
                        if os.readlink(entry.path) == f"socket:[{inode}]":
                            return inode
                    except FileNotFoundError:
                        continue
    except OSError:
        pass
    raise CmisError("IO_FAILURE")
