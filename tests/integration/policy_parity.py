"""Check policy transactions, write guards and audit records over both protocols."""

import base64
from contextlib import ExitStack, contextmanager
from functools import partial
import http.client
import json
import logging
import os
from pathlib import Path
import re
import ssl
import sys
from time import sleep
from unittest.mock import patch
from xml.etree import ElementTree as ET

from examples.netconf_demo import CONTROL, IF, NC, RPC, check, element

DEFAULT = "default-policy"
READ = "remote-read-allowed-pages"
WRITE = "remote-write-allowed-pages"
PORTS = ("Ethernet0", "Ethernet4")
ALIAS = "Ethernet1"


def interface_tree(contents, ports=("Ethernet0",)):
    entries = "".join(f"<interface><name>{name}</name>{contents(name) if callable(contents) else contents}</interface>"
                      for name in ports)
    return f'<interfaces xmlns="{IF}">{entries}</interfaces>'


def serve(mode, marker):
    from integration.sonic import emulator_server

    emulator_server.require_container_isolation()
    with ExitStack() as stack:
        if os.environ.get("CMIS_TEST_MULTI_PORT") == "1":
            fixture = partial(emulator_server.EmulatorFixture, {PORTS[0]: 1, ALIAS: 1, PORTS[1]: 2})
            stack.enter_context(patch.object(emulator_server, "EmulatorFixture", fixture))
        run_fault_server(emulator_server, mode, marker)


def run_fault_server(emulator_server, mode, marker):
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


def netconf_session(stack, user, key):
    from ncclient import manager

    return stack.enter_context(manager.connect(host="127.0.0.1", port=830, hostkey_verify=True,
                                               allow_agent=False, look_for_keys=False, timeout=10,
                                               username=user, key_filename=key))


def expect_netconf(action, rejected, error=None):
    from ncclient.operations import RPCError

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


def netconf_operator_rpc(operator):
    from ncclient.xml_ import to_ele

    def rpc(bank, data=None, *, denied=False, page=176, offset=128, error=None, port="Ethernet0"):
        operation = "read" if data is None else "write"
        body = "<size>2</size>" if data is None else f"<data>{data}</data>"
        query = (f'<cmis-{operation} xmlns="{RPC}"><interface-name>{port}</interface-name>'
                 f"<page>{page}</page><bank>{bank}</bank><offset>{offset}</offset>{body}</cmis-{operation}>")
        reply = expect_netconf(lambda: operator.dispatch(to_ele(query)), denied or error is not None, error)
        if reply is None:
            return None
        fields = ("data",) if data is None else ("status", "post-write-value")
        return {name: value for name in fields if (value := element(reply, RPC, name)) is not None}

    return rpc


def netconf_client(stack, admin_key, operator_key):
    admin = netconf_session(stack, "cmis-admin", admin_key)
    operator = netconf_session(stack, "cmis-operator", operator_key)

    def edit(leaf, value, *, abort=False, port="Ethernet0", also=(), denied=False, page_overrides=None):
        def node(name):
            if leaf == DEFAULT:
                body = f"<{leaf}>{value}</{leaf}>"
            else:
                page = (page_overrides or {}).get(name, 176)
                delete = f' xmlns:nc="{NC}" nc:operation="delete"' if value is None else ""
                body = f"<{leaf}{delete}><page-num>{page}</page-num></{leaf}>"
            return f'<cmis-control xmlns="{CONTROL}">{body}</cmis-control>'

        config = f'<config xmlns="{NC}">{interface_tree(node, (port, *also))}</config>'
        expect_netconf(lambda: admin.edit_config(target="running", config=config), abort or denied)

    def policy(port="Ethernet0"):
        tree = ET.fromstring(admin.get_config("running", ("subtree", interface_tree("", (port,)))).xml)

        def pages(leaf):
            return tuple(int(row.findtext(f"{{{CONTROL}}}page-num")) for row in tree.iter(f"{{{CONTROL}}}{leaf}"))

        return element(tree, CONTROL, DEFAULT) or "read-only", pages(READ), pages(WRITE)

    def register(bank, data, *, create=False, denied=False):
        delete = f' xmlns:nc="{NC}" nc:operation="delete"' if data is None else ""
        value = "" if data is None else f"<value><offset>128</offset><size>2</size><value-data>{data}</value-data></value>"
        node = (f'<cmis-control xmlns="{CONTROL}"><cmis-page{delete}><page-num>176</page-num>'
                f"<bank>{bank}</bank>{value}</cmis-page></cmis-control>")
        config = f'<config xmlns="{NC}">{interface_tree(node)}</config>'
        expect_netconf(lambda: operator.edit_config(target="running", config=config), denied)

    def register_data(bank, *, missing=False):
        tree = ET.fromstring(operator.get_config("running", ("subtree", interface_tree(""))).xml)
        for page in tree.iter(f"{{{CONTROL}}}cmis-page"):
            if page.findtext(f"{{{CONTROL}}}bank") == str(bank):
                check(missing, False)
                return element(page, CONTROL, "value-data")
        return None

    return edit, policy, netconf_operator_rpc(operator), register, register_data


def restconf_client(stack, cert):
    session = http.client.HTTPSConnection("127.0.0.1", 8443, timeout=6,
                                          context=ssl.create_default_context(cafile=cert))
    stack.callback(session.close)
    def control(port):
        return f"/restconf/data/ietf-interfaces:interfaces/interface={port}/ietf-cmis-control:cmis-control"

    root = control("Ethernet0")
    credentials = {"admin": os.environ["CMIS_TEST_REST_ADMIN"], "operator": os.environ["CMIS_TEST_REST_OPERATOR"]}

    def request(method, path, expected, role, body=None, *, error_tag=None, allow_rate_limit=False):
        auth = base64.b64encode(credentials[role].encode()).decode("ascii")
        media = "application/yang-data+json"
        session.request(method, path, None if body is None else json.dumps(body),
                        {"Authorization": f"Basic {auth}", "Accept": media, "Content-Type": media})
        with session.getresponse() as response:
            payload = response.read()
            if allow_rate_limit and response.status == 503 and b"RATE_LIMIT" in payload:
                return None
            if response.status != expected:
                raise AssertionError(f"{method} {path}: expected {expected}, got {response.status}: {payload!r}")
        if error_tag is not None:
            error, = json.loads(payload)["ietf-restconf:errors"]["error"]
            check(error["error-tag"], error_tag)
        return json.loads(payload) if payload and expected < 300 else None

    def edit(leaf, value, *, abort=False, port="Ethernet0", denied=False, status=None):
        path = f"{control(port)}/{leaf}" + ("" if leaf == DEFAULT else "=176")
        body = value if leaf == DEFAULT else [{"page-num": 176}]
        failure = status or (409 if abort else 403 if denied else None)
        if value is None:
            request("DELETE", path, failure or 204, "admin")
        else:
            request("PUT", path, failure or (204 if leaf == DEFAULT else 201), "admin",
                    {f"ietf-cmis-control:{leaf}": body})

    def policy(port="Ethernet0"):
        result = request("GET", f"{control(port)}?content=config", 200, "admin")["ietf-cmis-control:cmis-control"]
        pages = tuple(tuple(row["page-num"] for row in result[leaf]) for leaf in (READ, WRITE))
        return result[DEFAULT], *pages

    def rpc(bank, data=None, *, denied=False, page=176, offset=128, error=None, port="Ethernet0",
            allow_rate_limit=False):
        operation = "read" if data is None else "write"
        inputs = {"interface-name": port, "page": page, "bank": bank, "offset": offset}
        inputs.update({"size": 2} if data is None else {"data": data})
        status, tag = error if error is not None else (403 if denied else 200, None)
        result = request("POST", f"/restconf/operations/ietf-cmis-control-rpc:cmis-{operation}",
                         status, "operator", {"ietf-cmis-control-rpc:input": inputs}, error_tag=tag,
                         allow_rate_limit=allow_rate_limit)
        return None if result is None else result["ietf-cmis-control-rpc:output"]

    def register(bank, data, *, create=False, denied=False, status=None):
        page = f"{root}/cmis-page=176,{bank}"
        if data is None:
            request("DELETE", page, 204, "operator")
        elif create:
            body = {"ietf-cmis-control:cmis-page": [{"page-num": 176, "bank": bank, "value": [
                {"offset": 128, "size": 2, "value-data": data}]}]}
            request("PUT", page, status or (403 if denied else 201), "operator", body)
        else:
            request("PATCH", f"{page}/value=128/value-data", status or (403 if denied else 204), "operator",
                    {"ietf-cmis-control:value-data": data})

    def register_data(bank, *, missing=False):
        result = request("GET", f"{root}/cmis-page=176,{bank}/value=128/value-data?content=config",
                         404 if missing else 200, "operator")
        return None if missing else result["ietf-cmis-control:value-data"]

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


def verify_multiport(client, marker, log, mode):
    edit, policy, rpc, *_ = client
    first, second = PORTS
    defaults = ("AAE=", "AAE=")
    modified = {first: ("AQM=", "AQc="), second: ("Agg=", "Agk=")}
    additional = {"also": (second,)} if mode == "netconf" else {}

    def calls():
        return log.read_text().count("Platform API write request=")

    def grant(port, expected):
        check(policy(port), ("read-only", (), (176,) if expected else ()))

    def values(port, expected):
        check(tuple(rpc(bank, port=port)["data"] for bank in (0, 1)), expected)

    def abort(value):
        marker.write_text("abort", encoding="ascii")
        edit(WRITE, value, port=first, abort=True, **additional)
        check(marker.exists(), False)

    before = calls()
    abort(176)
    for port in PORTS:
        grant(port, False)
        values(port, defaults)
    check(calls() - before, 0)

    edit(WRITE, 176, port=first, **additional)
    if mode == "restconf":
        edit(WRITE, 176, port=second)
    for port, data in modified.items():
        grant(port, True)
        for bank, value in enumerate(data):
            check(rpc(bank, value, port=port), {"status": "success", "post-write-value": value})

    before = calls()
    edit(WRITE, 176, port=ALIAS, denied=True)
    grant(ALIAS, False)
    for bank in (0, 1):
        check(rpc(bank, "/w==", port=ALIAS), {"status": "not-permitted"})
    values(ALIAS, modified[first])
    values(second, modified[second])
    check(calls() - before, 0)
    print("Conflicting alias grant and writes rejected; the alias read the same slot")

    before = calls()
    abort(None)
    for port, data in modified.items():
        grant(port, True)
        values(port, data)
    check(calls() - before, 8 if mode == "netconf" else 4)
    print("Confirmed abort preserved both grants and all four values")

    edit(WRITE, None, port=first, **additional)
    grant(first, False)
    values(first, defaults)
    if mode == "restconf":
        grant(second, True)
        values(second, modified[second])
        edit(WRITE, None, port=second)
    grant(second, False)
    values(second, defaults)
    print("Committed return restored all four bank values")


def verify_wire_load(cert, log):
    from integration.sonic.emulator_server import require_container_isolation
    from revoke_under_load import report, verify_revoke_under_load

    require_container_isolation()

    @contextmanager
    def open_client():
        with ExitStack() as stack:
            _, _, rpc, *_ = restconf_client(stack, cert)

            def request(bank, write):
                output = rpc(bank, "AQc=" if write else None, allow_rate_limit=True)
                if output is None:
                    return "rate-limit"
                return output["status"] if write else "success"

            yield request

    with ExitStack() as stack:
        edit, policy, rpc, *_ = restconf_client(stack, cert)
        edit(WRITE, 176)
        for bank in (0, 1):
            check(rpc(bank, "AQM="), {"status": "success", "post-write-value": "AQM="})

        def calls():
            return log.read_text().count("Platform API write request=")

        writes_at_return = []

        def revoke():
            edit(WRITE, None)
            writes_at_return.append(calls())

        elapsed, by_bank = verify_revoke_under_load(open_client, revoke)
        check(writes_at_return, [calls()])
        check(policy(), ("read-only", (), ()))
        sleep(0.4)
        for bank in (0, 1):
            check(rpc(bank), {"data": "AAE="})
        report(elapsed, by_bank)
        print("HTTPS return restored both banks; zero Platform API writes after return")


if __name__ == "__main__":
    action, path, *arguments = sys.argv[1:]
    purpose, mode = action.split("-", 1)
    if purpose == "serve":
        del sys.argv[1:3]
        serve(mode, Path(path))
    elif action == "load-restconf":
        log, = arguments
        verify_wire_load(path, Path(log))
    else:
        connect = {"netconf": netconf_client, "restconf": restconf_client}[mode]
        with ExitStack() as stack:
            if purpose == "check":
                log, *connection = arguments
                verify(connect(stack, *connection), Path(path), Path(log))
            elif purpose == "multiport":
                log, *connection = arguments
                verify_multiport(connect(stack, *connection), Path(path), Path(log), mode)
            elif purpose == "guard":
                verify_guards(connect(stack, *arguments), Path(path), mode, arguments)
            elif purpose == "register":
                verify_registers(connect(stack, path, *arguments))
            else:
                raise SystemExit("Unknown test mode")
