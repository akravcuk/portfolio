# Raft key-value store with on-prem consensus and Azure backup

A learning project that builds a small replicated key-value store on the Raft
consensus algorithm, in Python. Consensus runs only inside the on-prem cluster.
Azure is an asynchronous backup and restore target, not a voting member.

Stdlib only for the core. `azure-storage-blob` is needed only for the Azure backup.

## The problem we solved, and how

**Problem.** The Azure backup path was never verified end to end. On a clean install
the Blob sink could not even be imported: `azure-storage-blob` was not declared in
`functions/requirements.txt`, and the Blob tests were skipped without a real storage
account. The Event Grid subscription also could not be created right after deploying
the Bicep template, because Event Grid validates the function endpoint and the function
did not exist yet.

**Solution.**
- The dependency is declared, so a fresh install gets the same packages the tests use.
- The Blob tests run against two real backends: the Azurite emulator locally, and a
  real storage account in Azure. Both pass all 42 tests.
- Deployment is split into three steps: infrastructure, then function code, then the
  Event Grid subscription. The subscription is created only after the function is live.
- A probe blob uploaded to `backups` triggered `on_backup` once, which confirms the
  Event Grid → Function path works.

## Architecture

```mermaid
flowchart LR
  subgraph OnPrem["On-prem: Raft cluster (consensus lives here)"]
    C[Client] --> L["n1 (leader)"]
    L <--> F1[n2]
    L <--> F2[n3]
    L -- "snapshot" --> B["backup.py"]
  end
  subgraph Azure["Azure: cold backup (idle until restore)"]
    B -- "export snapshot + manifest" --> S[("Blob container 'backups'")]
    S -- "BlobCreated" --> E[Event Grid]
    E --> FN["Function on_backup (logs)"]
    S -. "manifest.json" .-> R["restore_cluster()"]
  end
  R -- "new 3 nodes" --> N[Restored cluster]
```

Three rules to keep in mind:
1. Writes are committed on-prem by a majority. Azure never votes.
2. Backup is a one-way copy: on-prem snapshot → Blob.
3. Restore is on demand: read the latest manifest and start new nodes from that snapshot.

| File | Role |
|---|---|
| `raft.py` | Raft node: roles, terms, election, log replication, commit, persistence, log base |
| `store.py` | KV state machine, applies committed entries, atomic snapshots |
| `server.py` | HTTP API: `PUT/GET/DELETE /kv/<key>`, `POST /snapshot`, Raft RPCs |
| `backup.py` | Export snapshots to a sink (local folder or Blob), restore a cluster from the latest one |
| `blob_sink.py` | Blob Storage sink with the same interface as `LocalSink` |
| `infra/main.bicep` | Azure resources: backup storage, Function app, Event Grid subscription |
| `functions/` | Function code (`on_backup`, triggered by Event Grid) |
| `test_stage*.py` | Tests, one file per build stage |

## Guarantees and limits

**Guaranteed**
- A write is acknowledged only after a majority commits it. Acknowledged writes survive the loss of a minority of nodes, and a leader change.
- Each node persists its term, vote, log base and log before replying to RPCs. A full cluster restart keeps committed data.
- Restore from a backup gives a state that is a committed prefix of the history. New writes after restore get correct indexes.

**Not guaranteed**
- **Reads are not linearizable.** `GET` reads the local store. A leader cut off from the majority can return stale values. Fixing this needs ReadIndex or leases.
- **Timeouts are ambiguous.** `PUT` that returns `504` may still commit. Retry only idempotent operations (`put`, `delete`).
- **Backup loses recent writes.** RPO equals the export interval. Writes after the last export are lost in a disaster.
- **No membership changes, no log compaction, no InstallSnapshot.** All nodes of a cluster must start from the same snapshot base.
- **No authentication or TLS.** The server listens on `127.0.0.1` only. It rejects requests with a non-local `Host` header (DNS rebinding) or any `Origin` header (cross-origin browser requests). Raft RPCs from unknown node ids are refused. Anyone with local access can still read and write the KV store. Running nodes on several machines requires authenticated RPCs (HMAC with a shared secret or mTLS) and an explicit bind address. Neither is implemented.
- Event Grid delivers at least once and not in order. The manifest only moves forward (by index), so duplicates and reordering are harmless.

## Run locally, step by step

Requirements: Python 3.11+. No other packages for the core.

### 1. Run the tests

```bash
cd paxos
python -m unittest discover -p 'test_*.py'
```

Expected: `Ran 42 tests ... OK`. Without `AZURE_STORAGE_CONNECTION_STRING`, the 3 Blob tests in `test_stage8` are skipped: `OK (skipped=3)`. The run takes about 20 seconds because the tests start real clusters.

Test files: `test_stage1`–`test_stage8` (one per build stage) and `test_security.py` (HTTP guards, Raft sender checks, snapshot races).

### 2. Start a 3-node cluster

Open three terminals in `paxos/`:

```bash
python server.py --id n1 --port 8001 --peers "n2=http://127.0.0.1:8002,n3=http://127.0.0.1:8003" --snapshot data/n1.json
python server.py --id n2 --port 8002 --peers "n1=http://127.0.0.1:8001,n3=http://127.0.0.1:8003" --snapshot data/n2.json
python server.py --id n3 --port 8003 --peers "n1=http://127.0.0.1:8001,n2=http://127.0.0.1:8002" --snapshot data/n3.json
```

Each node stores its Raft state in `data/raft-<id>/raft.json`.

### 3. Write and read

Find the leader. A write to a follower returns `503` and names the leader. Writes to the leader return `204`.

```bash
curl -X PUT --data 'v1' http://127.0.0.1:8001/kv/order   # 204 on the leader, 503 on followers
curl http://127.0.0.1:8002/kv/order                       # v1 (a follower may lag briefly)
```

### 4. Kill a node and bring it back

```bash
# Stop n2 (Ctrl+C in its terminal), keep writing to the leader, then restart n2 with the same command.
curl -X PUT --data 'v2' http://127.0.0.1:8001/kv/order
curl http://127.0.0.1:8002/kv/order   # v2 after n2 catches up
```

### 5. Export a backup

Take a snapshot from a node, then export it:

```bash
curl -X POST http://127.0.0.1:8001/snapshot              # writes data/n1.json
python backup.py --snapshot data/n1.json --target ./backups-local
# exported index 4
```

To export to Azure Blob instead, set the connection string for this shell only and use `azure:<container>`:

```bash
pip install azure-storage-blob
export AZURE_STORAGE_CONNECTION_STRING="..."           # never commit this
python backup.py --snapshot data/n1.json --target azure:backups
```

### 6. Restore a cluster from the backup

Restore is done from Python. Stop the old cluster first, then:

```python
import tempfile
from backup import LocalSink, restore_cluster
from test_stage2 import Cluster

root = "data/restored"
restore_cluster(LocalSink("backups-local"), root, ("n1", "n2", "n3"))
cluster = Cluster(root=root)   # in-process cluster from the restored state
```

`restore_cluster` accepts any sink, including `BlobSink`. The `Cluster` helper runs nodes in one process. To run the restored nodes as separate processes, use the commands from step 2 with the restored snapshot files.

## Deploy the Azure part (optional)

The Azure part is a cold standby. Nothing runs in Azure until a restore is needed.

Requirements: Azure CLI, an active subscription, `az login`.

```bash
az group create -n rg-raft-backup -l westeurope
# Step 1: storage, Function app, topic (no subscription yet)
az deployment group create -g rg-raft-backup -f infra/main.bicep
# Step 2: deploy the function code
cd functions && zip ../functions.zip function_app.py requirements.txt host.json && cd ..
az functionapp deployment source config-zip -g rg-raft-backup -n <function-app-name> --src functions.zip --build-remote true
# Step 3: create the Event Grid subscription (needs the function to exist)
az deployment group create -g rg-raft-backup -f infra/main.bicep -p deploySubscription=true
```

Delete everything when finished:

```bash
az group delete -n rg-raft-backup --yes
```

Notes:
- `host.json` must contain the `extensionBundle`. Without it the Event Grid trigger does not register, and deliveries fail with 401.
- The Function reads its own storage through an account key in app settings (`AzureWebJobsStorage`). This is a simplification. Production should use managed identity.
- Deployment and the Function app's logs were not inspected directly during development. Event Grid metrics were used to confirm delivery.

## Tests that need Azure

`test_stage8.py` runs against a blob service and is skipped unless `AZURE_STORAGE_CONNECTION_STRING` is set. It uses the container `stage8-test`, which it empties before and after each test.

Verified against two backends, both with all 42 tests passing:
- **Local emulator (Azurite):** start `azurite-blob --blobHost 127.0.0.1 --blobPort 10000`, then set the connection string to the emulator's standard development account (`UseDevelopmentStorage=true` in the Azurite docs).
- **Real storage account:** the string from `az storage account show-connection-string`. Never commit it.
