import sys
import threading
import time

def summary(values):
    values = sorted(values)
    n = len(values)
    return (f"n{n} p50 {values[n // 2]:.1f} p95 {values[min(n - 1, (95 * n - 1) // 100)]:.1f} "
            f"max {values[-1]:.1f}")

class Window:
    def __init__(self, name, period=5.0, out=None, clock=time.monotonic):
        self.name = name
        self.period = period
        self.out = out
        self.clock = clock
        self.lock = threading.Lock()
        self.reset(clock())

    def reset(self, now):
        self.started = now
        self.samples = {}
        self.counts = {}

    def add(self, key, ms):
        with self.lock:
            self.samples.setdefault(key, []).append(ms)

    def count(self, key, n=1):
        with self.lock:
            self.counts[key] = self.counts.get(key, 0) + n

    def flush(self, trigger="input"):
        with self.lock:
            return self._flush(trigger)

    def _flush(self, trigger):
        now = self.clock()
        if now - self.started < self.period:
            return None
        if not self.samples.get(trigger):
            self.reset(now)
            return None
        parts = [f"RD timing {self.name} {now - self.started:.1f}s"]
        parts += [f"{key}=[{summary(v)}]" for key, v in sorted(self.samples.items())]
        parts += [f"{key}={n}" for key, n in sorted(self.counts.items())]
        line = " ".join(parts)
        print(line, file=self.out or sys.stderr, flush=True)
        self.reset(now)
        return line

class Stopwatch:

    def __init__(self, window):
        self.window = window

    def __call__(self, key):
        return _Span(self.window, key)

class _Span:
    def __init__(self, window, key):
        self.window, self.key = window, key

    def __enter__(self):
        self.began = time.monotonic()
        return self

    def __exit__(self, *exc):
        self.window.add(self.key, (time.monotonic() - self.began) * 1000)
        return False
