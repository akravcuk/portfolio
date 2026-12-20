# Azure VNet IP Usage Monitoring

Three approaches to tracking free IP addresses in Azure VNet subnets.

## Solutions

| Solution | Approach | Real-time | Stack | Location |
|---|---|---|---|---|
| 1. Infrastructure-driven | Activity Log → Event Grid → Azure Function | Yes (events) | Bicep, Event Grid, Python | `az-event-grid/solution1-infra-driven/` |
| 2. Simple query | On-demand query of VNet/subnet state (polling baseline) | No (snapshot) | Python, Azure SDK | `az-event-grid/solution2-simple-query/` |
| 3. FastAPI decorator | Decorator checks free IPs before a NIC is created | Yes (checked on request) | FastAPI, Python | `az-event-grid/solution3-fastapi-decorator/` |

Comparison of cost, complexity and test results: [`az-event-grid/README_SOLUTIONS.md`](az-event-grid/README_SOLUTIONS.md).

## Solution 1: Event Flow

Solution 1 does not poll. It reacts to the resource-creation event that Azure already emits.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant ARM as Azure Resource Manager
    participant AL as Activity Log
    participant EG as Event Grid (system topic)
    participant Fn as Azure Function<br/>MonitorIPUsage
    participant Net as Network API
    participant Topic as Event Grid (custom topic)
    participant Sub as Subscriber

    User->>ARM: Create NIC or public IP in a subnet
    ARM->>AL: Record write operation
    AL->>EG: Emit system event
    EG->>Fn: Trigger (EventGridEvent)
    Fn->>Fn: Extract subnet ID from resourceId
    alt resource is a NIC
        Fn->>Net: Get NIC's subnet
        Net-->>Fn: subnetId
    end
    Fn->>Net: Get subnet address prefix and allocated IPs
    Net-->>Fn: Address space and usage
    Fn->>Fn: Calculate free IPs
    Fn->>Topic: Publish IP usage event
    Topic->>Sub: Deliver event
```

## Repository Layout

```
az-event-grid/
├── solution1-infra-driven/     # Bicep infrastructure, Azure Function, deploy script
├── solution2-simple-query/     # Baseline query script and tests
├── solution3-fastapi-decorator/ # FastAPI app and IP-check decorator
├── docs/                       # Guides, evaluation framework, TCO
└── test_all_solutions.py       # Cross-solution test runner
```

## Getting Started

Solution 1 (Azure deployment):

```bash
cd az-event-grid/solution1-infra-driven
bash scripts/deploy.sh
```

Solution 3 (local run):

```bash
cd az-event-grid/solution3-fastapi-decorator
uvicorn solution3_app:app --reload
```

See each solution's own guide for prerequisites and environment variables.
