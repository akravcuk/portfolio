"""Stage 3 checks: replication, commit by majority, failover keeps data, log rules.

Run: python -m unittest test_stage3 -v
"""
import unittest

from raft import NotLeader, RaftNode
from test_stage2 import Cluster, append_req, wait_until


def put(key, value):
    return {"op": "put", "key": key, "value": value}


class ReplicationTests(unittest.TestCase):
    def setUp(self):
        self.cluster = Cluster()
        wait_until(lambda: len(self.cluster.leaders()) == 1)

    def tearDown(self):
        self.cluster.close()

    def leader(self):
        return self.cluster.leaders()[0]

    def test_committed_write_reaches_every_node(self):
        self.leader().propose(put("a", "1"))
        self.assertTrue(wait_until(lambda: all(s.get("a") == "1" for s in self.cluster.alive_stores())))

    def test_follower_rejects_write(self):
        follower = next(n for n in self.cluster.nodes.values() if n is not self.leader())
        with self.assertRaises(NotLeader):
            follower.propose(put("a", "1"))

    def test_write_survives_leader_failover(self):
        old = self.leader()
        old.propose(put("a", "1"))
        self.cluster.kill(old.id)
        self.assertTrue(wait_until(lambda: len(self.cluster.leaders()) == 1))
        self.leader().propose(put("b", "2"))
        self.assertTrue(wait_until(lambda: all(
            s.get("a") == "1" and s.get("b") == "2" for s in self.cluster.alive_stores())))

    def test_write_without_majority_is_not_applied(self):
        leader = self.leader()
        for nid in list(self.cluster.alive):
            if nid != leader.id:
                self.cluster.kill(nid)
        with self.assertRaises(TimeoutError):
            leader.propose(put("x", "1"), timeout=0.5)
        self.assertIsNone(self.cluster.stores[leader.id].get("x"))


class LogRuleTests(unittest.TestCase):
    def test_conflicting_entries_are_overwritten(self):
        node = RaftNode("a", {})
        node.log = [{"term": 1, "command": put("x", "old")}]
        reply = node.handle_append_entries(append_req(
            term=2, prev=0, prev_term=0, entries=[{"term": 2, "command": put("x", "new")}], commit=1))
        self.assertTrue(reply["success"])
        self.assertEqual(node.log, [{"term": 2, "command": put("x", "new")}])

    def test_vote_denied_to_candidate_with_older_log(self):
        node = RaftNode("a", {})
        node.log = [{"term": 2, "command": put("x", "1")}]
        reply = node.handle_request_vote(
            {"term": 3, "candidate_id": "b", "last_log_index": 5, "last_log_term": 1})
        self.assertFalse(reply["granted"])


if __name__ == "__main__":
    unittest.main()
