import importlib.util
import os
import socket
import tempfile
import unittest
from pathlib import Path
from time import time

from cmis_control import Actor, CmisError, Policy
from integration.sonic.fixture import initialize
from integration.sonic.restconf.bridge import Bridge
from integration.sonic.restconf.config_db import ConfigPolicies, DEFAULT, READ_LIST, WRITE_LIST
from integration.sonic.virtual_platform import create_sonic_service

REDIS_SOCKET = os.environ.get("CMIS_TEST_REDIS_SOCKET")
PORT = "Ethernet9876"


@unittest.skipUnless(REDIS_SOCKET and hasattr(socket, "SO_PEERCRED")
                     and importlib.util.find_spec("sonic_platform_base")
                     and importlib.util.find_spec("redis"),
                     "requires an isolated Linux Redis and the pinned SONiC sources")
class ConfigDBTests(unittest.TestCase):
    def setUp(self):
        from redis import Redis

        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name) / "fixture"
        initialize(root, {PORT: 1})
        self.db = Redis(unix_socket_path=REDIS_SOCKET, db=4, decode_responses=True)
        self.key = ConfigPolicies.key(PORT)
        self.assertFalse(self.db.exists(self.key), "the isolated test key must be unused")
        self.addCleanup(self.db.delete, self.key)
        self.service = create_sonic_service(root)
        self.config = ConfigPolicies(self.service, self.db)
        self.bridge = Bridge(Path(workspace.name) / "bridge.sock", self.service, os.getuid(), self.config)
        self.addCleanup(self.bridge.server_close)
        self.admin = Actor("cmis-admin", "admin")
        self.operator = Actor("cmis-operator", "operator")
        self.root = root

    def data(self, method="GET", leaf="", page=None, payload=None, *, user="cmis-admin", content=""):
        return self.bridge.dispatch({
            "user": user, "operation": "data", "deadline_ms": int(time() * 1000) + 5000,
            "input": {"interface-name": PORT, "method": method, "leaf": leaf, "page": page,
                      "payload": payload, "content": content},
        })

    def read(self):
        return self.service.read(self.operator, PORT, 0xB0, 1, 128, 4)

    def test_restconf_policy_persistence(self):
        state, status = self.data(user=self.operator.id)
        self.assertEqual(status, 200)
        self.assertTrue(state["ietf-cmis-control:cmis-control"]["cmis-enabled"])
        self.assertEqual(self.data("PUT", DEFAULT, payload={DEFAULT: "disabled"})[1], 204)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.read()
        row = {READ_LIST: [{"page-num": 176}]}
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.data("PUT", READ_LIST, 176, row, user=self.operator.id)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.data("PUT", WRITE_LIST, 176, {WRITE_LIST: row[READ_LIST]})
        self.assertEqual(self.data("PUT", READ_LIST, 176, row)[1], 201)
        self.assertEqual(self.data("PUT", READ_LIST, 176, row)[1], 204)
        self.assertEqual(self.read(), b"\x00\x01\x00\x2b")
        second_service = create_sonic_service(self.root)
        ConfigPolicies(second_service, self.db)
        self.assertEqual(second_service.get_policy(self.admin, PORT), Policy("disabled", {176}))
        self.assertEqual(self.data("DELETE", READ_LIST, 176)[1], 204)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.read()
        self.assertEqual(self.db.hget(self.key, DEFAULT), "disabled")
        self.assertEqual(self.db.hget(self.key, READ_LIST), "[]")

    def test_watch_conflict_reconciles_committed_policy(self):
        def conflict(before):
            self.db.hset(self.key, DEFAULT, "disabled")
            return Policy(read_pages={176})

        with self.assertRaisesRegex(CmisError, "REVOKED"):
            self.config.edit(self.admin, PORT, conflict)
        with self.assertRaisesRegex(CmisError, "REVOKED"):
            self.read()
        result, status = self.data()
        self.assertEqual(status, 200)
        self.assertEqual(result["ietf-cmis-control:cmis-control"][DEFAULT], "disabled")
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.read()
