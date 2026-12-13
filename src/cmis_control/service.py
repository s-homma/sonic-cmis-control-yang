import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass, replace
from time import monotonic
from typing import Optional
from uuid import uuid4

from .audit import REQUEST_ID
from .backends.base import Address, CmisBackend
from .backends.mock import MockBackend
from .errors import CmisError, WriteStatus
from .handover import Lease, Owner, validate_policy
from .locking import Slots, locked
from .mock_host import MockHostManager
from .policy import Policy, uint8
from .rate_limit import RateLimiter


@dataclass(frozen=True)
class Actor:
    id: str
    role: str


@dataclass(frozen=True)
class WriteResult:
    status: WriteStatus
    post_write_value: Optional[bytes] = None


class CmisControlService:
    def __init__(self, backend: CmisBackend, interfaces, *, clock=monotonic,
                 io_timeout=1.0, management_timeout=3.0):
        self.backend = backend
        self.slots = Slots(interfaces)
        self.clock = clock
        self.io_timeout = io_timeout
        self.management_timeout = management_timeout
        self.limiter = RateLimiter(clock)
        self.log = logging.getLogger("cmis_control.audit")
        self.host = None
        if isinstance(backend, MockBackend):
            self.host = MockHostManager(self)
            for slot in self.slots.by_name.values():
                if slot.number not in backend.modules:
                    backend.replace(slot)

    @contextmanager
    def _audit(self, actor, interface, operation, *, page=None, bank=None,
               offset=None, size=None):
        start = self.clock()
        request = REQUEST_ID.get()
        token = REQUEST_ID.set(uuid4().hex) if request == "-" else None
        known_interface = interface if isinstance(interface, str) and interface in self.slots.by_name else None
        fields = dict(request_id=REQUEST_ID.get(), actor=actor.id, role=actor.role, interface=known_interface,
                      operation=operation, slot=None, generation=None, revision=None, insertion=None,
                      page=page if uint8(page) else None, bank=bank if uint8(bank) else None,
                      offset=offset if uint8(offset) else None,
                      size=size if type(size) is int and 0 <= size <= 256 else None, transitions=[])
        outcome, reason = "success", "OK"
        try:
            yield fields
        except CmisError as error:
            outcome, reason = error.write_status.value, error.reason
            raise
        except Exception:
            outcome, reason = "io-error", "UNEXPECTED"
            raise
        finally:
            try:
                fields.update(outcome=outcome, reason=reason, elapsed=self.clock() - start)
                self.log.info("CMIS audit %s", json.dumps(fields, separators=(",", ":")), extra={"cmis": fields})
            finally:
                if token is not None:
                    REQUEST_ID.reset(token)

    def _resolve(self, interface, fields):
        slot = self.slots.resolve(interface)
        fields.update(interface=interface, slot=slot.number, generation=slot.generation, revision=slot.revision)
        return slot

    @staticmethod
    def _authorize(actor, *roles):
        if actor.role not in roles:
            raise CmisError("FORBIDDEN")

    def get_info(self, actor, interface):
        with self._audit(actor, interface, "get-info") as fields:
            self._authorize(actor, "admin", "operator")
            slot = self._resolve(interface, fields)
            self._refresh(slot, self.clock() + self.io_timeout)
            with slot.state:
                if slot.changing:
                    raise CmisError("REVOKED")
                return self.backend.info(slot, slot.generation)

    def get_policy(self, actor, interface):
        with self._audit(actor, interface, "get-policy") as fields:
            self._authorize(actor, "admin", "operator")
            slot = self._resolve(interface, fields)
            with slot.state:
                return slot.policies[interface]

    def _refresh(self, slot, deadline):
        refresh = getattr(self.backend, "refresh", None)
        if refresh is not None:
            refresh(slot, deadline)

    def _read(self, slot, generation, address, deadline):
        data = self.backend.read(slot, generation, address, deadline)
        if len(data) != address.size:
            raise CmisError("IO_FAILURE")
        return data

    def _write(self, slot, generation, address, data, deadline):
        if self.backend.write(slot, generation, address, data, deadline) != len(data):
            raise CmisError("IO_FAILURE")

    def read(self, actor, interface, page, bank, offset, size=1, *, deadline=None):
        with self._audit(actor, interface, "read", page=page, bank=bank,
                         offset=offset, size=size) as fields:
            self._authorize(actor, "operator")
            slot = self._resolve(interface, fields)
            address = Address(page, bank, offset, size)
            return self._transfer(slot, interface, address, fields, deadline=deadline)

    def write(self, actor, interface, page, bank, offset, data):
        return self.write_result(actor, interface, page, bank, offset, data).status

    def write_result(self, actor, interface, page, bank, offset, data, *, deadline=None,
                     check_admission=None):
        size = len(data) if type(data) is bytes else None
        try:
            with self._audit(actor, interface, "write", page=page, bank=bank,
                             offset=offset, size=size) as fields:
                self._authorize(actor, "operator")
                slot = self._resolve(interface, fields)
                address = Address(page, bank, offset, size)
                verified = self._transfer(slot, interface, address, fields, data, deadline=deadline,
                                          check_admission=check_admission)
        except CmisError as error:
            return WriteResult(error.write_status)
        return WriteResult(WriteStatus.SUCCESS, verified)

    def _transfer(self, slot, interface, address, fields, data=None, *, deadline=None,
                  check_admission=None):
        budget = self.clock() + self.io_timeout
        deadline = budget if deadline is None else min(deadline, budget)
        self.limiter.consume(interface)
        if data is None:
            self._refresh(slot, deadline)
        with slot.state:
            generation, revision = slot.generation, slot.revision
            fields.update(generation=generation, revision=revision)
            if slot.changing:
                raise CmisError("REVOKED")
        with locked(slot.io, deadline, self.clock):
            with slot.state:
                if slot.generation != generation:
                    raise CmisError("STALE_MODULE")
                if slot.changing or slot.revision != revision:
                    raise CmisError("REVOKED")
                self._check_access(slot, interface, address, writing=data is not None)
                slot.active = True
            try:
                if data is None:
                    return self._read(slot, generation, address, deadline)
                if check_admission is not None:
                    check_admission()
                self._write(slot, generation, address, data, deadline)
            finally:
                with slot.state:
                    slot.active = False

    def _check_access(self, slot, interface, address, writing):
        if writing and self.host is None:
            raise CmisError("FORBIDDEN")
        region = self.backend.region(slot, slot.generation, address)
        policy = slot.policies[interface]
        if not writing:
            if region.host_clear_on_read or not policy.allows_read(address):
                raise CmisError("FORBIDDEN")
            return
        lease = slot.leases.get(address.page)
        if not (address.upper and region.writable and self.host is not None
                and self.backend.shared_exclusion and address.page in policy.write_pages
                and lease and lease.owner == Owner.REMOTE and lease.interface == interface):
            raise CmisError("FORBIDDEN")

    @staticmethod
    def _transition(lease, page, owner, fields):
        fields["transitions"].append((page, lease.owner.value, owner.value))
        lease.owner = owner

    def set_policy(self, actor, interface, policy):
        deadline = self.clock() + self.management_timeout
        with self._audit(actor, interface, "set-policy") as fields:
            self._authorize(actor, "admin")
            slot = self._resolve(interface, fields)
            with locked(slot.manage, deadline, self.clock):
                self._refresh(slot, deadline)
                self._set_policy(slot, interface, policy, deadline, fields)

    def _close(self, slot, fields):
        slot.changing = True
        slot.revision += 1
        fields.update(generation=slot.generation, revision=slot.revision)

    def _set_policy(self, slot, interface, policy, deadline, fields, *, reserved=False):
        with slot.state:
            if slot.changing and not reserved:
                raise CmisError("REVOKED")
            validate_policy(self.backend, slot, interface, policy)
            previous = slot.policies[interface]
            if policy.write_pages and self.host is None:
                raise CmisError("FORBIDDEN")
            added = policy.write_pages - previous.write_pages
            restoring = {page: lease for page, lease in slot.leases.items()
                         if lease.interface == interface and page not in policy.write_pages}
            if previous == policy and not restoring:
                return
            if not reserved:
                self._close(slot, fields)
            for page, lease in restoring.items():
                self._transition(lease, page, Owner.RESTORING, fields)
            if restoring:
                slot.policies[interface] = replace(
                    previous, write_pages=previous.write_pages - restoring.keys()
                )
        try:
            with locked(slot.io, deadline, self.clock):
                for page, lease in restoring.items():
                    self._restore(slot, page, lease, deadline, fields)
                pending = {}
                for page in sorted(added):
                    regions = self.backend.writable_regions(slot, slot.generation, page)
                    pending[page] = Lease(interface, Owner.HOST,
                                          self.host.suppress(slot, regions, deadline))
                with slot.state:
                    for page, lease in pending.items():
                        self._transition(lease, page, Owner.REMOTE, fields)
                    slot.leases.update(pending)
                    slot.policies[interface] = policy
        finally:
            with slot.state:
                for page, lease in restoring.items():
                    if lease.owner == Owner.RESTORING:
                        self._transition(lease, page, Owner.ERROR, fields)
                if not reserved:
                    slot.changing = False

    def _restore(self, slot, page, lease, deadline, fields):
        for address, data in lease.saved.items():
            self._write(slot, slot.generation, address, data, deadline)
        self.host.resume()
        with slot.state:
            self._transition(lease, page, Owner.HOST, fields)
            del slot.leases[page]

    def _host_transfer(self, interface, address, data=None):
        operation = "host-read" if data is None else "host-write"
        with self._audit(Actor("mock-host", "host"), interface, operation,
                         page=address.page, bank=address.bank,
                         offset=address.offset, size=address.size) as fields:
            slot = self._resolve(interface, fields)
            deadline = self.clock() + self.io_timeout
            with slot.state:
                generation = slot.generation
            with locked(slot.io, deadline, self.clock):
                with slot.state:
                    if generation != slot.generation:
                        raise CmisError("STALE_MODULE")
                    if data is not None and (slot.changing or address.page in slot.leases):
                        raise CmisError("FORBIDDEN")
                if data is None:
                    return self._read(slot, generation, address, deadline)
                self._write(slot, generation, address, data, deadline)

    def _host_intervene(self, interface, address, data):
        deadline = self.clock() + self.management_timeout
        with self._audit(Actor("mock-host", "host"), interface, "safety-intervention",
                         page=address.page, bank=address.bank,
                         offset=address.offset, size=address.size) as fields:
            slot = self._resolve(interface, fields)
            with locked(slot.manage, deadline, self.clock):
                self._intervene(slot, address, data, deadline, fields)

    def _intervene(self, slot, address, data, deadline, fields):
        page = address.page
        with slot.state:
            if not self.backend.region(slot, slot.generation, address).writable:
                raise CmisError("FORBIDDEN")
            generation = slot.generation
            lease = slot.leases.get(page)
            if lease:
                policy = slot.policies[lease.interface]
                slot.policies[lease.interface] = replace(policy, write_pages=policy.write_pages - {page})
                self._transition(lease, page, Owner.RESTORING, fields)
            self._close(slot, fields)
        try:
            with locked(slot.io, deadline, self.clock):
                if lease:
                    for region, value in lease.saved.items():
                        self._write(slot, generation, region, value, deadline)
                self._write(slot, generation, address, data, deadline)
                if lease:
                    self.host.resume()
                    with slot.state:
                        self._transition(lease, page, Owner.HOST, fields)
                        del slot.leases[page]
        finally:
            with slot.state:
                if lease and lease.owner == Owner.RESTORING:
                    self._transition(lease, page, Owner.ERROR, fields)
                slot.changing = False

    def replace_module(self, interface, *, present=True, cmis=True):
        """Simulate a hotplug event in the mock environment."""
        if self.host is None:
            raise CmisError("FORBIDDEN")
        deadline = self.clock() + self.management_timeout
        with self._audit(Actor("mock-host", "host"), interface, "hotplug") as fields:
            slot = self._resolve(interface, fields)
            with locked(slot.manage, deadline, self.clock):
                with slot.state:
                    self._close(slot, fields)
                    slot.generation += 1
                    fields["generation"] = slot.generation
                try:
                    # The backend checks generation before mutating memory. Drain the
                    # old transfer before publishing the replacement or reopening.
                    with slot.io, slot.state:
                        self.backend.replace(slot, present, cmis)
                        slot.leases.clear()
                        slot.policies = {name: Policy() for name in slot.policies}
                finally:
                    with slot.state:
                        slot.changing = False


def create_mock_service(*, interfaces=None, clock=monotonic, **options):
    if interfaces is None:
        interfaces = {"Ethernet0": 0, "Ethernet4": 1}
    return CmisControlService(MockBackend(clock=clock), interfaces, clock=clock, **options)
