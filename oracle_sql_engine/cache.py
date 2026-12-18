import threading
import time
from collections import OrderedDict


class LRUCache:

    def __init__(self, max_size=500, ttl=None):
        self.max_size = max_size
        self.ttl = ttl
        self.store = OrderedDict()
        self.lock = threading.RLock()

    # -----------------------------------------------------

    def _is_expired(self, entry):
        if self.ttl is None:
            return False
        return (time.time() - entry["timestamp"]) > self.ttl

    # -----------------------------------------------------

    def get(self, key):
        with self.lock:
            key = key.upper()

            if key not in self.store:
                return None

            entry = self.store[key]

            if self._is_expired(entry):
                del self.store[key]
                return None

            self.store.move_to_end(key)
            return entry["value"]

    # -----------------------------------------------------

    def set(self, key, value):
        with self.lock:
            key = key.upper()

            if key in self.store:
                self.store.move_to_end(key)

            self.store[key] = {
                "value": value,
                "timestamp": time.time()
            }

            if len(self.store) > self.max_size:
                self.store.popitem(last=False)

    # -----------------------------------------------------

    def clear(self):
        with self.lock:
            self.store.clear()


# =====================================================
# PERFORMANCE CACHE WRAPPER
# =====================================================

class PerformanceCache:

    def __init__(self):

        self.package_cache = LRUCache(max_size=300, ttl=1800)
        self.dependency_cache = LRUCache(max_size=500, ttl=3600)
        self.table_column_cache = LRUCache(max_size=500, ttl=3600)

    # ---------------- PACKAGE ---------------- #

    def cache_package(self, name, data):
        self.package_cache.set(name, data)

    def get_package(self, name):
        return self.package_cache.get(name)

    # ---------------- DEPENDENCY ---------------- #

    def cache_dependency(self, name, data):
        self.dependency_cache.set(name, data)

    def get_dependency(self, name):
        return self.dependency_cache.get(name)

    # ---------------- TABLE COLUMNS ---------------- #

    def cache_table_columns(self, table, columns):
        self.table_column_cache.set(table, columns)

    def get_table_columns(self, table):
        return self.table_column_cache.get(table)

    # ---------------- CLEAR ALL ---------------- #

    def clear_all(self):
        self.package_cache.clear()
        self.dependency_cache.clear()
        self.table_column_cache.clear()


# Global instance
global_cache = PerformanceCache()