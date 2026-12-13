"""SONiC CONFIG_DB policy persistence."""

import json
from dataclasses import dataclass
from uuid import uuid4

from cmis_control import Actor, CmisError, Policy
from cmis_control.transactions import PolicyTransactions
from integration.yang_server.register_data import register_address

MODULE = "ietf-cmis-control"
READ_LIST = "remote-read-allowed-pages"
WRITE_LIST = "remote-write-allowed-pages"
DEFAULT = "default-policy"
TABLE = "CMIS_CONTROL"
REVISION = "revision"
TRANSACTION = "transaction-id"
REGISTER_VALUES = "register-values"


@dataclass
class PendingEdit:
    reservations: list
    before: dict
    expected: dict
    lost_response: bool = False


class ConfigPolicies:
    def __init__(self, service, db):
        from redis.exceptions import RedisError, WatchError

        self.service = service
        self.db = db
        emulator_transactions = getattr(service, "policy_transactions", None)
        self.writable = emulator_transactions is not None
        self.transactions = emulator_transactions or PolicyTransactions(service)
        self.redis_error = RedisError
        self.watch_error = WatchError
        self.unresolved = {}
        self.pending_edits = {}
        self.db_run_id = self._db_run_id() if self.writable else None
        initial = {interface: self.read(interface) for interface in service.slots.by_name}
        if self.writable:
            service.initialize_from_datastore(initial)
        else:
            for interface, policy in initial.items():
                service.set_policy(Actor("startup", "admin"), interface, policy)

    @staticmethod
    def key(interface):
        return f"{TABLE}|{interface}"

    @staticmethod
    def parse(fields):
        def pages(field):
            value = json.loads(fields.get(field, "[]"))
            if not isinstance(value, list) or any(type(page) is not int for page in value):
                raise ValueError("Invalid CONFIG_DB page list")
            return frozenset(value)

        return Policy(fields.get(DEFAULT, "read-only"), pages(READ_LIST), pages(WRITE_LIST))

    def read(self, interface):
        try:
            return self.parse(self.db.hgetall(self.key(interface)))
        except (self.redis_error, ValueError, TypeError):
            raise CmisError("IO_FAILURE") from None

    @staticmethod
    def parse_registers(fields):
        stored = json.loads(fields.get(REGISTER_VALUES, "{}"))
        if not isinstance(stored, dict):
            raise ValueError("Invalid stored register values")
        result = {}
        for bank, encoded in stored.items():
            if bank not in ("0", "1") or not isinstance(encoded, str) or len(encoded) != 4:
                raise ValueError("Invalid stored register entry")
            value = bytes.fromhex(encoded)
            if len(value) != 2:
                raise ValueError("Invalid stored register length")
            result[register_address(176, int(bank), 128)] = value
        return result

    def read_registers(self, interface):
        try:
            return self.parse_registers(self.db.hgetall(self.key(interface)))
        except (self.redis_error, ValueError, TypeError):
            raise CmisError("IO_FAILURE") from None

    def edit_register(self, actor, interface, address, data, *, check_connection=None,
                      require_existing=False):
        if not self.writable:
            raise CmisError("UNSUPPORTED_ADDRESS")
        return self._edit_emulator(actor, interface, None, register=(address, data),
                                   check_connection=check_connection, require_existing=require_existing)

    def suspend_grants(self):
        self.service.suspend_grants()
        for edit in self.pending_edits.values():
            edit.lost_response = True

    def _db_run_id(self):
        try:
            identity = self.db.info("server").get("run_id")
        except self.redis_error:
            identity = None
        if not isinstance(identity, str) or not identity:
            self.suspend_grants()
            raise CmisError("IO_FAILURE")
        return identity

    def _check_db(self):
        identity = self._db_run_id()
        if identity != self.db_run_id:
            self.suspend_grants()
            self.db_run_id = identity
            raise CmisError("REVOKED")

    def require_synchronized(self, interface):
        self._check_db()
        slot = self.service.slots.resolve(interface)
        try:
            stored = {name: self.read(name) for name in slot.policies}
        except CmisError:
            self.suspend_grants()
            raise
        with slot.state:
            matches = stored == slot.policies
        if not matches:
            self.service.inhibit(slot)
            raise CmisError("REVOKED")

    def reconcile(self):
        if self.writable:
            self._check_db()
            for interface, edit in tuple(self.pending_edits.items()):
                try:
                    with self.db.pipeline() as pipe:
                        for key in edit.before:
                            pipe.hgetall(key)
                        actual = dict(zip(edit.before, pipe.execute()))
                except self.redis_error:
                    edit.lost_response = True
                    raise CmisError("IO_FAILURE") from None
                if actual == edit.expected:
                    committed = True
                elif actual == edit.before:
                    committed = False
                else:
                    edit.lost_response = True
                    raise CmisError("REVOKED")
                self.transactions.finish(edit.reservations, commit=committed,
                                         suspended=edit.lost_response)
                del self.pending_edits[interface]
                del self.unresolved[interface]
            return
        for interface, reservations in tuple(self.unresolved.items()):
            policy = self.read(interface)
            slot = self.service.slots.resolve(interface)
            policies = {name: self.read(name) for name in slot.policies}
            policies[interface] = policy
            self.transactions.reconcile_read_only(Actor("recovery", "admin"), reservations, policies)
            del self.unresolved[interface]

    def edit(self, actor, interface, transform):
        if self.writable:
            return self._edit_emulator(actor, interface, transform)
        key = self.key(interface)
        pending = None
        try:
            with self.db.pipeline() as pipe:
                pipe.watch(key)
                current = self.parse(pipe.hgetall(key))
                updated = transform(current)
                if current == updated:
                    return current
                pending = self.transactions.prepare(actor, {interface: updated})
                pipe.multi()
                pipe.hset(key, mapping={DEFAULT: updated.default_policy,
                                        READ_LIST: json.dumps(sorted(updated.read_pages))})
                pipe.execute()
        except self.watch_error:
            # EXEC rejected the edit. Adopt the winning committed DB value on recovery.
            if pending:
                self.unresolved[interface] = pending
            raise CmisError("REVOKED") from None
        except self.redis_error:
            # A transport failure may occur after Redis has committed. Keep the slot closed.
            if pending:
                self.unresolved[interface] = pending
            raise CmisError("IO_FAILURE") from None
        if pending:
            self.unresolved[interface] = pending
            self.transactions.finish(pending, commit=True)
            del self.unresolved[interface]
        return current

    def _edit_emulator(self, actor, interface, transform, *, register=None, check_connection=None,
                       require_existing=False):
        self.service._authorize(actor, "admin" if register is None else "operator")
        self._check_db()
        slot = self.service.slots.resolve(interface)
        key = self.key(interface)
        transaction = uuid4().hex
        pending = None
        try:
            with self.db.pipeline() as pipe:
                keys = [self.key(name) for name in slot.policies]
                pipe.watch(*keys, *(f"PORT|{name}" for name in slot.policies))
                snapshot = {watched: pipe.hgetall(watched) for watched in
                            keys + [f"PORT|{name}" for name in slot.policies]}
                before = {name: self.parse(snapshot[self.key(name)]) for name in slot.policies}
                with slot.state:
                    matches = before == slot.policies
                if not matches:
                    self.service.inhibit(slot)
                    raise CmisError("REVOKED")
                revision = int(snapshot[key].get(REVISION, 0)) + 1
                fields = {REVISION: str(revision), TRANSACTION: transaction}
                if register is None:
                    current = before[interface]
                    updated = transform(current)
                    if updated == current:
                        return current
                    fields.update({DEFAULT: updated.default_policy,
                                   READ_LIST: json.dumps(sorted(updated.read_pages)),
                                   WRITE_LIST: json.dumps(sorted(updated.write_pages))})
                    pending = self.transactions.prepare(actor, {interface: updated})
                else:
                    address, data = register
                    registers = self.parse_registers(snapshot[key])
                    current = registers.get(address)
                    if current is None and (data is None or require_existing):
                        raise CmisError("NOT_FOUND")
                    if data is None:
                        del registers[address]
                        pending = []
                    else:
                        pending = self.transactions.prepare_registers(
                            actor, interface, {address: data}, check_admission=check_connection)
                        registers[address] = data
                    fields[REGISTER_VALUES] = json.dumps({str(item.bank): value.hex()
                                                         for item, value in registers.items()})
                self.unresolved[interface] = pending
                expected = {**snapshot, key: {**snapshot[key], **fields}}
                self.pending_edits[interface] = PendingEdit(pending, snapshot, expected)
                if check_connection is not None:
                    try:
                        check_connection()
                    except CmisError:
                        self.pending_edits[interface].lost_response = True
                        raise
                pipe.multi()
                pipe.hset(key, mapping=fields)
                results = pipe.execute()
                if len(results) != 1 or type(results[0]) is not int:
                    self.pending_edits[interface].lost_response = True
                    raise CmisError("IO_FAILURE")
        except self.watch_error:
            raise CmisError("REVOKED") from None
        except (self.redis_error, ValueError, TypeError):
            if pending:
                self.pending_edits[interface].lost_response = True
            else:
                self.service.inhibit(slot)
            raise CmisError("IO_FAILURE") from None
        self.reconcile()
        return current
