"""Virtual SFPs backed by an isolated directory and SONiC's optoe API."""

import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from threading import local
from time import monotonic, sleep

from cmis_control import CmisControlService, CmisError
from cmis_control.backends.sonic import SonicBackend

VIRTUAL_MARKER = "cmis-virtual-v1\n"


def load_ports(root):
    root = Path(root).resolve(strict=True)
    if (root / ".cmis-virtual").read_text() != VIRTUAL_MARKER:
        raise ValueError("Expected a CMIS virtual fixture directory")
    ports = json.loads((root / "ports.json").read_text())
    if not isinstance(ports, dict) or not ports or not all(
        re.fullmatch(r"Ethernet[0-9]+", name) and type(index) is int and index >= 0
        for name, index in ports.items()
    ):
        raise ValueError("Invalid virtual front-panel port map")
    return root, ports


class VirtualPlatform:
    def __init__(self, root, *, allow_host_write=False):
        from sonic_platform_base.sonic_xcvr.sfp_optoe_base import SfpOptoeBase

        self.root, self.ports = load_ports(root)
        self._held = local()
        self.sfps = {}
        platform = self

        class VirtualSfp(SfpOptoeBase):
            def __init__(self, number):
                self.number = number
                self._identity = None
                super().__init__(bank=0)

            def get_eeprom_path(self):
                return str(platform._eeprom(self.number))

            def get_presence(self):
                return platform.identity(self.number) is not None

            def is_replaceable(self):
                return True

            def read_eeprom(self, offset, num_bytes):
                with platform.lock(self.number):
                    if not self.get_presence():
                        return None
                    return super().read_eeprom(offset, num_bytes)

            def write_eeprom(self, offset, num_bytes, write_buffer):
                if not allow_host_write:
                    # A nominal Read can call set_page0() in the upstream implementation.
                    raise CmisError("FORBIDDEN")
                with platform.lock(self.number):
                    if not self.get_presence():
                        return False
                    return super().write_eeprom(offset, num_bytes, write_buffer)

            def get_xcvr_api(self):
                with platform.lock(self.number):
                    identity = platform.identity(self.number)
                    if identity != self._identity:
                        self.remove_xcvr_api()
                        self._identity = identity
                    return super().get_xcvr_api()

        for index in set(self.ports.values()):
            self.sfps[index] = VirtualSfp(index)
        self._observed = {index: self.identity(index) for index in self.sfps}

    def get_sfp(self, index):
        return self.sfps[index]

    def get_change_event(self, timeout):
        deadline = monotonic() + timeout / 1000 if timeout else None
        while True:
            current = {index: self.identity(index) for index in self.sfps}
            changed = {index: "1" if identity is not None else "0"
                       for index, identity in current.items() if identity != self._observed[index]}
            self._observed = current
            if changed or (deadline is not None and monotonic() >= deadline):
                return True, {"sfp": changed}
            sleep(0.05)

    def _eeprom(self, index):
        return self.root / f"{index}.eeprom"

    def identity(self, index):
        try:
            entry = self._eeprom(index).lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(entry.st_mode):
            raise CmisError("FORBIDDEN")
        generation = (self.root / f"{index}.generation").read_text(encoding="ascii")
        return (entry.st_dev, entry.st_ino, generation)

    @contextmanager
    def lock(self, index, deadline=None):
        held = getattr(self._held, "locks", set())
        if index in held:
            yield
            return
        # Stable file shared by service, host and fixture controller.
        fd = os.open(self.root / f"{index}.lock", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if deadline is not None and monotonic() >= deadline:
                        raise CmisError("TIMEOUT") from None
                    sleep(0.005)
                else:
                    break
            if deadline is not None and monotonic() >= deadline:
                raise CmisError("TIMEOUT")
            self._held.locks = held
            held.add(index)
            try:
                yield
            finally:
                held.remove(index)
        finally:
            os.close(fd)


def create_sonic_service(root, *, use_config_db=False):
    from sonic_platform_base.sonic_xcvr.api.public.cmis import CmisApi
    from sonic_platform_base.sonic_xcvr.mem_maps.public.cmis.pages.page import CmisPage
    from sonic_platform_base.sonic_xcvr.sfp_optoe_base import CMIS_MODULE_IDS, SfpOptoeBase

    platform = VirtualPlatform(root)
    if use_config_db:
        from xcvrd.xcvrd_utilities.port_event_helper import get_port_mapping

        mapping = get_port_mapping([""])
        for name, index in platform.ports.items():
            if not mapping.is_logical_port(name) or mapping.logical_port_name_to_physical_port_list(name) != [index]:
                raise ValueError(f"Virtual slot does not match CONFIG_DB PORT index: {name}")

    import logging
    import inspect
    logging.getLogger(__name__).info("SONiC Platform API: %s", inspect.getfile(SfpOptoeBase))
    backend = SonicBackend(platform, CmisPage.linear_offset, CmisApi, CMIS_MODULE_IDS)
    return CmisControlService(backend, platform.ports)
