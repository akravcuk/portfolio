"""HTTP API over KVStore. Stdlib only.

PUT    /kv/<key>   body = value (text)
GET    /kv/<key>   200 with value, or 404
DELETE /kv/<key>
POST   /snapshot   write snapshot to --snapshot path

Usage: python server.py --port 8001 --snapshot data/node1.json
"""
import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from raft import NotLeader, RaftNode
from store import KVStore


def make_handler(store, snapshot_path):
    class Handler(BaseHTTPRequestHandler):
        def _key(self):
            if not self.path.startswith("/kv/"):
                return None
            return unquote(self.path[len("/kv/"):])

        def parse_request(self):
            # Anti DNS-rebinding and anti cross-origin: only local Host values, and no Origin
            # header (browsers always send Origin on cross-origin requests).
            if not super().parse_request():
                return False
            port = self.server.server_address[1]
            host_ok = self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")
            if not host_ok or self.headers.get("Origin") is not None:
                self._send(403)
                return False
            return True

        def _send(self, code, body=b""):
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_PUT(self):
            key = self._key()
            if not key:
                return self._send(404)
            length = int(self.headers.get("Content-Length", 0))
            value = self.rfile.read(length).decode("utf-8")
            return self._write({"op": "put", "key": key, "value": value})

        def do_GET(self):
            key = self._key()
            if not key:
                return self._send(404)
            value = store.get(key)
            if value is None:
                return self._send(404)
            self._send(200, value.encode("utf-8"))

        def do_DELETE(self):
            key = self._key()
            if not key:
                return self._send(404)
            return self._write({"op": "delete", "key": key})

        def do_POST(self):
            if self.path in ("/raft/request_vote", "/raft/append_entries"):
                return self._raft()
            if self.path == "/snapshot":
                store.save_snapshot(snapshot_path)
                return self._send(204)
            self._send(404)

        def _write(self, command):
            raft = self.server.raft
            if raft is None:            # single-node mode (stage 1)
                store.submit(command)
                return self._send(204)
            try:
                raft.propose(command)
            except NotLeader as e:
                return self._send(503, f"leader is {e.leader_id}".encode("utf-8"))
            except TimeoutError:
                return self._send(504)
            self._send(204)

        def _raft(self):
            raft = self.server.raft
            if raft is None:
                return self._send(404)
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length))
            # Check the same field the handler will use for this endpoint.
            field = "candidate_id" if self.path == "/raft/request_vote" else "leader_id"
            sender = payload.get(field)
            if not isinstance(sender, str) or sender not in raft.peers:   # only configured members
                return self._send(403)
            if self.path == "/raft/request_vote":
                reply = raft.handle_request_vote(payload)
            else:
                reply = raft.handle_append_entries(payload)
            self._send(200, json.dumps(reply).encode("utf-8"))

        def log_message(self, format, *args):
            pass  # keep test output quiet

    return Handler


def serve(port, snapshot_path, store=None):
    store = store or KVStore()
    if os.path.exists(snapshot_path):
        store.load_snapshot(snapshot_path)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(store, snapshot_path))
    server.raft = None   # set by the caller once the RaftNode exists
    return server, store


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--snapshot", default="data/node1.json")
    parser.add_argument("--id", default="node1")
    parser.add_argument("--peers", default="", help="comma list: id=http://host:port, excluding self")
    args = parser.parse_args()
    os.makedirs(os.path.dirname(args.snapshot) or ".", exist_ok=True)
    peers = dict(p.split("=", 1) for p in args.peers.split(",") if p)
    server, store = serve(args.port, args.snapshot)
    data_dir = os.path.join(os.path.dirname(args.snapshot) or ".", f"raft-{args.id}")
    server.raft = RaftNode(args.id, peers, apply_fn=store.apply, data_dir=data_dir)
    server.raft.start()
    print(f"{args.id} listening on 127.0.0.1:{args.port}")
    server.serve_forever()
