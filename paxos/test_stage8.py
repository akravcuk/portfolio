"""Stage 8 checks: export to Azure Blob Storage and restore from it.

Needs a real storage account, so the tests are skipped unless
AZURE_STORAGE_CONNECTION_STRING is set. They use a separate container
(stage8-test), emptied before and after each test, not the production 'backups'.
Container deletion is avoided on purpose: Azure deletes asynchronously, and a
re-create right after a delete fails with ContainerBeingDeleted.

Run: AZURE_STORAGE_CONNECTION_STRING="..." python -m unittest test_stage8 -v
"""
import os
import tempfile
import unittest

from azure.storage.blob import BlobServiceClient

from backup import export_snapshot, read_manifest, restore_cluster
from blob_sink import BlobSink
from store import KVStore
from test_stage2 import Cluster, wait_until

CONN = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
TEST_CONTAINER = "stage8-test"


def put(key, value):
    return {"op": "put", "key": key, "value": value}


@unittest.skipUnless(CONN, "set AZURE_STORAGE_CONNECTION_STRING to run")
class BlobSinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = BlobServiceClient.from_connection_string(CONN)
        cls.container = cls.service.get_container_client(TEST_CONTAINER)
        if not cls.container.exists():
            cls.container.create_container()
        cls.sink = BlobSink(TEST_CONTAINER, CONN)

    def setUp(self):
        # Each test starts with an empty container, so the manifest from one test
        # cannot leak into the next.
        self._empty_container()

    def tearDown(self):
        self._empty_container()

    def _empty_container(self):
        for blob in self.container.list_blobs():
            self.container.delete_blob(blob.name)

    def test_put_get_exists_round_trip(self):
        self.assertFalse(self.sink.exists("probe.bin"))
        self.sink.put("probe.bin", b"hello")
        self.assertTrue(self.sink.exists("probe.bin"))
        self.assertEqual(self.sink.get("probe.bin"), b"hello")

    def test_export_then_restore_from_blob(self):
        store = KVStore()
        store.apply(1, put("a", "1"))
        store.apply(2, put("a", "2"))
        self.assertEqual(export_snapshot(store, self.sink), 2)
        self.assertEqual(read_manifest(self.sink)["latest"]["index"], 2)
        fresh = KVStore()
        from backup import restore_latest
        self.assertEqual(restore_latest(self.sink, fresh), 2)
        self.assertEqual(fresh.get("a"), "2")

    def test_cluster_restores_from_blob(self):
        first = Cluster()
        wait_until(lambda: len(first.leaders()) == 1)
        first.leaders()[0].propose(put("k", "9"))
        self.assertTrue(wait_until(lambda: all(s.get("k") == "9" for s in first.alive_stores())))
        export_snapshot(first.stores[first.leaders()[0].id], self.sink)
        first.close()

        with tempfile.TemporaryDirectory() as d:
            restore_cluster(self.sink, d, ("n1", "n2", "n3"))
            second = Cluster(root=d)
            try:
                self.assertTrue(wait_until(lambda: len(second.leaders()) == 1))
                self.assertTrue(wait_until(lambda: all(s.get("k") == "9" for s in second.alive_stores())))
            finally:
                second.close()


if __name__ == "__main__":
    unittest.main()
