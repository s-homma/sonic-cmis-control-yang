"""SONiC CONFIG_DB persistence for read-only CMIS policy."""

import json

from cmis_control import Actor, CmisError, Policy
from cmis_control.transactions import PolicyTransactions

MODULE = "ietf-cmis-control"
READ_LIST = "remote-read-allowed-pages"
WRITE_LIST = "remote-write-allowed-pages"
DEFAULT = "default-policy"
TABLE = "CMIS_CONTROL"


class ConfigPolicies:
    def __init__(self, service, db):
        from redis.exceptions import RedisError, WatchError

        self.service = service
        self.db = db
        self.transactions = PolicyTransactions(service)
        self.redis_error = RedisError
        self.watch_error = WatchError
        self.unresolved = {}
        for interface in service.slots.by_name:
            service.set_policy(Actor("startup", "admin"), interface, self.read(interface))

    @staticmethod
    def key(interface):
        return f"{TABLE}|{interface}"

    @staticmethod
    def parse(fields):
        return Policy(fields.get(DEFAULT, "read-only"),
                      frozenset(json.loads(fields.get(READ_LIST, "[]"))))

    def read(self, interface):
        try:
            return self.parse(self.db.hgetall(self.key(interface)))
        except (self.redis_error, ValueError, TypeError):
            raise CmisError("IO_FAILURE") from None

    def reconcile(self):
        for interface, reservations in tuple(self.unresolved.items()):
            policy = self.read(interface)
            slot = self.service.slots.resolve(interface)
            policies = {name: self.read(name) for name in slot.policies}
            policies[interface] = policy
            self.transactions.reconcile_read_only(Actor("recovery", "admin"), reservations, policies)
            del self.unresolved[interface]

    def edit(self, actor, interface, transform):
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
