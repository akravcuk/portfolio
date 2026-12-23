"""Stage 6-7: export KV snapshots to a sink with a manifest, and restore a cluster from it.

A sink is any object with put(name, data: bytes), get(name) -> bytes and
exists(name) -> bool. LocalSink is a folder. Stage 8 adds a Blob Storage sink
with the same three methods.

Order matters on export: upload the snapshot first, then move the manifest,
so the manifest never points at a blob that does not exist yet.
"""
import argparse
import json
import os
import tempfile

from raft import seed_raft_state
from store import KVStore, write_json_atomic

MANIFEST = "manifest.json"


class LocalSink:
    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def put(self, name, data):
        path = os.path.join(self.root, name)
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".tmp")   # unique temp per call
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def get(self, name):
        with open(os.path.join(self.root, name), "rb") as f:
            return f.read()

    def exists(self, name):
        return os.path.exists(os.path.join(self.root, name))


def snapshot_name(index):
    return f"snapshot-{index:012d}.json"


def read_manifest(sink):
    if not sink.exists(MANIFEST):
        return None
    return json.loads(sink.get(MANIFEST))


def export_snapshot(store, sink):
    """Upload the store's state, then move the manifest forward if this snapshot is newer.

    Returns the exported index, or None if nothing has been applied yet.
    """
    payload = store.to_payload()
    index = payload["last_applied"]
    if index == 0:
        return None
    name = snapshot_name(index)
    sink.put(name, json.dumps(payload).encode("utf-8"))
    current = read_manifest(sink)
    if current is None or index > current["latest"]["index"]:
        manifest = {"latest": {"index": index, "blob": name}}
        sink.put(MANIFEST, json.dumps(manifest).encode("utf-8"))
    return index


def restore_latest(sink, store):
    """Load the snapshot the manifest points at. Returns its index, or None if there is no backup."""
    manifest = read_manifest(sink)
    if manifest is None:
        return None
    store.load_payload(json.loads(sink.get(manifest["latest"]["blob"])))
    return manifest["latest"]["index"]


def restore_cluster(sink, root, ids):
    """Prepare `root` so that Cluster(root=root, ids=ids) starts from the latest backup.

    Each node gets the snapshot file (serve() loads it) and a raft seed at the
    snapshot's (index, term), so the next entries are numbered after it.
    """
    manifest = read_manifest(sink)
    if manifest is None:
        raise FileNotFoundError("no backup in sink")
    os.makedirs(root, exist_ok=True)
    payload = json.loads(sink.get(manifest["latest"]["blob"]))
    for nid in ids:
        write_json_atomic(os.path.join(root, f"snap-{nid}.json"), payload)
        seed_raft_state(os.path.join(root, f"raft-{nid}"), payload["last_applied"], payload["last_term"])


def sink_from_target(target):
    if target.startswith("azure:"):
        from blob_sink import BlobSink      # needs azure-storage-blob and AZURE_STORAGE_CONNECTION_STRING
        return BlobSink(target[len("azure:"):])
    return LocalSink(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export a node snapshot file (from POST /snapshot) to a backup sink.")
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--target", required=True, help="local folder, or azure:<container>")
    args = parser.parse_args()
    store = KVStore()
    with open(args.snapshot, encoding="utf-8") as f:
        store.load_payload(json.load(f))
    index = export_snapshot(store, sink_from_target(args.target))
    print("exported index", index if index is not None else "(nothing applied yet)")
