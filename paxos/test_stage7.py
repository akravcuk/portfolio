"""Stage 7 checks: restore a whole cluster from a backup, then keep writing.

Run: python -m unittest test_stage7 -v
"""
import os
import tempfile
import unittest

from backup import LocalSink, export_snapshot, restore_cluster
from raft import RaftNode, seed_raft_state
from test_stage2 import Cluster, wait_until


def put(key, value):
    return {"op": "put", "key": key, "value": value}


class RestoreTests(unittest.TestCase):
    def test_restored_cluster_has_backed_up_writes(self):
        with tempfile.TemporaryDirectory() as d:
            sink = LocalSink(os.path.join(d, "backups"))
            first = Cluster()
            wait_until(lambda: len(first.leaders()) == 1)
            first.leaders()[0].propose(put("k", "3"))
            self.assertTrue(wait_until(lambda: all(s.get("k") == "3" for s in first.alive_stores())))
            export_snapshot(first.stores[first.leaders()[0].id], sink)
            first.close()

            root = os.path.join(d, "restored")
            restore_cluster(sink, root, ("n1", "n2", "n3"))
            second = Cluster(root=root)
            try:
                self.assertTrue(wait_until(lambda: len(second.leaders()) == 1))
                self.assertTrue(wait_until(lambda: all(s.get("k") == "3" for s in second.alive_stores())))
            finally:
                second.close()   # inside the with block: the folder must outlive the nodes

    def test_restored_cluster_accepts_new_writes(self):
        # Without a log base, new entries would get indexes that the restored
        # store considers already applied, and they would be silently skipped.
        with tempfile.TemporaryDirectory() as d:
            sink = LocalSink(os.path.join(d, "backups"))
            first = Cluster()
            wait_until(lambda: len(first.leaders()) == 1)
            first.leaders()[0].propose(put("k", "1"))
            self.assertTrue(wait_until(lambda: all(s.get("k") == "1" for s in first.alive_stores())))
            export_snapshot(first.stores[first.leaders()[0].id], sink)
            first.close()

            root = os.path.join(d, "restored")
            restore_cluster(sink, root, ("n1", "n2", "n3"))
            second = Cluster(root=root)
            try:
                wait_until(lambda: len(second.leaders()) == 1)
                second.leaders()[0].propose(put("k", "2"))
                self.assertTrue(wait_until(lambda: all(s.get("k") == "2" for s in second.alive_stores())))
            finally:
                second.close()


class SeedTests(unittest.TestCase):
    def test_seeded_node_starts_after_base(self):
        with tempfile.TemporaryDirectory() as d:
            seed_raft_state(d, 5, 2)
            node = RaftNode("a", {}, data_dir=d)
            self.assertEqual((node.base_index, node.commit_index, node.last_applied), (5, 5, 5))
            self.assertEqual((node.term, node._last_index()), (2, 5))


if __name__ == "__main__":
    unittest.main()
