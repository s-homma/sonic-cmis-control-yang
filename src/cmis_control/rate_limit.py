from threading import Lock

from .errors import CmisError


class RateLimiter:
    def __init__(self, clock, capacity=20, per_second=10):
        self.clock = clock
        self.capacity = capacity
        self.per_second = per_second
        self.buckets = {}
        self.lock = Lock()

    def consume(self, interface):
        with self.lock:
            now = self.clock()
            tokens, last = self.buckets.get(interface, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.per_second)
            if tokens < 1:
                raise CmisError("RATE_LIMIT")
            self.buckets[interface] = (tokens - 1, now)
