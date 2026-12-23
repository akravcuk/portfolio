"""Stage 1 checks: store semantics, snapshot round-trip, HTTP API.

Run: python -m unittest test_stage1 -v
"""
import http.client
import os
import tempfile
import threading
import unittest

from server import serve
from store import KVStore


class StoreTests(unittest.TestCase):
    def test_put_get_delete(self):
        s = KVStore()
        s.submit({"op": "put", "key": "a", "value": "1"})
        self.assertEqual(s.get("a"), "1")
        s.submit({"op": "delete", "key": "a"})
        self.assertIsNone(s.get("a"))

    def test_indexes_increase(self):
        s = KVStore()
        i1 = s.submit({"op": "put", "key": "a", "value": "1"})
        i2 = s.submit({"op": "put", "key": "a", "value": "2"})
        self.assertEqual((i1, i2), (1, 2))

    def test_snapshot_round_trip_keeps_data_and_index(self):
        s = KVStore()
        s.submit({"op": "put", "key": "a", "value": "1"})
        s.submit({"op": "put", "key": "b", "value": "2"})
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "snap.json")
            s.save_snapshot(path)
            restored = KVStore()
            restored.load_snapshot(path)
        self.assertEqual(restored.get("a"), "1")
        self.assertEqual(restored.get("b"), "2")
        # next submit must continue from the restored index, not restart at 1
        self.assertEqual(restored.submit({"op": "put", "key": "c", "value": "3"}), 3)


class HttpTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.server, self.store = serve(0, os.path.join(self._dir.name, "snap.json"))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._dir.cleanup()

    def _request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request(method, path, body=body)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8")
        conn.close()
        return resp.status, data

    def test_http_put_get_delete(self):
        self.assertEqual(self._request("PUT", "/kv/name", body="alice")[0], 204)
        self.assertEqual(self._request("GET", "/kv/name"), (200, "alice"))
        self.assertEqual(self._request("DELETE", "/kv/name")[0], 204)
        self.assertEqual(self._request("GET", "/kv/name")[0], 404)

    def test_http_snapshot_endpoint_writes_file(self):
        self._request("PUT", "/kv/x", body="1")
        self.assertEqual(self._request("POST", "/snapshot")[0], 204)
        self.assertTrue(os.path.exists(os.path.join(self._dir.name, "snap.json")))


if __name__ == "__main__":
    unittest.main()
