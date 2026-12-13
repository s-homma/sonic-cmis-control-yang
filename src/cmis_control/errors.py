from enum import Enum


class WriteStatus(str, Enum):
    SUCCESS = "success"
    NOT_PERMITTED = "not-permitted"
    IO_ERROR = "io-error"
    INVALID_PARAMS = "invalid-params"


class CmisError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason

    @property
    def write_status(self) -> WriteStatus:
        if self.reason in {"INVALID_RANGE", "UNKNOWN_INTERFACE", "UNSUPPORTED_ADDRESS"}:
            return WriteStatus.INVALID_PARAMS
        if self.reason in {"ABSENT", "STALE_MODULE", "TIMEOUT", "IO_FAILURE", "WRITE_UNCERTAIN"}:
            return WriteStatus.IO_ERROR
        return WriteStatus.NOT_PERMITTED
