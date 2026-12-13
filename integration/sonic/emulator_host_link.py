"""Private readiness link between a test controller and the current xcvrd process."""

import json
import os
import socket
import stat
import struct
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from cmis_control import CmisError
from cmis_control.locking import locked

QUERY = struct.Struct("!Q")
PEER = struct.Struct("iII")
MAX_REPLY = 512


def running_since(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        if fields[0] not in {"X", "Z"}:
            return int(fields[19])
    except (OSError, ValueError, IndexError):
        pass
    raise CmisError("IO_FAILURE")


class HostLink:
    def __init__(self, fixture):
        self.fixture = fixture
        self.path = fixture.root / "xcvrd.sock"
        self.record = "xcvrd.session"
        self.prior = None
        self.on_replacement = None
        self.lock = Lock()

    def publish(self, pid):
        self.fixture._publish(self.record, {"run_id": self.fixture.run_id, "pid": pid,
                                            "started": running_since(pid), "epoch": uuid4().hex})

    def withdraw(self):
        self.fixture._publish(self.record, {})

    def remove_closed_socket(self):
        try:
            entry = self.path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.geteuid():
            raise CmisError("FORBIDDEN")
        self.path.unlink()

    def identity(self):
        record = self.fixture._read_record(self.record)
        if (not isinstance(record, dict) or record.get("run_id") != self.fixture.run_id
                or type(record.get("pid")) is not int or record["pid"] < 2
                or record.get("started") != running_since(record["pid"])):
            raise CmisError("IO_FAILURE")
        return record

    def matches(self, expected):
        try:
            return self.identity() == expected
        except CmisError:
            return False

    def check(self, index, deadline):
        with locked(self.lock, deadline, monotonic):
            current = self.identity()
            replaced = self.prior is not None and self.prior != current
            self.prior = current
            if replaced:
                self.on_replacement()
                raise CmisError("REVOKED")
            insertion = self.fixture.identity(index)
            if insertion is None:
                raise CmisError("ABSENT")
            expected = [asdict(insertion), list(self.fixture._locks[index])]
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
                    conn.settimeout(max(0, deadline - monotonic()))
                    conn.connect(os.fspath(self.path))
                    pid, uid, _ = PEER.unpack(conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER.size))
                    if pid != current["pid"] or uid != os.geteuid():
                        raise CmisError("REVOKED")
                    conn.sendall(QUERY.pack(index))
                    conn.settimeout(max(0, deadline - monotonic()))
                    result = json.loads(conn.recv(MAX_REPLY))
            except (OSError, ValueError):
                raise CmisError("IO_FAILURE") from None
            if result != expected or not self.matches(current):
                raise CmisError("REVOKED")
            return lambda: self.matches(current)

    def serve(self, check):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(os.fspath(self.path))
            listener.listen(2)
            while True:
                conn, _ = listener.accept()
                with conn:
                    try:
                        conn.settimeout(0.25)
                        pid, uid, _ = PEER.unpack(conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER.size))
                        payload = conn.recv(QUERY.size + 1)
                        if pid < 2 or uid != os.geteuid() or len(payload) != QUERY.size:
                            continue
                        result, identity = check(QUERY.unpack(payload)[0])
                        response = [asdict(identity[0]), identity[1]] if result == "ready" else None
                        conn.sendall(json.dumps(response).encode())
                    except OSError:
                        continue
