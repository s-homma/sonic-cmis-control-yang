"""Platform entry point used by unmodified xcvrd in the isolated test image."""

import os

from integration.sonic.virtual_platform import VirtualPlatform


class Platform:
    def __init__(self):
        self.chassis = VirtualPlatform(os.environ["CMIS_VIRTUAL_ROOT"], allow_host_write=True)

    def get_chassis(self):
        return self.chassis
