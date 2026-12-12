"""Reservation and compensation for external configuration transactions."""

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, replace

from .errors import CmisError
from .handover import Owner, validate_policy
from .locking import locked


@dataclass
class Reservation:
    slot: object
    generation: int
    revision: int
    policies: dict
    leases: dict
    memory: dict = None


class PolicyTransactions:
    def __init__(self, service):
        self.service = service

    def prepare(self, actor, changes):
        service = self.service
        service._authorize(actor, "admin")
        deadline = service.clock() + service.management_timeout
        slots = {name: service.slots.resolve(name) for name in changes}
        reservations = []
        with ExitStack() as stack:
            unique = {slot.number: slot for slot in slots.values()}
            for slot in sorted(unique.values(), key=lambda item: item.number):
                stack.enter_context(locked(slot.manage, deadline, service.clock))
            for name, policy in changes.items():
                slot = slots[name]
                service._refresh(slot, deadline)
                with slot.state:
                    if slot.changing:
                        raise CmisError("REVOKED")
                    validate_policy(service.backend, slot, name, policy)
            for slot in unique.values():
                owners = {}
                for name, current in slot.policies.items():
                    for page in changes.get(name, current).write_pages:
                        if page in owners:
                            raise CmisError("FORBIDDEN")
                        owners[page] = name
            try:
                for slot in unique.values():
                    with slot.state:
                        slot.changing = True
                        slot.revision += 1
                        reservations.append(Reservation(
                            slot, slot.generation, slot.revision,
                            dict(slot.policies), deepcopy(slot.leases),
                        ))
                for entry in reservations:
                    slot = entry.slot
                    pages = set(entry.leases)
                    for name, policy in changes.items():
                        if slots[name] is slot:
                            pages.update(policy.write_pages)
                    if pages:
                        with locked(slot.io, deadline, service.clock), slot.state:
                            entry.memory = service.backend.snapshot(slot, entry.generation, pages)
                for name, policy in changes.items():
                    with service._audit(actor, name, "policy-prepare") as fields:
                        slot = service._resolve(name, fields)
                        service._set_policy(slot, name, policy, deadline, fields, reserved=True)
            except Exception:
                self._finish_locked(reservations, commit=False)
                raise
        return reservations

    def finish(self, reservations, *, commit):
        deadline = self.service.clock() + self.service.management_timeout
        with ExitStack() as stack:
            for entry in sorted(reservations, key=lambda item: item.slot.number):
                stack.enter_context(entry.slot.manage)
            if self.service.host is None:
                for entry in reservations:
                    self.service.backend.refresh(entry.slot, deadline, reserved=True)
            self._finish_locked(reservations, commit)

    def reconcile_read_only(self, actor, reservations, policies):
        """Apply confirmed running policies to slots still reserved after a failed finish."""
        service = self.service
        service._authorize(actor, "admin")
        if service.host is not None:
            raise CmisError("FORBIDDEN")
        deadline = service.clock() + service.management_timeout
        with ExitStack() as stack:
            ordered = sorted(reservations, key=lambda item: item.slot.number)
            for entry in ordered:
                stack.enter_context(locked(entry.slot.manage, deadline, service.clock))
            for entry in ordered:
                slot = entry.slot
                with slot.state:
                    if not slot.changing or slot.revision != entry.revision:
                        raise CmisError("STALE_MODULE")
                service.backend.refresh(slot, deadline, reserved=True)
                with slot.state:
                    for name in slot.policies:
                        validate_policy(service.backend, slot, name, policies[name])
            for entry in ordered:
                slot = entry.slot
                with slot.state:
                    slot.policies = {name: policies[name] for name in slot.policies}
                    slot.changing = False

    def _finish_locked(self, reservations, commit):
        if (commit or self.service.host is None) and any(
            (entry.generation, entry.revision) != (entry.slot.generation, entry.slot.revision)
            for entry in reservations
        ):
            raise CmisError("STALE_MODULE")
        for entry in reversed(reservations):
            slot = entry.slot
            with slot.io, slot.state:
                if (entry.generation, entry.revision) != (slot.generation, slot.revision):
                    continue
                if not slot.changing:
                    continue
                if not commit:
                    failed = {page: lease for page, lease in slot.leases.items()
                              if lease.owner == Owner.ERROR}
                    if entry.memory is not None:
                        self.service.backend.restore_snapshot(
                            slot, entry.generation, entry.memory, excluded=failed
                        )
                    for name, policy in entry.policies.items():
                        slot.policies[name] = replace(policy, write_pages=policy.write_pages - failed.keys())
                    slot.leases = {**entry.leases, **failed}
                slot.changing = False
