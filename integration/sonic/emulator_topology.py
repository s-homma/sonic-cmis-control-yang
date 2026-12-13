"""Pin the port mapping of the isolated writable fixture to CONFIG_DB."""

from contextlib import contextmanager
from time import monotonic

from cmis_control import CmisError

# Read the complete PORT table in one Redis turn. The writable fixture runs
# against its own small, isolated CONFIG_DB. Ignore non-topology port fields.
_READ_PORTS = """
local ports = redis.call('KEYS', 'PORT|*')
table.sort(ports)
local rows = {}
for _, port in ipairs(ports) do
    rows[#rows + 1] = {port, redis.call('HMGET', port, 'index', 'alias', 'lanes')}
end
return rows
"""


def open_topology_db():
    from redis import Redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    return Redis(unix_socket_path="/run/redis/redis.sock", db=4, decode_responses=True,
                 socket_timeout=0.15, retry=Retry(NoBackoff(), 0))


class EmulatorTopology:
    def __init__(self, db, ports, *, baseline=None):
        from redis.exceptions import RedisError, WatchError

        self.db = db
        self.redis_error = RedisError
        self.watch_error = WatchError
        self.port_keys = tuple(f"PORT|{name}" for name in sorted(ports))
        if baseline is None:
            baseline = self._read(db, monotonic() + 1)
            expected = {f"PORT|{name}": str(index) for name, index in ports.items()}
            if {key: fields[0] for key, fields in baseline} != expected:
                raise CmisError("REVOKED")
        self.baseline = baseline

    @staticmethod
    def _check_deadline(deadline):
        if monotonic() >= deadline:
            raise CmisError("TIMEOUT")

    def _read(self, db, deadline):
        self._check_deadline(deadline)
        try:
            result = tuple((key, tuple(fields)) for key, fields in db.eval(_READ_PORTS, 0))
        except self.redis_error:
            raise CmisError("IO_FAILURE") from None
        self._check_deadline(deadline)
        return result

    def require(self, deadline, *, db=None):
        if self._read(self.db if db is None else db, deadline) != self.baseline:
            raise CmisError("REVOKED")

    @contextmanager
    def watch(self, deadline):
        with self.db.pipeline() as transaction:
            def begin():
                self._check_deadline(deadline)
                try:
                    transaction.watch(*self.port_keys)
                except self.redis_error:
                    raise CmisError("IO_FAILURE") from None

            def check_watched_ports():
                self._check_deadline(deadline)
                try:
                    transaction.multi()
                    transaction.ping()
                    if transaction.execute() != [True]:
                        raise CmisError("IO_FAILURE")
                except self.watch_error:
                    raise CmisError("REVOKED") from None
                except self.redis_error:
                    raise CmisError("IO_FAILURE") from None
                self._check_deadline(deadline)

            def require_current():
                # Detect edits that were undone between observations of the table.
                check_watched_ports()
                begin()
                self.require(deadline, db=transaction)

            def confirm():
                try:
                    self.require(deadline, db=transaction)
                    check_watched_ports()
                except CmisError:
                    # A write already reached the Platform API. Keep its outcome uncertain.
                    raise CmisError("WRITE_UNCERTAIN") from None

            begin()
            yield require_current, confirm
