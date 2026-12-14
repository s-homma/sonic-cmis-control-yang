import hashlib
import importlib.util
import os
import sys
import unittest
from time import monotonic
from unittest.mock import patch

from cmis_control import CmisError
from cmis_control.backends.base import Address
from cmis_control.backends.sonic_emulator import SonicEmulatorBackend
from cmis_control.locking import Slots
from integration.sonic.emulator_fixture import EmulatorFixture, VENDOR_OFFSETS
from integration.sonic.emulator_platform import EmulatorPlatform


@unittest.skipUnless(sys.platform == "linux" and importlib.util.find_spec("sonic_platform_base"),
                     "requires Linux tmpfs and pinned SONiC packages")
class EmulatorTests(unittest.TestCase):
    def setUp(self):
        from sonic_platform_base.sonic_xcvr.api.public.cmis import CmisApi
        from sonic_platform_base.sonic_xcvr.sfp_optoe_base import CMIS_MODULE_IDS

        self.fixture = EmulatorFixture({"Ethernet0": 1, "Ethernet1": 1, "Ethernet4": 2})
        self.addCleanup(self.fixture.close)
        self.platform = EmulatorPlatform(self.fixture)
        self.slots = Slots(self.fixture.ports)
        self.backend = SonicEmulatorBackend(self.platform, self.fixture.linear_offset,
                                            CmisApi, CMIS_MODULE_IDS)
        self.addCleanup(self.backend.close)

    def read_image(self, index=1):
        with self.fixture.lock(index), self.fixture.eeprom(index, self.fixture.identity(index)) as fd:
            return os.pread(fd, 55552, 0)

    def transfer(self, bank=0, offset=128, data=b"\x01\x03", interface="Ethernet0"):
        slot = self.slots.resolve(interface)
        deadline = monotonic() + 1
        self.backend.refresh(slot, deadline)
        address = Address(0xB0, bank, offset, len(data))
        return self.backend._write_scoped(slot, slot.generation, address, data, deadline, lambda: None)

    def test_real_api_and_isolation(self):
        expected = {index: bytearray(self.read_image(index)) for index in (1, 2)}
        for interface, index in (("Ethernet0", 1), ("Ethernet4", 2)):
            for bank in (0, 1):
                for offset, data in ((128, b"\x12"), (129, b"\x34"), (128, bytes((index, bank)))):
                    with self.subTest(interface=interface, bank=bank, offset=offset, size=len(data)):
                        self.assertEqual(self.transfer(bank, offset, data, interface), data)
                        start = VENDOR_OFFSETS[bank] + offset - 128
                        expected[index][start:start + len(data)] = data
                        for slot, contents in expected.items():
                            self.assertEqual(self.read_image(slot), contents)
        self.assertEqual(self.transfer(1, 129, b"\x07", "Ethernet1"), b"\x07")
        expected[1][VENDOR_OFFSETS[1] + 1] = 7
        for index, contents in expected.items():
            self.assertEqual(self.read_image(index), contents)

    def test_ineligible_cmis_profiles_never_reach_the_writer(self):
        bank_capability = self.fixture.linear_offset(1, 0, 142)
        profiles = (
            ("non-CMIS identifier", 0, b"\x03"),
            ("flat memory", 2, b"\x80"),
            ("one bank", bank_capability, b"\x00"),
            ("four banks", bank_capability, b"\x02"),
            ("unrecognized bank count", bank_capability, b"\x03"),
        )
        path = self.fixture.root / "1.eeprom"
        for profile, offset, value in profiles:
            with self.subTest(profile=profile):
                self.fixture.replace(1)
                with (self.fixture.lock(1),
                      self.fixture.eeprom(1, self.fixture.identity(1), writing=True) as fd):
                    self.assertEqual(os.pwrite(fd, value, offset), 1)
                # The checked opener rejects this synthetic image even for reads.
                before = path.read_bytes()
                with patch.object(self.fixture.sfp_base, "write_eeprom") as upstream:
                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                        self.transfer()
                    upstream.assert_not_called()
                self.assertEqual(path.read_bytes(), before)

    def test_invalid_range_and_unscoped_calls(self):
        before = self.read_image()
        with self.assertRaisesRegex(CmisError, "UNSUPPORTED_ADDRESS"):
            self.transfer(2)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.transfer(0, 129)
        with self.assertRaisesRegex(CmisError, "INVALID_RANGE"):
            self.transfer(0, 255)
        sfp = self.platform.get_sfp(1)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            sfp.write_eeprom(VENDOR_OFFSETS[0], 2, b"\xff\xff")
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            sfp.set_optoe_write_timeout(1)
        self.assertEqual(self.read_image(), before)

    def test_missing_and_replacement_invalidate_bound_handles(self):
        sfp = self.platform.get_sfp(1)
        original = sfp.insertion
        self.fixture.remove(1)
        self.assertFalse(sfp.get_presence())
        with self.assertRaisesRegex(CmisError, "ABSENT"):
            self.transfer()
        self.fixture.replace(1)
        self.assertNotEqual(self.platform.get_sfp(1).insertion, original)
        with self.assertRaisesRegex(CmisError, "STALE_MODULE"):
            sfp.read_eeprom(0, 1)

    def test_link_and_inode_substitution(self):
        p = self.fixture.root / "1.eeprom"
        before = hashlib.sha256(p.read_bytes()).hexdigest()
        other = self.fixture.root / "spare"
        p.rename(other)
        p.symlink_to(other)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.transfer()
        p.unlink()
        os.link(other, p)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.transfer()
        p.unlink()
        p.write_bytes(other.read_bytes())
        p.chmod(0o600)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.transfer()
        self.assertEqual(hashlib.sha256(other.read_bytes()).hexdigest(), before)

    def test_fixture_permissions_and_lock_substitution_prevent_upstream_write(self):
        eeprom = self.fixture.root / "1.eeprom"
        lock = self.fixture.root / "1.lock"
        original_lock = lock.with_name("original.lock")
        before = self.read_image()
        with patch.object(self.fixture.sfp_base, "write_eeprom") as api:
            eeprom.chmod(0o660)
            try:
                with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                    self.transfer()
            finally:
                eeprom.chmod(0o600)
            self.fixture.root.chmod(0o750)
            try:
                with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                    self.transfer()
            finally:
                self.fixture.root.chmod(0o700)
            if os.geteuid() == 0:
                uid = 65534
                os.chown(eeprom, uid, -1)
                try:
                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                        self.transfer()
                finally:
                    os.chown(eeprom, 0, -1)
            lock.rename(original_lock)
            try:
                lock.touch(mode=0o600)
                with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                    self.transfer()
            finally:
                lock.unlink(missing_ok=True)
                original_lock.rename(lock)
            api.assert_not_called()
        self.assertEqual(self.read_image(), before)

    def test_wrong_writer_result_and_partial_effect(self):
        sfp = self.platform.get_sfp(1)
        actual_write = self.fixture.sfp_base.write_eeprom
        for result in (False, None, 2):
            with self.subTest(result=result), patch.object(self.fixture.sfp_base, "write_eeprom",
                                                          return_value=result):
                with self.assertRaisesRegex(CmisError, "WRITE_UNCERTAIN"):
                    self.transfer()
        with patch.object(self.fixture.sfp_base, "write_eeprom",
                          lambda obj, offset, count, data: actual_write(obj, offset, count, data[:1])):
            with self.assertRaisesRegex(CmisError, "WRITE_UNCERTAIN"):
                self.transfer()
        self.assertEqual(sfp.read_eeprom(VENDOR_OFFSETS[0], 2), b"\x01\x01")

    def test_legacy_paths_and_unverified_source_rejected(self):
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            EmulatorPlatform(self.fixture.root)
        with patch("integration.sonic.emulator_fixture.WRITER_SHA256", "0" * 64):
            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                EmulatorFixture()

    def test_fixture_rejects_a_directory_on_the_wrong_mount(self):
        from tempfile import TemporaryDirectory

        if os.stat("/tmp").st_dev == os.stat("/dev/shm").st_dev:
            self.skipTest("requires separate /tmp and /dev/shm mounts")

        def on_other_mount(*, prefix, dir):
            self.assertEqual(dir, "/dev/shm")
            return TemporaryDirectory(prefix=prefix, dir="/tmp")

        with patch("integration.sonic.emulator_fixture.TemporaryDirectory", on_other_mount):
            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                EmulatorFixture()


@unittest.skipUnless(sys.platform == "linux" and importlib.util.find_spec("sonic_platform_base"),
                     "requires Linux tmpfs and pinned SONiC packages")
class EmulatorServiceTests(unittest.TestCase):
    def setUp(self):
        from cmis_control import Actor
        from integration.sonic.emulator_platform import create_emulator_service

        self.fixture = EmulatorFixture({"Ethernet0": 1, "Ethernet1": 1, "Ethernet4": 2})
        self.addCleanup(self.fixture.close)
        self.service = create_emulator_service(self.fixture)
        self.addCleanup(self.service.close)
        self.admin = Actor("cmis-admin", "admin")
        self.operator = Actor("cmis-operator", "operator")

    def write(self, data=b"\x01\x03", *, name="Ethernet0", bank=0, page=0xB0, offset=128):
        return self.service.write_result(self.operator, name, page, bank, offset, data)

    def read(self, bank):
        return self.service.read(self.operator, "Ethernet0", 0xB0, bank, 128, 2)

    def test_netconf_register_edit_commit_abort_and_delete(self):
        from test_level2_adapter import Session

        from cmis_control import Policy
        from integration.yang_server.adapter import Adapter, CONTAINER

        adapter = Adapter(self.service)

        def edit(value, *, user="cmis-operator", delegated=True, offset=128):
            session = Session(("Ethernet0", [176] if delegated else []), user=user)
            if value is not None:
                session.tree["interfaces"]["interface"][0][CONTAINER]["cmis-page"] = [
                    {"page-num": 176, "bank": bank,
                     "value": [{"offset": offset, "size": 2, "value-data": value}]}
                    for bank in (0, 1)
                ]
            return session

        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            adapter.change(edit("AQc=", delegated=False), "change", 1, None)
        self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={176}))
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            adapter.change(edit("AQc=", user="cmis-admin"), "change", 2, None)
        with self.assertRaisesRegex(CmisError, "UNSUPPORTED_ADDRESS"):
            adapter.change(edit("AQc=", offset=129), "change", 3, None)
        provision = edit("AQc=")
        adapter.change(provision, "change", 4, None)
        with self.assertRaisesRegex(CmisError, "REVOKED"):
            self.read(1)
        adapter.change(provision, "done", 4, None)
        self.assertEqual((self.read(0), self.read(1)), (b"\x01\x07",) * 2)

        change = edit("AQM=")
        adapter.change(change, "change", 5, None)
        adapter.change(change, "abort", 5, None)
        self.assertEqual((self.read(0), self.read(1)), (b"\x01\x07",) * 2)
        self.assertEqual(set(adapter.register_config.values()), {b"\x01\x07"})

        delete = edit(None)
        with patch.object(self.fixture.sfp_base, "write_eeprom") as upstream:
            adapter.change(delete, "change", 6, None)
            adapter.change(delete, "done", 6, None)
            upstream.assert_not_called()
        self.assertFalse(adapter.register_config)
        self.assertEqual(self.read(1), b"\x01\x07")
        self.service.set_policy(self.admin, "Ethernet0", Policy())
        self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)

    def test_verified_handover_with_abort_and_alias(self):
        from cmis_control import Policy, WriteStatus

        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
        tx = self.service.policy_transactions
        pending = tx.prepare(self.admin, {"Ethernet0": Policy(write_pages={0xB0})})
        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
        tx.finish(pending, commit=True)
        self.assertEqual(self.write().post_write_value, b"\x01\x03")
        self.assertEqual(self.write(b"\x01\x07", bank=1).post_write_value, b"\x01\x07")
        self.assertEqual(self.write(name="Ethernet1").status, WriteStatus.NOT_PERMITTED)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.service.set_policy(self.admin, "Ethernet1", Policy(write_pages={0xB0}))
        pending = tx.prepare(self.admin, {"Ethernet0": Policy()})
        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
        tx.finish(pending, commit=False)
        self.assertEqual((self.read(0), self.read(1)), (b"\x01\x03", b"\x01\x07"))
        self.service.set_policy(self.admin, "Ethernet0", Policy())
        self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)
        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)

    def test_sysrepo_grouped_return_preserves_both_slots_on_abort(self):
        from test_level2_adapter import Session

        from cmis_control import WriteStatus
        from integration.yang_server.adapter import Adapter

        adapter = Adapter(self.service)
        ports = {"Ethernet0": (b"\x01\x03", b"\x01\x07"),
                 "Ethernet4": (b"\x02\x08", b"\x02\x09")}
        delegated = Session(*((name, [176]) for name in ports))
        returned = Session()
        adapter.change(delegated, "change", 1, None)
        adapter.change(delegated, "abort", 1, None)
        for name in ports:
            self.assertEqual(self.write(name=name).status, WriteStatus.NOT_PERMITTED)
        adapter.change(delegated, "change", 2, None)
        adapter.change(delegated, "done", 2, None)
        for name, values in ports.items():
            for bank, value in enumerate(values):
                self.assertEqual(self.write(value, name=name, bank=bank).post_write_value, value)
        aliased = Session(("Ethernet0", [176]), ("Ethernet1", [176]), ("Ethernet4", [176]))
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            adapter.change(aliased, "change", 3, None)
        self.assertEqual(self.write(name="Ethernet1").status, WriteStatus.NOT_PERMITTED)

        original = self.fixture.sfp_base.write_eeprom
        with patch.object(self.fixture.sfp_base, "write_eeprom", autospec=True, side_effect=original) as upstream:
            adapter.change(returned, "change", 4, None)
            self.assertEqual(upstream.call_count, 4)
            for name in (*ports, "Ethernet1"):
                self.assertEqual(self.write(name=name).status, WriteStatus.NOT_PERMITTED)
            adapter.change(returned, "abort", 4, None)
            self.assertEqual(upstream.call_count, 8)
        for name, values in ports.items():
            for bank, value in enumerate(values):
                self.assertEqual(self.service.read(self.operator, name, 176, bank, 128, 2), value)

        adapter.change(returned, "change", 5, None)
        adapter.change(returned, "done", 5, None)
        for name in (*ports, "Ethernet1"):
            for bank in (0, 1):
                self.assertEqual(self.service.read(self.operator, name, 176, bank, 128, 2), b"\x00\x01")
                self.assertEqual(self.write(name=name, bank=bank).status, WriteStatus.NOT_PERMITTED)

    def test_restore_failure_requires_successful_retry(self):
        from cmis_control import Policy, WriteStatus

        original_write = self.fixture.sfp_base.write_eeprom
        self.service.limiter.capacity = 100
        host = EmulatorPlatform(self.fixture, host=True)
        for failing_bank in (0, 1):
            with self.subTest(bank=failing_bank):
                self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={0xB0}))
                for bank in (0, 1):
                    self.assertEqual(self.write(bank=bank).status, WriteStatus.SUCCESS)

                def fail_bank(sfp, offset, size, data):
                    if offset == VENDOR_OFFSETS[failing_bank]:
                        return False
                    return original_write(sfp, offset, size, data)

                with patch.object(self.fixture.sfp_base, "write_eeprom", fail_bank):
                    with self.assertRaisesRegex(CmisError, "WRITE_UNCERTAIN"):
                        self.service.set_policy(self.admin, "Ethernet0", Policy())
                self.assertEqual(self.read(0), b"\x00\x01" if failing_bank else b"\x01\x03")
                self.assertEqual(self.read(1), b"\x01\x03")
                for bank in (0, 1):
                    self.assertEqual(self.write(bank=bank).status, WriteStatus.NOT_PERMITTED)
                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                        host.test_host_probe(1, bank)
                self.service.set_policy(self.admin, "Ethernet0", Policy())
                self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)

    def test_replacement_does_not_inherit_grant_or_restore(self):
        from cmis_control import Policy, WriteStatus

        # Both insertions advertise the same serial and CMIS revision.
        self.fixture.replace(1)
        original = self.service.backend.platform.get_sfp(1)
        serial = original.read_eeprom(166, 16)
        self.service.set_policy(self.admin, "Ethernet0", Policy("disabled", write_pages={0xB0}))
        self.assertEqual(self.write().status, WriteStatus.SUCCESS)
        with patch.object(self.fixture.sfp_base, "write_eeprom") as api:
            self.fixture.remove(1)
            self.assertNotEqual(self.write().status, WriteStatus.SUCCESS)
            self.fixture.replace(1)
            replacement = self.service.backend.platform.get_sfp(1)
            self.assertEqual(replacement.read_eeprom(166, 16), serial)
            self.assertEqual(replacement.read_eeprom(1, 1), b"\x51")
            self.assertNotEqual(replacement.insertion, original.insertion)
            self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                self.read(0)
            self.service.set_policy(self.admin, "Ethernet0", Policy())
            api.assert_not_called()
        self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)

    def test_host_replacement_keeps_controller_and_suspends_all_grants(self):
        from multiprocessing import get_context
        from time import sleep

        from cmis_control import Policy, WriteStatus
        from integration.sonic.emulator_host_link import HostLink

        link = HostLink(self.fixture)
        link.on_replacement = self.service.suspend_grants
        self.service.check_host = link.check
        ctx = get_context("fork")

        def report(index):
            return "ready", (self.fixture.identity(index), self.fixture._locks[index])

        def start():
            proc = ctx.Process(target=link.serve, args=(report,))
            proc.start()

            def stop():
                if proc.is_alive():
                    proc.terminate()
                proc.join(timeout=2)
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=2)

            self.addCleanup(stop)
            deadline = monotonic() + 2
            while not link.path.is_socket() and proc.is_alive() and monotonic() < deadline:
                sleep(.01)
            self.assertTrue(link.path.is_socket())
            link.publish(proc.pid)
            return stop

        grant = Policy(write_pages={0xB0})
        stop_old = start()
        for name in ("Ethernet0", "Ethernet4"):
            self.service.set_policy(self.admin, name, grant)
            self.assertEqual(self.write(name=name).status, WriteStatus.SUCCESS)
        admitted = link.check(1, monotonic() + 1)
        self.assertTrue(admitted())
        stop_old()
        link.withdraw()
        link.remove_closed_socket()
        self.assertFalse(admitted())

        with patch.object(self.fixture.sfp_base, "write_eeprom") as api:
            self.assertEqual(self.write().status, WriteStatus.IO_ERROR)
            start()
            self.assertFalse(admitted())
            for name in ("Ethernet0", "Ethernet4"):
                self.assertEqual(self.write(name=name).status, WriteStatus.NOT_PERMITTED)
            api.assert_not_called()
        for name in ("Ethernet0", "Ethernet4"):
            self.service.set_policy(self.admin, name, Policy())
            self.assertEqual(self.service.read(self.operator, name, 0xB0, 0, 128, 2), b"\x00\x01")
            self.service.set_policy(self.admin, name, grant)
            self.assertEqual(self.write(name=name).status, WriteStatus.SUCCESS)

    def test_netconf_tcp_disconnect_before_and_after_write(self):
        import socket
        from functools import partial
        from pathlib import Path

        from cmis_control import Policy, WriteStatus
        from integration.sonic.emulator_server import NetconfFrontend
        from integration.yang_server.adapter import Adapter, RPC

        grant = Policy(write_pages={0xB0})
        frontend = NetconfFrontend(Path("unused"), self.service)
        platform = self.service.backend.platform
        write_verified = platform._write_verified
        actual_write = self.fixture.sfp_base.write_eeprom

        for bank, after in ((0, False), (1, True)):
            self.service.set_policy(self.admin, "Ethernet0", grant)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                port = listener.getsockname()[1]
                with socket.create_connection(("127.0.0.1", port), timeout=1) as peer:
                    accepted, endpoint = listener.accept()
                    with accepted:
                        accepted.settimeout(1)

                        def drop():
                            peer.close()
                            self.assertEqual(accepted.recv(1), b"")

                        def write_with_disconnect(*args, **kwargs):
                            if not after:
                                drop()
                            result = write_verified(*args, **kwargs)
                            drop()
                            return result

                        adapter = Adapter(self.service, session_guard=partial(frontend.session_guard, server_port=port))
                        inputs = {"interface-name": "Ethernet0", "page": 0xB0, "bank": bank,
                                  "offset": 128, "data": "AQc="}
                        with patch.object(frontend, "identity", return_value=(os.getpid(), 1)), \
                                patch.object(platform, "_write_verified", write_with_disconnect), \
                                patch.object(self.fixture.sfp_base, "write_eeprom", autospec=True,
                                             side_effect=actual_write) as api:
                            result = adapter.rpc(f"/{RPC}:cmis-write", inputs, "rpc", None,
                                                 user=self.operator.id, netconf_peer_port=endpoint[1])
                            self.assertEqual(result, {"status": "io-error"})
                            self.assertEqual(api.call_count, int(after))
            self.assertEqual(self.read(0), b"\x00\x01")
            self.assertEqual(self.read(1), b"\x01\x07" if after else b"\x00\x01")
            for number in (0, 1):
                self.assertEqual(self.write(bank=number).status, WriteStatus.NOT_PERMITTED)
            self.service.set_policy(self.admin, "Ethernet0", Policy())
            self.assertEqual(self.read(1), b"\x00\x01")

    def test_simulated_channel_close_before_and_after_write(self):
        from threading import Event

        from cmis_control import Policy, WriteStatus
        from integration.yang_server.adapter import Adapter, RPC

        grant = Policy(write_pages={0xB0})
        platform = self.service.backend.platform
        write_verified = platform._write_verified
        actual_write = self.fixture.sfp_base.write_eeprom

        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                closed = Event()

                def check_channel():
                    if closed.is_set():
                        raise CmisError("IO_FAILURE")

                def simulate_close(*args, **kwargs):
                    if phase == "before":
                        closed.set()
                    value = write_verified(*args, **kwargs)
                    closed.set()
                    return value

                def session_guard(_, _session_id):
                    return check_channel

                self.service.set_policy(self.admin, "Ethernet0", grant)
                adapter = Adapter(self.service, session_guard=session_guard)
                inputs = {"interface-name": "Ethernet0", "page": 0xB0, "bank": 1,
                          "offset": 128, "data": "AQc="}
                with patch.object(platform, "_write_verified", simulate_close), \
                        patch.object(self.fixture.sfp_base, "write_eeprom", autospec=True,
                                     side_effect=actual_write) as api:
                    result = adapter.rpc(f"/{RPC}:cmis-write", inputs, "rpc", None, user=self.operator.id)
                    self.assertEqual(result, {"status": "io-error"})
                    for bank in (0, 1):
                        self.assertEqual(self.write(bank=bank).status, WriteStatus.NOT_PERMITTED)
                    self.assertEqual(api.call_count, int(phase == "after"))
                self.assertEqual(self.read(0), b"\x00\x01")
                expected = b"\x01\x07" if phase == "after" else b"\x00\x01"
                self.assertEqual(self.read(1), expected)
                self.service.set_policy(self.admin, "Ethernet0", Policy())
                self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)

    def test_abort_add_and_reject_protected_batch(self):
        from cmis_control import Policy, WriteStatus

        tx = self.service.policy_transactions
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            tx.prepare(self.admin, {"Ethernet0": Policy(write_pages={0xB0}),
                                    "Ethernet4": Policy(write_pages={0x9F})})
        pending = tx.prepare(self.admin, {"Ethernet0": Policy(write_pages={0xB0}),
                                         "Ethernet4": Policy(write_pages={0xB0})})
        tx.finish(pending, commit=False)
        for name in ("Ethernet0", "Ethernet4"):
            self.assertEqual(self.write(name=name).status, WriteStatus.NOT_PERMITTED)

    def test_abort_compensation_failure_quarantines_and_duplicate_cannot_reopen(self):
        from cmis_control import Policy, WriteStatus

        tx = self.service.policy_transactions
        self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={0xB0}))
        for bank in (0, 1):
            self.assertEqual(self.write(bank=bank).status, WriteStatus.SUCCESS)
        prepared = tx.prepare(self.admin, {"Ethernet0": Policy()})
        with patch.object(self.fixture.sfp_base, "write_eeprom", return_value=False):
            with self.assertRaisesRegex(CmisError, "WRITE_UNCERTAIN"):
                tx.finish(prepared, commit=False)
        tx.finish(prepared, commit=False)
        host = EmulatorPlatform(self.fixture, host=True)
        for bank in (0, 1):
            self.assertEqual(self.write(bank=bank).status, WriteStatus.NOT_PERMITTED)
            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                host.test_host_probe(1, bank)
        self.service.set_policy(self.admin, "Ethernet0", Policy())
        self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)

    def test_failed_second_slot_prepare_resumes_host_on_both_slots(self):
        from cmis_control import Policy, WriteStatus

        record = self.fixture.record_delegation

        def fail_second(index, insertion, interface):
            if index == 2 and interface is not None:
                raise CmisError("IO_FAILURE")
            return record(index, insertion, interface)

        with patch.object(self.fixture, "record_delegation", fail_second):
            with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                self.service.policy_transactions.prepare(
                    self.admin, dict.fromkeys(("Ethernet0", "Ethernet4"), Policy(write_pages={0xB0})))
        host = EmulatorPlatform(self.fixture, host=True)
        for name, index in (("Ethernet0", 1), ("Ethernet4", 2)):
            self.assertEqual(self.write(name=name).status, WriteStatus.NOT_PERMITTED)
            self.assertEqual(host.test_host_probe(index, 0), b"\x00\x01")

    def test_unpublished_group_decision_grants_neither_slot(self):
        from cmis_control import Policy, WriteStatus

        tx = self.service.policy_transactions
        pending = tx.prepare(
            self.admin, dict.fromkeys(("Ethernet0", "Ethernet4"), Policy(write_pages={0xB0})))
        with patch.object(self.fixture, "publish_decision", side_effect=OSError):
            with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                tx.finish(pending, commit=True)
        host = EmulatorPlatform(self.fixture, host=True)
        for name, index in (("Ethernet0", 1), ("Ethernet4", 2)):
            self.assertEqual(self.write(name=name).status, WriteStatus.NOT_PERMITTED)
            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                host.test_host_probe(index, 0)

    def test_flock_timeout_contains_write_and_process_exit_releases_lock(self):
        from multiprocessing import get_context

        from cmis_control import Policy, WriteStatus

        for name in ("Ethernet0", "Ethernet4"):
            self.service.set_policy(self.admin, name, Policy(write_pages={0xB0}))
        self.service.io_timeout = .15
        context = get_context("fork")
        acquired = context.Event()
        hold = context.Event()

        def lock_slot():
            with self.fixture.lock(1):
                acquired.set()
                hold.wait(5)

        process = context.Process(target=lock_slot)
        process.start()
        try:
            self.assertTrue(acquired.wait(3))
            self.assertEqual(self.write().status, WriteStatus.IO_ERROR)
            self.assertEqual(self.write(name="Ethernet4").status, WriteStatus.SUCCESS)
        finally:
            if process.is_alive():
                process.kill()
            process.join(3)
        self.assertEqual(process.exitcode, -9)
        # The request deadline can expire before the platform worker finishes unwinding.
        with self.assertRaisesRegex(CmisError, "TIMEOUT"):
            self.service.backend._pending[1].result(timeout=2)
        self.assertEqual(self.read(0), b"\x00\x01")
        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
        self.service.set_policy(self.admin, "Ethernet0", Policy())
        self.assertEqual(self.read(0), b"\x00\x01")

    def test_ticket_cannot_cross_redelegation_or_replacement(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, get_ident

        from cmis_control import Policy, WriteStatus

        main_ident = get_ident()
        delegated = Policy(write_pages={0xB0})
        refresh = self.service._refresh
        for change in ("redelegate", "replace"):
            with self.subTest(change=change):
                self.service.set_policy(self.admin, "Ethernet0", delegated)
                queued = Event()
                resume = Event()

                def hold_after_admission(slot, deadline):
                    if get_ident() != main_ident:
                        queued.set()
                        if not resume.wait(3):
                            raise CmisError("TIMEOUT")
                    refresh(slot, deadline)

                with patch.object(self.service, "_refresh", hold_after_admission):
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        result = executor.submit(self.write)
                        try:
                            self.assertTrue(queued.wait(2))
                            if change == "redelegate":
                                self.service.set_policy(self.admin, "Ethernet0", Policy())
                                self.service.set_policy(self.admin, "Ethernet0", delegated)
                            else:
                                self.fixture.replace(1)
                            with patch.object(self.fixture.sfp_base, "write_eeprom") as upstream:
                                resume.set()
                                self.assertNotEqual(result.result(2).status, WriteStatus.SUCCESS)
                                upstream.assert_not_called()
                        finally:
                            resume.set()
                self.assertEqual(self.read(0), b"\x00\x01")
                self.service.set_policy(self.admin, "Ethernet0", Policy())

    def test_writable_service_denies_protected_ranges_and_limits_alias_group(self):
        from cmis_control import Policy, WriteStatus

        self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={0xB0}))
        with patch.object(self.fixture.sfp_base, "write_eeprom") as upstream:
            for page in range(0x9F, 0xB0):
                with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                    self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={page}))
            for page, offset in ((0xB0, 127), (0xB0, 130), (0x10, 128), (0x9F, 128)):
                self.assertNotEqual(self.write(page=page, offset=offset, data=b"x").status,
                                    WriteStatus.SUCCESS)
            with self.assertRaises(CmisError):
                self.service.read(self.operator, "Ethernet0", 0, 0, 10, 1)
            upstream.assert_not_called()
        self.service.limiter.capacity = 2
        self.service.limiter.per_second = 0
        self.service.limiter.buckets.clear()
        self.assertEqual(self.write().status, WriteStatus.SUCCESS)
        self.assertEqual(self.write(name="Ethernet1").status, WriteStatus.NOT_PERMITTED)
        with self.assertRaisesRegex(CmisError, "RATE_LIMIT"):
            self.read(0)
    def test_shared_gate_across_processes(self):
        from multiprocessing import get_context

        from cmis_control import Policy

        context = get_context("fork")
        parent, child = context.Pipe()

        def host():
            parent.close()
            platform = EmulatorPlatform(self.fixture, host=True)
            while True:
                bank = child.recv()
                if bank is None:
                    break
                try:
                    platform.test_host_probe(1, bank)
                except CmisError as error:
                    child.send(error.reason)
                else:
                    child.send("allowed")
            child.close()

        process = context.Process(target=host)
        process.start()
        child.close()
        try:
            for expected, policy in (("allowed", Policy()), ("FORBIDDEN", Policy(write_pages={0xB0})),
                                     ("allowed", Policy())):
                self.service.set_policy(self.admin, "Ethernet0", policy)
                for bank in (0, 1):
                    parent.send(bank)
                    self.assertTrue(parent.poll(3), "host probe did not reply")
                    self.assertEqual(parent.recv(), expected)
        finally:
            if process.is_alive():
                parent.send(None)
                process.join(3)
            if process.is_alive():
                process.terminate()
                process.join(3)
            parent.close()
        self.assertEqual(process.exitcode, 0)

    def test_second_authority_and_missing_decision_are_denied(self):
        from cmis_control import Policy, WriteStatus
        from integration.sonic.emulator_platform import create_emulator_service

        with self.assertRaisesRegex(CmisError, "REVOKED"):
            create_emulator_service(self.fixture)
        self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={0xB0}))
        for record in self.fixture.root.glob("decision-*"):
            record.unlink()
        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.service.backend.platform.test_host_probe(1, 0)

    def test_force_kill_mid_write_reconciles_same_insertion(self):
        from multiprocessing import get_context

        from cmis_control import Policy, WriteStatus
        from integration.sonic.emulator_platform import create_emulator_service

        context = get_context("fork")
        with EmulatorFixture({"Ethernet0": 1}) as fixture:
            applied = context.Event()
            hold = context.Event()
            delegated = Policy(write_pages={0xB0})
            original = fixture.sfp_base.write_eeprom
            insertion = fixture.identity(1)

            def crash_after_apply(sfp, offset, length, data):
                result = original(sfp, offset, length, data)
                applied.set()
                hold.wait(10)
                return result

            def serve():
                service = create_emulator_service(fixture, authority="restconf")
                service.set_policy(self.admin, "Ethernet0", delegated)
                with patch.object(fixture.sfp_base, "write_eeprom", crash_after_apply):
                    service.write(self.operator, "Ethernet0", 0xB0, 1, 128, b"\x01\x07")

            worker = context.Process(target=serve)
            worker.start()
            try:
                self.assertTrue(applied.wait(5), "child did not reach the upstream write")
            finally:
                if worker.is_alive():
                    worker.kill()
                worker.join(5)
            self.assertEqual(worker.exitcode, -9)
            with fixture.lock(1):
                self.assertEqual(fixture._read_record("1.mutation")["state"], "applying")
            with self.assertRaisesRegex(CmisError, "REVOKED"):
                create_emulator_service(fixture, authority="netconf")
            service = create_emulator_service(fixture, authority="restconf")
            try:
                self.assertTrue(service.recovery_required)
                service.initialize_from_datastore({"Ethernet0": delegated})
                self.assertEqual(fixture.identity(1), insertion)
                self.assertEqual(service.read(self.operator, "Ethernet0", 0xB0, 1, 128, 2),
                                 b"\x01\x07")
                host = EmulatorPlatform(fixture, host=True)
                for bank in (0, 1):
                    self.assertEqual(service.write(self.operator, "Ethernet0", 0xB0, bank, 128, b"\xff"),
                                     WriteStatus.NOT_PERMITTED)
                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                        host.test_host_probe(1, bank)
                service.set_policy(self.admin, "Ethernet0", Policy())
                for bank in (0, 1):
                    self.assertEqual(service.read(self.operator, "Ethernet0", 0xB0, bank, 128, 2),
                                     b"\x00\x01")
                    self.assertEqual(host.test_host_probe(1, bank), b"\x00\x01")
            finally:
                service.close()

    def test_controller_death_before_group_publication_keeps_both_slots_closed(self):
        from multiprocessing import get_context

        from cmis_control import Policy, WriteStatus
        from integration.sonic.emulator_platform import create_emulator_service

        context = get_context("fork")
        ports = {"Ethernet0": 1, "Ethernet4": 2}
        desired = dict.fromkeys(ports, Policy(write_pages={0xB0}))
        with EmulatorFixture(ports) as fixture:
            publishing, release = context.Event(), context.Event()

            def worker():
                service = create_emulator_service(fixture, authority="restconf")
                transactions = service.policy_transactions
                prepared = transactions.prepare(self.admin, desired)

                def hold_before_publish(_):
                    publishing.set()
                    release.wait(8)

                with patch.object(fixture, "publish_decision", hold_before_publish):
                    transactions.finish(prepared, commit=True)

            process = context.Process(target=worker)
            process.start()
            host = EmulatorPlatform(fixture, host=True)
            try:
                self.assertTrue(publishing.wait(4))
                records = [fixture._read_record(f"{index}.gate") for index in ports.values()]
                self.assertTrue(all(record["owner"] == "remote" for record in records))
                self.assertEqual(records[0]["decision"], records[1]["decision"])
                self.assertFalse(list(fixture.root.glob("decision-*")))
                for index in ports.values():
                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                        host.test_host_probe(index, 0)
            finally:
                if process.is_alive():
                    process.kill()
                process.join(4)
            self.assertEqual(process.exitcode, -9)

            service = create_emulator_service(fixture, authority="restconf")
            try:
                service.initialize_from_datastore(desired)
                with patch.object(fixture.sfp_base, "write_eeprom") as api:
                    for name, index in ports.items():
                        for bank in (0, 1):
                            self.assertEqual(service.write(self.operator, name, 0xB0, bank, 128, b"\xff"),
                                             WriteStatus.NOT_PERMITTED)
                            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                                host.test_host_probe(index, bank)
                    api.assert_not_called()
                for name, index in ports.items():
                    service.set_policy(self.admin, name, Policy())
                    for bank in (0, 1):
                        self.assertEqual(host.test_host_probe(index, bank), b"\x00\x01")
            finally:
                service.close()

    def test_confirmed_return_is_verified_when_controller_reopens(self):
        from cmis_control import Policy
        from integration.sonic.emulator_platform import create_emulator_service

        self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={0xB0}))
        self.write()
        self.write(bank=1)
        self.service.close()
        self.service = create_emulator_service(self.fixture)
        self.addCleanup(self.service.close)
        # The committed datastore no longer has the grant, but the controller exited
        # before publishing the return. Only this verified insertion can be restored.
        self.service.initialize_from_datastore(dict.fromkeys(self.fixture.ports, Policy()))
        for bank in (0, 1):
            self.assertEqual(self.read(bank), b"\x00\x01")

    def test_sysrepo_adapter_callbacks_use_the_emulator(self):
        from integration.yang_server.adapter import Adapter, RPC
        from test_level2_adapter import Session

        adapter = Adapter(self.service)
        delegation = Session(("Ethernet0", [0xB0]))
        inputs = {"interface-name": "Ethernet0", "bank": 1, "page": 0xB0,
                  "offset": 128, "data": "AQc="}

        def write():
            return adapter.rpc("/" + RPC + ":cmis-write", inputs, "rpc", None,
                               user=self.operator.id)

        adapter.change(delegation, "change", 1, None)
        self.assertEqual(write(), {"status": "not-permitted"})
        adapter.change(delegation, "done", 1, None)
        self.assertEqual(write(), {"status": "success", "post-write-value": "AQc="})
        adapter.change(Session(), "change", 2, None)
        adapter.change(Session(), "abort", 2, None)
        self.assertEqual(self.read(1), b"\x01\x07")
        adapter.change(Session(), "change", 3, None)
        adapter.change(Session(), "done", 3, None)
        self.assertEqual(self.read(1), b"\x00\x01")

    def test_sysrepo_missing_done_keeps_multiport_grants_closed(self):
        from cmis_control import Policy, WriteStatus
        from integration.yang_server.adapter import Adapter
        from test_level2_adapter import Session

        class Running(Session):
            def lock(self, module):
                self.locked = module

            def unlock(self, module):
                if self.locked != module:
                    raise RuntimeError("Datastore lock mismatch")
                self.locked = None

            def get_data(self, xpath):
                if self.locked != "ietf-interfaces":
                    raise RuntimeError("Running policy was read without the module lock")
                return super().get_data(xpath)

        adapter = Adapter(self.service)
        ports = ("Ethernet0", "Ethernet4")
        candidate = Session(*((name, [0xB0]) for name in ports))
        adapter.change(candidate, "change", 1, None)
        request = next(iter(adapter.pending_since))
        adapter.pending_since[request] -= 6
        with patch.object(self.fixture.sfp_base, "write_eeprom") as api:
            with self.assertRaisesRegex(CmisError, "REVOKED"):
                adapter.reconcile(Running((ports[0], [0xB0])), self.admin)
            self.assertIn(request, adapter.pending)
            adapter.reconcile(Running(*((name, [0xB0]) for name in ports)), self.admin)
            self.assertFalse(adapter.pending)
            adapter.change(candidate, "done", 1, None)
            for name in ports:
                self.assertEqual(self.service.get_policy(self.operator, name).write_pages, {0xB0})
                for bank in (0, 1):
                    self.assertEqual(self.write(name=name, bank=bank).status, WriteStatus.NOT_PERMITTED)
            api.assert_not_called()
        for name in ports:
            self.service.set_policy(self.admin, name, Policy())
            for bank in (0, 1):
                self.assertEqual(self.service.read(self.operator, name, 0xB0, bank, 128, 2), b"\x00\x01")

    def test_missing_or_corrupt_gate_blocks_only_its_slot(self):
        from cmis_control import Policy, WriteStatus

        grant = Policy(write_pages={0xB0})
        self.service.set_policy(self.admin, "Ethernet4", grant)
        path = self.fixture.root / "1.gate"
        host = EmulatorPlatform(self.fixture, host=True)
        actual_write = self.fixture.sfp_base.write_eeprom
        for missing in (True, False):
            with self.subTest(missing=missing):
                self.service.set_policy(self.admin, "Ethernet0", grant)
                with self.fixture.lock(1):
                    if missing:
                        path.unlink()
                    else:
                        path.write_text("corrupt")
                with patch.object(self.fixture.sfp_base, "write_eeprom", autospec=True,
                                  side_effect=actual_write) as api:
                    for bank in (0, 1):
                        self.assertEqual(self.write(bank=bank).status, WriteStatus.NOT_PERMITTED)
                        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                            host.test_host_probe(1, bank)
                    api.assert_not_called()
                    self.assertEqual(self.write(name="Ethernet4").status, WriteStatus.SUCCESS)
                    self.assertEqual(api.call_count, 1)
                self.service.set_policy(self.admin, "Ethernet0", Policy())
                self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)

    def test_safety_inhibit_requires_clearance_before_restoration(self):
        from cmis_control import Policy, WriteStatus

        self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={0xB0}))
        self.assertEqual(self.write().status, WriteStatus.SUCCESS)
        host = EmulatorPlatform(self.fixture, host=True)
        with self.assertLogs("integration.sonic.emulator_platform", "WARNING") as audit:
            self.assertEqual(host.test_safety_intervention(1), b"\x00\x00")
        expected = f"Host safety intervention fixture={self.fixture.run_id} slot=1 generation=1"
        self.assertEqual([record.getMessage() for record in audit.records], [expected])
        self.assertEqual(self.read(0), b"\x00\x00")
        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
        with self.assertRaises(CmisError):
            self.service.set_policy(self.admin, "Ethernet0", Policy())
        self.assertEqual(self.read(0), b"\x00\x00")
        with self.fixture.lock(1):
            self.fixture.set_safety_inhibit(1, self.fixture.identity(1), False)
        self.assertEqual(self.write().status, WriteStatus.NOT_PERMITTED)
        self.service.set_policy(self.admin, "Ethernet0", Policy())
        self.assertEqual(self.read(0), b"\x00\x01")

    def test_late_write_quarantines_both_banks_and_preserves_restore(self):
        from threading import Event

        from cmis_control import Policy, WriteStatus

        self.service.set_policy(self.admin, "Ethernet0", Policy(write_pages={0xB0}))
        self.service.io_timeout = 0.1
        actual = self.fixture.sfp_base.write_eeprom
        entered, release = Event(), Event()

        def delayed(sfp, offset, count, data):
            entered.set()
            if not release.wait(3):
                return False
            return actual(sfp, offset, count, data)

        slot = self.service.slots.resolve("Ethernet0")
        with patch.object(self.fixture.sfp_base, "write_eeprom", delayed):
            try:
                result = self.write()
                self.assertTrue(entered.is_set(), "upstream write was not claimed")
                self.assertEqual(result.status, WriteStatus.IO_ERROR)
            finally:
                release.set()
                self.service.backend._pending[slot.number].exception(timeout=2)
        for bank in (0, 1):
            self.assertEqual(self.write(bank=bank).status, WriteStatus.NOT_PERMITTED)
        self.assertEqual(self.read(0), b"\x01\x03")
        self.service.set_policy(self.admin, "Ethernet0", Policy())
        self.assertEqual((self.read(0), self.read(1)), (b"\x00\x01",) * 2)


@unittest.skipUnless(sys.platform == "linux" and importlib.util.find_spec("sonic_platform_base")
                     and importlib.util.find_spec("redis") and os.getenv("CMIS_TEST_REDIS_SOCKET"),
                     "requires Linux and isolated Redis")
class EmulatorConfigDBTests(unittest.TestCase):
    def test_restconf_register_edit_persists_and_compensates_watch_conflict(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from time import time

        from redis import Redis
        from redis.client import Pipeline

        from cmis_control import Actor, Policy
        from integration.sonic.emulator_platform import create_emulator_service
        from integration.sonic.restconf.bridge import Bridge
        from integration.sonic.restconf.config_db import ConfigPolicies, REGISTER_VALUES

        name = "Ethernet0"
        key = ConfigPolicies.key(name)
        admin, operator = Actor("cmis-admin", "admin"), Actor("cmis-operator", "operator")
        with (Redis(unix_socket_path=os.environ["CMIS_TEST_REDIS_SOCKET"], db=4, decode_responses=True) as db,
              EmulatorFixture({name: 1}) as fixture, TemporaryDirectory() as directory):
            self.assertFalse(db.exists(key))
            service = create_emulator_service(fixture)
            try:
                config = ConfigPolicies(service, db)
                with Bridge(Path(directory) / "bridge.sock", service, os.getuid(), config) as bridge:
                    def operate(method, part, body=None, actor=operator):
                        return bridge.dispatch({"user": actor.id, "operation": "register",
                                                "deadline_ms": int(time() * 1000) + 3000,
                                                "input": {"interface-name": name, "page": 176, "bank": 1,
                                                          "offset": 128, "part": part, "method": method,
                                                          "content": "", "payload": body}})

                    page = {"cmis-page": [{"page-num": 176, "bank": 1, "value": [
                        {"offset": 128, "size": 2, "value-data": "AQc="}]}]}
                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                        operate("PUT", "cmis-page", page)
                    config.edit(admin, name, lambda _: Policy(write_pages={176}))
                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                        operate("PUT", "cmis-page", page, admin)
                    with self.assertRaisesRegex(CmisError, "NOT_FOUND"):
                        operate("PUT", "value-data", {"value-data": "AQM="})
                    self.assertEqual(operate("PUT", "cmis-page", page), ({}, 201))
                    self.assertEqual(operate("GET", "value-data"), ({"ietf-cmis-control:value-data": "AQc="}, 200))
                    self.assertEqual(service.read(operator, name, 176, 1, 128, 2), b"\x01\x07")

                    execute = Pipeline.execute

                    def conflict(pipe, *args, **kwargs):
                        if any(command[0][:2] == ("HSET", key) for command in pipe.command_stack):
                            db.hset(key, "test-conflict", 1)
                            db.hdel(key, "test-conflict")
                        return execute(pipe, *args, **kwargs)

                    with patch.object(Pipeline, "execute", conflict), self.assertRaisesRegex(CmisError, "REVOKED"):
                        operate("PATCH", "value-data", {"value-data": "AQM="})
                    self.assertEqual(operate("GET", "value-data"), ({"ietf-cmis-control:value-data": "AQc="}, 200))
                    self.assertEqual(service.read(operator, name, 176, 1, 128, 2), b"\x01\x07")
                    self.assertEqual(operate("PATCH", "value-data", {"value-data": "AQM="}), ({}, 204))
                    self.assertEqual(service.read(operator, name, 176, 1, 128, 2), b"\x01\x03")
                    self.assertEqual(operate("DELETE", "cmis-page"), ({}, 204))
                    self.assertEqual(db.hget(key, REGISTER_VALUES), "{}")
                    self.assertEqual(service.read(operator, name, 176, 1, 128, 2), b"\x01\x03")
                    config.edit(admin, name, lambda _: Policy())
                    self.assertEqual(service.read(operator, name, 176, 1, 128, 2), b"\x00\x01")
            finally:
                service.close()
                db.delete(key)

    def test_controller_death_during_bank_restore_and_after_commit(self):
        from contextlib import ExitStack
        from multiprocessing import get_context
        from time import sleep

        from redis import Redis

        from cmis_control import Actor, Policy, WriteStatus
        from integration.sonic.emulator_platform import create_emulator_service
        from integration.sonic.restconf.config_db import ConfigPolicies

        context = get_context("fork")
        interface = "Ethernet0"
        admin, operator = Actor("cmis-admin", "admin"), Actor("cmis-operator", "operator")
        delegated, returned = Policy(write_pages={0xB0}), Policy()
        host_default, remote_value = b"\x00\x01", b"\x01\x07"
        key = ConfigPolicies.key(interface)

        def connect_db():
            return Redis(unix_socket_path=os.environ["CMIS_TEST_REDIS_SOCKET"], db=4,
                         decode_responses=True, socket_timeout=1)

        with connect_db() as db:
            self.assertFalse(db.exists(key))
            for checkpoint in ("bank-0-verified", "bank-1-verified", "removal-committed"):
                with (self.subTest(checkpoint=checkpoint), EmulatorFixture({interface: 1}) as fixture,
                      ExitStack() as cleanup):
                    cleanup.callback(db.delete, key)
                    reached = context.Event()
                    insertion = fixture.identity(1)
                    committed = checkpoint == "removal-committed"
                    last_bank = int(checkpoint != "bank-0-verified")
                    record = fixture.record_mutation

                    def pause():
                        reached.set()
                        sleep(8)
                        raise AssertionError("Worker was not terminated at the test barrier")

                    def record_and_pause(index, identity, offset, value, state):
                        record(index, identity, offset, value, state)
                        if state == "verified" and offset == VENDOR_OFFSETS[last_bank]:
                            pause()

                    def pause_before_finish(_, *, commit, suspended):
                        self.assertTrue(commit)
                        self.assertFalse(suspended)
                        pause()

                    def run_controller():
                        with connect_db() as child_db:
                            service = create_emulator_service(fixture, authority="restconf")
                            try:
                                config = ConfigPolicies(service, child_db)
                                config.edit(admin, interface, lambda _: delegated)
                                for bank in (0, 1):
                                    self.assertEqual(service.write(operator, interface, 0xB0, bank, 128,
                                                                   remote_value), WriteStatus.SUCCESS)
                                barrier = (patch.object(config.transactions, "finish", pause_before_finish)
                                           if committed else patch.object(fixture, "record_mutation", record_and_pause))
                                with barrier:
                                    config.edit(admin, interface, lambda _: returned)
                            finally:
                                service.close()

                    worker = context.Process(target=run_controller)
                    worker.start()
                    try:
                        self.assertTrue(reached.wait(5), "Controller did not reach the restore checkpoint")
                        if not committed:
                            with self.assertRaisesRegex(CmisError, "TIMEOUT"), fixture.lock(1, monotonic() + 0.05):
                                self.fail("Restoring controller did not keep the slot locked")
                    finally:
                        if worker.is_alive():
                            worker.kill()
                        worker.join(5)
                    self.assertEqual(worker.exitcode, -9)

                    with fixture.lock(1), fixture.eeprom(1, insertion) as fd:
                        fixture.require_gate(1, insertion, "blocked")
                        self.assertEqual(fixture.recorded_delegation(1, insertion), interface)
                        observed = tuple(os.pread(fd, 2, offset) for offset in VENDOR_OFFSETS)
                    self.assertEqual(observed, (host_default, host_default if last_bank else remote_value))
                    self.assertEqual(ConfigPolicies.parse(db.hgetall(key)), returned if committed else delegated)

                    service = create_emulator_service(fixture, authority="restconf")
                    try:
                        self.assertTrue(service.recovery_required)
                        host = EmulatorPlatform(fixture, host=True)
                        upstream = fixture.sfp_base.write_eeprom
                        with patch.object(fixture.sfp_base, "write_eeprom", autospec=True, side_effect=upstream) as api:
                            config = ConfigPolicies(service, db)
                            self.assertEqual(service.get_policy(operator, interface), returned if committed else delegated)
                            for bank in (0, 1):
                                self.assertEqual(service.read(operator, interface, 0xB0, bank, 128, 2), observed[bank])
                                self.assertEqual(service.write(operator, interface, 0xB0, bank, 128, remote_value),
                                                 WriteStatus.NOT_PERMITTED)
                                if not committed:
                                    with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                                        host.test_host_probe(1, bank)
                            api.assert_not_called()
                            if not committed:
                                config.edit(admin, interface, lambda _: returned)
                            restores = [(call.args[1], bytes(call.args[3])) for call in api.call_args_list]
                            self.assertEqual(restores, [(VENDOR_OFFSETS[1], host_default)] if last_bank == 0 else [])
                        self.assertEqual(config.read(interface), returned)
                        self.assertEqual(fixture.identity(1), insertion)
                        for bank in (0, 1):
                            self.assertEqual(service.read(operator, interface, 0xB0, bank, 128, 2), host_default)
                            self.assertEqual(host.test_host_probe(1, bank), host_default)
                    finally:
                        service.close()

    def test_inflight_topology_change_suspends_delegation(self):
        from redis import Redis

        from cmis_control import Actor, Policy, WriteStatus
        from integration.sonic.emulator_platform import create_emulator_service
        from integration.sonic.emulator_topology import EmulatorTopology

        db = Redis(unix_socket_path=os.environ["CMIS_TEST_REDIS_SOCKET"], db=4,
                   decode_responses=True, socket_timeout=1)
        paths = ("PORT|Ethernet0", "PORT|Ethernet1", "PORT|Ethernet4")
        self.assertFalse(db.exists(*paths))
        self.addCleanup(db.close)
        self.addCleanup(db.delete, *paths)

        def restore_topology():
            with db.pipeline() as transaction:
                transaction.delete(paths[1])
                transaction.hset(paths[0], mapping={"index": "1", "alias": "Ethernet0", "lanes": "1,2,3,4"})
                transaction.hset(paths[2], mapping={"index": "2", "alias": "Ethernet4", "lanes": "5,6,7,8"})
                transaction.execute()

        def remap():
            db.hset(paths[0], "index", "2")

        def split():
            with db.pipeline() as transaction:
                transaction.hset(paths[0], "lanes", "1,2")
                transaction.hset(paths[1], mapping={"index": "1", "alias": "Ethernet1", "lanes": "3,4"})
                transaction.execute()

        restore_topology()
        admin, operator = Actor("cmis-admin", "admin"), Actor("cmis-operator", "operator")
        fixture = EmulatorFixture({"Ethernet0": 1, "Ethernet4": 2})
        self.addCleanup(fixture.close)
        topology = EmulatorTopology(db, fixture.ports)
        service = create_emulator_service(fixture, topology=topology)
        self.addCleanup(service.close)
        grant = Policy(write_pages={0xB0})
        record = fixture.record_mutation
        upstream = fixture.sfp_base.write_eeprom

        def write(bank=1):
            return service.write_result(operator, "Ethernet0", 0xB0, bank, 128, b"\x01\x07")

        def read_banks(interface):
            slot = fixture.ports[interface]
            with fixture.lock(slot), fixture.eeprom(slot, fixture.identity(slot)) as fd:
                return tuple(os.pread(fd, 2, offset) for offset in VENDOR_OFFSETS)

        for change, after, revert in ((remap, False, False), (split, False, False),
                                     (remap, False, True), (remap, True, False), (split, True, True)):
            with self.subTest(change=change.__name__, after=after, revert=revert):
                service.set_policy(admin, "Ethernet0", grant)

                def record_with_change(index, insertion, offset, value, state):
                    record(index, insertion, offset, value, state)
                    if not after and state == "applying":
                        change()
                        if revert:
                            restore_topology()

                def write_with_change(sfp, offset, count, data):
                    result = upstream(sfp, offset, count, data)
                    if after:
                        change()
                        if revert:
                            restore_topology()
                    return result

                with (patch.object(fixture, "record_mutation", record_with_change),
                      patch.object(fixture.sfp_base, "write_eeprom", autospec=True,
                                   side_effect=write_with_change) as api,
                      self.assertLogs(service.log, level="INFO") as audit):
                    result = write()
                    self.assertEqual(result.status, WriteStatus.IO_ERROR if after else WriteStatus.NOT_PERMITTED)
                    self.assertIsNone(result.post_write_value)
                    self.assertEqual(api.call_count, int(after))
                self.assertEqual([entry.cmis["reason"] for entry in audit.records],
                                 ["WRITE_UNCERTAIN" if after else "REVOKED"])
                restore_topology()
                self.assertEqual(read_banks("Ethernet0"), (b"\x00\x01", b"\x01\x07" if after else b"\x00\x01"))
                self.assertEqual(read_banks("Ethernet4"), (b"\x00\x01",) * 2)
                for bank in (0, 1):
                    self.assertEqual(write(bank).status, WriteStatus.NOT_PERMITTED)
                service.set_policy(admin, "Ethernet0", Policy())
                self.assertEqual(read_banks("Ethernet0"), (b"\x00\x01",) * 2)

    def test_management_return_under_continuous_operator_load(self):
        import json
        import socket
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import contextmanager
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Event
        from time import time

        from redis import Redis
        from revoke_under_load import report, verify_revoke_under_load

        from cmis_control import Actor, Policy, WriteStatus
        from integration.sonic.emulator_platform import create_emulator_service
        from integration.sonic.restconf.bridge import Bridge
        from integration.sonic.restconf.config_db import ConfigPolicies, WRITE_LIST

        interface = "Ethernet0"
        admin, operator = Actor("cmis-admin", "admin"), Actor("cmis-operator", "operator")
        key = ConfigPolicies.key(interface)
        with (Redis(unix_socket_path=os.environ["CMIS_TEST_REDIS_SOCKET"], db=4, decode_responses=True) as db,
              EmulatorFixture({interface: 1}) as fixture, TemporaryDirectory() as directory):
            self.assertFalse(db.exists(key))
            service = create_emulator_service(fixture)
            try:
                config = ConfigPolicies(service, db)
                config.edit(admin, interface, lambda _: Policy(write_pages={176}))
                for bank in (0, 1):
                    status = service.write(operator, interface, 176, bank, 128, b"\x01\x03")
                    self.assertEqual(status, WriteStatus.SUCCESS)
                ordinary = Path(directory) / "rpc.sock"
                management = Path(directory) / "management.sock"
                stopped = Event()

                def exchange(path, actor, operation, payload):
                    frame = {"user": actor.id, "operation": operation, "input": payload,
                             "deadline_ms": int(time() * 1000) + 3000}
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(3)
                        client.connect(os.fspath(path))
                        client.sendall(json.dumps(frame).encode() + b"\n")
                        with client.makefile("rb") as response:
                            return json.loads(response.readline())

                @contextmanager
                def open_client():
                    def request(bank, write):
                        payload = {"interface-name": interface, "page": 176, "bank": bank, "offset": 128}
                        payload.update({"data": "AQc="} if write else {"size": 2})
                        reply = exchange(ordinary, operator, "cmis-write" if write else "cmis-read", payload)
                        if reply.get("error") == "RATE_LIMIT":
                            return "rate-limit"
                        if write:
                            return reply["output"]["status"]
                        self.assertIn(reply["output"]["data"], ("AAE=", "AQM=", "AQc="))
                        return "success"

                    yield request

                actual_write = fixture.sfp_base.write_eeprom
                with (Bridge(ordinary, service, os.getuid(), config) as bridge,
                      bridge.management_queue(management) as handle_ready,
                      ThreadPoolExecutor(1) as server,
                      patch.object(fixture.sfp_base, "write_eeprom", autospec=True, side_effect=actual_write) as api):
                    def serve():
                        while not stopped.is_set():
                            handle_ready()

                    writes_at_return = []

                    def revoke():
                        edit = {"interface-name": interface, "method": "DELETE", "leaf": WRITE_LIST,
                                "page": 176, "payload": None, "content": ""}
                        self.assertEqual(exchange(management, admin, "data", edit), {"output": {}, "status": 204})
                        writes_at_return.append(api.call_count)

                    worker = server.submit(serve)
                    try:
                        elapsed, by_bank = verify_revoke_under_load(open_client, revoke)
                        self.assertEqual(writes_at_return, [api.call_count])
                    finally:
                        stopped.set()
                        with socket.socket(socket.AF_UNIX) as wake:
                            wake.settimeout(1)
                            wake.connect(os.fspath(ordinary))
                            wake.shutdown(socket.SHUT_WR)
                        worker.result(timeout=2)

                self.assertEqual(config.read(interface), Policy())
                with fixture.lock(1), fixture.eeprom(1, fixture.identity(1)) as fd:
                    self.assertEqual(tuple(os.pread(fd, 2, offset) for offset in VENDOR_OFFSETS), (b"\x00\x01",) * 2)
                report(elapsed, by_bank)
            finally:
                service.close()
                db.delete(key)

    def test_management_queue_revokes_during_operator_backlog(self):
        import json
        import socket
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import ExitStack
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Event
        from time import time

        from redis import Redis

        from cmis_control import Actor, Policy, WriteStatus
        from integration.sonic.emulator_platform import create_emulator_service
        from integration.sonic.restconf.bridge import Bridge
        from integration.sonic.restconf.config_db import ConfigPolicies, WRITE_LIST

        db = Redis(unix_socket_path=os.environ["CMIS_TEST_REDIS_SOCKET"], db=4,
                   decode_responses=True, socket_timeout=1)
        key = ConfigPolicies.key("Ethernet0")
        self.assertFalse(db.exists(key))
        self.addCleanup(db.delete, key)
        admin, operator = Actor("cmis-admin", "admin"), Actor("cmis-operator", "operator")
        runtime = TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        fixture = EmulatorFixture({"Ethernet0": 1})
        self.addCleanup(fixture.close)
        service = create_emulator_service(fixture)
        self.addCleanup(service.close)
        config = ConfigPolicies(service, db)
        config.edit(admin, "Ethernet0", lambda _: Policy(write_pages={0xB0}))
        for bank in (0, 1):
            result = service.write_result(operator, "Ethernet0", 0xB0, bank, 128, b"\x01\x03")
            self.assertEqual(result.status, WriteStatus.SUCCESS)

        rpc_path, management_path = (Path(runtime.name) / name for name in ("rpc.sock", "management.sock"))

        def frame(operation, actor, payload):
            return json.dumps({"operation": operation, "user": actor.id, "input": payload,
                               "deadline_ms": int(time() * 1000) + 4000}).encode() + b"\n"

        def receive(client):
            with client.makefile("rb") as reply:
                return json.loads(reply.readline())

        edit = {"interface-name": "Ethernet0", "method": "DELETE", "leaf": WRITE_LIST,
                "page": 0xB0, "payload": None, "content": ""}
        write = {"interface-name": "Ethernet0", "page": 0xB0, "bank": 0,
                 "offset": 128, "data": "AQc="}
        accepted = Event()
        actual_write = fixture.sfp_base.write_eeprom

        with Bridge(rpc_path, service, os.getuid(), config) as bridge, ExitStack() as clients:
            def connect(path, request=None, timeout=2):
                client = clients.enter_context(socket.socket(socket.AF_UNIX))
                client.settimeout(timeout)
                client.connect(os.fspath(path))
                if request is not None:
                    client.sendall(request)
                return client

            accept = bridge.get_request

            def notify_accept():
                connected = accept()
                accepted.set()
                return connected

            with bridge.management_queue(management_path) as handle_ready, ThreadPoolExecutor(1) as runner:
                idle = connect(rpc_path)
                with patch.object(bridge, "get_request", notify_accept):
                    reader = runner.submit(handle_ready)
                    self.assertTrue(accepted.wait(1))
                    queued = []
                    for _ in range(bridge.request_queue_size + 2):
                        try:
                            queued.append(connect(rpc_path, frame("cmis-write", operator, write), timeout=0.05))
                        except (BlockingIOError, TimeoutError):
                            break
                    else:
                        self.fail("The ordinary receive queue was not bounded")
                    self.assertGreaterEqual(len(queued), bridge.request_queue_size)
                    revoke = connect(management_path, frame("data", admin, edit))
                    reader.result(timeout=2)
                self.assertEqual(idle.recv(1), b"")

                with patch.object(fixture.sfp_base, "write_eeprom", autospec=True,
                                  side_effect=actual_write) as upstream:
                    handle_ready()
                    self.assertEqual(receive(revoke), {"output": {}, "status": 204})
                    self.assertEqual(upstream.call_count, 2)
                    for peer in queued:
                        handle_ready()
                        self.assertEqual(receive(peer), {"output": {"status": "not-permitted"}})
                    self.assertEqual(upstream.call_count, 2)

                for path, request in ((management_path, frame("data", operator, edit)),
                                      (rpc_path, frame("data", admin, edit))):
                    denied = connect(path, request)
                    handle_ready()
                    self.assertEqual(receive(denied), {"error": "FORBIDDEN"})

        self.assertEqual(db.hget(key, WRITE_LIST), "[]")
        for bank in (0, 1):
            self.assertEqual(service.read(operator, "Ethernet0", 0xB0, bank, 128, 2), b"\x00\x01")

    def test_bridge_disconnect_before_and_after_platform_write(self):
        import json
        import socket
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Event
        from time import time

        from redis import Redis

        from cmis_control import Actor, Policy
        from integration.sonic.emulator_platform import create_emulator_service
        from integration.sonic.restconf.bridge import Bridge
        from integration.sonic.restconf.config_db import ConfigPolicies, WRITE_LIST

        db = Redis(unix_socket_path=os.environ["CMIS_TEST_REDIS_SOCKET"], db=4,
                   decode_responses=True)
        runtime = TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        fixture = EmulatorFixture({"Ethernet0": 1, "Ethernet4": 2})
        self.addCleanup(fixture.close)
        service = create_emulator_service(fixture, io_timeout=3)
        self.addCleanup(service.close)
        for interface in fixture.ports:
            key = ConfigPolicies.key(interface)
            self.assertFalse(db.exists(key))
            self.addCleanup(db.delete, key)
        config = ConfigPolicies(service, db)
        admin = Actor("cmis-admin", "admin")
        grant = Policy(write_pages={0xB0})
        config.edit(admin, "Ethernet0", lambda _: grant)
        config.edit(admin, "Ethernet4", lambda _: grant)
        path = Path(runtime.name) / "bridge.sock"

        def frame(operation, bank=0, data="AQM=", interface="Ethernet0"):
            address = {"interface-name": interface, "page": 0xB0, "bank": bank, "offset": 128}
            inputs = {**address, "size": 2} if operation == "cmis-read" else {**address, "data": data}
            return json.dumps({"user": "cmis-operator", "operation": operation, "input": inputs,
                               "deadline_ms": int(time() * 1000) + 5000}).encode() + b"\n"

        def send(request):
            client = socket.socket(socket.AF_UNIX)
            try:
                client.settimeout(4)
                client.connect(os.fspath(path))
                client.sendall(request)
            except OSError:
                client.close()
                raise
            return client

        actual_write = fixture.sfp_base.write_eeprom
        with Bridge(path, service, os.getuid(), config) as bridge, ThreadPoolExecutor(1) as runner:
            def exchange(request):
                with send(request) as client:
                    server = runner.submit(bridge.handle_request)
                    with client.makefile("rb") as response:
                        result = json.loads(response.readline())
                    server.result(timeout=4)
                return result["output"]

            def disconnect_during(request, target, name, replacement):
                reached, resume = Event(), Event()

                def pause(*args, **kwargs):
                    return replacement(reached, resume, *args, **kwargs)

                with patch.object(target, name, pause):
                    with send(request) as client:
                        server = runner.submit(bridge.handle_request)
                        try:
                            self.assertTrue(reached.wait(2), "fault injection barrier was not reached")
                            client.shutdown(socket.SHUT_RDWR)
                        finally:
                            resume.set()
                        server.result(timeout=4)

            def both_values():
                return tuple(exchange(frame("cmis-read", bank))["data"] for bank in (0, 1))

            def both_denied():
                for bank in (0, 1):
                    self.assertEqual(exchange(frame("cmis-write", bank)), {"status": "not-permitted"})

            platform = service.backend.platform
            verified_write = platform._write_verified

            def before_claim(reached, resume, *args, **kwargs):
                reached.set()
                self.assertTrue(resume.wait(2))
                return verified_write(*args, **kwargs)

            with patch.object(fixture.sfp_base, "write_eeprom", autospec=True,
                              side_effect=actual_write) as write:
                for complete in (False, True):
                    request = frame("cmis-write")
                    send(request if complete else request[:-1]).close()
                    runner.submit(bridge.handle_request).result(timeout=4)
                disconnect_during(frame("cmis-write"), platform, "_write_verified", before_claim)
                both_denied()
                write.assert_not_called()
            self.assertEqual(both_values(), ("AAE=", "AAE="))
            self.assertEqual(db.hget(config.key("Ethernet0"), WRITE_LIST), "[176]")
            config.edit(admin, "Ethernet0", lambda _: Policy())
            config.edit(admin, "Ethernet0", lambda _: grant)

            calls = []

            def after_mutation(reached, resume, sfp, offset, count, data):
                calls.append(offset)
                result = actual_write(sfp, offset, count, data)
                if len(calls) == 1:
                    reached.set()
                    self.assertTrue(resume.wait(2))
                return result

            with self.assertLogs("root", level="WARNING") as logs:
                disconnect_during(frame("cmis-write", bank=1, data="AQc="), fixture.sfp_base,
                                  "write_eeprom", after_mutation)
            self.assertIn("response lost after cmis-write, suspended slot 1", logs.output[0])
            self.assertEqual(calls, [VENDOR_OFFSETS[1]])
            with patch.object(fixture.sfp_base, "write_eeprom", autospec=True,
                              side_effect=actual_write) as write:
                both_denied()
                write.assert_not_called()
                self.assertEqual(exchange(frame("cmis-write", interface="Ethernet4"))["status"], "success")
                self.assertEqual(write.call_count, 1)
            self.assertEqual(both_values(), ("AAE=", "AQc="))
            self.assertEqual(db.hget(config.key("Ethernet0"), WRITE_LIST), "[176]")
            config.edit(admin, "Ethernet0", lambda _: Policy())
            self.assertEqual(both_values(), ("AAE=", "AAE="))
            both_denied()

            edit_policy = config.edit

            def after_policy_commit(reached, resume, *args, **kwargs):
                result = edit_policy(*args, **kwargs)
                reached.set()
                self.assertTrue(resume.wait(2))
                return result

            edit_request = json.dumps({
                "user": "cmis-admin", "operation": "data", "deadline_ms": int(time() * 1000) + 5000,
                "input": {"interface-name": "Ethernet0", "method": "PUT", "leaf": WRITE_LIST,
                          "page": 176, "payload": {WRITE_LIST: [{"page-num": 176}]}, "content": ""},
            }).encode() + b"\n"
            with self.assertLogs("root", level="WARNING") as logs:
                disconnect_during(edit_request, config, "edit", after_policy_commit)
            self.assertIn("response lost after data, suspended slot 1", logs.output[0])
            self.assertEqual(db.hget(config.key("Ethernet0"), WRITE_LIST), "[176]")
            both_denied()
            config.edit(admin, "Ethernet0", lambda _: Policy())
            self.assertEqual(both_values(), ("AAE=", "AAE="))

    def test_bridge_delegates_and_revokes_with_redis(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from time import time

        from redis import Redis

        from integration.sonic.emulator_platform import create_emulator_service
        from integration.sonic.restconf.bridge import Bridge
        from integration.sonic.restconf.config_db import ConfigPolicies, DEFAULT, WRITE_LIST

        db = Redis(unix_socket_path=os.environ["CMIS_TEST_REDIS_SOCKET"], db=4,
                   decode_responses=True)
        key = ConfigPolicies.key("Ethernet0")
        self.assertFalse(db.exists(key))
        self.addCleanup(db.delete, key)
        runtime = TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        fixture = EmulatorFixture({"Ethernet0": 1})
        self.addCleanup(fixture.close)
        service = create_emulator_service(fixture)
        self.addCleanup(service.close)
        bridge = Bridge(Path(runtime.name) / "cmis.sock", service, os.getuid(),
                        ConfigPolicies(service, db))
        self.addCleanup(bridge.server_close)

        def dispatch(operation, inputs, user):
            return bridge.dispatch({"user": user, "operation": operation, "input": inputs,
                                    "deadline_ms": int(time() * 1000) + 3000})

        def edit(method, leaf, payload, *, page=None, user="cmis-admin"):
            return dispatch("data", {"interface-name": "Ethernet0", "method": method, "leaf": leaf,
                                     "page": page, "payload": payload, "content": ""}, user)

        def rpc(operation="cmis-write", bank=1):
            body = {"interface-name": "Ethernet0", "page": 176, "bank": bank, "offset": 128}
            body.update({"data": "AQc="} if operation == "cmis-write" else {"size": 2})
            return dispatch(operation, body, "cmis-operator")

        row = {WRITE_LIST: [{"page-num": 176}]}
        self.assertEqual(rpc(), {"status": "not-permitted"})
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            edit("PUT", WRITE_LIST, row, page=176, user="cmis-operator")
        self.assertEqual(edit("PUT", WRITE_LIST, row, page=176)[1], 201)
        self.assertEqual(db.hget(key, WRITE_LIST), "[176]")
        self.assertEqual(edit("PUT", DEFAULT, {DEFAULT: "disabled"})[1], 204)
        result, status = edit("GET", "", None)
        self.assertEqual(status, 200)
        self.assertEqual(result["ietf-cmis-control:cmis-control"][WRITE_LIST], row[WRITE_LIST])
        self.assertEqual(rpc(), {"status": "success", "post-write-value": "AQc="})
        self.assertEqual(rpc("cmis-read"), {"data": "AQc="})
        self.assertEqual(edit("DELETE", WRITE_LIST, None, page=176)[1], 204)
        self.assertEqual(db.hget(key, WRITE_LIST), "[]")
        self.assertEqual(rpc(), {"status": "not-permitted"})
        self.assertEqual(edit("DELETE", DEFAULT, None)[1], 204)
        self.assertEqual(rpc("cmis-read"), {"data": "AAE="})

        from redis.client import Pipeline
        from redis.exceptions import ConnectionError

        original_execute = Pipeline.execute
        port_key = "PORT|Ethernet0"
        self.assertFalse(db.exists(port_key))
        self.addCleanup(db.delete, port_key)

        def remap_before_execute(pipeline, *args, **kwargs):
            if any(command[0][0] == "HSET" for command in pipeline.command_stack):
                db.hset(port_key, "index", "2")
            return original_execute(pipeline, *args, **kwargs)

        with patch.object(Pipeline, "execute", remap_before_execute):
            with self.assertRaisesRegex(CmisError, "REVOKED"):
                edit("PUT", WRITE_LIST, row, page=176)
        self.assertEqual(db.hget(key, WRITE_LIST), "[]")
        with self.assertRaisesRegex(CmisError, "REVOKED"):
            rpc()
        db.delete(port_key)
        self.assertEqual(rpc(), {"status": "not-permitted"})

        def fail_before_execute(pipeline, *args, **kwargs):
            if any(command[0][0] == "HSET" for command in pipeline.command_stack):
                raise ConnectionError("simulated disconnect before EXEC")
            return original_execute(pipeline, *args, **kwargs)

        with patch.object(Pipeline, "execute", fail_before_execute):
            with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                edit("PUT", WRITE_LIST, row, page=176)
        self.assertEqual(db.hget(key, WRITE_LIST), "[]")
        self.assertEqual(rpc(), {"status": "not-permitted"})
        self.assertEqual(rpc("cmis-read"), {"data": "AAE="})

        def lose_execute_response(pipeline, *args, **kwargs):
            edit = any(command[0][0] == "HSET" for command in pipeline.command_stack)
            result = original_execute(pipeline, *args, **kwargs)
            if edit:
                raise ConnectionError("simulated response loss after committed EXEC")
            return result

        with patch.object(Pipeline, "execute", lose_execute_response):
            with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                edit("PUT", WRITE_LIST, row, page=176)
        self.assertEqual(db.hget(key, WRITE_LIST), "[176]")
        self.assertEqual(rpc(), {"status": "not-permitted"})
        self.assertEqual(edit("DELETE", WRITE_LIST, None, page=176)[1], 204)
        self.assertEqual(rpc("cmis-read"), {"data": "AAE="})

        def invalid_execute_response(pipeline, *args, **kwargs):
            edit = any(command[0][0] == "HSET" for command in pipeline.command_stack)
            result = original_execute(pipeline, *args, **kwargs)
            return [None] if edit else result

        with patch.object(Pipeline, "execute", invalid_execute_response):
            with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
                edit("PUT", WRITE_LIST, row, page=176)
        self.assertEqual(db.hget(key, WRITE_LIST), "[176]")
        self.assertEqual(rpc(), {"status": "not-permitted"})
        self.assertEqual(edit("DELETE", WRITE_LIST, None, page=176)[1], 204)

        self.assertEqual(edit("PUT", WRITE_LIST, row, page=176)[1], 201)
        with patch.object(db, "info", return_value={"run_id": "simulated-restarted-redis"}):
            with self.assertRaisesRegex(CmisError, "REVOKED"):
                rpc()
            self.assertEqual(rpc(), {"status": "not-permitted"})
            self.assertEqual(edit("DELETE", WRITE_LIST, None, page=176)[1], 204)
