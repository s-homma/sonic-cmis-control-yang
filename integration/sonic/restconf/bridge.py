"""Credential-checked local RPC transport for translib."""

import argparse
import json
import logging
import os
import select
import selectors
import socket
import socketserver
import struct
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from time import monotonic, time

from cmis_control import CmisError
from cmis_control.policy import uint8
from integration.sonic.virtual_platform import create_sonic_service
from integration.yang_server.adapter import Adapter, RPC
from integration.yang_server.register_data import register_address, register_page, register_row, register_value
from .config_db import ConfigPolicies, DEFAULT, MODULE, READ_LIST, WRITE_LIST

MAX_MESSAGE = 8192


class Bridge(socketserver.UnixStreamServer):
    request_queue_size = 4
    frame_timeout = 2

    def __init__(self, path, service, peer_uid, config=None):
        if not hasattr(socket, "SO_PEERCRED"):
            raise RuntimeError("Linux SO_PEERCRED is required")
        self.adapter = Adapter(service)
        self.peer_uid = peer_uid
        self.peer_pid = None
        self.config = config
        self.separate_management = False
        super().__init__(str(path), Request)

    @contextmanager
    def management_queue(self, path, group=None):
        self.separate_management = True
        self.frame_timeout = 0.25
        with ManagementListener(path, self) as management, selectors.DefaultSelector() as ready:
            if group is not None:
                os.chown(path, -1, group)
            ready.register(self, selectors.EVENT_READ)
            ready.register(management, selectors.EVENT_READ)
            def handle_ready():
                listeners = {key.fileobj for key, _ in ready.select()}
                # Complete at most one ordinary request before checking for waiting revocations.
                (management if management in listeners else self).handle_request()

            yield handle_ready

    def serve_with_management(self, path, group=None):
        with self.management_queue(path, group) as handle_ready:
            while True:
                handle_ready()

    def verify_request(self, request, address):
        pid, uid, _ = struct.unpack("iII", request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != self.peer_uid:
            return False
        if self.config is not None and self.config.writable and self.peer_pid not in (None, pid):
            self.config.suspend_grants()
            logging.warning("RESTCONF peer replaced, active controller grants suspended")
        self.peer_pid = pid
        return True

    def dispatch(self, message, *, check_connection=None, management=False):
        if not isinstance(message, dict) or set(message) != {"user", "operation", "deadline_ms", "input"}:
            raise CmisError("INVALID_RANGE")
        deadline = message["deadline_ms"]
        if type(deadline) is not int or deadline <= int(time() * 1000):
            raise CmisError("TIMEOUT")
        if not isinstance(message["user"], str):
            raise CmisError("INVALID_RANGE")
        operation = message["operation"]
        actor = self.adapter.actor(message["user"])
        if self.separate_management:
            inputs = message["input"]
            edit = ((operation, actor.role) in (("data", "admin"), ("register", "operator"))
                    and isinstance(inputs, dict) and inputs.get("method") in ("PUT", "PATCH", "DELETE"))
            if management != edit:
                raise CmisError("FORBIDDEN")
        if operation in ("cmis-read", "cmis-write") and actor.role != "operator":
            raise CmisError("FORBIDDEN")
        if self.config is not None and self.config.unresolved:
            self.config.reconcile()
        if operation == "data":
            if self.config is None:
                raise CmisError("UNSUPPORTED_ADDRESS")
            return self.data(actor, message["input"])
        if operation == "register":
            return self.register(actor, message["input"], check_connection=check_connection)
        if operation not in ("cmis-read", "cmis-write"):
            raise CmisError("UNSUPPORTED_ADDRESS")
        inputs = message["input"]
        required = {"interface-name", "page", "bank", "offset"}
        if operation == "cmis-write":
            required.add("data")
        allowed = required | ({"size"} if operation == "cmis-read" else set())
        if not isinstance(inputs, dict) or not required <= inputs.keys() <= allowed:
            raise CmisError("INVALID_RANGE")
        if not isinstance(message["user"], str) or not isinstance(inputs["interface-name"], str):
            raise CmisError("INVALID_RANGE")
        if operation == "cmis-write" and not isinstance(inputs["data"], str):
            raise CmisError("INVALID_RANGE")
        if self.config is not None and self.config.writable and operation == "cmis-write":
            self.config.require_synchronized(inputs["interface-name"])
        remaining = deadline / 1000 - time()
        if remaining <= 0:
            raise CmisError("TIMEOUT")
        return self.adapter.rpc("/" + RPC + ":" + operation, inputs, "rpc", None,
                                user=message["user"], json_wire=True,
                                deadline=self.adapter.service.clock() + remaining,
                                check_admission=check_connection)

    def suspend_after_response_loss(self, message, output):
        if self.config is None or not self.config.writable:
            return
        operation, inputs = message["operation"], message["input"]
        write = operation == "cmis-write" and output.get("status") == "success"
        edit = operation in {"data", "register"} and inputs["method"] in {"PUT", "PATCH", "DELETE"}
        if write or edit:
            slot = self.adapter.service.slots.resolve(inputs["interface-name"])
            self.adapter.service.inhibit(slot)
            logging.warning("RESTCONF bridge response lost after %s, suspended slot %d", operation, slot.number)

    def register(self, actor, inputs, *, check_connection=None):
        if self.config is None or not self.config.writable:
            raise CmisError("UNSUPPORTED_ADDRESS")
        if not isinstance(inputs, dict) or set(inputs) != {
                "interface-name", "method", "part", "page", "bank", "offset", "content", "payload"}:
            raise CmisError("INVALID_RANGE")
        name, part, method = inputs["interface-name"], inputs["part"], inputs["method"]
        self.adapter.service.slots.resolve(name)
        if part not in ("cmis-page", "value", "value-data"):
            raise CmisError("UNSUPPORTED_ADDRESS")
        address = register_address(inputs["page"], inputs["bank"], inputs["offset"])
        if method == "GET":
            if inputs["content"] not in ("", "all", "config"):
                raise CmisError("UNSUPPORTED_ADDRESS")
            data = self.config.read_registers(name).get(address)
            if data is None:
                raise CmisError("NOT_FOUND")
            if part == "cmis-page":
                body = [register_page(address, data)]
            else:
                row = register_row(address, data)
                body = [row] if part == "value" else row["value-data"]
            return {f"{MODULE}:{part}": body}, 200
        if actor.role != "operator":
            raise CmisError("FORBIDDEN")
        if method == "DELETE" and part != "value-data":
            self.config.edit_register(actor, name, address, None, check_connection=check_connection)
            return {}, 204
        if method not in ("PUT", "PATCH"):
            raise CmisError("UNSUPPORTED_ADDRESS")
        payload = inputs["payload"]
        if not isinstance(payload, dict) or set(payload) not in ({part}, {f"{MODULE}:{part}"}):
            raise CmisError("INVALID_RANGE")
        value = next(iter(payload.values()))
        if part == "cmis-page":
            if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
                raise CmisError("INVALID_RANGE")
            page = value[0]
            if (set(page) != {"page-num", "bank", "value"} or not uint8(page["page-num"])
                    or not uint8(page["bank"]) or (page["page-num"], page["bank"]) != (address.page, address.bank)):
                raise CmisError("INVALID_RANGE")
            value = page["value"]
        if part != "value-data":
            if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
                raise CmisError("INVALID_RANGE")
            row = value[0]
            if (set(row) != {"offset", "size", "value-data"} or not uint8(row["offset"])
                    or not uint8(row["size"]) or (row["offset"], row["size"]) != (address.offset, address.size)):
                raise CmisError("INVALID_RANGE")
            value = row["value-data"]
        data = register_value(address, value)
        previous = self.config.edit_register(actor, name, address, data, check_connection=check_connection,
                                             require_existing=part != "cmis-page" or method == "PATCH")
        return {}, (201 if previous is None else 204)


    def data(self, actor, inputs):
        if not isinstance(inputs, dict) or set(inputs) != {"interface-name", "method", "leaf", "page", "payload", "content"}:
            raise CmisError("INVALID_RANGE")
        name, leaf, page = inputs["interface-name"], inputs["leaf"], inputs["page"]
        method, payload, content = inputs["method"], inputs["payload"], inputs["content"]
        self.adapter.service.slots.resolve(name)
        if method == "GET":
            if leaf or content not in ("", "all", "config", "non-config"):
                raise CmisError("UNSUPPORTED_ADDRESS")
            values = {}
            if content != "non-config":
                policy = self.config.read(name)
                values = {DEFAULT: policy.default_policy,
                          READ_LIST: [{"page-num": allowed} for allowed in sorted(policy.read_pages)]}
                if self.config.writable:
                    values[WRITE_LIST] = [{"page-num": allowed} for allowed in sorted(policy.write_pages)]
            if content != "config":
                info = self.adapter.service.get_info(actor, name)
                values["cmis-enabled"] = info.cmis_enabled
                if info.cmis_version is not None:
                    values["cmis-version"] = info.cmis_version
            return {MODULE + ":cmis-control": values}, 200
        if actor.role != "admin" or (leaf == WRITE_LIST and not self.config.writable):
            raise CmisError("FORBIDDEN")
        if method not in ("PUT", "PATCH", "DELETE") or leaf not in (DEFAULT, READ_LIST, WRITE_LIST):
            raise CmisError("UNSUPPORTED_ADDRESS")
        if method != "DELETE":
            if not isinstance(payload, dict) or len(payload) != 1:
                raise CmisError("INVALID_RANGE")
            key, value = next(iter(payload.items()))
            if key not in (leaf, MODULE + ":" + leaf):
                raise CmisError("INVALID_RANGE")
        if leaf == DEFAULT:
            if page is not None:
                raise CmisError("INVALID_RANGE")
            default = "read-only" if method == "DELETE" else value
            self.config.edit(actor, name, lambda prior: replace(prior, default_policy=default))
        else:
            if not uint8(page) or (method != "DELETE" and (
                not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict)
                or set(value[0]) != {"page-num"} or not uint8(value[0]["page-num"])
                or value[0]["page-num"] != page
            )):
                raise CmisError("INVALID_RANGE")

            field = "write_pages" if leaf == WRITE_LIST else "read_pages"

            def transform(prior):
                allowed = getattr(prior, field)
                if method in ("DELETE", "PATCH") and page not in allowed:
                    raise CmisError("NOT_FOUND")
                updated = allowed - {page} if method == "DELETE" else allowed | {page}
                return replace(prior, **{field: updated})

            prior = self.config.edit(actor, name, transform)
            if method == "PUT" and page not in getattr(prior, field):
                return {}, 201
        return {}, 204


class ManagementListener(socketserver.UnixStreamServer):
    """Give authenticated configuration edits an independent receive queue."""

    request_queue_size = 4
    frame_timeout = 2

    def __init__(self, path, bridge):
        self.bridge = bridge
        super().__init__(str(path), Request)

    def verify_request(self, request, address):
        return self.bridge.verify_request(request, address)

    def dispatch(self, message, *, check_connection=None):
        return self.bridge.dispatch(message, check_connection=check_connection, management=True)

    def suspend_after_response_loss(self, message, output):
        self.bridge.suspend_after_response_loss(message, output)


def unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CmisError("INVALID_RANGE")
        obj[key] = value
    return obj


class Request(socketserver.StreamRequestHandler):
    def require_connection(self):
        poller = select.poll()
        # POLLHUP detects a closed peer while allowing it to finish sending and wait for the reply.
        try:
            poller.register(self.request, select.POLLHUP | select.POLLERR)
            if not poller.poll(0):
                return
        except (OSError, ValueError):
            pass
        raise CmisError("IO_FAILURE")

    def handle(self):
        output = None
        try:
            raw = bytearray()
            deadline = monotonic() + self.server.frame_timeout
            while not raw.endswith(b"\n"):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return
                self.request.settimeout(remaining)
                packet = self.request.recv(MAX_MESSAGE + 1 - len(raw))
                raw.extend(packet)
                if not packet or len(raw) > MAX_MESSAGE:
                    raise CmisError("INVALID_RANGE")
            message = json.loads(raw, object_pairs_hook=unique_json_object)
            self.require_connection()
            output = self.server.dispatch(message, check_connection=self.require_connection)
            if isinstance(output, tuple):
                result = {"output": output[0], "status": output[1]}
            else:
                result = {"output": output}
        except (ValueError, RecursionError):
            result = {"error": "INVALID_RANGE"}
        except CmisError as error:
            result = {"error": error.reason}
        except (ConnectionResetError, TimeoutError):
            return
        try:
            self.request.settimeout(1)
            self.wfile.write(json.dumps(result).encode() + b"\n")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            if output is not None:
                self.server.suspend_after_response_loss(message, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--peer-uid", required=True, type=int)
    parser.add_argument("--virtual-root", required=True, type=Path)
    parser.add_argument("--verify-config-db", action="store_true")
    parser.add_argument("--config-db-socket", type=Path,
                        help="Enable policy integration with the isolated single-ASIC CONFIG_DB")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    service = create_sonic_service(args.virtual_root, use_config_db=args.verify_config_db)
    config = None
    if args.config_db_socket is not None:
        from redis import Redis

        # The selected SONiC single-ASIC CONFIG_DB uses Redis database 4.
        db = Redis(unix_socket_path=os.fspath(args.config_db_socket), db=4,
                   decode_responses=True, socket_timeout=1)
        config = ConfigPolicies(service, db)
    os.umask(0o117)
    with Bridge(args.socket, service, args.peer_uid, config) as server:
        try:
            server.serve_forever()
        finally:
            args.socket.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
