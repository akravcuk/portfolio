# Solution 2: Simple Subnet IP Polling Scheduler

## Overview

**Solution 2** is a periodic polling approach: an Azure Function with a timer trigger that queries subnets every N minutes (default: 10 min), detects IP usage changes, and logs alerts.

**Key characteristic:** Periodic snapshots, low cost, simple implementation.

### How It Works

```
Timer Trigger (every 10 minutes)
    ↓
Azure Function executes
    ↓
Query Azure REST API: Get all NICs in resource group
    ↓
Calculate IP usage per subnet
    ↓
Compare with previous snapshot
    ↓
Detect changes: ├─ New subnets
               ├─ IP usage increased/decreased
               ├─ Low IP warnings (< 10 free)
    ↓
Log changes
```

### Core Components

| Component | Purpose |
|-----------|---------|
| `solution2_scheduler.py` | Polling logic: subnet query, change detection |
| `test_solution2.py` | 14 comprehensive tests |
| Azure Function with TimerTrigger | Scheduled execution every 10 min |

---

## Architecture

### Change Detection

The scheduler detects three types of events:

1. **subnet_discovered** — New subnet found
2. **ip_usage_changed** — Used/free IPs changed (includes delta)
3. **low_ip_warning** — Free IPs < 10 (indicates exhaustion risk)

### Polling Cycle

```
Poll Interval (10 minutes)
│
├─ Get all VNets in resource group
├─ For each VNet, get all subnets
├─ For each subnet:
│  ├─ Get address prefix (CIDR)
│  ├─ Count NICs with IPs in this subnet
│  ├─ Calculate free IPs = total - used
│
├─ Load previous snapshot
├─ Compare current vs previous
├─ Generate change events
│
└─ Save current snapshot for next cycle
```

---

## Installation & Setup

### 1. Create Azure Function

```bash
# Create function app (if not exists)
az functionapp create \
  --resource-group my-rg \
  --consumption-plan-location westeurope \
  --runtime python \
  --runtime-version 3.13 \
  --functions-version 4 \
  --name my-subnet-poller

# Create timer-triggered function
func new --name PollSubnetIPs --template "TimerTrigger"
```

### 2. Configure Timer Trigger

In `PollSubnetIPs/function_app.py`:

```python
import azure.functions as func
from solution2_scheduler import poll_and_detect
import os
import json

app = func.FunctionApp()

@app.function_name("PollSubnetIPs")
@app.schedule_trigger(schedule="0 */10 * * * *")  # Every 10 minutes
def poll_subnet_ips(mytimer: func.TimerRequest):
    """Poll subnet IP usage every 10 minutes."""
    subscription_id = os.getenv("SUBSCRIPTION_ID")
    resource_group = os.getenv("RESOURCE_GROUP")

    result = poll_and_detect(subscription_id, resource_group)

    # Log results
    if result["status"] == "success":
        func.get_logger().info(
            f"Poll complete: {result['subnets_checked']} subnets, "
            f"{result['changes_detected']} changes"
        )

        # Alert on changes
        for change in result["changes"]:
            func.get_logger().warning(f"Change detected: {change['event']}")
    else:
        func.get_logger().error(f"Poll failed: {result['message']}")
```

### 3. Set Environment Variables

```bash
# In Azure Portal or via CLI
az functionapp config appsettings set \
  --name my-subnet-poller \
  --resource-group my-rg \
  --settings SUBSCRIPTION_ID="your-sub-id" RESOURCE_GROUP="my-rg"
```

### 4. Deploy

```bash
func azure functionapp publish my-subnet-poller
```

---

## Usage

### Local Testing

```bash
export SUBSCRIPTION_ID="your-sub-id"
export RESOURCE_GROUP="my-rg"

python3 solution2_scheduler.py
```

Output:
```json
{
  "status": "success",
  "timestamp": "2026-08-20T12:57:00Z",
  "subnets_checked": 2,
  "changes_detected": 1,
  "snapshots": [
    {
      "subnet_id": "...",
      "subnet_name": "prod-subnet",
      "used_ips": 100,
      "free_ips": 151,
      "total_ips": 251,
      "timestamp": "2026-08-20T12:57:00Z"
    }
  ],
  "changes": [
    {
      "event": "ip_usage_changed",
      "subnet_name": "prod-subnet",
      "used_ips": 100,
      "free_ips": 151,
      "delta_used": 5
    }
  ]
}
```

### Running Tests

```bash
pytest test_solution2.py -v
```

Result: **14/14 tests passing** ✅

---

## Polling Interval Recommendations

| Polling Interval | Use Case | Cost |
|------------------|----------|------|
| **1 minute** | Development (detect changes immediately) | Highest |
| **5 minutes** | High-traffic environments (frequent scaling) | High |
| **10 minutes** | Default (recommended) | Medium |
| **30 minutes** | Low-traffic (don't need real-time detection) | Low |
| **1 hour** | Compliance reports only | Very low |

---

## Change Event Types

### subnet_discovered
```json
{
  "event": "subnet_discovered",
  "subnet_name": "new-subnet",
  "subnet_id": "...",
  "used_ips": 5,
  "free_ips": 246,
  "total_ips": 251
}
```

### ip_usage_changed
```json
{
  "event": "ip_usage_changed",
  "subnet_name": "prod-subnet",
  "subnet_id": "...",
  "used_ips": 150,
  "free_ips": 101,
  "total_ips": 251,
  "prev_used_ips": 100,
  "prev_free_ips": 151,
  "delta_used": 50
}
```

### low_ip_warning
```json
{
  "event": "low_ip_warning",
  "severity": "warning",
  "subnet_name": "prod-subnet",
  "subnet_id": "...",
  "free_ips": 7,
  "message": "Low IP availability in prod-subnet: only 7 free IPs remaining"
}
```

---

## State Persistence (Optional)

By default, Solution 2 compares against no previous state (each run is independent). For true change detection, you can persist state to Azure Blob Storage:

```python
# In solution2_scheduler.py, update these functions:

def load_previous_state() -> Dict[str, Dict[str, int]]:
    """Load previous state from blob storage."""
    from azure.storage.blob import BlobClient
    
    blob_client = BlobClient.from_connection_string(
        os.getenv("STORAGE_CONNECTION_STRING"),
        container_name="subnet-state",
        blob_name="current.json"
    )
    
    try:
        data = blob_client.download_blob().readall()
        return json.loads(data)
    except:
        return {}

def save_current_state(snapshots: List[SubnetSnapshot]) -> None:
    """Save current state to blob storage."""
    from azure.storage.blob import BlobClient
    
    state = {
        s.subnet_id: {...}
        for s in snapshots
    }
    
    blob_client = BlobClient.from_connection_string(
        os.getenv("STORAGE_CONNECTION_STRING"),
        container_name="subnet-state",
        blob_name="current.json"
    )
    
    blob_client.upload_blob(json.dumps(state), overwrite=True)
```

---

## Monitoring & Alerts

### Application Insights Integration

```python
# Add to function app
from azure.monitor.opentelemetry import configure_azure_monitor

configure_azure_monitor()

# Logs are automatically sent to Application Insights
logger.warning(f"Low IP warning: {subnet_name}")
```

### Alert Rule (Azure Monitor)

Create an alert when `low_ip_warning` is logged:

```bash
az monitor metrics alert create \
  --name "SubnetIPExhausted" \
  --resource-group my-rg \
  --scopes "/subscriptions/.../providers/Microsoft.Insights/components/..."
```

---

## Pros & Cons vs. Other Solutions

### Solution 2 Advantages ✅
- **Simple:** ~150 LOC, easy to understand
- **Cheap:** Only pay for function execution (~$0-5/month)
- **No external services:** Just timer + Azure SDK
- **Flexible polling:** Adjust interval as needed
- **Easy debugging:** Just logs, no event infrastructure

### Solution 2 Limitations ❌
- **Not real-time:** 10-minute delay between IP change and detection
- **No audit trail:** Overwrites state each run (unless using blob storage)
- **Reactive only:** Finds issues after they happen
- **Polling overhead:** Queries all subnets every interval (even if no changes)

---

## Comparison: Solution 2 vs Others

| Aspect | Solution 1 (Event) | Solution 2 (Polling) | Solution 3 (Decorator) |
|--------|-------------------|---------------------|------------------------|
| **Latency** | ~seconds | ~10 min | <100ms |
| **Cost/month** | $10-20 | $1-5 | $0-1 |
| **Setup** | 2-3 hours | 1 hour | 15 min |
| **Real-time** | ✅ Yes | ❌ No | ✅ Yes |
| **Audit trail** | ✅ Complete | ⚠️ Snapshots | ❌ No |
| **Infrastructure** | Complex | Simple | None |

---

## Integration Examples

### Send Alerts to Slack

```python
import requests

def send_slack_alert(change: dict):
    """Send change event to Slack."""
    webhook_url = os.getenv("SLACK_WEBHOOK")
    
    message = {
        "text": f"⚠️ {change['event']}",
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*{change['subnet_name']}*\nFree IPs: {change['free_ips']}"
                }
            }
        ]
    }
    
    requests.post(webhook_url, json=message)
```

### Send to Event Grid (Optional)

```python
from azure.eventgrid import EventGridPublisherClient
from azure.core.credentials import AzureKeyCredential

def publish_changes_to_eventgrid(changes: list):
    """Optionally publish changes to Event Grid for downstream processing."""
    client = EventGridPublisherClient(
        os.getenv("EVENT_GRID_ENDPOINT"),
        AzureKeyCredential(os.getenv("EVENT_GRID_KEY"))
    )
    
    for change in changes:
        from azure.eventgrid import EventGridEvent
        from datetime import datetime
        
        event = EventGridEvent(
            event_type="subnetIPChanged",
            data=change,
            subject=change["subnet_name"],
            event_time=datetime.utcnow(),
            data_version="1.0"
        )
        
        client.send([event])
```

---

## Troubleshooting

### Function Not Running

Check timer trigger status:
```bash
az functionapp function show \
  --function-name PollSubnetIPs \
  --name my-subnet-poller \
  --resource-group my-rg
```

### No Changes Detected

First poll always has empty `previous_state`:
```python
# First run: all subnets show as "subnet_discovered"
# Subsequent runs: only changes trigger events
```

### Quota/Rate Limiting

If polling too frequently:
- Increase poll interval to 30 minutes
- Or optimize by querying only specific resource groups

---

## Testing

```bash
# Run all tests
pytest test_solution2.py -v

# Coverage:
# - SubnetSnapshot data class (2 tests)
# - Change detection logic (5 tests)
# - Polling with Azure SDK (3 tests)
# - Realistic scenarios (2 tests)
# - Gradual exhaustion detection (1 test)
# - Multi-subnet mixed activity (1 test)

# Result: 14 passed ✅
```

---

## Next Steps

1. ✅ Review `solution2_scheduler.py`
2. ✅ Run tests: `pytest test_solution2.py -v`
3. ✅ Create Azure Function app
4. ✅ Set environment variables
5. ✅ Deploy to Azure
6. ✅ Monitor logs in Application Insights
7. ✅ Compare with Solutions 1 & 3

---

## References

- [Azure Function Timer Trigger](https://docs.microsoft.com/azure/azure-functions/functions-bindings-timer)
- [Azure Python SDK: Network Management](https://docs.microsoft.com/python/api/azure-mgmt-network/azure.mgmt.network)
- [NCRONTAB Expressions](https://docs.microsoft.com/azure/azure-functions/functions-bindings-timer#ncrontab-expressions)
