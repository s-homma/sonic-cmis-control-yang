"""Credential-checked local RPC transport for translib."""

import argparse
import json
import logging
import os
import socket
import socketserver
import struct
from pathlib import Path
from time import time

from cmis_control import CmisError, Policy
from cmis_control.policy import uint8
from integration.sonic.virtual_platform import create_sonic_service
from integration.yang_server.adapter import Adapter, RPC
from .config_db import ConfigPolicies, DEFAULT, MODULE, READ_LIST, WRITE_LIST

MAX_MESSAGE = 8192


class Bridge(socketserver.UnixStreamServer):
    def __init__(self, path, service, peer_uid, config=None):
        if not hasattr(socket, "SO_PEERCRED"):
            raise RuntimeError("Linux SO_PEERCRED is required")
        self.adapter = Adapter(service)
        self.peer_uid = peer_uid
        self.config = config
        super().__init__(str(path), Request)

    def verify_request(self, request, address):
        _, uid, _ = struct.unpack("3i", request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        return uid == self.peer_uid

    def dispatch(self, message):
        if not isinstance(message, dict) or set(message) != {"user", "operation", "deadline_ms", "input"}:
            raise CmisError("INVALID_RANGE")
        deadline = message["deadline_ms"]
        if type(deadline) is not int or deadline <= int(time() * 1000):
            raise CmisError("TIMEOUT")
        if not isinstance(message["user"], str):
            raise CmisError("INVALID_RANGE")
        operation = message["operation"]
        if self.config is not None and self.config.unresolved:
            self.config.reconcile()
        if operation == "data":
            if self.config is None:
                raise CmisError("UNSUPPORTED_ADDRESS")
            return self.data(self.adapter.actor(message["user"]), message["input"])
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
        return self.adapter.rpc("/" + RPC + ":" + operation, inputs, "rpc", None, user=message["user"])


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
            if content != "config":
                info = self.adapter.service.get_info(actor, name)
                values["cmis-enabled"] = info.cmis_enabled
                if info.cmis_version is not None:
                    values["cmis-version"] = info.cmis_version
            return {MODULE + ":cmis-control": values}, 200
        if actor.role != "admin" or leaf == WRITE_LIST:
            raise CmisError("FORBIDDEN")
        if method not in ("PUT", "PATCH", "DELETE") or leaf not in (DEFAULT, READ_LIST):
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
            self.config.edit(actor, name, lambda prior: Policy(default, prior.read_pages))
        else:
            if not uint8(page) or (method != "DELETE" and (
                not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict)
                or set(value[0]) != {"page-num"} or not uint8(value[0]["page-num"])
                or value[0]["page-num"] != page
            )):
                raise CmisError("INVALID_RANGE")

            def transform(prior):
                if method in ("DELETE", "PATCH") and page not in prior.read_pages:
                    raise CmisError("NOT_FOUND")
                allowed = prior.read_pages - {page} if method == "DELETE" else prior.read_pages | {page}
                return Policy(prior.default_policy, allowed)

            prior = self.config.edit(actor, name, transform)
            if method == "PUT" and page not in prior.read_pages:
                return {}, 201
        return {}, 204


class Request(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        try:
            raw = self.rfile.readline(MAX_MESSAGE + 1)
            if not raw.endswith(b"\n") or len(raw) > MAX_MESSAGE:
                raise CmisError("INVALID_RANGE")
            output = self.server.dispatch(json.loads(raw))
            if isinstance(output, tuple):
                result = {"output": output[0], "status": output[1]}
            else:
                result = {"output": output}
        except (UnicodeError, json.JSONDecodeError):
            result = {"error": "INVALID_RANGE"}
        except CmisError as error:
            result = {"error": error.reason}
        except TimeoutError:
            return
        try:
            self.wfile.write(json.dumps(result).encode() + b"\n")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass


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
