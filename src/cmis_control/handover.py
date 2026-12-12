from dataclasses import dataclass, field
from enum import Enum

from .errors import CmisError
from .policy import Policy


class Owner(str, Enum):
    HOST = "HOST_CONTROLLED"
    REMOTE = "REMOTE_CONTROLLED"
    RESTORING = "RESTORING"
    ERROR = "ERROR"


@dataclass
class Lease:
    interface: str
    owner: Owner
    saved: dict = field(default_factory=dict)


def validate_policy(backend, slot, interface, policy):
    if not isinstance(policy, Policy):
        raise CmisError("INVALID_RANGE")
    for page in policy.write_pages:
        if 0x9F <= page <= 0xAF or not backend.shared_exclusion:
            raise CmisError("FORBIDDEN")
        if not backend.writable_regions(slot, slot.generation, page):
            raise CmisError("FORBIDDEN")
        lease = slot.leases.get(page)
        if lease and (lease.interface != interface or lease.owner != Owner.REMOTE):
            raise CmisError("FORBIDDEN")
    if policy.read_pages and not policy.read_pages <= backend.pages(slot, slot.generation):
        raise CmisError("UNSUPPORTED_ADDRESS")
