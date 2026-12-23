"""Stage 6 checks: export snapshots to a sink, manifest points at the newest one.

Run: python -m unittest test_stage6 -v
"""
import os
import tempfile
import unittest

from backup import LocalSink, export_snapshot, read_manifest, restore_latest
from store import KVStore
from test_stage2 import Cluster, wait_until


def put(key, value):
    return {"op": "put", "key": key, "value": value}


class ExportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sink = LocalSink(os.path.join(self._tmp.name, "backups"))
        self.store = KVStore()

    def tearDown(self):
        self._tmp.cleanup()

    def test_empty_store_exports_nothing(self):
        self.assertIsNone(export_snapshot(self.store, self.sink))
        self.assertIsNone(read_manifest(self.sink))

    def test_export_writes_blob_and_manifest(self):
        self.store.apply(1, put("a", "1"))
        self.assertEqual(export_snapshot(self.store, self.sink), 1)
        manifest = read_manifest(self.sink)
        self.assertEqual(manifest["latest"]["index"], 1)
        self.assertTrue(self.sink.exists(manifest["latest"]["blob"]))

    def test_manifest_never_moves_backwards(self):
        self.store.apply(1, put("a", "1"))
        self.store.apply(2, put("a", "2"))
        export_snapshot(self.store, self.sink)
        older = KVStore()
        older.apply(1, put("a", "1"))
        export_snapshot(older, self.sink)
        self.assertEqual(read_manifest(self.sink)["latest"]["index"], 2)

    def test_restore_gives_latest_state(self):
        self.store.apply(1, put("a", "1"))
        self.store.apply(2, put("a", "2"))
        self.store.apply(3, put("b", "x"))
        export_snapshot(self.store, self.sink)
        fresh = KVStore()
        self.assertEqual(restore_latest(self.sink, fresh), 3)
        self.assertEqual(fresh.get("a"), "2")
        self.assertEqual(fresh.get("b"), "x")


class ClusterBackupTests(unittest.TestCase):
    def test_backup_from_follower_restores_acked_writes(self):
        cluster = Cluster()
        self.addCleanup(cluster.close)
        wait_until(lambda: len(cluster.leaders()) == 1)
        leader = cluster.leaders()[0]
        for v in range(1, 4):
            leader.propose(put("k", str(v)))
        follower_id = next(i for i in cluster.ids if i != leader.id)
        self.assertTrue(wait_until(lambda: cluster.stores[follower_id].get("k") == "3"))

        with tempfile.TemporaryDirectory() as d:
            sink = LocalSink(d)
            export_snapshot(cluster.stores[follower_id], sink)
            fresh = KVStore()
            restore_latest(sink, fresh)
        self.assertEqual(fresh.get("k"), "3")


if __name__ == "__main__":
    unittest.main()
