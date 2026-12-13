from threading import Lock

from .errors import CmisError


class RateLimiter:
    def __init__(self, clock, capacity=20, per_second=10):
        self.clock = clock
        self.capacity = capacity
        self.per_second = per_second
        self.buckets = {}
        self.lock = Lock()

    def consume(self, *keys):
        with self.lock:
            now = self.clock()
            updates = {}
            for key in keys:
                tokens, last = self.buckets.get(key, (self.capacity, now))
                tokens = min(self.capacity, tokens + (now - last) * self.per_second)
                if tokens < 1:
                    raise CmisError("RATE_LIMIT")
                updates[key] = (tokens - 1, now)
            self.buckets.update(updates)
