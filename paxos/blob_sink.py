"""Stage 8: Blob Storage sink with the same put/get/exists interface as LocalSink.

Connection string comes from AZURE_STORAGE_CONNECTION_STRING (never stored in the repo).
Requires: pip install azure-storage-blob
"""
import os

from azure.storage.blob import BlobServiceClient


class BlobSink:
    def __init__(self, container, connection_string=None):
        conn = connection_string or os.environ["AZURE_STORAGE_CONNECTION_STRING"]
        self._container = BlobServiceClient.from_connection_string(conn).get_container_client(container)

    def put(self, name, data):
        self._container.upload_blob(name, data, overwrite=True)

    def get(self, name):
        return self._container.download_blob(name).readall()

    def exists(self, name):
        return self._container.get_blob_client(name).exists()
