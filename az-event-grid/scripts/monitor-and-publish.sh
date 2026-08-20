#!/bin/bash

# Automatically monitor Activity Log and publish IP usage events to Event Grid
# This watches for Microsoft.Network resourceWrites and publishes ipUsageChanged events

set -euo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-ipmonitor-rg}"
SUBNET_NAME="ipmonitor-dev-subnet"
VNET_NAME="ipmonitor-dev-vnet"
TOPIC_NAME="ipmonitor-dev-topic"
POLL_INTERVAL="${POLL_INTERVAL:-10}"  # seconds

echo "=== Azure Event Grid IP Monitoring Auto-Publisher ==="
echo "Resource Group: $RESOURCE_GROUP"
echo "Poll Interval: ${POLL_INTERVAL}s"
echo "Press Ctrl+C to stop"
echo ""

# Get Event Grid endpoint and key
ENDPOINT=$(az eventgrid topic list -g $RESOURCE_GROUP --query "[0].endpoint" -o tsv)
KEY=$(az eventgrid topic key list --name $TOPIC_NAME -g $RESOURCE_GROUP --query key1 -o tsv)
TOPIC_ID="/subscriptions/$(az account show --query id -o tsv)/resourceGroups/$RESOURCE_GROUP/providers/Microsoft.EventGrid/topics/$TOPIC_NAME"

if [ -z "$ENDPOINT" ] || [ -z "$KEY" ]; then
  echo "Error: Could not get Event Grid topic details"
  exit 1
fi

echo "✓ Event Grid endpoint: $ENDPOINT"
echo ""

# Get initial state
get_ip_usage() {
  local nic_count=$(az network nic list -g $RESOURCE_GROUP --query "length([])" -o tsv 2>/dev/null || echo "0")
  local ip_count=$(az network nic list -g $RESOURCE_GROUP --query "length([].ipConfigurations[])" -o tsv 2>/dev/null || echo "0")
  echo "$ip_count"
}

LAST_IP_COUNT=$(get_ip_usage)
LAST_EVENT_TIME=$(date -u +%s)

echo "Initial IP usage: $LAST_IP_COUNT / 251 ($(echo "scale=2; $LAST_IP_COUNT*100/251" | bc)%)"
echo ""
echo "Monitoring for changes..."
echo ""

while true; do
  CURRENT_IP_COUNT=$(get_ip_usage)

  if [ "$CURRENT_IP_COUNT" != "$LAST_IP_COUNT" ]; then
    CURRENT_TIME=$(date -u +%s)
    TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)

    echo "$(date): IP usage changed: $LAST_IP_COUNT → $CURRENT_IP_COUNT"

    # Get recent Activity Log event (what triggered this)
    TRIGGER_RESOURCE=$(az monitor activity-log list \
      --resource-group $RESOURCE_GROUP \
      --status Succeeded \
      --query "[?contains(operationName.value, 'Microsoft.Network/networkInterfaces/write')] | [0].resourceId" \
      --start-time "$(date -u -d '2 minutes ago' +%Y-%m-%dT%H:%M:%S)" \
      -o tsv 2>/dev/null || echo "")

    # Calculate metrics
    TOTAL_IPS=251
    FREE_IPS=$((TOTAL_IPS - CURRENT_IP_COUNT))
    UTILIZATION=$(echo "scale=2; $CURRENT_IP_COUNT*100/$TOTAL_IPS" | bc)

    # Create and publish event
    EVENT="[{
      \"id\": \"$(uuidgen)\",
      \"eventType\": \"ipUsageChanged\",
      \"subject\": \"/subscriptions/$(az account show --query id -o tsv)/resourceGroups/$RESOURCE_GROUP/providers/Microsoft.Network/virtualNetworks/$VNET_NAME/subnets/$SUBNET_NAME\",
      \"dataVersion\": \"1.0\",
      \"eventTime\": \"$TIMESTAMP\",
      \"data\": {
        \"subnet_id\": \"/subscriptions/$(az account show --query id -o tsv)/resourceGroups/$RESOURCE_GROUP/providers/Microsoft.Network/virtualNetworks/$VNET_NAME/subnets/$SUBNET_NAME\",
        \"subnet_name\": \"$SUBNET_NAME\",
        \"address_prefix\": \"10.0.1.0/24\",
        \"total_ips\": $TOTAL_IPS,
        \"used_ips\": $CURRENT_IP_COUNT,
        \"free_ips\": $FREE_IPS,
        \"utilization_percent\": $UTILIZATION,
        \"resource_group\": \"$RESOURCE_GROUP\",
        \"vnet_name\": \"$VNET_NAME\",
        \"trigger_resource\": \"$TRIGGER_RESOURCE\",
        \"timestamp\": \"$TIMESTAMP\"
      }
    }]"

    # Publish to Event Grid
    RESPONSE=$(curl -s -w "%{http_code}" -X POST "$ENDPOINT" \
      -H "aeg-sas-key: $KEY" \
      -H "Content-Type: application/json" \
      -d "$EVENT")

    HTTP_CODE="${RESPONSE: -3}"

    if [ "$HTTP_CODE" = "200" ]; then
      echo "  ✅ Event published to Event Grid"
      echo "     Used IPs: $CURRENT_IP_COUNT | Free IPs: $FREE_IPS | Utilization: ${UTILIZATION}%"
      LAST_IP_COUNT=$CURRENT_IP_COUNT
      LAST_EVENT_TIME=$CURRENT_TIME
    else
      echo "  ❌ Failed to publish event (HTTP $HTTP_CODE)"
    fi
    echo ""
  fi

  sleep $POLL_INTERVAL
done
