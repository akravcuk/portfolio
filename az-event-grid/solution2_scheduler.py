"""
Solution 2: Simple Subnet IP Polling Scheduler.

Scheduled function that polls subnets for IP usage every N minutes.
Detects changes and logs them. No Event Grid, no complex setup.

This is the simplest possible monitoring approach:
Timer → Query → Detect Change → Log
"""

import os
import json
import logging
from datetime import datetime
from typing import Optional, Dict, List, Any
from azure.identity import DefaultAzureCredential, ManagedIdentityCredential
from azure.mgmt.network import NetworkManagementClient

logger = logging.getLogger("SubnetIPPoller")


class SubnetSnapshot:
    """Snapshot of subnet IP state at a point in time."""

    def __init__(self, subnet_id: str, subnet_name: str, used_ips: int, free_ips: int, total_ips: int):
        self.subnet_id = subnet_id
        self.subnet_name = subnet_name
        self.used_ips = used_ips
        self.free_ips = free_ips
        self.total_ips = total_ips
        self.timestamp = datetime.utcnow().isoformat() + "Z"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "subnet_id": self.subnet_id,
            "subnet_name": self.subnet_name,
            "used_ips": self.used_ips,
            "free_ips": self.free_ips,
            "total_ips": self.total_ips,
            "timestamp": self.timestamp
        }


def get_credential():
    """Get Azure credential (Managed Identity or DefaultAzureCredential)."""
    try:
        client_id = os.getenv("AZURE_CLIENT_ID")
        if client_id:
            return ManagedIdentityCredential(client_id=client_id)
    except Exception:
        pass
    return DefaultAzureCredential()


def poll_subnet_ip_usage(
    subscription_id: str,
    resource_group: str,
    credential=None
) -> Optional[List[SubnetSnapshot]]:
    """
    Query all subnets in a resource group and get their IP usage.

    Args:
        subscription_id: Azure subscription ID
        resource_group: Resource group name
        credential: Azure credential

    Returns:
        List of SubnetSnapshot or None if query failed
    """
    try:
        if credential is None:
            credential = get_credential()

        network_client = NetworkManagementClient(credential, subscription_id)

        snapshots = []

        # Get all virtual networks in resource group
        vnets = network_client.virtual_networks.list(resource_group)

        for vnet in vnets:
            vnet_name = vnet.name

            # Get all subnets in this VNet
            subnets = network_client.subnets.list(resource_group, vnet_name)

            for subnet in subnets:
                subnet_id = subnet.id
                subnet_name = subnet.name
                address_prefix = subnet.address_prefix

                # Calculate total usable IPs
                try:
                    _, prefix = address_prefix.split('/')
                    prefix_len = int(prefix)
                    total_hosts = 2 ** (32 - prefix_len)
                    total_ips = max(total_hosts - 5, 1)  # Reserve ~5 IPs
                except Exception:
                    total_ips = 0

                # Count used IPs
                used_ips = 0
                nics = network_client.network_interfaces.list(resource_group)

                for nic in nics:
                    if nic.ip_configurations:
                        for ip_config in nic.ip_configurations:
                            if ip_config.subnet and ip_config.subnet.id.lower() == subnet_id.lower():
                                used_ips += 1

                free_ips = max(0, total_ips - used_ips)

                snapshot = SubnetSnapshot(
                    subnet_id=subnet_id,
                    subnet_name=subnet_name,
                    used_ips=used_ips,
                    free_ips=free_ips,
                    total_ips=total_ips
                )
                snapshots.append(snapshot)

        return snapshots

    except Exception as e:
        logger.error(f"Error polling subnet IP usage: {e}", exc_info=True)
        return None


def detect_changes(
    current: List[SubnetSnapshot],
    previous: Dict[str, Dict[str, int]]
) -> List[Dict[str, Any]]:
    """
    Detect changes between current state and previous state.

    Args:
        current: Current subnet snapshots
        previous: Previous state as {subnet_id: {used_ips, free_ips, ...}}

    Returns:
        List of change events
    """
    changes = []

    for snapshot in current:
        subnet_id = snapshot.subnet_id

        if subnet_id not in previous:
            # New subnet
            changes.append({
                "event": "subnet_discovered",
                "subnet_name": snapshot.subnet_name,
                "subnet_id": subnet_id,
                "used_ips": snapshot.used_ips,
                "free_ips": snapshot.free_ips,
                "total_ips": snapshot.total_ips
            })
        else:
            # Existing subnet - check for changes
            prev_state = previous[subnet_id]

            if (snapshot.used_ips != prev_state.get("used_ips") or
                snapshot.free_ips != prev_state.get("free_ips")):
                changes.append({
                    "event": "ip_usage_changed",
                    "subnet_name": snapshot.subnet_name,
                    "subnet_id": subnet_id,
                    "used_ips": snapshot.used_ips,
                    "free_ips": snapshot.free_ips,
                    "total_ips": snapshot.total_ips,
                    "prev_used_ips": prev_state.get("used_ips"),
                    "prev_free_ips": prev_state.get("free_ips"),
                    "delta_used": snapshot.used_ips - prev_state.get("used_ips", 0)
                })

                # Alert if free IPs < 10
                if snapshot.free_ips < 10:
                    changes.append({
                        "event": "low_ip_warning",
                        "severity": "warning",
                        "subnet_name": snapshot.subnet_name,
                        "subnet_id": subnet_id,
                        "free_ips": snapshot.free_ips,
                        "message": f"Low IP availability in {snapshot.subnet_name}: only {snapshot.free_ips} free IPs remaining"
                    })

    return changes


def load_previous_state() -> Dict[str, Dict[str, int]]:
    """Load previous state from blob storage or return empty dict."""
    # In production, this would read from Azure Blob Storage
    # For now, return empty dict (fresh state each run)
    return {}


def save_current_state(snapshots: List[SubnetSnapshot]) -> None:
    """Save current state to blob storage for next run."""
    # In production, this would write to Azure Blob Storage
    # For now, just log it
    state = {
        snapshot.subnet_id: {
            "subnet_name": snapshot.subnet_name,
            "used_ips": snapshot.used_ips,
            "free_ips": snapshot.free_ips,
            "total_ips": snapshot.total_ips,
            "timestamp": snapshot.timestamp
        }
        for snapshot in snapshots
    }
    logger.info(f"Current state saved: {json.dumps(state, indent=2)}")


def poll_and_detect(subscription_id: str, resource_group: str) -> Dict[str, Any]:
    """
    Main polling function: query subnets, detect changes, return results.

    Args:
        subscription_id: Azure subscription ID
        resource_group: Resource group name

    Returns:
        Result dict with snapshots and changes
    """
    # Get current state
    snapshots = poll_subnet_ip_usage(subscription_id, resource_group)

    if snapshots is None:
        return {
            "status": "error",
            "message": "Failed to query subnet IP usage",
            "timestamp": datetime.utcnow().isoformat() + "Z"
        }

    # Load previous state
    previous_state = load_previous_state()

    # Detect changes
    changes = detect_changes(snapshots, previous_state)

    # Save current state for next run
    save_current_state(snapshots)

    # Prepare result
    result = {
        "status": "success",
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "subnets_checked": len(snapshots),
        "changes_detected": len(changes),
        "snapshots": [s.to_dict() for s in snapshots],
        "changes": changes
    }

    # Log summary
    logger.info(f"Poll complete: {len(snapshots)} subnets, {len(changes)} changes detected")
    for change in changes:
        logger.info(f"  - {change['event']}: {change.get('subnet_name', 'unknown')}")

    return result


# For local testing
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    subscription_id = os.getenv("SUBSCRIPTION_ID")
    resource_group = os.getenv("RESOURCE_GROUP")

    if not subscription_id or not resource_group:
        print("Set SUBSCRIPTION_ID and RESOURCE_GROUP environment variables")
        exit(1)

    result = poll_and_detect(subscription_id, resource_group)
    print(json.dumps(result, indent=2))
