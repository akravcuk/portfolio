"""
Tests for Solution 2: Simple Subnet IP Polling Scheduler.

Tests cover:
1. Snapshot creation and serialization
2. Polling logic with mocked Azure SDK
3. Change detection (new subnets, IP changes, low IP alerts)
4. State management
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from solution2_scheduler import (
    SubnetSnapshot,
    poll_subnet_ip_usage,
    detect_changes,
    poll_and_detect
)


# ============================================================================
# Unit Tests: SubnetSnapshot
# ============================================================================

class TestSubnetSnapshot:
    """Test SubnetSnapshot data class."""

    def test_initialization(self):
        """Test creating a SubnetSnapshot."""
        snapshot = SubnetSnapshot(
            subnet_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet/subnets/subnet",
            subnet_name="subnet",
            used_ips=100,
            free_ips=151,
            total_ips=251
        )

        assert snapshot.subnet_name == "subnet"
        assert snapshot.used_ips == 100
        assert snapshot.free_ips == 151

    def test_to_dict(self):
        """Test serialization to dict."""
        snapshot = SubnetSnapshot(
            subnet_id="id",
            subnet_name="subnet",
            used_ips=100,
            free_ips=151,
            total_ips=251
        )

        d = snapshot.to_dict()
        assert d["subnet_name"] == "subnet"
        assert d["used_ips"] == 100
        assert "timestamp" in d


# ============================================================================
# Unit Tests: Change Detection
# ============================================================================

class TestChangeDetection:
    """Test IP usage change detection."""

    def test_detects_new_subnet(self):
        """Test detecting a newly discovered subnet."""
        current = [
            SubnetSnapshot("id1", "subnet1", 50, 200, 250)
        ]
        previous = {}

        changes = detect_changes(current, previous)

        assert len(changes) == 1
        assert changes[0]["event"] == "subnet_discovered"
        assert changes[0]["subnet_name"] == "subnet1"

    def test_detects_ip_usage_increase(self):
        """Test detecting increase in used IPs."""
        current = [
            SubnetSnapshot("id1", "subnet1", 150, 100, 250)
        ]
        previous = {
            "id1": {"used_ips": 100, "free_ips": 150, "total_ips": 250}
        }

        changes = detect_changes(current, previous)

        assert len(changes) == 1
        assert changes[0]["event"] == "ip_usage_changed"
        assert changes[0]["delta_used"] == 50

    def test_detects_ip_usage_decrease(self):
        """Test detecting decrease in used IPs (NICs deleted)."""
        current = [
            SubnetSnapshot("id1", "subnet1", 50, 200, 250)
        ]
        previous = {
            "id1": {"used_ips": 100, "free_ips": 150, "total_ips": 250}
        }

        changes = detect_changes(current, previous)

        assert len(changes) == 1
        assert changes[0]["event"] == "ip_usage_changed"
        assert changes[0]["delta_used"] == -50

    def test_detects_low_ip_warning(self):
        """Test detecting low free IP alert."""
        current = [
            SubnetSnapshot("id1", "subnet1", 245, 5, 250)  # Only 5 free
        ]
        previous = {
            "id1": {"used_ips": 100, "free_ips": 150, "total_ips": 250}
        }

        changes = detect_changes(current, previous)

        # Should have both usage change and low IP warning
        assert len(changes) == 2
        assert any(c["event"] == "low_ip_warning" for c in changes)

    def test_no_changes_if_state_same(self):
        """Test no changes when state is identical."""
        current = [
            SubnetSnapshot("id1", "subnet1", 100, 150, 250)
        ]
        previous = {
            "id1": {"used_ips": 100, "free_ips": 150, "total_ips": 250}
        }

        changes = detect_changes(current, previous)

        assert len(changes) == 0

    def test_multiple_subnets(self):
        """Test detecting changes across multiple subnets."""
        current = [
            SubnetSnapshot("id1", "subnet1", 100, 150, 250),
            SubnetSnapshot("id2", "subnet2", 50, 50, 100),
            SubnetSnapshot("id3", "subnet3", 85, 5, 90),  # New subnet with low IPs
        ]
        previous = {
            "id1": {"used_ips": 100, "free_ips": 150, "total_ips": 250},
            "id2": {"used_ips": 40, "free_ips": 60, "total_ips": 100},
        }

        changes = detect_changes(current, previous)

        # id1: no change (0)
        # id2: usage changed (1)
        # id3: new subnet (1)
        # Low IP warning only triggers on existing subnets with changes
        assert len(changes) == 2
        assert any(c["event"] == "subnet_discovered" for c in changes)


# ============================================================================
# Integration Tests: Polling
# ============================================================================

class TestPolling:
    """Test the polling and detection workflow."""

    @patch('solution2_scheduler.NetworkManagementClient')
    def test_poll_subnet_ip_usage_success(self, mock_network_client_class):
        """Test successful subnet IP polling."""
        # Mock the NetworkManagementClient
        mock_client = MagicMock()
        mock_network_client_class.return_value = mock_client

        # Mock VNet
        mock_vnet = MagicMock()
        mock_vnet.name = "test-vnet"
        mock_client.virtual_networks.list.return_value = [mock_vnet]

        # Mock Subnet
        mock_subnet = MagicMock()
        mock_subnet.id = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet/subnets/subnet"
        mock_subnet.name = "test-subnet"
        mock_subnet.address_prefix = "10.0.0.0/24"
        mock_client.subnets.list.return_value = [mock_subnet]

        # Mock NIC
        mock_nic = MagicMock()
        mock_ip_config = MagicMock()
        mock_ip_config.subnet.id = mock_subnet.id
        mock_nic.ip_configurations = [mock_ip_config]
        mock_client.network_interfaces.list.return_value = [mock_nic]

        # Call polling function
        snapshots = poll_subnet_ip_usage("sub", "rg")

        assert snapshots is not None
        assert len(snapshots) == 1
        assert snapshots[0].subnet_name == "test-subnet"

    @patch('solution2_scheduler.NetworkManagementClient')
    def test_poll_subnet_ip_usage_failure(self, mock_network_client_class):
        """Test polling handles errors gracefully."""
        # Mock the client to raise an error
        mock_network_client_class.side_effect = Exception("Connection failed")

        snapshots = poll_subnet_ip_usage("sub", "rg")

        assert snapshots is None

    @patch('solution2_scheduler.save_current_state')
    @patch('solution2_scheduler.load_previous_state')
    @patch('solution2_scheduler.poll_subnet_ip_usage')
    def test_poll_and_detect_success(self, mock_poll, mock_load, mock_save):
        """Test complete poll and detect workflow."""
        # Mock poll result
        current_snapshots = [
            SubnetSnapshot("id1", "subnet1", 100, 150, 250)
        ]
        mock_poll.return_value = current_snapshots

        # Mock previous state
        mock_load.return_value = {}

        result = poll_and_detect("sub", "rg")

        assert result["status"] == "success"
        assert result["subnets_checked"] == 1
        assert "timestamp" in result

    @patch('solution2_scheduler.poll_subnet_ip_usage')
    def test_poll_and_detect_failure(self, mock_poll):
        """Test poll_and_detect handles polling failure."""
        mock_poll.return_value = None

        result = poll_and_detect("sub", "rg")

        assert result["status"] == "error"
        assert "Failed to query" in result["message"]


# ============================================================================
# Scenario Tests
# ============================================================================

class TestScenarios:
    """Test realistic scenarios."""

    def test_scenario_gradual_ip_exhaustion(self):
        """Test detecting gradual IP exhaustion over multiple polls."""
        # Simulate 4 polling cycles
        cycles = [
            [SubnetSnapshot("id1", "subnet1", 100, 150, 250)],  # 60% util
            [SubnetSnapshot("id1", "subnet1", 150, 100, 250)],  # 60% util → 75%
            [SubnetSnapshot("id1", "subnet1", 200, 50, 250)],   # 75% → 80%
            [SubnetSnapshot("id1", "subnet1", 242, 8, 250)],    # 80% → 96.8% (< 10 free)
        ]

        changes_log = []
        previous = {}

        for cycle_snapshots in cycles:
            changes = detect_changes(cycle_snapshots, previous)
            changes_log.extend(changes)

            # Update previous state
            previous = {
                s.subnet_id: {
                    "used_ips": s.used_ips,
                    "free_ips": s.free_ips,
                    "total_ips": s.total_ips
                }
                for s in cycle_snapshots
            }

        # Should detect:
        # 1. Initial discovery
        # 2-4. Usage changes
        # Final: Low IP warning (when free IPs < 10)
        assert len(changes_log) > 0
        assert any(c["event"] == "subnet_discovered" for c in changes_log)
        assert any(c["event"] == "low_ip_warning" for c in changes_log)

    def test_scenario_multiple_subnets_mixed_activity(self):
        """Test monitoring multiple subnets with different changes."""
        current = [
            SubnetSnapshot("id1", "prod-subnet", 200, 50, 250),   # High util
            SubnetSnapshot("id2", "staging-subnet", 10, 240, 250), # Low util
            SubnetSnapshot("id3", "dev-subnet", 50, 5, 55),        # Very low free IPs
        ]

        previous = {
            "id1": {"used_ips": 150, "free_ips": 100, "total_ips": 250},
            "id2": {"used_ips": 20, "free_ips": 230, "total_ips": 250},
        }

        changes = detect_changes(current, previous)

        # Should detect:
        # - Increased usage in prod-subnet
        # - Decreased usage in staging-subnet
        # - New dev-subnet
        # - Low IP warning for dev-subnet
        assert len(changes) >= 3
        assert any(c["subnet_name"] == "prod-subnet" for c in changes)
        assert any(c["subnet_name"] == "dev-subnet" for c in changes)


# ============================================================================
# Run Tests
# ============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
