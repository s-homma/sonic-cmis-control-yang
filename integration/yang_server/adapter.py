"""Sysrepo subscriptions for CMIS, served by Netopeer2."""

import base64
import binascii
import logging
import os
import signal
from threading import Event
from uuid import uuid4

from cmis_control import Actor, CmisError, Policy, create_mock_service
from cmis_control.backends.sonic import REQUEST_ID
from cmis_control.transactions import PolicyTransactions

CONTROL = "ietf-cmis-control"
RPC = "ietf-cmis-control-rpc"
INTERFACES = "/ietf-interfaces:interfaces/interface"
CONTAINER = CONTROL + ":cmis-control"
ROLES = {"cmis-admin": "admin", "cmis-operator": "operator"}
LOG = logging.getLogger(__name__)


class Adapter:
    def __init__(self, service, *, probe_host=False):
        self.service = service
        self.transactions = PolicyTransactions(service)
        self.pending = {}
        self.pending_since = {}
        self.probe_host = probe_host

    def actor(self, user):
        if user not in ROLES:
            LOG.warning("CMIS rejected unrecognized session user %r", user)
            raise CmisError("FORBIDDEN")
        return Actor(user, ROLES[user])

    def policies(self, tree):
        records = tree.get("ietf-interfaces:interfaces", tree.get("interfaces", {}))
        result = {name: Policy() for name in self.service.slots.by_name}
        for record in records.get("interface", []):
            name = record["name"]
            if name not in result:
                continue
            config = record.get(CONTAINER, record.get("cmis-control", {}))
            result[name] = Policy(
                config.get("default-policy", "read-only"),
                {row["page-num"] for row in config.get("remote-read-allowed-pages", [])},
                {row["page-num"] for row in config.get("remote-write-allowed-pages", [])},
            )
        return result

    def change(self, session, event, request_id, _):
        if event not in {"change", "done", "abort"}:
            return
        if session.get_originator_name() != "netopeer2":
            raise CmisError("FORBIDDEN")
        user = session.get_user()
        key = (session.get_netconf_id(), request_id, user)
        LOG.info("policy event=%s session=%s request=%s user=%s", event, *key)
        if event == "change":
            if key in self.pending:
                return
            actor = self.actor(user)
            candidate = self.policies(session.get_data(INTERFACES))
            changes = {name: policy for name, policy in candidate.items()
                       if policy != self.service.get_policy(actor, name)
                       or self.service.slots.resolve(name).leases}
            self.pending[key] = self.transactions.prepare(actor, changes)
            self.pending_since[key] = self.service.clock()
        elif key in self.pending:
            reservations = self.pending[key]
            self.transactions.finish(reservations, commit=event == "done")
            del self.pending[key], self.pending_since[key]
            if event == "done" and self.probe_host:
                self._probe_host(request_id, self.actor(user), reservations)

    def reconcile(self, session, actor):
        if not any(self.service.clock() - since >= 5 for since in tuple(self.pending_since.values())):
            return
        session.lock("ietf-interfaces")
        try:
            policies = self.policies(session.get_data(INTERFACES))
            for key, since in tuple(self.pending_since.items()):
                if self.service.clock() - since < 5:
                    continue
                self.transactions.reconcile_read_only(actor, self.pending[key], policies)
                del self.pending[key], self.pending_since[key]
                LOG.info("Reconciled running policies for session=%s request=%s user=%s", *key)
        finally:
            session.unlock("ietf-interfaces")

    def _probe_host(self, request_id, actor, reservations):
        interface, page = "Ethernet0", 0xB0
        if not any(interface in entry.policies for entry in reservations):
            return
        policy = self.service.get_policy(actor, interface)
        try:
            value = self.service.host.read(interface, page, 0, 128, 2)
            self.service.host.write(interface, page, 0, 128, value)
            result = "allowed"
        except CmisError as error:
            result = error.reason
        LOG.info("host-probe request=%s delegated=%s write=%s",
                 request_id, page in policy.write_pages, result)

    def rpc(self, xpath, inputs, event, _, *, user=None, **details):
        if event != "rpc":
            return None
        actor = self.actor(user)
        if actor.role != "operator":
            raise CmisError("FORBIDDEN")
        request_id = uuid4().hex
        LOG.info("rpc=%s user=%s session=%s request=%s", xpath, user, details.get("netconf_id"), request_id)
        args = (actor, inputs["interface-name"], inputs["page"], inputs["bank"], inputs["offset"])
        if xpath == "/" + RPC + ":cmis-read":
            token = REQUEST_ID.set(request_id)
            try:
                value = self.service.read(*args, inputs.get("size", 1))
            finally:
                REQUEST_ID.reset(token)
            return {"data": base64.b64encode(value).decode("ascii")}
        if xpath == "/" + RPC + ":cmis-write":
            try:
                data = base64.b64decode("".join(inputs["data"].split()), validate=True)
            except (binascii.Error, ValueError):
                raise CmisError("INVALID_RANGE") from None
            return {"status": self.service.write(*args, data).value}
        raise CmisError("UNSUPPORTED_ADDRESS")

    def operational(self, xpath, _, *, user=None, **details):
        actor = self.actor(user)
        entries = []
        for name in self.service.slots.by_name:
            info = self.service.get_info(actor, name)
            values = {"cmis-enabled": info.cmis_enabled}
            if info.cmis_version is not None:
                values["cmis-version"] = info.cmis_version
            entries.append({"name": name, CONTAINER: values})
        return {"ietf-interfaces:interfaces": {"interface": entries}}


def configured_service():
    mode = os.environ.get("CMIS_POC_BACKEND", "mock")
    if mode == "mock":
        return create_mock_service()
    if mode == "sonic":
        from integration.sonic.virtual_platform import create_sonic_service

        return create_sonic_service(
            os.environ["CMIS_VIRTUAL_ROOT"],
            use_config_db=os.environ.get("CMIS_VERIFY_CONFIG_DB") == "1",
        )
    raise ValueError(f"Unsupported CMIS_POC_BACKEND: {mode}")


def main(configure_test_subscriptions=None):
    import sysrepo

    logging.basicConfig(level=logging.INFO)
    service = configured_service()
    adapter = Adapter(service, probe_host=service.host is not None and os.environ.get("CMIS_DEMO_HOST_PROBE") == "1")
    finished = Event()
    signal.signal(signal.SIGTERM, lambda *_: finished.set())
    signal.signal(signal.SIGINT, lambda *_: finished.set())

    def handle(callback):
        def wrapped(*args, **kwargs):
            try:
                return callback(*args, **kwargs)
            except CmisError as error:
                LOG.warning("CMIS denied request: %s", error.reason)
                if error.reason == "FORBIDDEN":
                    raise sysrepo.SysrepoUnauthorizedError(error.reason) from None
                raise sysrepo.SysrepoValidationFailedError(error.reason) from None
        # sysrepo-python checks callback signatures.
        from functools import update_wrapper
        return update_wrapper(wrapped, callback)

    with sysrepo.SysrepoConnection() as connection, connection.start_session("running") as session:
        running = session.get_data(INTERFACES)
        startup = adapter.policies(running)
        if any(policy.write_pages for policy in startup.values()):
            raise RuntimeError("Clear retained write allowlists before starting CMIS control")
        records = running.get("interfaces", running.get("ietf-interfaces:interfaces", {}))
        if service.host is None and set(startup) - {row["name"] for row in records.get("interface", [])}:
            raise RuntimeError("The datastore is missing SONiC interface names")
        admin = Actor("bootstrap", "admin")
        for name, policy in startup.items():
            adapter.service.set_policy(admin, name, policy)
        # Mark the pre-provisioned parent interface list as in use in operational.
        session.subscribe_module_change(
            "ietf-interfaces", INTERFACES,
            lambda event, req_id, changes, private_data: None, done_only=True,
        )
        session.subscribe_module_change_unsafe(
            "ietf-interfaces", INTERFACES + "/" + CONTAINER, handle(adapter.change),
            priority=1,
        )
        if configure_test_subscriptions is not None:
            configure_test_subscriptions(session, adapter)
        session.subscribe_oper_data_request(
            "ietf-interfaces", INTERFACES + "/" + CONTAINER,
            handle(adapter.operational), extra_info=True,
        )
        for rpc in ("cmis-read", "cmis-write"):
            session.subscribe_rpc_call(
                "/" + RPC + ":" + rpc, handle(adapter.rpc), extra_info=True, strict=True,
            )
        LOG.info("CMIS subscriptions ready backend=%s", type(service.backend).__name__)
        if service.host is not None:
            finished.wait()
        else:
            with connection.start_session("running") as recovery:
                while not finished.wait(1):
                    try:
                        adapter.reconcile(recovery, admin)
                    except (sysrepo.SysrepoError, CmisError) as error:
                        LOG.warning("CMIS reconciliation pending: %s", error)


if __name__ == "__main__":
    main()
