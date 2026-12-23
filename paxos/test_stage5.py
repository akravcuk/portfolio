"""Stage 5 checks: network partitions and crash/restart.

Run: python -m unittest test_stage5 -v
"""
import time
import unittest

from raft import NotLeader
from test_stage2 import Cluster, wait_until


def put_value(value):
    return {"op": "put", "key": "k", "value": str(value)}


class FaultTests(unittest.TestCase):
    def setUp(self):
        self.cluster = Cluster()
        wait_until(lambda: len(self.cluster.leaders()) == 1)

    def tearDown(self):
        self.cluster.close()

    def write(self, value, attempts=50):
        """Retry a put until a leader acks it. `put` is idempotent, so retrying is safe."""
        for _ in range(attempts):
            leaders = self.cluster.leaders()
            if leaders:
                leader = max(leaders, key=lambda n: n.term)   # ignore a stale, isolated leader
                try:
                    leader.propose(put_value(value), timeout=0.5)
                    return
                except (NotLeader, TimeoutError):
                    pass
            time.sleep(0.1)
        self.fail(f"write {value} was never acknowledged")

    def test_isolated_leader_is_replaced_and_no_acked_write_is_lost(self):
        for v in range(1, 6):
            self.write(v)
        old = self.cluster.leaders()[0]
        self.cluster.network.isolate(old.id)
        self.assertTrue(wait_until(lambda: any(n.id != old.id for n in self.cluster.leaders())))
        for v in range(6, 11):
            self.write(v)
        self.cluster.network.heal()
        self.assertTrue(wait_until(lambda: all(s.get("k") == "10" for s in self.cluster.alive_stores())))
        self.assertTrue(wait_until(lambda: old.role == "follower"))

    def test_restarted_node_catches_up_and_keeps_acked_writes(self):
        for v in range(1, 6):
            self.write(v)
        old = self.cluster.leaders()[0]
        self.cluster.kill(old.id)
        self.assertTrue(wait_until(lambda: len(self.cluster.leaders()) == 1))
        for v in range(6, 11):
            self.write(v)
        self.cluster.restart(old.id)
        self.assertTrue(wait_until(lambda: all(s.get("k") == "10" for s in self.cluster.alive_stores())))

    def test_known_limitation_isolated_leader_serves_stale_reads(self):
        """Documents a limit, not a fix: a leader cut off from the majority still
        answers GET from its local store. Linearizable reads need ReadIndex or a
        lease, and this project does not implement either."""
        for v in range(1, 6):
            self.write(v)
        old = self.cluster.leaders()[0]
        self.cluster.network.isolate(old.id)
        self.assertTrue(wait_until(lambda: any(n.id != old.id for n in self.cluster.leaders())))
        for v in range(6, 11):
            self.write(v)
        self.assertEqual(self.cluster.stores[old.id].get("k"), "5")   # stale: 10 was acked
        self.cluster.network.heal()


if __name__ == "__main__":
    unittest.main()
