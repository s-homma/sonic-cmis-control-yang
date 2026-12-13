"""Private Linux fixture for the pinned SONiC optoe API."""

import fcntl
import hashlib
import inspect
import json
import os
import re
import stat
import sys
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import local
from time import monotonic, sleep
from types import MappingProxyType
from uuid import uuid4

from cmis_control import CmisError

from .fixture import PORTS, image

PROFILE = "cmis-emulator-v2"
IMAGE_SIZE = 55552
VENDOR_OFFSETS = (22656, 55424)
# sonic-platform-common 910b38bc5d94eb3475cd670a42a0f95250bdc184
WRITER_SHA256 = "19cfde5a79c2e6aee4f88bb15c3863788fdedcd51525a9468ce97797edd975e0"
CONVERTER_SHA256 = "a62e3d01f6e2a0a295bb2163e575c796c9dbec619fb4a36b3439585cac77826a"
OPEN_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


@dataclass(frozen=True)
class Insertion:
    run_id: str
    slot: int
    generation: int
    device: int
    inode: int


def _key(entry):
    return entry.st_dev, entry.st_ino


def verify_platform_api():
    from sonic_platform_base.sonic_xcvr.mem_maps.public.cmis.pages.page import CmisPage
    from sonic_platform_base.sonic_xcvr.sfp_optoe_base import SfpOptoeBase

    for method, expected in ((SfpOptoeBase.write_eeprom, WRITER_SHA256),
                             (CmisPage.linear_offset, CONVERTER_SHA256)):
        source = Path(inspect.getfile(method)).resolve(strict=True)
        if hashlib.sha256(source.read_bytes()).hexdigest() != expected:
            raise CmisError("FORBIDDEN")
    if tuple(CmisPage.linear_offset(0xB0, bank, 128) for bank in (0, 1)) != VENDOR_OFFSETS:
        raise CmisError("FORBIDDEN")
    return SfpOptoeBase, CmisPage.linear_offset


class EmulatorFixture:
    """Own a fresh fixture. No caller-selected path or existing file can enable writes."""

    profile = PROFILE

    def __init__(self, ports=None):
        if sys.platform != "linux":
            raise CmisError("FORBIDDEN")
        mounts = Path("/proc/self/mountinfo").read_text().splitlines()
        if not any(row.split()[4] == "/dev/shm" and row.split(" - ")[1].split()[0] == "tmpfs"
                   for row in mounts):
            raise CmisError("FORBIDDEN")
        ports = dict(PORTS if ports is None else ports)
        if not ports or not all(re.fullmatch(r"Ethernet[0-9]+", name)
                                and type(index) is int and 0 <= index < 10**13
                                for name, index in ports.items()):
            raise CmisError("INVALID_RANGE")
        self.ports = MappingProxyType(ports)
        self.run_id = uuid4().hex
        self.sfp_base, self.linear_offset = verify_platform_api()
        self._runtime = TemporaryDirectory(prefix="cmis-emulator-", dir="/dev/shm")
        self.root = Path(self._runtime.name)
        self._directory = None
        self._locks = {}
        self._controller_key = None
        self._host_view = False
        self._insertions = {}
        self._generations = {}
        self._held = local()
        try:
            self._directory = os.open(self.root, OPEN_FLAGS | os.O_RDONLY | os.O_DIRECTORY)
            directory = os.fstat(self._directory)
            if (directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) != 0o700
                    or directory.st_dev != os.stat("/dev/shm").st_dev):
                raise CmisError("FORBIDDEN")
            self._directory_key = _key(directory)
            with self._create("controller.lock") as fd:
                self._controller_key = _key(os.fstat(fd))
            for index in sorted(set(ports.values())):
                with self._create(f"{index}.lock") as fd:
                    self._locks[index] = _key(os.fstat(fd))
                self._generations[index] = 0
                with self.lock(index):
                    self._insert(index, 0x50)
        except BaseException:
            self.close()
            raise

    @contextmanager
    def _create(self, name):
        fd = os.open(name, OPEN_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     0o600, dir_fd=self._directory)
        try:
            yield fd
        finally:
            os.close(fd)

    def _check_directory(self):
        if self._directory is None:
            raise CmisError("FORBIDDEN")
        current = self.root.lstat()
        if (not stat.S_ISDIR(current.st_mode) or _key(current) != self._directory_key
                or stat.S_IMODE(current.st_mode) != 0o700 or current.st_uid != os.geteuid()):
            raise CmisError("FORBIDDEN")

    @contextmanager
    def _open_verified(self, name, expected, size, *, writing=False):
        self._check_directory()
        try:
            path_fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=self._directory)
        except FileNotFoundError:
            raise CmisError("STALE_MODULE") from None
        except OSError:
            raise CmisError("FORBIDDEN") from None
        try:
            entry = os.fstat(path_fd)
            if (not stat.S_ISREG(entry.st_mode) or _key(entry) != expected
                    or entry.st_dev != self._directory_key[0] or entry.st_nlink != 1
                    or entry.st_uid != os.geteuid() or stat.S_IMODE(entry.st_mode) != 0o600
                    or entry.st_size != size):
                raise CmisError("FORBIDDEN")
            # O_PATH did not open the underlying device. Only a verified inode is reopened.
            fd = os.open(f"/proc/self/fd/{path_fd}", os.O_CLOEXEC | os.O_NONBLOCK |
                         (os.O_RDWR if writing else os.O_RDONLY))
            try:
                if _key(os.fstat(fd)) != expected:
                    raise CmisError("FORBIDDEN")
                yield fd
            finally:
                os.close(fd)
        finally:
            os.close(path_fd)

    @contextmanager
    def lock(self, index, deadline=None):
        if index not in self._locks:
            raise CmisError("UNKNOWN_INTERFACE")
        if deadline is None:
            deadline = monotonic() + 1
        if monotonic() >= deadline:
            raise CmisError("TIMEOUT")
        held = getattr(self._held, "slots", set())
        if index in held:
            yield
            return
        with self._open_verified(f"{index}.lock", self._locks[index], 0) as fd:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if monotonic() >= deadline:
                        raise CmisError("TIMEOUT") from None
                    sleep(0.005)
            if monotonic() >= deadline:
                raise CmisError("TIMEOUT")
            # Reject an inode swap while waiting for the original lock.
            actual = os.stat(f"{index}.lock", dir_fd=self._directory, follow_symlinks=False)
            if _key(actual) != self._locks[index] or actual.st_nlink != 1:
                raise CmisError("FORBIDDEN")
            self._held.slots = held
            held.add(index)
            try:
                yield
            finally:
                held.remove(index)

    def _insert(self, index, revision):
        memory = image(index, revision=revision)
        if len(memory) != IMAGE_SIZE:
            raise CmisError("IO_FAILURE")
        with self._create(f"{index}.eeprom") as fd:
            if os.write(fd, memory) != len(memory):
                raise CmisError("IO_FAILURE")
            generation = self._generations[index] + 1
            self._generations[index] = generation
            self._insertions[index] = Insertion(self.run_id, index, generation, *_key(os.fstat(fd)))
        insertion = self._insertions[index]
        self.record_delegation(index, insertion, None)
        self.set_safety_inhibit(index, insertion, False)
        self.set_gate(index, insertion, "host")
        self._publish(f"{index}.insertion", asdict(insertion))

    def identity(self, index):
        if index not in self._locks:
            raise CmisError("UNKNOWN_INTERFACE")
        if not self._host_view:
            return self._insertions.get(index)
        record = self._read_record(f"{index}.insertion")
        if record == {"absent": True}:
            return None
        try:
            insertion = Insertion(**record)
        except TypeError:
            raise CmisError("FORBIDDEN") from None
        if (insertion.run_id != self.run_id or insertion.slot != index
                or insertion.device != self._directory_key[0]
                or type(insertion.generation) is not int or insertion.generation <= 0):
            raise CmisError("FORBIDDEN")
        return insertion

    @contextmanager
    def eeprom(self, index, insertion, *, writing=False):
        if index not in getattr(self._held, "slots", ()):
            raise CmisError("FORBIDDEN")
        if insertion is None or insertion != self.identity(index):
            raise CmisError("STALE_MODULE")
        with self._open_verified(f"{index}.eeprom", (insertion.device, insertion.inode),
                                 IMAGE_SIZE, writing=writing) as fd:
            lower = os.pread(fd, 3, 0)
            if (len(lower) != 3 or lower[0] != 0x18 or lower[1] not in (0x50, 0x51)
                    or lower[2] & 0x80 or os.pread(fd, 1, 270) != b"\x01"
                    or os.pread(fd, 16, 166) != f"POC{index:013d}".encode("ascii")
                    or os.pread(fd, 4, 51456) != b"BAD!"):
                raise CmisError("FORBIDDEN")
            yield fd

    @contextmanager
    def controller(self, authority):
        if authority not in {"local", "restconf", "netconf"} or self._host_view:
            raise CmisError("FORBIDDEN")
        with self._open_verified("controller.lock", self._controller_key, 0) as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CmisError("REVOKED") from None
            key = "controller.state"
            try:
                os.stat(key, dir_fd=self._directory, follow_symlinks=False)
            except FileNotFoundError:
                restarted = False
            else:
                record = self._read_record(key)
                if (not isinstance(record, dict) or record.get("run_id") != self.run_id
                        or record.get("authority") != authority):
                    raise CmisError("REVOKED")
                restarted = True
            if restarted:
                for index in sorted(self._locks):
                    with self.lock(index):
                        insertion = self.identity(index)
                        if insertion is not None:
                            self.set_gate(index, insertion, "blocked")
            self._publish(key, {"run_id": self.run_id, "authority": authority, "epoch": uuid4().hex})
            yield restarted

    def _gate_name(self, index, insertion):
        if (index not in getattr(self._held, "slots", ()) or insertion is None
                or insertion != self.identity(index)):
            raise CmisError("STALE_MODULE")
        self._check_directory()
        return f"{index}.gate"

    def set_gate(self, index, insertion, owner, *, decision=None):
        if owner not in {"host", "remote", "blocked"}:
            raise ValueError("Invalid fixture gate")
        destination = self._gate_name(index, insertion)
        if owner != "blocked":
            self.require_no_safety_inhibit(index, insertion)
        record = {"insertion": asdict(insertion), "owner": owner, "decision": decision}
        self._publish(destination, record)

    def set_safety_inhibit(self, index, insertion, active):
        self._gate_name(index, insertion)
        self._publish(f"{index}.safety", {"insertion": asdict(insertion), "active": active})

    def record_delegation(self, index, insertion, interface):
        """Record the authority to restore the fixed host settings for this insertion."""
        self._gate_name(index, insertion)
        if interface is not None and self.ports.get(interface) != index:
            raise CmisError("FORBIDDEN")
        self._publish(f"{index}.delegation", {"insertion": asdict(insertion), "interface": interface})

    def recorded_delegation(self, index, insertion):
        self._gate_name(index, insertion)
        record = self._read_record(f"{index}.delegation")
        if (not isinstance(record, dict) or set(record) != {"insertion", "interface"}
                or record["insertion"] != asdict(insertion)):
            raise CmisError("FORBIDDEN")
        interface = record["interface"]
        if interface is not None and (not isinstance(interface, str) or self.ports.get(interface) != index):
            raise CmisError("FORBIDDEN")
        return interface

    def record_mutation(self, index, insertion, offset, data, state):
        self._gate_name(index, insertion)
        self._publish(f"{index}.mutation", {
            "insertion": asdict(insertion), "linear": offset,
            "data": data.hex(), "state": state,
        })

    def require_no_safety_inhibit(self, index, insertion):
        self._gate_name(index, insertion)
        if self._read_record(f"{index}.safety") != {"insertion": asdict(insertion), "active": False}:
            raise CmisError("FORBIDDEN")

    def publish_decision(self, decision):
        self._check_directory()
        if not re.fullmatch(r"[0-9a-f]{32}", decision):
            raise ValueError("Invalid fixture decision")
        self._publish(f"decision-{decision}", {"run_id": self.run_id, "decision": decision})

    def _publish(self, destination, record):
        payload = json.dumps(record).encode()
        temporary = f".update-{uuid4().hex}"
        try:
            with self._create(temporary) as fd:
                if os.write(fd, payload) != len(payload):
                    raise CmisError("IO_FAILURE")
                os.fsync(fd)
            os.replace(temporary, destination, src_dir_fd=self._directory, dst_dir_fd=self._directory)
            os.fsync(self._directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=self._directory)
            except FileNotFoundError:
                pass

    def _read_record(self, name):
        try:
            fd = os.open(name, OPEN_FLAGS | os.O_RDONLY, dir_fd=self._directory)
            try:
                entry = os.fstat(fd)
                if (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                        or entry.st_uid != os.geteuid() or stat.S_IMODE(entry.st_mode) != 0o600
                        or not 0 < entry.st_size <= 512 or entry.st_dev != self._directory_key[0]):
                    raise CmisError("FORBIDDEN")
                result = json.loads(os.read(fd, 513))
            finally:
                os.close(fd)
        except (OSError, ValueError):
            raise CmisError("FORBIDDEN") from None
        return result

    def require_gate(self, index, insertion, owner):
        if owner != "blocked":
            self.require_no_safety_inhibit(index, insertion)
        gate = self._read_record(self._gate_name(index, insertion))
        if (not isinstance(gate, dict) or gate.get("insertion") != asdict(insertion)
                or gate.get("owner") != owner):
            raise CmisError("FORBIDDEN")
        decision = gate.get("decision")
        if decision is not None:
            if not isinstance(decision, str) or not re.fullmatch(r"[0-9a-f]{32}", decision):
                raise CmisError("FORBIDDEN")
            record = self._read_record(f"decision-{decision}")
            if record != {"run_id": self.run_id, "decision": decision}:
                raise CmisError("FORBIDDEN")

    def remove(self, index):
        with self.lock(index):
            prior = self._insertions.pop(index, None)
            if prior is not None:
                self._publish(f"{index}.insertion", {"absent": True})
                os.unlink(f"{index}.eeprom", dir_fd=self._directory)

    def replace(self, index):
        with self.lock(index):
            self.remove(index)
            self._insert(index, 0x51)

    def close(self):
        if self._directory is not None:
            os.close(self._directory)
            self._directory = None
        self._runtime.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
