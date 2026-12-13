"""Verified writes to a fixture through the SONiC optoe API."""

from ..errors import CmisError
from .base import Address, Region
from .sonic import SonicBackend

VENDOR_PAGE = 0xB0
RESTORE_REGIONS = tuple(Address(VENDOR_PAGE, bank, 128, 2) for bank in (0, 1))
HOST_DEFAULT = b"\x00\x01"


class SonicEmulatorBackend(SonicBackend):
    def writable_regions(self, slot, generation, page):
        capability = self._current(slot, generation)
        if (page != VENDOR_PAGE or not capability.info.cmis_enabled
                or capability.flat_memory or capability.banks != 2):
            return ()
        return RESTORE_REGIONS

    def region(self, slot, generation, address):
        super().region(slot, generation, address)
        return Region(writable=bool(address.upper and address.offset + address.size <= 130
                                    and self.writable_regions(slot, generation, address.page)))

    def _write_scoped(self, slot, generation, address, data, deadline, claim):
        with slot.state:
            if not self.region(slot, generation, address).writable:
                raise CmisError("FORBIDDEN")
            if type(data) is not bytes or len(data) != address.size:
                raise CmisError("INVALID_RANGE")
            insertion = self._current(slot, generation).identity
        offset = self.linear_offset(address.page, address.bank, address.offset)
        return self.platform._write_verified(self.platform._writer_token, slot.number, insertion,
                                             offset, data, deadline, claim)

    def close(self):
        for worker in self._workers.values():
            worker.shutdown(wait=True, cancel_futures=True)
