import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from cmis_control import Actor, CmisError, Policy, WriteStatus
from cmis_control.transactions import PolicyTransactions
from integration.sonic.fixture import initialize, replace
from integration.sonic.virtual_platform import VirtualPlatform, create_sonic_service


@unittest.skipUnless(importlib.util.find_spec("sonic_platform_base"), "requires pinned SONiC packages")
class SonicPlatformTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "eeproms"
        initialize(self.root, {"Ethernet0": 1, "Ethernet1": 1, "Ethernet4": 2})
        self.service = create_sonic_service(self.root)
        self.operator = Actor("controller", "operator")
        self.admin = Actor("admin", "admin")
        self.transactions = PolicyTransactions(self.service)

    def read(self, bank=0, interface="Ethernet0"):
        return self.service.read(self.operator, interface, 0xB0, bank, 128, 4)

    def test_native_api_read_and_mapping(self):
        sfp = self.service.backend.platform.get_sfp(1)
        self.assertIn("SfpOptoeBase", {cls.__name__ for cls in type(sfp).__mro__})
        info = self.service.get_info(self.operator, "Ethernet0")
        self.assertTrue(info.cmis_enabled)
        self.assertEqual(info.cmis_version, "5.0")
        with patch.object(sfp, "read_eeprom", wraps=sfp.read_eeprom) as read, \
                patch.object(sfp, "write_eeprom", wraps=sfp.write_eeprom) as write:
            self.assertEqual(self.read(), b"\x00\x01\x00\x2a")
            self.assertEqual(self.read(1, "Ethernet1"), b"\x00\x01\x00\x2b")
            read.assert_any_call(22656, 4)
            read.assert_any_call(55424, 4)
            with self.assertRaisesRegex(CmisError, "UNSUPPORTED_ADDRESS"):
                self.read(2)
            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                self.service.read(self.operator, "Ethernet0", 0, 0, 8)
            status = self.service.write(self.operator, "Ethernet0", 0xB0, 0, 128, b"\x01")
            self.assertEqual(status, WriteStatus.NOT_PERMITTED)
            write.assert_not_called()
        self.assertEqual(self.read(1, "Ethernet4"), b"\x00\x01\x00\x3b")

    def test_read_only_policy_abort_and_commit(self):
        disabled = Policy("disabled")
        reservations = self.transactions.prepare(self.admin, {"Ethernet0": disabled})
        with self.assertRaisesRegex(CmisError, "REVOKED"):
            self.read()
        self.transactions.finish(reservations, commit=False)
        self.assertEqual(self.read()[-1], 0x2A)
        self.transactions.finish(reservations, commit=False)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.transactions.prepare(self.admin, {"Ethernet0": Policy(write_pages={0xB0})})
        reservations = self.transactions.prepare(
            self.admin, {"Ethernet0": disabled, "Ethernet4": Policy("disabled", {0xB0})}
        )
        self.transactions.finish(reservations, commit=True)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.read()
        self.assertEqual(self.read(1, "Ethernet4")[-1], 0x3B)

    def test_replacement_during_prepare_and_reconciliation(self):
        running = {"Ethernet0": Policy("disabled", {0xB0}), "Ethernet1": Policy(),
                   "Ethernet4": Policy("disabled")}
        reservations = self.transactions.prepare(self.admin, running)
        platform = self.service.backend.platform
        replace(platform, 1, revision=0x51)
        with self.assertRaisesRegex(CmisError, "STALE_MODULE"):
            self.transactions.finish(reservations, commit=True)
        with self.assertRaisesRegex(CmisError, "REVOKED"):
            self.read(0, "Ethernet4")
        self.transactions.reconcile_read_only(self.admin, reservations, running)
        self.assertEqual(self.service.get_info(self.operator, "Ethernet0").cmis_version, "5.1")
        self.assertEqual(self.read(1)[-1], 0x2B)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.read(0, "Ethernet4")

    def test_short_reads_and_late_worker(self):
        self.service.get_info(self.operator, "Ethernet0")
        sfp = self.service.backend.platform.get_sfp(1)
        for returned in (None, b"\x00"):
            with patch.object(sfp, "read_eeprom", return_value=returned):
                with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                    self.read()
        release = Event()
        started = Event()
        normal_read = sfp.read_eeprom

        def delayed(offset, size):
            started.set()
            release.wait(2)
            return normal_read(offset, size)

        self.service.io_timeout = 0.05
        with patch.object(sfp, "read_eeprom", side_effect=delayed) as method:
            try:
                with self.assertRaisesRegex(CmisError, "TIMEOUT"):
                    self.read()
                self.assertTrue(started.is_set())
                with self.assertRaisesRegex(CmisError, "TIMEOUT"):
                    self.read(1, "Ethernet1")
                self.assertEqual(method.call_count, 1)
            finally:
                release.set()
        backend = self.service.backend
        with self.assertRaisesRegex(CmisError, "TIMEOUT"):
            backend._pending[1].result(timeout=2)
        self.service.io_timeout = 1
        self.assertEqual(self.read()[-1], 0x2A)

    def test_process_shared_exclusion_and_hotplug_event(self):
        command = [
            sys.executable, "-c",
            "from integration.sonic.virtual_platform import VirtualPlatform; "
            "import sys; p=VirtualPlatform(sys.argv[1]); "
            "lock=p.lock(1); lock.__enter__(); print('locked', flush=True); sys.stdin.readline()",
            os.fspath(self.root),
        ]
        self.service.get_info(self.operator, "Ethernet0")
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as host:
            try:
                self.assertEqual(host.stdout.readline().strip(), "locked")
                self.service.io_timeout = 0.05
                with self.assertRaisesRegex(CmisError, "TIMEOUT"):
                    self.read()
            finally:
                host.stdin.close()
                host.wait(timeout=5)
        self.service.io_timeout = 1
        self.assertEqual(self.read()[-1], 0x2A)
        platform = VirtualPlatform(self.root, allow_host_write=True)
        with platform.lock(1):
            (self.root / "1.eeprom").unlink()
        self.assertEqual(platform.get_change_event(20), (True, {"sfp": {1: "0"}}))
        self.assertFalse(self.service.get_info(self.operator, "Ethernet0").present)
        replace(platform, 1, revision=0x51)
        self.assertEqual(platform.get_change_event(20), (True, {"sfp": {1: "1"}}))
        self.assertEqual(self.service.get_info(self.operator, "Ethernet1").cmis_version, "5.1")

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux peer credentials")
    def test_bridge_rpc_checks_identity_shape_and_deadline(self):
        import json
        import socket
        from threading import Thread
        from time import time

        from integration.sonic.restconf.bridge import Bridge

        path = self.root / "test.sock"
        request = {"user": "cmis-operator", "operation": "cmis-read",
                   "deadline_ms": int(time() * 1000) + 5000,
                   "input": {"interface-name": "Ethernet0", "page": 0xB0,
                             "bank": 1, "offset": 128, "size": 4}}

        def exchange(payload, *, raw=False):
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(2)
                client.connect(os.fspath(path))
                client.sendall(payload if raw else json.dumps(payload).encode() + b"\n")
                client.shutdown(socket.SHUT_WR)
                with client.makefile("rb") as response:
                    return response.readline()

        with Bridge(path, self.service, os.getuid()) as bridge:
            server = Thread(target=bridge.serve_forever)
            server.start()
            try:
                self.assertEqual(json.loads(exchange(request)), {"output": {"data": "AAEAKw=="}})
                spoof = {**request, "user": "cmis-admin"}
                self.assertEqual(json.loads(exchange(spoof)), {"error": "FORBIDDEN"})
                invalid = {**request, "input": {**request["input"], "role": "operator"}}
                self.assertEqual(json.loads(exchange(invalid)), {"error": "INVALID_RANGE"})
                self.assertEqual(json.loads(exchange({**request, "deadline_ms": 0})), {"error": "TIMEOUT"})
                self.assertEqual(json.loads(exchange(b'{"user":"x","user":"y"}\n', raw=True)),
                                 {"error": "INVALID_RANGE"})
                self.assertEqual(json.loads(exchange(b" " * 8192 + b"\n", raw=True)),
                                 {"error": "INVALID_RANGE"})
                self.assertEqual(json.loads(exchange(b'{"user":"cmis-operator"', raw=True)),
                                 {"error": "INVALID_RANGE"})
                write_inputs = {**request["input"], "data": "AQ=="}
                del write_inputs["size"]
                put = {**request, "operation": "cmis-write", "input": write_inputs}
                self.assertEqual(json.loads(exchange(put)),
                                 {"output": {"status": "not-permitted"}})
            finally:
                bridge.shutdown()
                server.join(2)
        path.unlink()
        with Bridge(path, self.service, os.getuid() + 1) as bridge:
            server = Thread(target=bridge.handle_request)
            server.start()
            try:
                try:
                    self.assertEqual(exchange(request), b"")
                except (ConnectionResetError, BrokenPipeError):
                    pass
            finally:
                server.join(2)
