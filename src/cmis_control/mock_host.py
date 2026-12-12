from .backends.base import Address
from .backends.mock import MockBackend
from .errors import CmisError


class MockHostManager:
    def __init__(self, service):
        if not isinstance(service.backend, MockBackend):
            raise TypeError("MockHostManager requires MockBackend")
        self.service = service
        self.fail_suppress = False
        self.fail_resume = False

    def suppress(self, slot, regions, deadline):
        if self.fail_suppress:
            raise CmisError("IO_FAILURE")
        # Only explicitly safe RW settings are snapshotted, while host owns the page.
        return {address: self.service._read(slot, slot.generation, address, deadline)
                for address in regions}

    def resume(self):
        if self.fail_resume:
            raise CmisError("IO_FAILURE")

    def read(self, interface, page, bank, offset, size=1):
        return self.service._host_transfer(interface, Address(page, bank, offset, size))

    def write(self, interface, page, bank, offset, data):
        address = Address(page, bank, offset, len(data))
        self.service._host_transfer(interface, address, data)

    def intervene(self, interface, page, bank, offset, data):
        address = Address(page, bank, offset, len(data))
        self.service._host_intervene(interface, address, data)
