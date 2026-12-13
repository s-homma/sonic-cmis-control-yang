import unittest

from cmis_control import CmisError, create_mock_service
from integration.yang_server.adapter import Adapter, CONTAINER, RPC


class Session:
    def __init__(self, *ports, user="cmis-admin"):
        self.user = user
        self.tree = {
            "interfaces": {"interface": [
                {"name": name, CONTAINER: {"remote-write-allowed-pages": [
                    {"page-num": page} for page in pages
                ]}} for name, pages in ports
            ]}
        }

    def get_originator_name(self):
        return "netopeer2"

    def get_netconf_id(self):
        return 71

    def get_user(self):
        return self.user

    def get_data(self, xpath):
        return self.tree


class NetconfChannelMarkerTests(unittest.TestCase):
    def test_close_and_marker_replacement_invalidate_existing_guard(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from integration.sonic.emulator_server import NetconfFrontend

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            marker = directory / "123-27"
            frontend = NetconfFrontend(directory / "pid", None, channel_directory=directory)
            with patch.object(frontend, "identity", return_value=(123, 1)), \
                    patch("integration.sonic.emulator_server.session_inode", return_value="42"):
                with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                    frontend.session_guard(32100, 27)
                marker.touch(mode=0o600)
                guard = frontend.session_guard(32100, 27)
                guard()

                marker.rename(directory / "previous")
                with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                    guard()
                marker.touch(mode=0o600)
                with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                    guard()
                frontend.session_guard(32100, 27)()


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.service = create_mock_service()
        self.adapter = Adapter(self.service)
        self.port = "Ethernet0"
        self.session = Session((self.port, [176]))
        self.inputs = {"interface-name": self.port, "page": 176, "bank": 0,
                       "offset": 128}

    def rpc(self, name, user="cmis-operator", **inputs):
        return self.adapter.rpc("/" + RPC + ":cmis-" + name,
                                {**self.inputs, **inputs}, "rpc", None, user=user)

    def change(self, event, request=1, session=None):
        self.adapter.change(session or self.session, event, request, None)

    def test_five_scenarios_and_ownership(self):
        state = self.adapter.operational("", None, user="cmis-operator")
        info = state["ietf-interfaces:interfaces"]["interface"][0][CONTAINER]
        self.assertEqual(info, {"cmis-enabled": True, "cmis-version": "5.0"})
        self.assertEqual(self.rpc("read", size=2), {"data": "AAE="})
        self.assertEqual(self.rpc("read"), {"data": "AA=="})
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "not-permitted"})
        self.change("change")
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "not-permitted"})
        self.change("done")
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "success"})
        self.assertEqual(self.rpc("read", size=2), {"data": "AQM="})
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.service.host.write(self.port, 176, 0, 128, b"\x00\x01")
        self.assertEqual(self.rpc("write", data="AQM=", offset=0), {"status": "not-permitted"})
        empty = Session()
        self.change("change", 2, empty)
        self.change("done", 2, empty)
        self.assertEqual(self.rpc("read", size=2), {"data": "AAE="})
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "not-permitted"})
        self.service.host.write(self.port, 176, 0, 128, b"\x00\x01")
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.change("change", 3, Session((self.port, [159])))

    def test_abort_add_and_revoke(self):
        self.change("change")
        self.change("abort")
        self.change("abort")
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "not-permitted"})
        self.change("change", 2)
        self.change("done", 2)
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "success"})
        self.assertEqual(self.rpc("write", data="AQc=", bank=1), {"status": "success"})
        empty = Session()
        self.change("change", 3, empty)
        with self.assertRaisesRegex(CmisError, "REVOKED"):
            self.rpc("read", size=2)
        self.change("abort", 3, empty)
        self.assertEqual(self.rpc("read", size=2), {"data": "AQM="})
        self.assertEqual(self.rpc("read", size=2, bank=1), {"data": "AQc="})

    def test_failed_multiport_prepare_rolls_back(self):
        both = Session((self.port, [176]), ("Ethernet4", [176]))
        self.service.backend.faults["read", 1, 0] = "error"
        with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
            self.change("change", 1, both)
        for port in (self.port, "Ethernet4"):
            self.assertEqual(self.rpc("write", **{"interface-name": port}, data="AQM="),
                             {"status": "not-permitted"})
            self.service.host.write(port, 176, 0, 128, b"\x00\x01")

    def test_failed_restore_stays_closed_and_can_retry(self):
        self.change("change")
        self.change("done")
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "success"})
        self.service.backend.faults["write", 0, 1] = "error"
        empty = Session()
        with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
            self.change("change", 2, empty)
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "not-permitted"})
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.service.host.write(self.port, 176, 0, 128, b"\x00\x01")
        self.change("change", 3, empty)
        self.change("done", 3, empty)
        self.assertEqual(self.rpc("read", size=2), {"data": "AAE="})

    def test_rpc_encoding_status_and_roles(self):
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.change("change", session=Session((self.port, [176]), user="cmis-operator"))
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.rpc("read", user="cmis-admin")
        with self.assertRaisesRegex(CmisError, "INVALID_RANGE"):
            self.rpc("write", data="@@@")
        self.assertEqual(self.rpc("write", data=""), {"status": "invalid-params"})
        self.change("change")
        self.change("done")
        self.service.backend.faults["write", 0, 0] = "error"
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "io-error"})

    def test_replacement_invalidates_prepared_settings(self):
        self.change("change")
        self.service.replace_module(self.port)
        with self.assertRaisesRegex(CmisError, "STALE_MODULE"):
            self.change("done")
        self.assertEqual(self.rpc("write", data="AQM="), {"status": "not-permitted"})
        self.assertEqual(self.rpc("read", size=2), {"data": "AAE="})
