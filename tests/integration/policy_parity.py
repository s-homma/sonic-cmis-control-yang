"""Check policy transactions, write guards and audit records over both protocols."""

import base64
from contextlib import ExitStack
from functools import partial
import http.client
import json
import logging
import os
from pathlib import Path
import re
import ssl
import sys
from unittest.mock import patch
from xml.etree import ElementTree as ET

from examples.netconf_demo import CONTROL, IF, NC, RPC, check, element

DEFAULT = "default-policy"
READ = "remote-read-allowed-pages"
WRITE = "remote-write-allowed-pages"
INTERFACE = f'<interfaces xmlns="{IF}"><interface><name>Ethernet0</name>{{}}</interface></interfaces>'


def serve(mode, marker):
    from integration.sonic import emulator_server

    emulator_server.require_container_isolation()
    if mode == "netconf":
        from integration.yang_server import adapter
        from integration.yang_server.failure_harness import configure

        os.environ["CMIS_TEST_FAULT_FILE"] = str(marker)
        run_adapter = partial(adapter.main, configure_test_subscriptions=configure)
        with patch.object(adapter, "main", run_adapter):
            emulator_server.main()
        return

    from redis import Redis
    from redis.client import Pipeline
    from redis.exceptions import WatchError

    from integration.sonic.restconf.config_db import ConfigPolicies

    key = ConfigPolicies.key("Ethernet0")
    execute = Pipeline.execute

    def reject_exec(pipeline, *args, **kwargs):
        if not marker.is_file() or not any(command[0][:2] == ("HSET", key)
                                           for command in pipeline.command_stack):
            return execute(pipeline, *args, **kwargs)
        marker.unlink()
        # Invalidate the active WATCH while leaving the stored policy exactly as it was.
        with Redis(unix_socket_path="/run/redis/redis.sock", db=4, socket_timeout=1) as db:
            with db.pipeline() as change:
                change.hset(key, "test-conflict", "1")
                change.hdel(key, "test-conflict")
                change.execute()
        try:
            execute(pipeline, *args, **kwargs)
        except WatchError:
            logging.info("Test policy EXEC rejected by Redis WATCH")
            raise
        raise AssertionError("Redis accepted the watched edit")

    with patch.object(Pipeline, "execute", reject_exec):
        emulator_server.main()


def netconf_client(stack, admin_key, operator_key):
    from ncclient import manager
    from ncclient.operations import RPCError
    from ncclient.xml_ import to_ele

    common = dict(host="127.0.0.1", port=830, hostkey_verify=True, allow_agent=False,
                  look_for_keys=False, timeout=10)
    admin = stack.enter_context(manager.connect(username="cmis-admin", key_filename=admin_key, **common))
    operator = stack.enter_context(manager.connect(username="cmis-operator", key_filename=operator_key, **common))

    def expect(action, rejected, error=None):
        try:
            reply = action()
        except RPCError as reply:
            if rejected:
                if error is not None:
                    check((reply.type, reply.tag), error)
                return None
            raise
        check(rejected, False)
        return ET.fromstring(reply.xml)

    def edit(leaf, value, *, abort=False):
        if leaf == DEFAULT:
            body = f"<{leaf}>{value}</{leaf}>"
        else:
            delete = f' xmlns:nc="{NC}" nc:operation="delete"' if value is None else ""
            body = f"<{leaf}{delete}><page-num>176</page-num></{leaf}>"
        node = f'<cmis-control xmlns="{CONTROL}">{body}</cmis-control>'
        config = f'<config xmlns="{NC}">{INTERFACE.format(node)}</config>'
        expect(lambda: admin.edit_config(target="running", config=config), abort)

    def policy():
        tree = ET.fromstring(admin.get_config("running", ("subtree", INTERFACE.format(""))).xml)

        def pages(leaf):
            return tuple(int(row.findtext(f"{{{CONTROL}}}page-num")) for row in tree.iter(f"{{{CONTROL}}}{leaf}"))

        return element(tree, CONTROL, DEFAULT) or "read-only", pages(READ), pages(WRITE)

    def rpc(bank, data=None, *, denied=False, page=176, offset=128, error=None):
        operation = "read" if data is None else "write"
        body = "<size>2</size>" if data is None else f"<data>{data}</data>"
        query = (f'<cmis-{operation} xmlns="{RPC}"><interface-name>Ethernet0</interface-name>'
                 f"<page>{page}</page><bank>{bank}</bank><offset>{offset}</offset>{body}</cmis-{operation}>")
        reply = expect(lambda: operator.dispatch(to_ele(query)), denied or error is not None, error)
        if reply is None:
            return None
        fields = ("data",) if data is None else ("status", "post-write-value")
        return {name: value for name in fields if (value := element(reply, RPC, name)) is not None}

    def register(bank, data, *, create=False, denied=False):
        delete = f' xmlns:nc="{NC}" nc:operation="delete"' if data is None else ""
        value = "" if data is None else f"<value><offset>128</offset><size>2</size><value-data>{data}</value-data></value>"
        node = (f'<cmis-control xmlns="{CONTROL}"><cmis-page{delete}><page-num>176</page-num>'
                f"<bank>{bank}</bank>{value}</cmis-page></cmis-control>")
        config = f'<config xmlns="{NC}">{INTERFACE.format(node)}</config>'
        expect(lambda: operator.edit_config(target="running", config=config), denied)

    def register_data(bank):
        tree = ET.fromstring(operator.get_config("running", ("subtree", INTERFACE.format(""))).xml)
        for page in tree.iter(f"{{{CONTROL}}}cmis-page"):
            if page.findtext(f"{{{CONTROL}}}bank") == str(bank):
                return element(page, CONTROL, "value-data")
        return None

    return edit, policy, rpc, register, register_data


def restconf_client(stack, cert):
    session = http.client.HTTPSConnection("127.0.0.1", 8443, timeout=6,
                                          context=ssl.create_default_context(cafile=cert))
    stack.callback(session.close)
    root = "/restconf/data/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control"
    credentials = {"admin": os.environ["CMIS_TEST_REST_ADMIN"], "operator": os.environ["CMIS_TEST_REST_OPERATOR"]}

    def request(method, path, expected, role, body=None, *, error_tag=None):
        auth = base64.b64encode(credentials[role].encode()).decode("ascii")
        media = "application/yang-data+json"
        session.request(method, path, None if body is None else json.dumps(body),
                        {"Authorization": f"Basic {auth}", "Accept": media, "Content-Type": media})
        with session.getresponse() as response:
            payload = response.read()
            if response.status != expected:
                raise AssertionError(f"{method} {path}: expected {expected}, got {response.status}: {payload!r}")
        if error_tag is not None:
            error, = json.loads(payload)["ietf-restconf:errors"]["error"]
            check(error["error-tag"], error_tag)
        return json.loads(payload) if payload and expected < 300 else None

    def edit(leaf, value, *, abort=False):
        path = f"{root}/{leaf}" + ("" if leaf == DEFAULT else "=176")
        body = value if leaf == DEFAULT else [{"page-num": 176}]
        if value is None:
            request("DELETE", path, 409 if abort else 204, "admin")
        else:
            request("PUT", path, 409 if abort else (204 if leaf == DEFAULT else 201), "admin",
                    {f"ietf-cmis-control:{leaf}": body})

    def policy():
        result = request("GET", f"{root}?content=config", 200, "admin")["ietf-cmis-control:cmis-control"]
        pages = tuple(tuple(row["page-num"] for row in result[leaf]) for leaf in (READ, WRITE))
        return result[DEFAULT], *pages

    def rpc(bank, data=None, *, denied=False, page=176, offset=128, error=None):
        operation = "read" if data is None else "write"
        inputs = {"interface-name": "Ethernet0", "page": page, "bank": bank, "offset": offset}
        inputs.update({"size": 2} if data is None else {"data": data})
        status, tag = error if error is not None else (403 if denied else 200, None)
        result = request("POST", f"/restconf/operations/ietf-cmis-control-rpc:cmis-{operation}",
                         status, "operator", {"ietf-cmis-control-rpc:input": inputs}, error_tag=tag)
        return None if result is None else result["ietf-cmis-control-rpc:output"]

    def register(bank, data, *, create=False, denied=False):
        page = f"{root}/cmis-page=176,{bank}"
        if data is None:
            request("DELETE", page, 204, "operator")
        elif create:
            body = {"ietf-cmis-control:cmis-page": [{"page-num": 176, "bank": bank, "value": [
                {"offset": 128, "size": 2, "value-data": data}]}]}
            request("PUT", page, 403 if denied else 201, "operator", body)
        else:
            request("PATCH", f"{page}/value=128/value-data", 403 if denied else 204, "operator",
                    {"ietf-cmis-control:value-data": data})

    def register_data(bank):
        result = request("GET", f"{root}/cmis-page=176,{bank}/value=128/value-data?content=config", 200, "operator")
        return result["ietf-cmis-control:value-data"]

    return edit, policy, rpc, register, register_data


def verify(client, marker, log):
    edit, policy, rpc, *_ = client
    defaults, modified = ("AAE=", "AAE="), ("AQM=", "AQc=")

    def values():
        return tuple(rpc(bank)["data"] for bank in (0, 1))

    def writes(permitted):
        for bank, data in enumerate(modified):
            expected = {"status": "success", "post-write-value": data} if permitted else {"status": "not-permitted"}
            check(rpc(bank, data), expected)

    def calls():
        return log.read_text().count("Platform API write request=")

    def abort_edit(value):
        marker.write_text("abort", encoding="ascii")
        edit(WRITE, value, abort=True)
        check(marker.exists(), False)

    check(policy(), ("read-only", (), ()))
    check(values(), defaults)
    edit(DEFAULT, "disabled")
    rpc(0, denied=True)
    edit(READ, 176)
    check(policy(), ("disabled", (176,), ()))
    check(values(), defaults)

    before = calls()
    abort_edit(176)
    check(policy(), ("disabled", (176,), ()))
    writes(False)
    check(values(), defaults)
    check(calls() - before, 0)
    print("Abort add: committed policy and both banks unchanged, write denied, 0 Platform API writes")

    before = calls()
    edit(WRITE, 176)
    edit(READ, None)
    check(policy(), ("disabled", (), (176,)))
    check(calls() - before, 0)
    writes(True)
    check(values(), modified)
    print("Commit add: write grant takes precedence over disabled, both banks verified")

    before = calls()
    abort_edit(None)
    check(policy(), ("disabled", (), (176,)))
    check(values(), modified)
    check(calls() - before, 4)
    writes(True)
    print("Abort remove: original grant and both modified banks restored, 4 Platform API writes")

    before = calls()
    edit(WRITE, None)
    check(policy(), ("disabled", (), ()))
    writes(False)
    rpc(1, denied=True)
    edit(DEFAULT, "read-only")
    check(policy(), ("read-only", (), ()))
    check(values(), defaults)
    check(calls() - before, 2)
    print("Commit remove: grant revoked, both host defaults restored, 2 Platform API writes")


def verify_guards(client, log, mode, connection):
    edit, policy, rpc, *_ = client
    start = log.stat().st_size
    protected = (
        (0, 0, 1, "qQ==", "not-permitted", "FORBIDDEN"),
        (1, 0, 142, "qQ==", "not-permitted", "FORBIDDEN"),
        (159, 0, 128, "qQ==", "invalid-params", "UNSUPPORTED_ADDRESS"),
        (176, 2, 128, "qQ==", "invalid-params", "UNSUPPORTED_ADDRESS"),
        (176, 0, 129, "qY4=", "not-permitted", "FORBIDDEN"),
        (176, 1, 130, "qQ==", "not-permitted", "FORBIDDEN"),
        (176, 1, 255, "qY4=", "invalid-params", "INVALID_RANGE"),
    )

    def log_since_start():
        with log.open("rb") as stream:
            stream.seek(start)
            return stream.read().decode()

    check(rpc(0, "qY4="), {"status": "not-permitted"})
    edit(WRITE, 176)
    for page, bank, offset, data, status, _ in protected:
        check(rpc(bank, data, page=page, offset=offset), {"status": status})
    check(log_since_start().count("Platform API write request="), 0)
    error = ("application", "operation-failed") if mode == "netconf" else (400, "invalid-value")
    rpc(2, error=error)
    print(f"{mode}: unsupported bank read returned {error}")

    for bank in (0, 1):
        for offset, data in ((128, "qQ=="), (129, "jg==")):
            check(rpc(bank, data, offset=offset), {"status": "success", "post-write-value": data})
        check(rpc(bank), {"data": "qY4="})

    observed = log_since_start()
    records = [json.loads(line.split("CMIS audit ", 1)[1])
               for line in observed.splitlines() if "CMIS audit " in line]
    writes = [record for record in records if record["operation"] == "write"]
    read_errors = [record for record in records if record["operation"] == "read" and record["reason"] != "OK"]
    expected_reasons = ["FORBIDDEN", *(row[-1] for row in protected), *(["OK"] * 4)]
    check([record["reason"] for record in writes], expected_reasons)
    guarded = writes[1:1 + len(protected)]
    check([(row["page"], row["bank"], row["offset"]) for row in guarded], [row[:3] for row in protected])
    check([(row["bank"], row["reason"]) for row in read_errors], [(2, "UNSUPPORTED_ADDRESS")])
    requests = [record["request_id"] for record in writes + read_errors]
    check(len(set(requests)), len(requests))
    check(all(re.fullmatch(r"[0-9a-f]{32}", value) for value in requests), True)
    upstream = re.findall(r"Platform API write request=([0-9a-f]+) slot=1 generation=1 linear=(\d+) size=(\d+)",
                          observed)
    successes = [record for record in writes if record["reason"] == "OK"]
    check(upstream, [(record["request_id"], str(offset), "1")
                     for record, offset in zip(successes, (22656, 22657, 55424, 55425))])
    for record in writes + read_errors:
        check((record["role"], record["interface"], record["slot"]), ("operator", "Ethernet0", 1))
        check(record["actor"], "cmis-operator")
        if record["reason"] == "INVALID_RANGE":
            check(record["insertion"], None)
        else:
            check(record["insertion"]["generation"], 1)
        check(record["revision"] >= 0 and record["elapsed"] >= 0, True)
        check(set(record).isdisjoint({"data", "post-write-value", "password", "payload"}), True)
    edit(WRITE, None)
    check(policy(), ("read-only", (), ()))
    check(tuple(rpc(bank)["data"] for bank in (0, 1)), ("AAE=", "AAE="))
    protected_strings = ["qQ==", "jg==", "qY4="]
    if mode == "netconf":
        frontend_logs = ("server.log",)
        for key in connection:
            protected_strings.extend(line for line in Path(key).read_text().splitlines() if not line.startswith("-"))
    else:
        frontend_logs = ("rest.log", "sshd.log")
        for name in ("CMIS_TEST_REST_ADMIN", "CMIS_TEST_REST_OPERATOR"):
            credentials = os.environ[name]
            protected_strings.extend((credentials.split(":", 1)[1], base64.b64encode(credentials.encode()).decode()))
    for path in (log, *(log.with_name(name) for name in frontend_logs)):
        contents = path.read_text()
        if any(value in contents for value in protected_strings):
            print(f"Test payload or authentication material appeared in {path.name}", file=sys.stderr)
            raise SystemExit(78)  # The launcher must skip dumping the logs on this failure.
    print("Eight denied writes made zero Platform API calls; four allowed writes matched the audit IDs")
    print("Both banks restored; test data and authentication material absent from checked logs")


def verify_registers(client):
    edit, _, rpc, register, register_data = client
    register(0, "AQM=", create=True, denied=True)
    edit(WRITE, 176)
    for bank in (0, 1):
        register(bank, "AQM=", create=True)
        check(register_data(bank), "AQM=")
        check(rpc(bank), {"data": "AQM="})
        register(bank, "AQc=")
        check(register_data(bank), "AQc=")
        check(rpc(bank), {"data": "AQc="})
    edit(WRITE, None)
    for bank in (0, 1):
        check(rpc(bank), {"data": "AAE="})
        register(bank, "AQM=", denied=True)
        register(bank, None)
    print("Datastore edits reached both virtual banks; revocation restored both defaults and denied further edits")


if __name__ == "__main__":
    action, path, *arguments = sys.argv[1:]
    purpose, mode = action.split("-", 1)
    if purpose == "serve":
        del sys.argv[1:3]
        serve(mode, Path(path))
    else:
        connect = {"netconf": netconf_client, "restconf": restconf_client}[mode]
        with ExitStack() as stack:
            if purpose == "check":
                log, *connection = arguments
                verify(connect(stack, *connection), Path(path), Path(log))
            elif purpose == "guard":
                verify_guards(connect(stack, *arguments), Path(path), mode, arguments)
            elif purpose == "register":
                verify_registers(connect(stack, path, *arguments))
            else:
                raise SystemExit("Unknown test mode")
