"""Stage 7: snapshot base. The log starts after base_index, so a node can start
from a restored snapshot instead of from index 1.

Log entries are {"term": int, "command": dict}. log[0] is index base_index + 1.
Persisted: term, vote, base, log. Not implemented: InstallSnapshot, so every
node in a cluster must start from the same base.
"""
import json
import os
import random
import threading
import time
import urllib.request

from store import write_json_atomic

ELECTION_MIN = 0.15   # seconds
ELECTION_MAX = 0.30
HEARTBEAT = 0.05
TICK = 0.01
MAX_BATCH = 100       # entries per AppendEntries


class NotLeader(Exception):
    def __init__(self, leader_id):
        super().__init__(f"not leader; leader is {leader_id}")
        self.leader_id = leader_id


def http_post(base_url, path, payload, timeout=0.1):
    """Send a JSON RPC. Returns the reply dict, or None if the peer is unreachable."""
    req = urllib.request.Request(
        base_url + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except (OSError, ValueError):
        return None


def seed_raft_state(data_dir, index, term):
    """Start a node from a snapshot taken at (index, term): empty log after that point."""
    os.makedirs(data_dir, exist_ok=True)
    write_json_atomic(os.path.join(data_dir, "raft.json"),
                      {"term": term, "voted_for": None, "base_index": index,
                       "base_term": term, "log": []})


class RaftNode:
    def __init__(self, node_id, peers, apply_fn=None, transport=http_post, data_dir=None):
        self.id = node_id
        self.peers = peers                      # {node_id: base_url}, without self
        self.apply_fn = apply_fn or (lambda index, command, term: None)
        self.transport = transport
        self.data_path = os.path.join(data_dir, "raft.json") if data_dir else None
        self.role = "follower"
        self.term = 0
        self.voted_for = None
        self.base_index = 0
        self.base_term = 0
        self.log = []
        if self.data_path:
            os.makedirs(data_dir, exist_ok=True)
            if os.path.exists(self.data_path):
                with open(self.data_path, encoding="utf-8") as f:
                    state = json.load(f)
                self.term, self.voted_for = state["term"], state["voted_for"]
                self.base_index, self.base_term = state["base_index"], state["base_term"]
                self.log = state["log"]
        self.leader_id = None
        # Everything up to the base is already in the state machine (restored from snapshot).
        self.commit_index = self.base_index
        self.last_applied = self.base_index
        self.next_index = {}                    # leader only
        self.match_index = {}                   # leader only
        self._votes = set()
        self._lock = threading.RLock()
        self._last_heartbeat_sent = 0.0
        self._deadline = 0.0
        self._reset_election_timer()
        self._stop = threading.Event()

    # ---- lifecycle -------------------------------------------------------

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the ticker and wait for it, so no disk write happens after stop returns."""
        self._stop.set()
        if getattr(self, "_thread", None) is not None:
            self._thread.join(timeout=2)

    def _run(self):
        while not self._stop.is_set():
            self.tick()
            time.sleep(TICK)

    def tick(self):
        now = time.monotonic()
        with self._lock:
            if self.role == "leader":
                if now - self._last_heartbeat_sent >= HEARTBEAT:
                    self._last_heartbeat_sent = now
                    self._broadcast_append()
            elif now >= self._deadline:
                self._start_election()

    # ---- client API ------------------------------------------------------

    def propose(self, command, timeout=2.0):
        """Append a command and wait until it is committed and applied.

        Raises NotLeader on a follower. Raises TimeoutError if no majority
        answers in time: the entry may still commit later, so clients should
        retry only idempotent commands.
        """
        with self._lock:
            if self.role != "leader":
                raise NotLeader(self.leader_id)
            entry = {"term": self.term, "command": command}
            self.log.append(entry)
            self._persist()
            index = self._last_index()
            self._broadcast_append()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self.last_applied >= index:
                    if self._entry(index) is entry:
                        return index
                    raise NotLeader(self.leader_id)   # our entry was overwritten
            time.sleep(0.005)
        raise TimeoutError(f"entry {index} not committed within {timeout}s")

    # ---- RPC handlers (called by the HTTP server) ------------------------

    def handle_request_vote(self, payload):
        with self._lock:
            self._maybe_step_down(payload["term"])
            granted = False
            if (payload["term"] == self.term
                    and self.voted_for in (None, payload["candidate_id"])
                    and self._log_up_to_date(payload["last_log_term"], payload["last_log_index"])):
                self.voted_for = payload["candidate_id"]
                self._persist()
                granted = True
                self._reset_election_timer()
            return {"term": self.term, "granted": granted}

    def handle_append_entries(self, payload):
        with self._lock:
            if payload["term"] < self.term:
                return {"term": self.term, "success": False}
            self._maybe_step_down(payload["term"])
            self.role = "follower"              # a candidate seeing a leader in its term gives up
            self.leader_id = payload["leader_id"]
            self._reset_election_timer()

            prev = payload["prev_log_index"]
            if (prev < self.base_index or prev > self._last_index()
                    or self._term_at(prev) != payload["prev_log_term"]):
                return {"term": self.term, "success": False}

            for offset, entry in enumerate(payload["entries"]):
                idx = prev + 1 + offset
                if idx <= self._last_index():
                    if self._term_at(idx) == entry["term"]:
                        continue
                    del self.log[idx - self.base_index - 1:]   # conflict: drop it and everything after
                self.log.append(entry)
            self._persist()                     # log is final for this RPC: persist before replying

            last_new = prev + len(payload["entries"])
            if payload["leader_commit"] > self.commit_index:
                self.commit_index = min(payload["leader_commit"], last_new)
                self._apply_committed()
            return {"term": self.term, "success": True}

    # ---- indexing (indexes are absolute; the log holds only entries after the base)

    def _last_index(self):
        return self.base_index + len(self.log)

    def _term_at(self, index):
        if index == self.base_index:
            return self.base_term
        return self.log[index - self.base_index - 1]["term"]

    def _entry(self, index):
        return self.log[index - self.base_index - 1]

    def _last_log(self):
        return (self._term_at(self._last_index()), self._last_index())

    def _log_up_to_date(self, cand_term, cand_index):
        return (cand_term, cand_index) >= self._last_log()

    # ---- internals (call with the lock held) -----------------------------

    def _reset_election_timer(self):
        self._deadline = time.monotonic() + random.uniform(ELECTION_MIN, ELECTION_MAX)

    def _maybe_step_down(self, remote_term):
        if remote_term > self.term:
            self.term = remote_term
            self.role = "follower"
            self.voted_for = None
            self.leader_id = None
            self._reset_election_timer()
            self._persist()

    def _persist(self):
        """Write term, vote, base and log to disk. Must happen before any reply that depends on them."""
        if self.data_path:
            write_json_atomic(self.data_path, {
                "term": self.term, "voted_for": self.voted_for,
                "base_index": self.base_index, "base_term": self.base_term, "log": self.log})

    def _cluster_size(self):
        return len(self.peers) + 1

    def _start_election(self):
        self.role = "candidate"
        self.term += 1
        self.voted_for = self.id
        self.leader_id = None
        self._votes = {self.id}
        self._persist()
        self._reset_election_timer()
        term = self.term
        last_term, last_index = self._last_log()
        for pid, url in self.peers.items():
            self._send_async(url, "/raft/request_vote",
                             {"term": term, "candidate_id": self.id,
                              "last_log_index": last_index, "last_log_term": last_term},
                             self._on_vote_reply, pid, term)

    def _on_vote_reply(self, pid, term, reply):
        if reply is None:
            return
        with self._lock:
            self._maybe_step_down(reply["term"])
            if self.role != "candidate" or self.term != term:
                return
            if reply["granted"]:
                self._votes.add(pid)
            if len(self._votes) * 2 > self._cluster_size():
                self._become_leader()

    def _become_leader(self):
        self.role = "leader"
        self.leader_id = self.id
        self.next_index = {p: self._last_index() + 1 for p in self.peers}
        self.match_index = {p: 0 for p in self.peers}
        # No-op in the new term: entries from older terms commit only once
        # an entry from the current term commits (Raft section 5.4.2).
        self.log.append({"term": self.term, "command": {"op": "noop"}})
        self._persist()
        self._last_heartbeat_sent = 0.0     # replicate on the next tick

    def _broadcast_append(self):
        term = self.term
        for pid, url in self.peers.items():
            ni = self.next_index[pid]
            prev = ni - 1
            entries = self.log[ni - self.base_index - 1: ni - self.base_index - 1 + MAX_BATCH]
            sent_end = prev + len(entries)
            self._send_async(url, "/raft/append_entries",
                             {"term": term, "leader_id": self.id,
                              "prev_log_index": prev, "prev_log_term": self._term_at(prev),
                              "entries": entries, "leader_commit": self.commit_index},
                             self._on_append_reply, pid, term, sent_end)

    def _on_append_reply(self, pid, term, sent_end, reply):
        if reply is None:
            return
        with self._lock:
            self._maybe_step_down(reply["term"])
            if self.role != "leader" or self.term != term:
                return
            if reply["success"]:
                if sent_end > self.match_index[pid]:
                    self.match_index[pid] = sent_end
                self.next_index[pid] = self.match_index[pid] + 1
                self._advance_commit()
            else:
                self.next_index[pid] = max(1, self.next_index[pid] - 1)

    def _advance_commit(self):
        # Highest index held by a majority, but only if it is from the current term.
        for n in range(self._last_index(), self.commit_index, -1):
            if self._term_at(n) != self.term:
                break
            replicas = 1 + sum(1 for p in self.peers if self.match_index[p] >= n)
            if replicas * 2 > self._cluster_size():
                self.commit_index = n
                self._apply_committed()
                break

    def _apply_committed(self):
        while self.last_applied < self.commit_index:
            self.last_applied += 1
            entry = self._entry(self.last_applied)
            self.apply_fn(self.last_applied, entry["command"], entry["term"])

    def _send_async(self, url, path, payload, on_reply, *args):
        """Send in a thread so one dead peer never blocks the ticker."""
        def run():
            reply = self.transport(url, path, payload)
            on_reply(*args, reply)
        threading.Thread(target=run, daemon=True).start()
