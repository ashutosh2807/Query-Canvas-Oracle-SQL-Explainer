import time
import threading


class Profiler:

    def __init__(self):
        self._timings = {}
        self._start_times = {}
        self._lock = threading.RLock()

    # =====================================================
    # START TIMER
    # =====================================================

    def start(self, key):

        with self._lock:
            key = key.lower()
            self._start_times[key] = time.perf_counter()

    # =====================================================
    # STOP TIMER
    # =====================================================

    def stop(self, key):

        with self._lock:
            key = key.lower()

            if key not in self._start_times:
                return

            elapsed = time.perf_counter() - self._start_times[key]

            if key in self._timings:
                self._timings[key] += elapsed
            else:
                self._timings[key] = elapsed

            del self._start_times[key]

    # =====================================================
    # REPORT
    # =====================================================

    def report(self):

        with self._lock:
            total = sum(self._timings.values())

            return {
                "total_seconds": round(total, 6),
                "breakdown": {
                    k: round(v, 6)
                    for k, v in self._timings.items()
                }
            }

    # =====================================================
    # RESET
    # =====================================================

    def reset(self):

        with self._lock:
            self._timings.clear()
            self._start_times.clear()