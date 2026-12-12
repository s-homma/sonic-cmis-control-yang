import logging
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from cmis_control import Actor, CmisError, Policy, WriteStatus, create_mock_service

ADMIN = Actor("admin", "admin")
OPERATOR = Actor("controller", "operator")
PORT = "Ethernet0"
PAGE = 0xB0
DELEGATED = Policy(write_pages={PAGE})
INITIAL = b"\x00\x01"


class Level1Tests(unittest.TestCase):
    def setUp(self):
        self.service = create_mock_service(
            interfaces={PORT: 0, "Ethernet1": 0, "Ethernet4": 1}
        )
        self.host = self.service.host
        self.backend = self.service.backend

    def read(self, bank=0, offset=128, size=2, interface=PORT):
        return self.service.read(OPERATOR, interface, PAGE, bank, offset, size)

    def write(self, data=b"\x01\x03", bank=0, offset=128, interface=PORT):
        return self.service.write(OPERATOR, interface, PAGE, bank, offset, data)

    def allow(self, policy=DELEGATED):
        self.service.set_policy(ADMIN, PORT, policy)

    def host_value(self, bank=0):
        return self.host.read(PORT, PAGE, bank, 128, 2)

    def test_end_to_end(self):
        info = self.service.get_info(OPERATOR, PORT)
        self.assertTrue(info.cmis_enabled)
        self.assertEqual(info.cmis_version, "5.0")
        self.assertEqual(self.read(), INITIAL)
        self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)
        self.assertEqual(self.read(), INITIAL)
        self.allow()
        before = len(self.backend.history)
        self.allow()
        self.assertEqual(len(self.backend.history), before)
        self.assertEqual(self.write(), WriteStatus.SUCCESS)
        self.assertEqual(len(self.backend.history), before + 1)
        self.assertEqual(self.read(), b"\x01\x03")
        self.assertEqual(self.write(b"\x01\x07", bank=1), WriteStatus.SUCCESS)
        self.assertEqual(self.read(interface="Ethernet4"), INITIAL)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.host.write("Ethernet1", PAGE, 1, 128, INITIAL)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.service.set_policy(ADMIN, "Ethernet1", DELEGATED)
        self.allow(Policy("disabled", write_pages={PAGE}))
        self.assertEqual(self.write(b"\x01\x04"), WriteStatus.SUCCESS)
        self.allow(Policy("disabled"))
        self.assertEqual(self.host_value(), INITIAL)
        self.assertEqual(self.host_value(1), INITIAL)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.read()
        self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)
        self.host.write(PORT, PAGE, 1, 128, b"\x01\x02")

    def test_memory_regions_and_boundaries(self):
        self.assertEqual(self.service.read(OPERATOR, PORT, 0, 0, 128), b"\x11")
        self.assertEqual(self.read(offset=130), b"\x00\x2a")
        self.assertEqual(self.read(bank=1, offset=130), b"\x00\x2b")
        for offset in (127, 255):
            self.assertEqual(self.read(offset=offset, size=1), b"\x00")
        before = len(self.backend.history)
        for page, bank, offset, size in (
            (-1, 0, 0, 1), (0, True, 0, 1), (0, 0, 256, 1),
            (0, 0, 0, 0), (0, 0, 127, 2), (0, 0, 255, 2),
            (PAGE, 2, 128, 1), (8, 0, 128, 1),
        ):
            with self.subTest(address=(page, bank, offset, size)), self.assertRaises(CmisError):
                self.service.read(OPERATOR, PORT, page, bank, offset, size)
        self.assertEqual(len(self.backend.history), before)
        self.assertEqual(self.write(b""), WriteStatus.INVALID_PARAMS)
        self.assertEqual(self.write("AQM="), WriteStatus.INVALID_PARAMS)
        self.assertEqual(self.write(interface="missing"), WriteStatus.INVALID_PARAMS)
        self.allow()
        self.assertEqual(self.write(offset=129), WriteStatus.NOT_PERMITTED)
        self.assertEqual(self.read(), INITIAL)

    def test_forbidden_regions_and_roles(self):
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.service.set_policy(OPERATOR, PORT, DELEGATED)
        for page in range(0x9F, 0xB0):
            with self.subTest(page=page), self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                self.allow(Policy(write_pages={page}))
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.allow(Policy(write_pages={0}))
        self.backend.shared_exclusion = False
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.allow()
        self.assertEqual(self.service.get_policy(ADMIN, PORT), Policy())
        self.backend.shared_exclusion = True
        self.allow()
        before = len(self.backend.history)
        self.assertEqual(self.write(offset=0), WriteStatus.NOT_PERMITTED)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.read(offset=7, size=2)
        self.assertEqual(len(self.backend.history), before)
        self.assertEqual(self.host.read(PORT, 0, 0, 8), b"\xa5")
        self.assertEqual(self.host.read(PORT, 0, 0, 8), b"\x00")

    def test_policy_matrix(self):
        for default in ("read-only", "disabled"):
            for allow_read in (False, True):
                for allow_write in (False, True):
                    with self.subTest(default=default, read=allow_read, write=allow_write):
                        self.allow(Policy(default, {PAGE} if allow_read else set(),
                                          {PAGE} if allow_write else set()))
                        if default == "read-only" or allow_read or allow_write:
                            self.assertEqual(self.read(), INITIAL)
                        else:
                            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                                self.read()
                        expected = WriteStatus.SUCCESS if allow_write else WriteStatus.NOT_PERMITTED
                        self.assertEqual(self.write(INITIAL), expected)
                        if default == "disabled":
                            with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
                                self.read(offset=0)

    def test_host_custom_settings_and_recovery(self):
        self.host.write(PORT, PAGE, 1, 128, b"\x01\x09")
        self.backend.faults[("write", 0, 1)] = "error"
        self.allow()
        self.assertEqual(self.write(), WriteStatus.SUCCESS)
        with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
            self.allow(Policy())
        self.assertEqual(self.service.get_policy(ADMIN, PORT), Policy())
        self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.host.write(PORT, PAGE, 0, 128, INITIAL)
        with self.assertRaisesRegex(CmisError, "FORBIDDEN"):
            self.allow()
        self.allow(Policy())
        self.assertEqual(self.host_value(), INITIAL)
        self.assertEqual(self.host_value(1), b"\x01\x09")
        self.allow()
        self.host.intervene(PORT, PAGE, 0, 128, b"\x00\x02")
        self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)
        self.assertEqual(self.host_value(), b"\x00\x02")

    def test_suppression_failure_is_atomic(self):
        self.host.fail_suppress = True
        with self.assertRaisesRegex(CmisError, "IO_FAILURE"):
            self.allow()
        self.assertEqual(self.service.get_policy(ADMIN, PORT), Policy())
        self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)
        self.host.write(PORT, PAGE, 0, 128, INITIAL)

    def test_presence_and_non_cmis(self):
        self.allow()
        self.service.replace_module(PORT, present=False)
        self.assertFalse(self.service.get_info(OPERATOR, PORT).present)
        self.assertEqual(self.write(), WriteStatus.IO_ERROR)
        self.service.replace_module(PORT, cmis=False)
        self.assertFalse(self.service.get_info(OPERATOR, PORT).cmis_enabled)
        self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)
        self.service.replace_module(PORT)
        self.assertEqual(self.read(), INITIAL)
        self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)

    def test_backend_errors_timeout_and_audit(self):
        self.service.io_timeout = 0.03
        with self.assertLogs("cmis_control.audit", logging.INFO) as logs:
            for fault, reason in (("error", "IO_FAILURE"), ("short", "IO_FAILURE"), (1, "TIMEOUT")):
                self.backend.faults[("read", 0, 0)] = fault
                with self.assertRaisesRegex(CmisError, reason):
                    self.read()
                self.assertEqual(self.read(), INITIAL)
            self.assertEqual(self.write(), WriteStatus.NOT_PERMITTED)
        audit = [record.cmis for record in logs.records]
        self.assertEqual([item["reason"] for item in audit],
                         ["IO_FAILURE", "OK", "IO_FAILURE", "OK", "TIMEOUT", "OK", "FORBIDDEN"])
        self.assertEqual(audit[-1]["actor"], "controller")
        self.assertEqual(audit[-1]["size"], 2)
        self.assertNotIn("data", audit[-1])

    def test_rate_limit(self):
        now = [0.0]
        self.service = create_mock_service(clock=lambda: now[0])
        for _ in range(20):
            self.assertEqual(self.read(), INITIAL)
        with self.assertRaisesRegex(CmisError, "RATE_LIMIT"):
            self.read()
        self.assertEqual(self.read(interface="Ethernet4"), INITIAL)
        now[0] += 0.1
        self.assertEqual(self.read(), INITIAL)
        with self.assertRaisesRegex(CmisError, "RATE_LIMIT"):
            self.read()

    def test_timed_out_write_has_no_late_side_effect(self):
        self.allow()
        self.service.io_timeout = 0.03
        self.backend.faults[("write", 0, 0)] = 1
        self.assertEqual(self.write(), WriteStatus.IO_ERROR)
        self.assertEqual(self.read(), INITIAL)
        self.assertEqual(self.write(), WriteStatus.SUCCESS)
        self.assertEqual(self.read(), b"\x01\x03")

    def test_alias_serializes_page_bank_selection(self):
        selected, queued, release = Event(), Event(), Event()
        slot = self.service.slots.resolve(PORT)
        original_lock = slot.io

        class ObservedLock:
            def acquire(self, **options):
                from threading import current_thread
                if current_thread().name.startswith("alias"):
                    queued.set()
                return original_lock.acquire(**options)

            def release(self):
                original_lock.release()

        def pause(operation, current_slot, address):
            if current_slot is slot and address.bank == 0:
                selected.set()
                if not release.wait(4):
                    raise AssertionError("test did not release transfer")

        slot.io = ObservedLock()
        self.backend.after_select = pause
        with ThreadPoolExecutor(1) as first, ThreadPoolExecutor(1, "alias") as second:
            bank_zero = first.submit(self.read, 0, 130)
            try:
                self.assertTrue(selected.wait(2))
                bank_one = second.submit(self.read, 1, 130, 2, "Ethernet1")
                self.assertTrue(queued.wait(2))
                self.assertEqual(len(self.backend.history), 1)
                self.assertEqual(self.read(interface="Ethernet4"), INITIAL)
            finally:
                release.set()
            self.assertEqual(bank_zero.result(timeout=3), b"\x00\x2a")
            self.assertEqual(bank_one.result(timeout=3), b"\x00\x2b")

    def test_waiting_write_is_invalidated(self):
        for mode in ("revoke", "policy", "replace"):
            with self.subTest(mode=mode):
                self._race(mode)

    def _race(self, mode):
        self.setUp()
        self.allow()
        selected, release, queued, closed = (Event() for _ in range(4))
        slot = self.service.slots.resolve(PORT)
        io_lock = slot.io

        def pause(operation, current_slot, address):
            if operation == "write" and current_slot is slot and not selected.is_set():
                selected.set()
                if not release.wait(4):
                    raise AssertionError("test did not release transfer")

        class ObservedLock:
            def acquire(self, **options):
                from threading import current_thread
                name = current_thread().name
                if name.startswith("queued"):
                    queued.set()
                if name.startswith("change"):
                    closed.set()
                return io_lock.acquire(**options)

            def release(self):
                io_lock.release()

            def __enter__(self):
                self.acquire()

            def __exit__(self, *exc):
                self.release()

        def change():
            if mode == "replace":
                self.service.replace_module(PORT)
            elif mode == "policy":
                self.allow(Policy("disabled", write_pages={PAGE}))
            else:
                self.allow(Policy())
                self.allow()

        self.backend.after_select = pause
        slot.io = ObservedLock()
        with ThreadPoolExecutor(1) as running, ThreadPoolExecutor(1, "queued") as waiting, \
                ThreadPoolExecutor(1, "change") as management:
            started = running.submit(self.write)
            try:
                self.assertTrue(selected.wait(2))
                pending = waiting.submit(self.write, b"\x01\x07", 1)
                self.assertTrue(queued.wait(2))
                self.assertEqual(self.read(interface="Ethernet4"), INITIAL)
                updated = management.submit(change)
                self.assertTrue(closed.wait(2))
                self.assertFalse(pending.done())
                self.assertFalse(updated.done())
            finally:
                release.set()
            expected = WriteStatus.IO_ERROR if mode == "replace" else WriteStatus.SUCCESS
            self.assertEqual(started.result(timeout=3), expected)
            rejected = WriteStatus.IO_ERROR if mode == "replace" else WriteStatus.NOT_PERMITTED
            self.assertEqual(pending.result(timeout=3), rejected)
            updated.result(timeout=3)
        self.assertEqual(self.host_value(1), INITIAL)
        bank_zero = b"\x01\x03" if mode == "policy" else INITIAL
        self.assertEqual(self.host_value(0), bank_zero)


if __name__ == "__main__":
    unittest.main()
