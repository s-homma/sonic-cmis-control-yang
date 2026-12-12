from dataclasses import dataclass
from typing import Optional, Protocol

from ..errors import CmisError
from ..locking import Slot
from ..policy import uint8


@dataclass(frozen=True)
class Address:
    page: int
    bank: int
    offset: int
    size: int

    def __post_init__(self):
        if not all(map(uint8, (self.page, self.bank, self.offset))):
            raise CmisError("INVALID_RANGE")
        if type(self.size) is not int or not 1 <= self.size <= 128:
            raise CmisError("INVALID_RANGE")
        if self.offset + self.size > (256 if self.upper else 128):
            raise CmisError("INVALID_RANGE")

    @property
    def upper(self):
        return self.offset >= 128


@dataclass(frozen=True)
class ModuleInfo:
    present: bool
    cmis_enabled: bool
    cmis_version: Optional[str]


@dataclass(frozen=True)
class Region:
    writable: bool = False
    host_clear_on_read: bool = False


class CmisBackend(Protocol):
    shared_exclusion: bool

    def info(self, slot: Slot, generation: int) -> ModuleInfo: ...
    def pages(self, slot: Slot, generation: int) -> frozenset: ...
    def writable_regions(self, slot: Slot, generation: int, page: int) -> tuple: ...
    def region(self, slot: Slot, generation: int, address: Address) -> Region: ...
    def read(self, slot: Slot, generation: int, address: Address, deadline: float) -> bytes: ...
    def write(self, slot: Slot, generation: int, address: Address,
              data: bytes, deadline: float) -> int: ...
