"""Stage 4 checks: term, vote and log survive restarts.

Run: python -m unittest test_stage4 -v
"""
import os
import tempfile
import unittest

from raft import RaftNode
from test_stage2 import Cluster, append_req, wait_until


def put(key, value):
    return {"op": "put", "key": key, "value": value}


class PersistenceUnitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self._tmp.name, "a")

    def tearDown(self):
        self._tmp.cleanup()

    def test_term_and_vote_survive_restart(self):
        node = RaftNode("a", {}, data_dir=self.dir)
        vote = lambda cand: {"term": 3, "candidate_id": cand, "last_log_index": 0, "last_log_term": 0}
        self.assertTrue(node.handle_request_vote(vote("b"))["granted"])
        reborn = RaftNode("a", {}, data_dir=self.dir)
        self.assertEqual((reborn.term, reborn.voted_for), (3, "b"))
        self.assertFalse(reborn.handle_request_vote(vote("c"))["granted"])

    def test_log_survives_restart(self):
        node = RaftNode("a", {}, data_dir=self.dir)
        node.handle_append_entries(append_req(term=1, entries=[{"term": 1, "command": put("x", "1")}]))
        reborn = RaftNode("a", {}, data_dir=self.dir)
        self.assertEqual(reborn.log, [{"term": 1, "command": put("x", "1")}])


class RestartTests(unittest.TestCase):
    def test_committed_write_survives_full_cluster_restart(self):
        root = tempfile.TemporaryDirectory()
        try:
            first = Cluster(root=root.name)
            wait_until(lambda: len(first.leaders()) == 1)
            first.leaders()[0].propose(put("a", "1"))
            first.close()                      # whole cluster down, no snapshot taken

            second = Cluster(root=root.name)   # same disks, empty in-memory stores
            try:
                self.assertTrue(wait_until(lambda: len(second.leaders()) == 1))
                self.assertTrue(wait_until(
                    lambda: all(s.get("a") == "1" for s in second.alive_stores())))
            finally:
                second.close()
        finally:
            root.cleanup()


if __name__ == "__main__":
    unittest.main()
