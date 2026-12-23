"""Stage 2 checks: leader election, failover, term rules. Also hosts the Cluster helper.

Run: python -m unittest test_stage2 -v
"""
import os
import tempfile
import threading
import time
import unittest

from raft import RaftNode, http_post
from server import serve


def wait_until(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return False


def append_req(term, leader="b", prev=0, prev_term=0, entries=(), commit=0):
    return {"term": term, "leader_id": leader, "prev_log_index": prev,
            "prev_log_term": prev_term, "entries": list(entries), "leader_commit": commit}


class Network:
    """Drops RPCs between cut-off nodes. Every node sends through here."""

    def __init__(self):
        self.blocked = set()
        self.url_to_id = {}

    def isolate(self, nid):
        for other in self.url_to_id.values():
            if other != nid:
                self.blocked.add((nid, other))
                self.blocked.add((other, nid))

    def heal(self):
        self.blocked.clear()

    def transport_for(self, src):
        def send(url, path, payload):
            dst = self.url_to_id[url]
            if (src, dst) in self.blocked:
                return None
            return http_post(url, path, payload)
        return send


class Cluster:
    """Real HTTP servers in this process, each with a RaftNode and KVStore."""

    def __init__(self, ids=("n1", "n2", "n3"), root=None):
        self._tmp = None
        if root is None:
            self._tmp = tempfile.TemporaryDirectory()
            root = self._tmp.name
        self.root, self.ids = root, ids
        self.network = Network()
        self.servers, self.nodes, self.stores, self.ports = {}, {}, {}, {}
        self.alive = set(ids)
        for nid in ids:
            srv, store = serve(0, self._snap(nid))
            self.servers[nid], self.stores[nid] = srv, store
            self.ports[nid] = srv.server_address[1]
            self.network.url_to_id[self._url(nid)] = nid
        for nid in ids:
            self._start_node(nid)

    def _url(self, nid):
        return f"http://127.0.0.1:{self.ports[nid]}"

    def _snap(self, nid):
        return os.path.join(self.root, f"snap-{nid}.json")

    def _start_node(self, nid):
        peers = {p: self._url(p) for p in self.ids if p != nid}
        node = RaftNode(nid, peers, apply_fn=self.stores[nid].apply,
                        transport=self.network.transport_for(nid),
                        data_dir=os.path.join(self.root, f"raft-{nid}"))
        self.servers[nid].raft = node
        self.nodes[nid] = node
        threading.Thread(target=self.servers[nid].serve_forever, daemon=True).start()
        node.start()

    def leaders(self):
        return [self.nodes[i] for i in self.alive if self.nodes[i].role == "leader"]

    def alive_stores(self):
        return [self.stores[i] for i in self.alive]

    def kill(self, nid):
        self.alive.discard(nid)
        self.nodes[nid].stop()
        self.servers[nid].shutdown()
        self.servers[nid].server_close()

    def restart(self, nid):
        """Bring a killed node back on the same port, with the same disk and an empty store."""
        self.servers[nid], self.stores[nid] = serve(self.ports[nid], self._snap(nid))
        self.alive.add(nid)
        self._start_node(nid)

    def close(self):
        for nid in list(self.alive):
            self.kill(nid)
        if self._tmp:
            self._tmp.cleanup()


class ElectionTests(unittest.TestCase):
    def setUp(self):
        self.cluster = Cluster()

    def tearDown(self):
        self.cluster.close()

    def test_one_leader_is_elected(self):
        self.assertTrue(wait_until(lambda: len(self.cluster.leaders()) == 1))
        time.sleep(0.5)  # stays stable: heartbeats keep followers quiet
        self.assertEqual(len(self.cluster.leaders()), 1)

    def test_followers_agree_on_leader(self):
        wait_until(lambda: len(self.cluster.leaders()) == 1)
        leader = self.cluster.leaders()[0]
        time.sleep(0.2)
        followers = [n for n in self.cluster.nodes.values() if n is not leader]
        self.assertTrue(all(f.leader_id == leader.id for f in followers))
        self.assertTrue(all(f.term == leader.term for f in followers))

    def test_failover_elects_new_leader_with_higher_term(self):
        wait_until(lambda: len(self.cluster.leaders()) == 1)
        old = self.cluster.leaders()[0]
        old_term = old.term
        self.cluster.kill(old.id)
        self.assertTrue(wait_until(
            lambda: len(self.cluster.leaders()) == 1 and self.cluster.leaders()[0] is not old))
        self.assertGreater(self.cluster.leaders()[0].term, old_term)


class RuleTests(unittest.TestCase):
    def test_votes_at_most_once_per_term(self):
        node = RaftNode("a", {})
        vote = lambda cand: {"term": 1, "candidate_id": cand, "last_log_index": 0, "last_log_term": 0}
        self.assertTrue(node.handle_request_vote(vote("b"))["granted"])
        self.assertFalse(node.handle_request_vote(vote("c"))["granted"])
        self.assertTrue(node.handle_request_vote(vote("b"))["granted"])

    def test_higher_term_makes_leader_step_down(self):
        node = RaftNode("a", {})
        node.role = "leader"
        node.term = 2
        node.handle_append_entries(append_req(term=5))
        self.assertEqual(node.role, "follower")
        self.assertEqual(node.term, 5)
        self.assertEqual(node.leader_id, "b")

    def test_stale_leader_is_rejected(self):
        node = RaftNode("a", {})
        node.term = 5
        reply = node.handle_append_entries(append_req(term=3))
        self.assertFalse(reply["success"])
        self.assertEqual(reply["term"], 5)


if __name__ == "__main__":
    unittest.main()
