"""Decode the canonical datastore entries exposed by the writable fixture."""

import base64
import binascii

from cmis_control import CmisError
from cmis_control.backends.base import Address
from cmis_control.backends.sonic_emulator import RESTORE_REGIONS


def decode_binary(wire_data, *, xml=False):
    if not isinstance(wire_data, str) or len(wire_data) > 1024:
        raise CmisError("INVALID_RANGE")
    if xml:
        wire_data = wire_data.translate(str.maketrans("", "", " \t\r\n"))
    if len(wire_data) > 172:
        raise CmisError("INVALID_RANGE")
    try:
        data = base64.b64decode(wire_data, validate=True)
    except (binascii.Error, ValueError):
        raise CmisError("INVALID_RANGE") from None
    if base64.b64encode(data).decode("ascii") != wire_data:
        raise CmisError("INVALID_RANGE")
    return data


def register_address(page, bank, offset, size=2):
    address = Address(page, bank, offset, size)
    if address not in RESTORE_REGIONS:
        raise CmisError("UNSUPPORTED_ADDRESS")
    return address


def register_value(address, encoded, *, xml=False):
    data = decode_binary(encoded, xml=xml)
    if len(data) != address.size:
        raise CmisError("INVALID_RANGE")
    return data


def register_row(address, data):
    return {"offset": address.offset, "size": address.size,
            "value-data": base64.b64encode(data).decode("ascii")}


def register_page(address, data):
    return {"page-num": address.page, "bank": address.bank, "value": [register_row(address, data)]}
