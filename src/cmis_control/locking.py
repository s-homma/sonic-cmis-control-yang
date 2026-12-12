from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock

from .errors import CmisError
from .policy import Policy


@dataclass
class Slot:
    number: int
    policies: dict
    manage: Lock = field(default_factory=Lock)
    io: Lock = field(default_factory=Lock)
    state: Lock = field(default_factory=Lock)
    generation: int = 0
    revision: int = 0
    changing: bool = False
    active: bool = False
    leases: dict = field(default_factory=dict)


class Slots:
    def __init__(self, interfaces):
        self.by_name = {}
        by_number = {}
        for name, number in interfaces.items():
            slot = by_number.setdefault(number, Slot(number, {}))
            slot.policies[name] = Policy()
            self.by_name[name] = slot

    def resolve(self, name):
        if not isinstance(name, str) or name not in self.by_name:
            raise CmisError("UNKNOWN_INTERFACE")
        return self.by_name[name]


@contextmanager
def locked(lock, deadline, clock):
    remaining = deadline - clock()
    if remaining <= 0 or not lock.acquire(timeout=remaining):
        raise CmisError("TIMEOUT")
    try:
        if deadline <= clock():
            raise CmisError("TIMEOUT")
        yield
    finally:
        lock.release()
