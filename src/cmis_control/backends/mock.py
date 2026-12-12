from dataclasses import dataclass, field
from time import monotonic, sleep

from .base import Address, ModuleInfo, Region
from ..errors import CmisError

VENDOR_PAGE = 0xB0
INITIAL_SETTINGS = b"\x00\x01"


def upper_memory():
    return {
        (0, 0): bytearray(b"\x11" + bytes(127)),
        (VENDOR_PAGE, 0): bytearray(INITIAL_SETTINGS + b"\x00\x2a" + bytes(124)),
        (VENDOR_PAGE, 1): bytearray(INITIAL_SETTINGS + b"\x00\x2b" + bytes(124)),
    }


@dataclass
class Module:
    info: ModuleInfo
    lower: bytearray = field(default_factory=lambda: bytearray(bytes(8) + b"\xa5" + bytes(119)))
    upper: dict = field(default_factory=upper_memory)
    selected: tuple = (0, 0)


class MockBackend:
    shared_exclusion = True

    def __init__(self, clock=monotonic, sleeper=sleep):
        self.clock = clock
        self.sleep = sleeper
        self.modules = {}
        self.history = []
        # Tests can inject a one-shot fault or pause between selection and transfer.
        self.faults = {}
        self.after_select = None

    def replace(self, slot, present=True, cmis=True):
        enabled = present and cmis
        self.modules[slot.number] = Module(ModuleInfo(present, enabled, "5.0" if enabled else None))

    def _module(self, slot, generation):
        if generation != slot.generation:
            raise CmisError("STALE_MODULE")
        return self.modules[slot.number]

    def info(self, slot, generation):
        return self._module(slot, generation).info

    def _ready(self, slot, generation):
        module = self._module(slot, generation)
        if not module.info.present:
            raise CmisError("ABSENT")
        if not module.info.cmis_enabled:
            raise CmisError("NOT_CMIS")
        return module

    def pages(self, slot, generation):
        return frozenset(page for page, _ in self._ready(slot, generation).upper)

    def writable_regions(self, slot, generation, page):
        module = self._ready(slot, generation)
        return tuple(Address(page, bank, 128, 2) for number, bank in module.upper
                     if number == page == VENDOR_PAGE)

    def region(self, slot, generation, address):
        module = self._ready(slot, generation)
        end = address.offset + address.size
        if not address.upper:
            return Region(host_clear_on_read=address.offset <= 8 < end)
        if (address.page, address.bank) not in module.upper:
            raise CmisError("UNSUPPORTED_ADDRESS")
        return Region(writable=address.page == VENDOR_PAGE and end <= 130)

    def _transfer(self, slot, generation, address, deadline, data=None):
        operation = "read" if data is None else "write"
        with slot.state:
            module = self._ready(slot, generation)
            region = self.region(slot, generation, address)
            if data is not None and (not region.writable or len(data) != address.size):
                raise CmisError("FORBIDDEN")
            if address.upper:
                module.selected = (address.page, address.bank)
            self.history.append((operation, slot.number, address))
            fault = self.faults.pop((operation, slot.number, address.bank), None)
        if self.after_select is not None:
            self.after_select(operation, slot, address)
        if isinstance(fault, (int, float)):
            self.sleep(min(fault, max(0, deadline - self.clock())))
        with slot.state:
            self._module(slot, generation)
            if self.clock() >= deadline:
                raise CmisError("TIMEOUT")
            if fault == "error":
                raise CmisError("IO_FAILURE")
            memory = module.upper[module.selected] if address.upper else module.lower
            start = address.offset - 128 if address.upper else address.offset
            end = start + address.size
            if data is not None:
                if fault == "short":
                    return len(data) - 1
                memory[start:end] = data
                return len(data)
            result = bytes(memory[start:end])
            if region.host_clear_on_read:
                memory[8] = 0
            return result[:-1] if fault == "short" else result

    def read(self, slot, generation, address, deadline):
        return self._transfer(slot, generation, address, deadline)

    def write(self, slot, generation, address, data, deadline):
        return self._transfer(slot, generation, address, deadline, data)

    def snapshot(self, slot, generation, pages):
        """Copy only known writable regions under the slot I/O and state locks."""
        memory = {}
        for page in pages:
            for address in self.writable_regions(slot, generation, page):
                data = self._module(slot, generation).upper[page, address.bank]
                start = address.offset - 128
                memory[address] = bytes(data[start:start + address.size])
        return memory

    def restore_snapshot(self, slot, generation, snapshot, *, excluded):
        module = self._module(slot, generation)
        for address, data in snapshot.items():
            if address.page not in excluded:
                start = address.offset - 128
                module.upper[address.page, address.bank][start:start + address.size] = data
