"""Virtual SFPs with descriptor-bound SONiC EEPROM access."""

import inspect
import logging
import os
from contextlib import contextmanager
from threading import local
from time import monotonic, sleep

from cmis_control import CmisError
from cmis_control.audit import REQUEST_ID

from .emulator_fixture import EmulatorFixture, IMAGE_SIZE, VENDOR_OFFSETS

LOG = logging.getLogger(__name__)


class EmulatorPlatform:
    def __init__(self, fixture, *, host=False):
        if type(fixture) is not EmulatorFixture:
            raise CmisError("FORBIDDEN")
        self.fixture = fixture
        LOG.info("SONiC Platform API %s, fixture profile=%s",
                 inspect.getfile(fixture.sfp_base), fixture.profile)
        self.ports = fixture.ports
        self._sfps = {}
        self._scope = local()
        self._writer_token = object()
        self._host = host
        self._observed = {index: fixture.identity(index) for index in set(self.ports.values())}
        self._sfp_type = self._build_sfp(fixture.sfp_base)

    def _build_sfp(self, base):
        platform = self

        class EmulatorSfp(base):
            def __init__(self, index, insertion):
                self.index = index
                self.insertion = insertion
                super().__init__(bank=0)

            def get_presence(self):
                return platform.identity(self.index) == self.insertion

            def is_replaceable(self):
                return True

            def get_eeprom_path(self):
                scope = getattr(platform._scope, "descriptor", None)
                if scope is None or scope[0] is not self:
                    raise CmisError("FORBIDDEN")
                return f"/proc/self/fd/{scope[1]}"

            def read_eeprom(self, offset, num_bytes):
                if (type(offset) is not int or type(num_bytes) is not int
                        or num_bytes <= 0 or offset < 0 or offset + num_bytes > IMAGE_SIZE):
                    raise CmisError("INVALID_RANGE")
                scope = getattr(platform._scope, "descriptor", None)
                with platform.lock(self.index):
                    if scope and scope[0] is self:
                        return super().read_eeprom(offset, num_bytes)
                    with platform.fixture.eeprom(self.index, self.insertion) as fd:
                        platform._scope.descriptor = (self, fd)
                        try:
                            return super().read_eeprom(offset, num_bytes)
                        finally:
                            platform._scope.descriptor = scope

            def write_eeprom(self, offset, num_bytes, write_buffer):
                permit = getattr(platform._scope, "permit", None)
                if (type(offset) is not int or type(num_bytes) is not int
                        or not isinstance(write_buffer, (bytes, bytearray))
                        or len(write_buffer) != num_bytes):
                    raise CmisError("INVALID_RANGE")
                if permit == (self, offset, num_bytes):
                    platform._scope.permit = None
                    return super().write_eeprom(offset, num_bytes, write_buffer)
                if platform._host:
                    with platform._host_access(self, offset, num_bytes) as allowed:
                        return allowed and super().write_eeprom(offset, num_bytes, write_buffer)
                raise CmisError("FORBIDDEN")

            def _unsupported_sysfs_write(self, *_):
                raise CmisError("FORBIDDEN")

            set_optoe_write_max = _unsupported_sysfs_write
            set_optoe_write_timeout = _unsupported_sysfs_write
            set_optoe_max_bank_size = _unsupported_sysfs_write

        return EmulatorSfp

    def identity(self, index):
        return self.fixture.identity(index)

    def lock(self, index, deadline=None):
        return self.fixture.lock(index, deadline)

    def get_sfp(self, index):
        with self.lock(index):
            insertion = self.identity(index)
            if insertion is None:
                raise CmisError("ABSENT")
            sfp = self._sfps.get(index)
            if sfp is None or sfp.insertion != insertion:
                self._sfps[index] = sfp = self._sfp_type(index, insertion)
            return sfp

    def get_change_event(self, timeout):
        deadline = monotonic() + timeout / 1000 if timeout else None
        while True:
            current = {index: self.identity(index) for index in self._observed}
            changes = {index: "0" if insertion is None else "1"
                       for index, insertion in current.items() if insertion != self._observed[index]}
            self._observed = current
            if changes or (deadline is not None and monotonic() >= deadline):
                return True, {"sfp": changes}
            sleep(0.05)

    @contextmanager
    def _host_access(self, sfp, offset, size):
        end = offset + size
        if (size <= 0 or not 0 <= offset < end <= IMAGE_SIZE
                or offset // 128 != (end - 1) // 128):
            raise CmisError("INVALID_RANGE")
        index = sfp.index
        insertion = sfp.insertion
        with self.lock(index):
            for start in VENDOR_OFFSETS:
                if offset < start + 128 and end > start:
                    try:
                        self.fixture.require_gate(index, insertion, "host")
                    except CmisError:
                        LOG.info("Host gate denied pid=%d slot=%d linear=%d size=%d", os.getpid(), index, offset, size)
                        yield False
                        return
                    if offset < start or end > start + 2:
                        yield False
                        return
            with self.fixture.eeprom(index, insertion, writing=True) as fd:
                previous = getattr(self._scope, "descriptor", None)
                self._scope.descriptor = (sfp, fd)
                try:
                    yield True
                finally:
                    self._scope.descriptor = previous

    def test_host_probe(self, index, bank):
        """Issue the fixed vendor-page host probe through the guarded SFP."""
        if type(bank) is not int or not 0 <= bank < len(VENDOR_OFFSETS):
            raise CmisError("INVALID_RANGE")
        if self._host:
            sfp = self.get_sfp(index)
            if sfp.write_eeprom(VENDOR_OFFSETS[bank], 2, bytearray(b"\x00\x01")) is not True:
                raise CmisError("FORBIDDEN")
            return b"\x00\x01"
        insertion = self.identity(index)
        return self._write_verified(
            self._writer_token, index, insertion, VENDOR_OFFSETS[bank], b"\x00\x01",
            monotonic() + 1, lambda: self.fixture.require_gate(index, insertion, "host"),
        )

    def test_safety_intervention(self, index):
        """Exercise a fixed, trusted fixture action and leave its inhibit in place."""
        if not self._host:
            raise CmisError("FORBIDDEN")
        deadline = monotonic() + 1
        with self.lock(index, deadline):
            insertion = self.identity(index)
            self.fixture.set_safety_inhibit(index, insertion, True)
            self.fixture.set_gate(index, insertion, "blocked")
            LOG.warning("Host safety intervention fixture=%s slot=%d generation=%d",
                        self.fixture.run_id, index, insertion.generation)
            return self._write_verified(
                self._writer_token, index, insertion, VENDOR_OFFSETS[0], b"\x00\x00",
                deadline, lambda: self.fixture.require_gate(index, insertion, "blocked"),
                safety=True,
            )

    def _write_verified(self, token, index, insertion, offset, data, deadline, claim, *, safety=False):
        if token is not self._writer_token:
            raise CmisError("FORBIDDEN")
        if type(data) is not bytes or type(offset) is not int or not 1 <= len(data) <= 2:
            raise CmisError("INVALID_RANGE")
        if not any(start <= offset and offset + len(data) <= start + 2 for start in VENDOR_OFFSETS):
            raise CmisError("FORBIDDEN")
        with self.lock(index, deadline):
            sfp = self.get_sfp(index)
            if sfp.insertion != insertion:
                raise CmisError("STALE_MODULE")
            if not safety:
                self.fixture.require_no_safety_inhibit(index, insertion)
            with self.fixture.eeprom(index, insertion, writing=True) as fd:
                self._scope.descriptor = (sfp, fd)
                try:
                    if monotonic() >= deadline:
                        raise CmisError("TIMEOUT")
                    claim()
                    self.fixture.record_mutation(index, insertion, offset, data, "applying")
                    if monotonic() >= deadline:
                        raise CmisError("TIMEOUT")
                    claim()
                    if monotonic() >= deadline:
                        raise CmisError("TIMEOUT")
                    self._scope.permit = (sfp, offset, len(data))
                    LOG.info("Platform API write request=%s slot=%d generation=%d linear=%d size=%d",
                             REQUEST_ID.get(), index, insertion.generation, offset, len(data))
                    try:
                        result = sfp.write_eeprom(offset, len(data), bytearray(data))
                        if result is not True:
                            raise CmisError("IO_FAILURE")
                        after = sfp.read_eeprom(offset, len(data))
                    except Exception:
                        raise CmisError("WRITE_UNCERTAIN") from None
                    self.fixture._check_directory()
                    if (self.identity(index) != insertion or after != data
                            or monotonic() >= deadline):
                        raise CmisError("WRITE_UNCERTAIN")
                    try:
                        self.fixture.record_mutation(index, insertion, offset, data, "verified")
                    except (CmisError, OSError):
                        raise CmisError("WRITE_UNCERTAIN") from None
                    if monotonic() >= deadline:
                        raise CmisError("WRITE_UNCERTAIN")
                    return bytes(after)
                finally:
                    self._scope.permit = None
                    self._scope.descriptor = None


def create_emulator_service(fixture, *, authority="local", **options):
    """Build the in-process test service for a new private fixture."""
    from sonic_platform_base.sonic_xcvr.api.public.cmis import CmisApi
    from sonic_platform_base.sonic_xcvr.sfp_optoe_base import CMIS_MODULE_IDS

    from cmis_control.backends.sonic_emulator import SonicEmulatorBackend
    from cmis_control.emulator_service import EmulatorControlService

    platform = EmulatorPlatform(fixture)
    backend = SonicEmulatorBackend(platform, fixture.linear_offset, CmisApi, CMIS_MODULE_IDS)
    service = EmulatorControlService(backend, fixture.ports, **options)
    controller = fixture.controller(authority)
    service.recovery_required = controller.__enter__()
    service._controller_context = controller
    return service
