"""KV state machine with snapshot save/restore.

Commands reach the store through `apply(index, command, term)` once Raft
commits them. `submit` is only used in single-node mode (no RaftNode).
"""
import json
import os
import tempfile
import threading


def write_json_atomic(path, payload):
    """Write JSON via a unique temp file + fsync + rename: a crash leaves the old file or the new one, never half of one.

    The temp name is unique per call, so concurrent writers never share a file.
    """
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class KVStore:
    def __init__(self):
        self._data = {}
        self._last_applied = 0
        self._last_term = 0
        self._lock = threading.Lock()
        self._snapshot_lock = threading.Lock()   # serializes snapshot writes: an older one cannot overwrite a newer one

    def submit(self, command):
        """Single-node mode: apply a command at the next index and return that index."""
        with self._lock:
            index = self._last_applied + 1
            self._apply(index, command, 0)
            return index

    def apply(self, index, command, term=0):
        """Apply a committed log entry. Entries at or below last_applied are skipped."""
        with self._lock:
            if index <= self._last_applied:
                return
            self._apply(index, command, term)

    def _apply(self, index, command, term):
        op = command["op"]
        if op == "put":
            self._data[command["key"]] = command["value"]
        elif op == "delete":
            self._data.pop(command["key"], None)
        elif op == "noop":
            pass
        else:
            raise ValueError(f"unknown op: {op}")
        self._last_applied = index
        self._last_term = term

    def get(self, key):
        with self._lock:
            return self._data.get(key)

    def to_payload(self):
        """Consistent copy of the state, safe to serialize outside the lock."""
        with self._lock:
            return {"last_applied": self._last_applied, "last_term": self._last_term,
                    "data": dict(self._data)}

    def load_payload(self, payload):
        with self._lock:
            self._data = payload["data"]
            self._last_applied = payload["last_applied"]
            self._last_term = payload.get("last_term", 0)

    def save_snapshot(self, path):
        with self._snapshot_lock:
            # The payload is taken inside the lock, so later writes never hold older state.
            write_json_atomic(path, self.to_payload())

    def load_snapshot(self, path):
        with open(path, encoding="utf-8") as f:
            self.load_payload(json.load(f))
