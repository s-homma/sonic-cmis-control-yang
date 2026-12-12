from dataclasses import dataclass

from .errors import CmisError


def uint8(value):
    return type(value) is int and 0 <= value <= 255


@dataclass(frozen=True)
class Policy:
    default_policy: str = "read-only"
    read_pages: frozenset = frozenset()
    write_pages: frozenset = frozenset()

    def __post_init__(self):
        object.__setattr__(self, "read_pages", frozenset(self.read_pages))
        object.__setattr__(self, "write_pages", frozenset(self.write_pages))
        if self.default_policy not in ("read-only", "disabled"):
            raise CmisError("INVALID_RANGE")
        if not all(map(uint8, self.read_pages)) or not all(map(uint8, self.write_pages)):
            raise CmisError("INVALID_RANGE")

    def allows_read(self, address):
        return self.default_policy == "read-only" or (
            address.upper and address.page in (self.read_pages | self.write_pages)
        )
