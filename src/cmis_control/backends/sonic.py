"""Read-only CMIS backend using the selected SONiC Platform API."""

import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from ..errors import CmisError
from .base import ModuleInfo, Region

LOG = logging.getLogger(__name__)
ABSENT = ModuleInfo(False, False, None)
REQUEST_ID = ContextVar("cmis_request_id", default="-")


@dataclass(frozen=True)
class Capabilities:
    identity: object
    sfp: object
    info: ModuleInfo
    flat_memory: bool = False
    banks: int = 0


class SonicBackend:
    # A read lock does not authorize any write delegation.
    shared_exclusion = False

    def __init__(self, platform, linear_offset, cmis_api, cmis_ids, *, clock=monotonic):
        self.platform = platform
        self.linear_offset = linear_offset
        self.cmis_api = cmis_api
        self.cmis_ids = cmis_ids
        self.clock = clock
        self._capabilities = {}
        self._workers = {}
        self._pending = {}
        self._worker_lock = Lock()

    def _submit(self, number, deadline, operation):
        with self._worker_lock:
            pending = self._pending.get(number)
            if self.clock() >= deadline or (pending is not None and not pending.done()):
                raise CmisError("TIMEOUT")
            if number not in self._workers:
                self._workers[number] = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"sfp-{number}")
            pending = self._workers[number].submit(copy_context().run, operation)
            self._pending[number] = pending
        try:
            return pending.result(timeout=max(0, deadline - self.clock()))
        except TimeoutError:
            # The next request may run only after the worker releases the shared lock.
            raise CmisError("TIMEOUT") from None
        except (OSError, ValueError, TypeError, IndexError, AttributeError, NotImplementedError):
            raise CmisError("IO_FAILURE") from None

    def _read_exact(self, sfp, offset, size):
        data = sfp.read_eeprom(offset, size)
        if not isinstance(data, (bytes, bytearray)) or len(data) != size:
            raise CmisError("IO_FAILURE")
        return bytes(data)

    def _probe(self, number, identity):
        if identity is None:
            return Capabilities(identity, None, ABSENT)
        sfp = self.platform.get_sfp(number)
        if not sfp.get_presence():
            raise CmisError("STALE_MODULE")
        identifier, _, memory_flags = self._read_exact(sfp, 0, 3)
        if identifier not in self.cmis_ids:
            return Capabilities(identity, sfp, ModuleInfo(True, False, None))
        sfp.remove_xcvr_api()
        api = sfp.get_xcvr_api()
        if not isinstance(api, self.cmis_api):
            raise CmisError("IO_FAILURE")
        version = api.get_cmis_rev()
        parts = version.split(".") if isinstance(version, str) else []
        if len(parts) != 2 or not all(part.isdecimal() for part in parts):
            raise CmisError("IO_FAILURE")
        flat = bool(memory_flags & 0x80)
        banks = 1
        if not flat:
            address = self.linear_offset(1, 0, 142)
            advertised = self._read_exact(sfp, address, 1)[0] & 3
            banks = {0: 1, 1: 2, 2: 4}.get(advertised, 1)
        return Capabilities(identity, sfp, ModuleInfo(True, True, version), flat, banks)

    def refresh(self, slot, deadline, *, reserved=False):
        try:
            identity = self.platform.identity(slot.number)
        except OSError:
            raise CmisError("IO_FAILURE") from None
        with slot.state:
            current = self._capabilities.get(slot.number)
            if slot.changing and not reserved:
                raise CmisError("REVOKED")
            if current is not None and current.identity == identity:
                return

        def update():
            with self.platform.lock(slot.number, deadline):
                identity = self.platform.identity(slot.number)
                capability = self._probe(slot.number, identity)
                if self.clock() >= deadline:
                    raise CmisError("TIMEOUT")
                if self.platform.identity(slot.number) != identity:
                    raise CmisError("STALE_MODULE")
                with slot.state:
                    if slot.changing and not reserved:
                        raise CmisError("REVOKED")
                    if self._capabilities.get(slot.number) != capability:
                        slot.generation += 1
                        self._capabilities[slot.number] = capability

        self._submit(slot.number, deadline, update)

    def _current(self, slot, generation):
        if generation != slot.generation:
            raise CmisError("STALE_MODULE")
        capability = self._capabilities.get(slot.number)
        if capability is None:
            raise CmisError("IO_FAILURE")
        return capability

    def info(self, slot, generation):
        return self._current(slot, generation).info

    def pages(self, slot, generation):
        capability = self._current(slot, generation)
        if not capability.info.cmis_enabled or capability.flat_memory:
            return frozenset()
        return frozenset((0x01, 0xB0))

    def writable_regions(self, slot, generation, page):
        return ()

    def region(self, slot, generation, address):
        capability = self._current(slot, generation)
        if not capability.info.present:
            raise CmisError("ABSENT")
        if not capability.info.cmis_enabled:
            raise CmisError("NOT_CMIS")
        if not address.upper:
            if address.offset + address.size > 2:
                raise CmisError("FORBIDDEN")
        elif address.page == 0x01 and address.bank == 0 and address.offset == 142 and address.size == 1:
            if capability.flat_memory:
                raise CmisError("UNSUPPORTED_ADDRESS")
        elif address.page == 0xB0 and address.offset + address.size <= 132:
            if capability.flat_memory or address.bank >= min(capability.banks, 2):
                raise CmisError("UNSUPPORTED_ADDRESS")
        else:
            raise CmisError("UNSUPPORTED_ADDRESS")
        return Region()

    def read(self, slot, generation, address, deadline):
        with slot.state:
            self.region(slot, generation, address)
            capability = self._current(slot, generation)
        page = address.page if address.upper else 0
        bank = address.bank if address.upper else 0
        linear = self.linear_offset(page, bank, address.offset)

        def transfer():
            with self.platform.lock(slot.number, deadline):
                if self.platform.identity(slot.number) != capability.identity:
                    raise CmisError("STALE_MODULE")
                LOG.info("EEPROM request=%s slot=%s generation=%s page=%02x bank=%s offset=%s linear=%s size=%s",
                         REQUEST_ID.get(), slot.number, generation, page, bank,
                         address.offset, linear, address.size)
                data = self._read_exact(capability.sfp, linear, address.size)
                if self.platform.identity(slot.number) != capability.identity:
                    raise CmisError("STALE_MODULE")
                if self.clock() >= deadline:
                    raise CmisError("TIMEOUT")
                return data

        return self._submit(slot.number, deadline, transfer)

    def write(self, slot, generation, address, data, deadline):
        raise CmisError("FORBIDDEN")
