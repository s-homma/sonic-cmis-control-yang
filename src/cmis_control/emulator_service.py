"""Service and policy transactions for the writable SONiC fixture."""

from contextlib import ExitStack
from dataclasses import dataclass
from uuid import uuid4

from .backends.sonic_emulator import HOST_DEFAULT, RESTORE_REGIONS, VENDOR_PAGE
from .errors import CmisError
from .handover import Lease, Owner
from .locking import locked
from .policy import Policy
from .service import Actor, CmisControlService

_BOOTSTRAP = Actor("bootstrap", "admin")


@dataclass
class Reservation:
    slot: object
    insertion: object
    generation: int
    revision: int
    previous: dict
    candidate: dict
    old_lease: object
    new_owner: object
    preimage: tuple = ()
    register_values: tuple = ()
    register_guard: object = None
    restored: bool = False
    uncertain: bool = False
    gated: bool = False


class EmulatorControlService(CmisControlService):
    def __init__(self, backend, interfaces, *, check_host=None, topology=None, **options):
        super().__init__(backend, interfaces, **options)
        self.policy_transactions = EmulatorPolicyTransactions(self)
        self._controller_context = None
        self.check_host = check_host
        self.topology = topology
        self.recovery_required = False

    def close(self):
        self.backend.close()
        if self._controller_context is not None:
            self._controller_context.__exit__(None, None, None)
            self._controller_context = None

    def inhibit(self, slot):
        with slot.state:
            lease = slot.leases.get(VENDOR_PAGE)
            if lease:
                lease.owner = Owner.ERROR
                if not slot.changing:
                    slot.revision += 1

    def suspend_grants(self):
        for slot in {slot.number: slot for slot in self.slots.by_name.values()}.values():
            self.inhibit(slot)

    def set_policy(self, actor, interface, policy):
        with self._audit(actor, interface, "set-policy") as fields:
            self._authorize(actor, "admin")
            self._resolve(interface, fields)
            reservations = self.policy_transactions.prepare(actor, {interface: policy})
            self.policy_transactions.finish(reservations, commit=True)

    def initialize_from_datastore(self, policies):
        """Load desired policy and reconcile without renewing retained grants."""
        if set(policies) != self.slots.by_name.keys():
            raise CmisError("INVALID_RANGE")
        recovering = self.recovery_required or any(policy.write_pages for policy in policies.values())
        if not recovering:
            for name, policy in policies.items():
                self.set_policy(_BOOTSTRAP, name, policy)
            return
        self.recovery_required = True
        slots = {slot.number: slot for slot in self.slots.by_name.values()}
        for slot in sorted(slots.values(), key=lambda item: item.number):
            with locked(slot.manage, self.clock() + self.management_timeout, self.clock):
                self.policy_transactions.recover_slot(slot, {name: policies[name] for name in slot.policies})
        self.recovery_required = False

    def _transfer(self, slot, interface, address, fields, data=None, *, deadline=None,
                  check_admission=None):
        if self.recovery_required:
            raise CmisError("REVOKED")
        budget = self.clock() + self.io_timeout
        deadline = budget if deadline is None else min(deadline, budget)
        self.limiter.consume(interface, slot.number)
        with slot.state:
            if slot.changing:
                raise CmisError("REVOKED")
            revision = slot.revision
            original = self.backend.platform.identity(slot.number)
            if original is not None:
                fields["insertion"] = {"fixture": original.run_id, "generation": original.generation}
        admitted_host = None
        if data is not None:
            try:
                if self.topology is not None:
                    self.topology.require(deadline)
                if self.check_host is not None:
                    admitted_host = self.check_host(slot.number, deadline)
            except CmisError:
                self.inhibit(slot)
                raise
        self._refresh(slot, deadline)
        generation = slot.generation
        fields.update(generation=generation, revision=revision)

        def check():
            if (generation != slot.generation
                    or original != self.backend.platform.identity(slot.number)):
                raise CmisError("STALE_MODULE")
            if slot.changing or slot.revision != revision:
                raise CmisError("REVOKED")
            policy = slot.policies[interface]
            lease = slot.leases.get(address.page)
            owns_page = (lease is not None and lease.owner == Owner.REMOTE
                         and lease.interface == interface and lease.saved["insertion"] == original)
            region = self.backend.region(slot, generation, address)
            if data is None:
                listed = (address.upper and (address.page in policy.read_pages
                                             or (address.page in policy.write_pages and owns_page)))
                if region.host_clear_on_read or (policy.default_policy != "read-only" and not listed):
                    raise CmisError("FORBIDDEN")
            elif not region.writable or address.page not in policy.write_pages or not owns_page:
                raise CmisError("FORBIDDEN")

        with locked(slot.io, deadline, self.clock):
            with slot.state:
                check()
            if data is None:
                return self._read(slot, generation, address, deadline)

            def check_request():
                if check_admission is not None:
                    try:
                        check_admission()
                    except CmisError:
                        self.inhibit(slot)
                        raise

            def claim():
                host_alive = admitted_host or getattr(self.check_host, "is_alive", None)
                if host_alive is not None and not host_alive():
                    self.inhibit(slot)
                    raise CmisError("IO_FAILURE")
                self.backend.platform.fixture.require_gate(slot.number, original, "remote")
                with slot.state:
                    check()
                check_request()

            def guarded_write():
                if self.topology is None:
                    return self.backend._write_scoped(slot, generation, address, data, deadline, claim)
                try:
                    with self.topology.watch(deadline) as (require_current, confirm):
                        def claim_with_topology():
                            claim()
                            require_current()

                        value = self.backend._write_scoped(slot, generation, address, data, deadline,
                                                           claim_with_topology)
                        confirm()
                        return value
                except CmisError:
                    self.inhibit(slot)
                    raise

            try:
                return self.backend._submit(slot.number, deadline, guarded_write)
            except CmisError as error:
                if error.reason in {"TIMEOUT", "WRITE_UNCERTAIN"}:
                    with slot.state:
                        lease = slot.leases.get(VENDOR_PAGE)
                        if lease is not None and lease.saved["insertion"] == original:
                            self._transition(lease, VENDOR_PAGE, Owner.ERROR, fields)
                            if not slot.changing:
                                slot.revision += 1
                raise


class EmulatorPolicyTransactions:
    """Reserve physical slots before any provisional restoration."""

    def __init__(self, service):
        self.service = service

    def _locks(self, stack, slots, deadline):
        for slot in sorted(slots, key=lambda item: item.number):
            stack.enter_context(locked(slot.manage, deadline, self.service.clock))

    def prepare(self, actor, changes):
        service = self.service
        service._authorize(actor, "admin")
        if service.recovery_required:
            raise CmisError("REVOKED")
        deadline = service.clock() + service.management_timeout
        grouped = {}
        for name, policy in changes.items():
            if not isinstance(policy, Policy):
                raise CmisError("INVALID_RANGE")
            slot = service.slots.resolve(name)
            grouped.setdefault(slot.number, (slot, {}))[1][name] = policy
        reservations = []
        with ExitStack() as stack:
            self._locks(stack, [slot for slot, _ in grouped.values()], deadline)
            for number in sorted(grouped):
                slot, edits = grouped[number]
                service._refresh(slot, deadline)
                with slot.state:
                    reservations.append(self._validate(slot, edits))
            for entry in reservations:
                with entry.slot.state:
                    entry.slot.revision = entry.revision
                    entry.slot.changing = True
            try:
                for entry in reservations:
                    if entry.new_owner:
                        if service.topology is not None:
                            service.topology.require(deadline)
                        if service.check_host is not None:
                            service.check_host(entry.slot.number, deadline)
                    if entry.insertion is not None:
                        self._set_gate(entry, "blocked", deadline)
                        entry.gated = True
                for entry in reservations:
                    self._prepare_slot(entry, deadline)
            except Exception:
                recovery_deadline = service.clock() + service.management_timeout
                self._finalize(reservations, False, recovery_deadline)
                raise
        return reservations

    def prepare_registers(self, actor, interface, updates, *, check_admission=None):
        """Prepare an edit of the canonical vendor-page ranges under a closed slot gate."""
        service = self.service
        with service._audit(actor, interface, "prepare-register-edit", page=VENDOR_PAGE) as fields:
            service._authorize(actor, "operator")
            if service.recovery_required:
                raise CmisError("REVOKED")
            if not updates or any(address not in RESTORE_REGIONS or type(data) is not bytes
                                  or len(data) != address.size for address, data in updates.items()):
                raise CmisError("INVALID_RANGE")
            slot = service._resolve(interface, fields)
            deadline = service.clock() + service.management_timeout
            with locked(slot.manage, deadline, service.clock):
                service._refresh(slot, deadline)
                with slot.state:
                    entry = self._validate(slot, {})
                    if entry.new_owner != interface or entry.old_lease is None or entry.insertion is None:
                        raise CmisError("FORBIDDEN")
                    slot.revision = entry.revision
                    slot.changing = True
                host_alive = None

                def guard(limit):
                    if host_alive is not None and not host_alive():
                        raise CmisError("IO_FAILURE")
                    if service.topology is not None:
                        service.topology.require(limit)

                entry.register_guard = guard

                def prepare_write(platform):
                    platform.fixture.require_gate(slot.number, entry.insertion, "remote")
                    entry.preimage = self._values(platform, entry)
                    entry.register_values = tuple(updates.get(address, value)
                                                  for address, value in zip(RESTORE_REGIONS, entry.preimage))
                    guard(deadline)
                    if check_admission is not None:
                        check_admission()
                    platform.fixture.set_gate(slot.number, entry.insertion, "blocked")
                    entry.gated = True
                    self._apply_registers(platform, entry, entry.register_values, deadline, check_admission)

                try:
                    if service.check_host is not None:
                        host_alive = service.check_host(slot.number, deadline)
                    self._run_slot(entry, deadline, prepare_write)
                except Exception:
                    if entry.gated:
                        entry.uncertain = True
                    self._finalize([entry], False, service.clock() + service.management_timeout)
                    raise
                return [entry]

    def _validate(self, slot, edits):
        backend = self.service.backend
        if slot.changing:
            raise CmisError("REVOKED")
        candidate = {**slot.policies, **edits}
        insertion = backend.platform.identity(slot.number)
        owners = []
        for name, policy in candidate.items():
            if policy.read_pages and not policy.read_pages <= backend.pages(slot, slot.generation):
                raise CmisError("UNSUPPORTED_ADDRESS")
            if policy.write_pages:
                if (policy.write_pages != {VENDOR_PAGE}
                        or not backend.writable_regions(slot, slot.generation, VENDOR_PAGE)):
                    raise CmisError("FORBIDDEN")
                owners.append(name)
        if len(owners) > 1:
            raise CmisError("FORBIDDEN")
        new_owner = owners[0] if owners else None
        old = slot.leases.get(VENDOR_PAGE)
        if old and new_owner and (new_owner != old.interface or old.owner != Owner.REMOTE
                                  or old.saved["insertion"] != insertion):
            raise CmisError("FORBIDDEN")
        return Reservation(slot, insertion, slot.generation, slot.revision + 1,
                           dict(slot.policies), candidate, old, new_owner)

    def _run_slot(self, entry, deadline, operation):
        service = self.service
        slot = entry.slot
        platform = service.backend.platform

        def run():
            with platform.lock(slot.number, deadline):
                if platform.identity(slot.number) != entry.insertion:
                    raise CmisError("STALE_MODULE")
                with slot.state:
                    if not slot.changing or slot.revision != entry.revision:
                        raise CmisError("REVOKED")
                return operation(platform)

        with locked(slot.io, deadline, service.clock):
            return service.backend._submit(slot.number, deadline, run)

    def _set_gate(self, entry, owner, deadline, *, decision=None):
        def publish(platform):
            if owner == "host":
                platform.fixture.record_delegation(entry.slot.number, entry.insertion, None)
            platform.fixture.set_gate(entry.slot.number, entry.insertion, owner, decision=decision)

        self._run_slot(entry, deadline, publish)

    def _values(self, platform, entry):
        backend = self.service.backend
        sfp = platform.get_sfp(entry.slot.number)
        return tuple(backend._read_exact(sfp, backend.linear_offset(address.page, address.bank,
                                                                  address.offset), address.size)
                     for address in RESTORE_REGIONS)

    def _apply(self, platform, entry, values, deadline, claim=lambda: None):
        backend = self.service.backend
        platform.fixture.require_gate(entry.slot.number, entry.insertion, "blocked")
        for address, current, desired in zip(RESTORE_REGIONS, self._values(platform, entry), values):
            if current != desired:
                backend._write_scoped(entry.slot, entry.generation, address, desired, deadline, claim)
        if self._values(platform, entry) != values:
            raise CmisError("WRITE_UNCERTAIN")

    def _apply_registers(self, platform, entry, values, deadline, check_admission=None):
        def claim():
            entry.register_guard(deadline)
            if check_admission is not None:
                check_admission()

        topology = self.service.topology
        if topology is None:
            claim()
            self._apply(platform, entry, values, deadline, claim)
            return
        with topology.watch(deadline) as (require_current, confirm):
            def guarded_claim():
                claim()
                require_current()

            guarded_claim()
            self._apply(platform, entry, values, deadline, guarded_claim)
            confirm()

    def _prepare_slot(self, entry, deadline):
        if entry.new_owner and not entry.old_lease:
            def verify_host(platform):
                if self._values(platform, entry) != (HOST_DEFAULT,) * 2:
                    raise CmisError("FORBIDDEN")
                platform.fixture.record_delegation(entry.slot.number, entry.insertion, entry.new_owner)
            self._run_slot(entry, deadline, verify_host)
        elif entry.old_lease and not entry.new_owner and entry.insertion is not None:
            def restore(platform):
                entry.preimage = self._values(platform, entry)
                if entry.old_lease.saved["insertion"] == entry.insertion:
                    self._apply(platform, entry, (HOST_DEFAULT,) * 2, deadline)
                elif entry.preimage != (HOST_DEFAULT,) * 2:
                    raise CmisError("FORBIDDEN")
                entry.restored = True

            try:
                self._run_slot(entry, deadline, restore)
            except Exception:
                entry.uncertain = True
                raise

    def recover_slot(self, slot, policies):
        service = self.service
        platform = service.backend.platform
        deadline = service.clock() + service.management_timeout
        holders = [name for name, policy in policies.items() if policy.write_pages]
        if len(holders) > 1 or any(policies[name].write_pages != {VENDOR_PAGE} for name in holders):
            raise CmisError("FORBIDDEN")
        service._refresh(slot, deadline)
        insertion = platform.identity(slot.number)
        recorded = None
        entry = Reservation(slot, insertion, slot.generation, slot.revision + 1,
                            slot.policies, policies, None, None)
        if insertion is not None:
            with platform.lock(slot.number, deadline):
                platform.fixture.set_gate(slot.number, insertion, "blocked")
                recorded = platform.fixture.recorded_delegation(slot.number, insertion)
                if not holders:
                    expected = (HOST_DEFAULT,) * 2
                    if recorded is not None:
                        self._apply(platform, entry, expected, deadline)
                    elif self._values(platform, entry) != expected:
                        raise CmisError("FORBIDDEN")
                    platform.fixture.set_gate(slot.number, insertion, "host")
                    platform.fixture.record_delegation(slot.number, insertion, None)
        with slot.state:
            slot.revision = entry.revision
            slot.policies = dict(policies)
            if holders:
                owner = holders[0]
                slot.leases[VENDOR_PAGE] = Lease(
                    owner, Owner.ERROR, {"insertion": insertion if recorded == owner else None,
                                         "id": uuid4().hex})
        service.log.info("Reconciled slot %s after startup, retained grant suspended=%s",
                         slot.number, bool(holders))

    def finish(self, reservations, *, commit, suspended=False):
        deadline = self.service.clock() + self.service.management_timeout
        with ExitStack() as stack:
            self._locks(stack, [entry.slot for entry in reservations], deadline)
            self._finalize(reservations, commit, deadline, suspended=suspended)

    def reconcile(self, reservations, policies):
        applied = all(all(policies[name] == value for name, value in entry.candidate.items())
                      for entry in reservations)
        aborted = all(all(policies[name] == value for name, value in entry.previous.items())
                      for entry in reservations)
        if not applied and not aborted:
            raise CmisError("REVOKED")
        self.finish(reservations, commit=applied, suspended=True)

    def _finalize(self, reservations, commit, deadline, *, suspended=False):
        backend = self.service.backend
        current = []
        failure = None
        for entry in reversed(reservations):
            slot = entry.slot
            with slot.state:
                if not slot.changing or slot.revision != entry.revision:
                    continue
            current.append(entry)
            try:
                if entry.uncertain or (entry.new_owner and entry.old_lease
                                       and entry.old_lease.owner != Owner.REMOTE):
                    raise CmisError("WRITE_UNCERTAIN")
                if entry.register_values and entry.gated:
                    if not suspended:
                        def check_registers(platform):
                            entry.register_guard(deadline)
                            platform.fixture.require_gate(slot.number, entry.insertion, "blocked")
                            if self._values(platform, entry) != entry.register_values:
                                raise CmisError("WRITE_UNCERTAIN")
                            if not commit:
                                self._apply_registers(platform, entry, entry.preimage, deadline)

                        self._run_slot(entry, deadline, check_registers)
                elif entry.restored:
                    def check(platform):
                        if commit and self._values(platform, entry) != (HOST_DEFAULT,) * 2:
                            raise CmisError("WRITE_UNCERTAIN")
                        if (not commit and not suspended and entry.old_lease.owner == Owner.REMOTE
                                and entry.old_lease.saved["insertion"] == entry.insertion):
                            self._apply(platform, entry, entry.preimage, deadline)
                    self._run_slot(entry, deadline, check)
                elif backend.platform.identity(slot.number) != entry.insertion:
                    raise CmisError("STALE_MODULE")
            except CmisError as error:
                failure = error
        if not failure and any(entry.gated for entry in current):
            decision = uuid4().hex
            try:
                for entry in current:
                    if not entry.gated:
                        continue
                    if commit:
                        owner = "remote" if entry.new_owner else "host"
                    elif not entry.old_lease:
                        owner = "host"
                    else:
                        owner = "remote" if entry.old_lease.owner == Owner.REMOTE else "blocked"
                    if suspended and owner == "remote":
                        owner = "blocked"
                    self._set_gate(entry, owner, deadline, decision=decision)
                backend.platform.fixture.publish_decision(decision)
            except (CmisError, OSError):
                failure = CmisError("IO_FAILURE")
        if failure:
            for entry in current:
                if entry.gated:
                    try:
                        self._set_gate(entry, "blocked", deadline)
                    except CmisError:
                        self.service.log.exception("Failed to publish fixture inhibit")
        for entry in current:
            slot = entry.slot
            with slot.state:
                if failure:
                    if entry.old_lease:
                        entry.old_lease.owner = Owner.ERROR
                elif commit:
                    slot.policies = entry.candidate
                    if entry.new_owner and not entry.old_lease:
                        slot.leases[VENDOR_PAGE] = Lease(
                            entry.new_owner, Owner.ERROR if suspended else Owner.REMOTE,
                            {"insertion": entry.insertion, "id": uuid4().hex})
                    elif not entry.new_owner:
                        slot.leases.pop(VENDOR_PAGE, None)
                if suspended and VENDOR_PAGE in slot.leases:
                    slot.leases[VENDOR_PAGE].owner = Owner.ERROR
                slot.changing = False
        if failure:
            raise failure
