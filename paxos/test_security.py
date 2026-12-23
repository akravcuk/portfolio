"""Security checks: Host/Origin filtering, sender checks on Raft RPCs, concurrent snapshot writes.

Run: python -m unittest test_security -v
"""
import http.client
import json
import os
import tempfile
import threading
import unittest

from raft import RaftNode
from server import serve
from store import KVStore


class HttpGuardTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.server, self.store = serve(0, os.path.join(self._dir.name, "snap.json"))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._dir.cleanup()

    def _request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request(method, path, body=body, headers=headers or {})
        status = conn.getresponse().status
        conn.close()
        return status

    def test_foreign_host_header_is_rejected(self):   # DNS rebinding
        self.assertEqual(self._request("GET", "/kv/x", {"Host": "evil.example"}), 403)

    def test_origin_header_is_rejected(self):         # cross-origin browser request
        self.assertEqual(self._request("GET", "/kv/x", {"Origin": "http://evil.example"}), 403)

    def test_local_request_still_works(self):
        self.assertEqual(self._request("PUT", "/kv/x", body="1"), 204)
        self.assertEqual(self._request("GET", "/kv/x"), 200)


class RaftSenderTests(unittest.TestCase):
    def test_vote_request_from_unknown_sender_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            srv, _ = serve(0, os.path.join(d, "snap.json"))
            srv.raft = RaftNode("n1", {"n2": "http://127.0.0.1:1"})
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1])
                body = json.dumps({"term": 9, "candidate_id": "intruder",
                                   "last_log_index": 0, "last_log_term": 0})
                conn.request("POST", "/raft/request_vote", body=body,
                             headers={"Content-Type": "application/json"})
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()
                self.assertEqual(srv.raft.term, 0)   # the intruder did not move our term
            finally:
                srv.shutdown()
                srv.server_close()


class RaftFieldTests(unittest.TestCase):
    """The sender check must read the same field the handler uses."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.srv, _ = serve(0, os.path.join(self._dir.name, "snap.json"))
        self.srv.raft = RaftNode("n1", {"n2": "http://127.0.0.1:1"})
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self._dir.cleanup()

    def _post(self, path, payload):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1])
        conn.request("POST", path, body=json.dumps(payload),
                     headers={"Content-Type": "application/json"})
        status = conn.getresponse().status
        conn.close()
        return status

    def test_append_entries_checks_leader_id_not_candidate_id(self):
        # A known candidate_id must not authorize an unknown leader_id.
        status = self._post("/raft/append_entries", {
            "term": 1, "candidate_id": "n2", "leader_id": "intruder",
            "prev_log_index": 0, "prev_log_term": 0, "entries": [], "leader_commit": 0})
        self.assertEqual(status, 403)

    def test_vote_checks_candidate_id_not_leader_id(self):
        status = self._post("/raft/request_vote", {
            "term": 1, "leader_id": "n2", "candidate_id": "intruder",
            "last_log_index": 0, "last_log_term": 0})
        self.assertEqual(status, 403)

    def test_non_string_sender_is_rejected(self):
        status = self._post("/raft/request_vote", {
            "term": 1, "candidate_id": ["n2"], "last_log_index": 0, "last_log_term": 0})
        self.assertEqual(status, 403)


class SnapshotRaceTests(unittest.TestCase):
    def test_concurrent_snapshots_leave_a_valid_file(self):
        store = KVStore()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "snap.json")
            errors = []

            def writer(i):
                try:
                    store.apply(i + 1, {"op": "put", "key": "k", "value": str(i)})
                    store.save_snapshot(path)
                except Exception as e:   # a shared temp file used to make these fail
                    errors.append(e)

            threads = [threading.Thread(target=writer, args=(i,)) for i in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            restored = KVStore()
            restored.load_snapshot(path)   # must parse
            self.assertEqual(restored.to_payload()["last_applied"], 20)


if __name__ == "__main__":
    unittest.main()
