"""
Unit tests for TWCManager TWCMaster module.

Tests master control logic, amperage distribution, and slave management.
"""

import pytest
import time
from unittest.mock import Mock, MagicMock, call, patch
from datetime import datetime, timedelta


class TestTWCMasterInitialization:
    """Test TWCMaster initialization."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "maxAmpsAllowedFromGrid": None,
            }
        }

    def test_master_initialization(self, mock_config):
        """Test TWCMaster initializes correctly."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)

        assert master.TWCID == "AB"
        assert master.config == mock_config
        assert master.version == "1.3.4"

    def test_master_default_settings(self, mock_config):
        """Test master has default settings."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)

        assert master.settings["chargeNowAmps"] == 0
        assert master.settings["chargeStopMode"] == "1"
        assert master.settings["kWhDelivered"] == 119

    def test_master_protocol_version(self, mock_config):
        """Test master protocol version defaults to 2."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)

        assert master.protocolVersion == 2

    def test_master_sign_values(self, mock_config):
        """Test master and slave sign values."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)

        assert master.masterSign == bytearray(b"\x77")
        assert master.slaveSign == bytearray(b"\x77")


class TestTWCMasterAmperage:
    """Test amperage distribution logic."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "maxAmpsAllowedFromGrid": None,
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_set_max_amps_to_divide(self, master):
        """Test setting max amps to divide among slaves."""
        master.setMaxAmpsToDivideAmongSlaves(32)

        assert master.maxAmpsToDivideAmongSlaves == 32

    def test_set_limit_amps_to_divide(self, master):
        """Test setting limit amps to divide among slaves."""
        master.setLimitAmpsToDivideAmongSlaves(16)

        assert master.limitAmpsToDivideAmongSlaves == 16

    def test_set_allowed_flex(self, master):
        """Test setting allowed flex amperage."""
        master.setAllowedFlex(8)

        assert master.allowed_flex == 8

    def test_add_kwh_delivered(self, master):
        """Test adding kWh delivered."""
        initial = master.settings["kWhDelivered"]
        master.addkWhDelivered(5.5)

        assert master.settings["kWhDelivered"] == initial + 5.5

    def test_add_kwh_delivered_multiple_times(self, master):
        """Test adding kWh multiple times accumulates."""
        initial = master.settings["kWhDelivered"]
        master.addkWhDelivered(2.0)
        master.addkWhDelivered(3.0)

        assert master.settings["kWhDelivered"] == initial + 5.0


class TestTWCMasterSlaveManagement:
    """Test slave TWC management."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "maxAmpsAllowedFromGrid": None,
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_add_slave_twc(self, master):
        """Test adding a slave TWC."""
        slave = Mock()
        slave.TWCID = "CD"

        master.addSlaveTWC(slave)

        assert slave in master.slaveTWCRoundRobin

    def test_get_slave_twcs(self, master):
        """Test getting slave TWCs."""
        slave1 = Mock()
        slave1.TWCID = "CD"
        slave2 = Mock()
        slave2.TWCID = "EF"

        master.addSlaveTWC(slave1)
        master.addSlaveTWC(slave2)

        slaves = master.getSlaveTWCs()

        assert len(slaves) == 2
        assert slave1 in slaves
        assert slave2 in slaves

    def test_get_slave_sign(self, master):
        """Test getting slave sign."""
        sign = master.getSlaveSign()

        assert sign == bytearray(b"\x77")

    def test_get_master_sign(self, master):
        """Test getting master sign."""
        sign = master.getMasterSign()

        assert sign == bytearray(b"\x77")


class TestTWCMasterSettings:
    """Test settings management."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "maxAmpsAllowedFromGrid": None,
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_get_setting(self, master):
        """Test getting a setting."""
        value = master.getSetting("chargeNowAmps")

        assert value == 0

    def test_get_setting_default(self, master):
        """Test getting a non-existent setting returns default."""
        value = master.getSetting("nonexistent", 42)

        assert value == 42

    def test_set_setting(self, master):
        """Test setting a value."""
        master.setSetting("chargeNowAmps", 32)

        assert master.settings["chargeNowAmps"] == 32

    def test_charge_now_amps(self, master):
        """Test chargeNowAmps setting."""
        master.setChargeNowAmps(16)

        assert master.settings["chargeNowAmps"] == 16

    def test_reset_charge_now_amps(self, master):
        """Test resetting chargeNowAmps."""
        master.setChargeNowAmps(16)
        master.resetChargeNowAmps()

        assert master.settings["chargeNowAmps"] == 0


class TestTWCMasterConfiguration:
    """Test configuration handling."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "maxAmpsAllowedFromGrid": None,
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_subtract_charger_load_config(self, mock_config):
        """Test subtractChargerLoad configuration."""
        mock_config["config"]["subtractChargerLoad"] = True
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)

        assert master.subtractChargerLoad is True

    def test_treat_generation_as_grid_delivery_config(self, mock_config):
        """Test treatGenerationAsGridDelivery configuration."""
        mock_config["config"]["treatGenerationAsGridDelivery"] = True
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)

        assert master.treatGenerationAsGridDelivery is True

    def test_debug_output_to_file_config(self, mock_config):
        """Test debugOutputToFile configuration."""
        mock_config["config"]["debugOutputToFile"] = True
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)

        assert master.debugOutputToFile is True


class TestTWCMasterModuleManagement:
    """Test module registration and management."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "maxAmpsAllowedFromGrid": None,
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        # Do NOT mock getModuleByName here — these tests verify the real implementation
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_register_module(self, master):
        """Test registering a module."""
        module_info = {"name": "TestModule", "ref": Mock(), "type": "Test"}

        master.registerModule(module_info)

        assert "TestModule" in master.modules

    def test_get_module_by_name(self, master):
        """Test getting module by name."""
        module_ref = Mock()
        module_info = {"name": "TestModule", "ref": module_ref, "type": "Test"}
        master.registerModule(module_info)

        result = master.getModuleByName("TestModule")

        assert result == module_ref

    def test_get_module_by_name_not_found(self, master):
        """Test getting non-existent module returns None."""
        result = master.getModuleByName("NonExistent")

        assert result is None


class TestTWCMasterHistory:
    """Test history snapshot management."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "maxAmpsAllowedFromGrid": None,
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_advance_history_snap(self, master):
        """Test advancing history snapshot."""
        # Simulate "snap time has arrived" by placing it in the past before re-advancing
        master.nextHistorySnap = datetime.now().astimezone() - timedelta(minutes=1)
        initial_snap = master.nextHistorySnap
        master.advanceHistorySnap()

        # Should have advanced to a future 5-minute boundary
        assert master.nextHistorySnap > initial_snap

    def test_history_snap_is_future(self, master):
        """Test history snap is in the future."""
        master.advanceHistorySnap()

        assert master.nextHistorySnap > datetime.now().astimezone()


class TestSettingsInitialization:
    """Test suite for settings initialization and persistence."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "minAmpsPerTWC": 6,
                "settingsPath": "/tmp/test_settings",
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance for testing."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_settings_has_default_values(self, master):
        """Test that settings contain all default values."""
        required_defaults = [
            "chargeNowAmps",
            "chargeStopMode",
            "chargeNowTimeEnd",
            "homeLat",
            "homeLon",
            "hourResumeTrackGreenEnergy",
            "kWhDelivered",
            "nonScheduledAmpsMax",
            "respondToSlaves",
            "scheduledAmpsDaysBitmap",
            "scheduledAmpsEndHour",
            "scheduledAmpsMax",
            "scheduledAmpsStartHour",
            "sendServerTime",
        ]

        for key in required_defaults:
            assert key in master.settings, f"Settings should contain {key}"

    def test_settings_default_values_correct(self, master):
        """Test that default settings have correct values."""
        assert master.settings["chargeNowAmps"] == 0
        assert master.settings["chargeStopMode"] == "1"
        assert master.settings["chargeNowTimeEnd"] == 0
        assert master.settings["homeLat"] == 10000
        assert master.settings["homeLon"] == 10000
        assert master.settings["hourResumeTrackGreenEnergy"] == -1
        assert master.settings["kWhDelivered"] == 119
        assert master.settings["nonScheduledAmpsMax"] == 0
        assert master.settings["respondToSlaves"] == 1
        assert master.settings["scheduledAmpsDaysBitmap"] == 0x7F
        assert master.settings["scheduledAmpsEndHour"] == -1
        assert master.settings["scheduledAmpsMax"] == 0
        assert master.settings["scheduledAmpsStartHour"] == -1
        assert master.settings["sendServerTime"] == 0

    def test_load_settings_with_missing_file(self, master, tmp_path):
        """Test loadSettings when settings file doesn't exist."""
        # Update config to use temp directory
        master.config["config"]["settingsPath"] = str(tmp_path)

        # Call loadSettings
        master.loadSettings()

        # Should have default settings
        assert master.settings["chargeNowAmps"] == 0
        assert master.settings["chargeNowTimeEnd"] == 0
        assert "chargeStopMode" in master.settings

    def test_load_settings_merges_with_defaults(self, master, tmp_path):
        """Test that loaded settings are merged with defaults."""
        import json
        import os

        # Create a settings file with partial data
        settings_dir = tmp_path / "settings"
        settings_dir.mkdir()
        settings_file = settings_dir / "settings.json"

        partial_settings = {"chargeNowAmps": 32, "customField": "custom_value"}

        with open(settings_file, "w") as f:
            json.dump(partial_settings, f)

        # Update config
        master.config["config"]["settingsPath"] = str(settings_dir)

        # Load settings
        master.loadSettings()

        # Should have loaded value
        assert master.settings["chargeNowAmps"] == 32
        # Should have custom field
        assert master.settings.get("customField") == "custom_value"
        # Should have defaults for missing keys
        assert master.settings["chargeNowTimeEnd"] == 0
        assert master.settings["chargeStopMode"] == "1"

    def test_get_status_with_charge_now_active(self, master):
        """Test getStatus when chargeNow is active."""
        master.settings["chargeNowAmps"] = 32
        master.settings["chargeNowTimeEnd"] = int(time.time()) + 3600

        # Mock required methods
        master.getScheduledAmpsBatterySize = Mock(return_value=100)
        master.getInterfaceModule = Mock(return_value=Mock(timeLastTx=time.time()))

        status = master.getStatus()

        assert status["chargeNowAmps"] == 32
        assert "chargeNowTimeEnd" in status

    def test_get_status_without_charge_now(self, master):
        """Test getStatus when chargeNow is not active."""
        master.settings["chargeNowAmps"] = 0
        master.settings["chargeNowTimeEnd"] = 0

        # Mock required methods
        master.getScheduledAmpsBatterySize = Mock(return_value=100)
        master.getInterfaceModule = Mock(return_value=Mock(timeLastTx=time.time()))

        status = master.getStatus()

        assert status.get("chargeNowAmps", 0) == 0
        assert (
            "chargeNowTimeEnd" not in status or status.get("chargeNowTimeEnd", 0) == 0
        )

    def test_charge_now_sets_correct_values(self, master):
        """Test that chargeNow sets correct settings values."""
        master.setChargeNowAmps(32)
        master.setChargeNowTimeEnd(3600)

        assert master.settings["chargeNowAmps"] == 32
        assert master.settings["chargeNowTimeEnd"] > time.time()

    def test_cancel_charge_now_clears_values(self, master):
        """Test that cancelChargeNow clears settings."""
        # First set charge now
        master.setChargeNowAmps(32)
        master.setChargeNowTimeEnd(3600)
        assert master.settings["chargeNowAmps"] == 32

        # Then cancel
        master.resetChargeNowAmps()

        assert master.settings["chargeNowAmps"] == 0
        assert master.settings["chargeNowTimeEnd"] == 0


class TestSettingsEdgeCases:
    """Test edge cases in settings handling."""

    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "settingsPath": "/tmp/test_settings",
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        """Create a TWCMaster instance for testing."""
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def test_charge_now_with_very_high_amps(self, master):
        """Test chargeNow with very high amperage."""
        master.setChargeNowAmps(200)
        master.setChargeNowTimeEnd(3600)
        # Should be rejected as it's above wiringMaxAmpsAllTWCs (default 100 in mock)
        assert master.settings["chargeNowAmps"] == 0

    def test_charge_now_with_very_long_duration(self, master):
        """Test chargeNow with very long duration."""
        master.setChargeNowAmps(32)
        master.setChargeNowTimeEnd(86400 * 7)
        assert master.settings["chargeNowTimeEnd"] > time.time() + 86400 * 6

    def test_charge_now_with_minimum_amps(self, master):
        """Test chargeNow with minimum amperage."""
        master.setChargeNowAmps(1)
        master.setChargeNowTimeEnd(3600)
        assert master.settings["chargeNowAmps"] == 1

    def test_charge_now_with_minimum_duration(self, master):
        """Test chargeNow with minimum duration."""
        master.setChargeNowAmps(32)
        master.setChargeNowTimeEnd(60)
        assert master.settings["chargeNowTimeEnd"] > time.time()

    def test_multiple_charge_now_calls_override(self, master):
        """Test that multiple chargeNow calls override previous values."""
        master.setChargeNowAmps(32)
        master.setChargeNowTimeEnd(3600)
        first_end_time = master.settings["chargeNowTimeEnd"]

        time.sleep(0.1)

        master.setChargeNowAmps(24)
        master.setChargeNowTimeEnd(7200)
        second_end_time = master.settings["chargeNowTimeEnd"]

        assert master.settings["chargeNowAmps"] == 24
        assert second_end_time > first_end_time


class TestSubtractChargerLoadGetMaxAmps:
    """Regression tests for subtractChargerLoad in getMaxAmpsForTargetGridUsage.

    Without the fix, when the spike-to-cancel-6A-limit temporarily drives
    charger draw far above generation, the incremental step produced a deeply
    negative newOffer which clamped the final result to 0 A even though net
    available solar was still positive.
    """

    @pytest.fixture
    def mock_config(self):
        return {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": True,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 80,
                "defaultVoltage": 240,
                "numberOfPhases": 1,
                "minAmpsPerTWC": 6,
                "realPowerFactorMinAmps": 1,
                "realPowerFactorMaxAmps": 1,
            }
        }

    @pytest.fixture
    def master(self, mock_config):
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster("AB", mock_config)
        master.registerModule = Mock()
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    def _add_fake_slave(self, master, reported_amps_actual):
        """Add a mock slave with the given actual amp draw."""
        slave = Mock()
        slave.reportedAmpsActual = reported_amps_actual
        slave.voltsPhaseA = 0
        slave.voltsPhaseB = 0
        slave.voltsPhaseC = 0
        slave.isCharging = 1
        master.slaveTWCRoundRobin.append(slave)
        return slave

    def test_returns_positive_when_charger_spiked(self, master):
        """After a spike to ~20 A, available power must stay positive, not drop to 0."""
        # Solar: 2838 W (~11.83 A @ 240 V)
        master.setGeneration("test", 2838)
        # Total consumption including 20 A charger draw: 5836 W
        master.setConsumption("test", 5836)
        # Charger is currently drawing 19.83 A (spike in progress)
        self._add_fake_slave(master, 19.83)
        # Previous offer was 7 A (before spike)
        master.maxAmpsToDivideAmongSlaves = 7.0
        master.limitAmpsToDivideAmongSlaves = 80.0

        result = master.getMaxAmpsForTargetGridUsage()

        # Net available = generation - other_load = ~11.83 - ~4.49 = ~7.3 A
        # Must be clearly positive, not clamped to 0
        assert result > 0, (
            f"Expected positive amps available but got {result}; "
            "subtractChargerLoad spike bug likely regressed"
        )

    def test_stable_at_min_charge_returns_correct_offer(self, master):
        """At steady 6 A charging, offer should reflect net solar surplus."""
        # Solar: 2757 W (~11.49 A), consumption 2691 W (charger 1554 W + other 1137 W)
        master.setGeneration("test", 2757)
        master.setConsumption("test", 2691)
        # Charger drawing 6.475 A
        self._add_fake_slave(master, 6.475)
        master.maxAmpsToDivideAmongSlaves = 6.28
        master.limitAmpsToDivideAmongSlaves = 80.0

        result = master.getMaxAmpsForTargetGridUsage()

        # Net: (2757 - 1137) / 240 = 6.75 A
        assert result > 0
        assert result < 12, f"Offer {result} A seems too high for available solar"


class TestBackgroundChargeTasks:
    """Regression tests for multi-vehicle charge command deduplication."""

    @pytest.fixture
    def master(self):
        from TWCManager.TWCMaster import TWCMaster

        config = {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 16,
                "maxAmpsAllowedFromGrid": None,
            }
        }
        return TWCMaster("AB", config)

    def test_stop_tasks_for_different_vins_are_queued_independently(self, master):
        master.queue_background_task({"cmd": "charge", "charge": False, "vin": "VIN_A"})
        master.queue_background_task({"cmd": "charge", "charge": False, "vin": "VIN_B"})

        assert master.backgroundTasksQueue.qsize() == 2
        assert ("charge", "VIN_A") in master.backgroundTasksCmds
        assert ("charge", "VIN_B") in master.backgroundTasksCmds

    def test_repeated_stop_for_same_vin_is_deduplicated(self, master):
        master.queue_background_task({"cmd": "charge", "charge": False, "vin": "VIN_A"})
        master.queue_background_task({"cmd": "charge", "charge": False, "vin": "VIN_A"})

        assert master.backgroundTasksQueue.qsize() == 1

    def test_finishing_one_vin_keeps_other_vin_registered(self, master):
        task_a = {"cmd": "charge", "charge": False, "vin": "VIN_A"}
        task_b = {"cmd": "charge", "charge": False, "vin": "VIN_B"}
        master.queue_background_task(task_a)
        master.queue_background_task(task_b)

        queued_task = master.getBackgroundTask()
        master.doneBackgroundTask(queued_task)

        assert ("charge", "VIN_A") not in master.backgroundTasksCmds
        assert ("charge", "VIN_B") in master.backgroundTasksCmds

    def test_rate_restore_tasks_are_isolated_per_vin(self, master):
        master.queue_background_task(
            {"cmd": "setChargeRate", "charge_rate": 16, "vin": "VIN_A"}
        )
        master.queue_background_task(
            {"cmd": "setChargeRate", "charge_rate": 16, "vin": "VIN_B"}
        )

        assert master.backgroundTasksQueue.qsize() == 2
        assert ("setChargeRate", "VIN_A") in master.backgroundTasksCmds
        assert ("setChargeRate", "VIN_B") in master.backgroundTasksCmds

    def test_repeated_rate_restore_updates_queued_vin_task(self, master):
        master.queue_background_task(
            {"cmd": "setChargeRate", "charge_rate": 12, "vin": "VIN_A"}
        )
        master.queue_background_task(
            {"cmd": "setChargeRate", "charge_rate": 16, "vin": "VIN_A"}
        )

        assert master.backgroundTasksQueue.qsize() == 1
        queued_task = master.getBackgroundTask()
        assert queued_task["charge_rate"] == 16

    def test_stop_uses_urgent_lane_and_cancels_queued_rate(self, master):
        master.queue_background_task({"cmd": "saveSettings"})
        master.queue_background_task(
            {"cmd": "setChargeRate", "charge_rate": 4, "vin": "VIN_A"}
        )

        master.stopCarsCharging("VIN_A")

        stop_task = master.getUrgentStop()
        assert stop_task == {"cmd": "charge", "charge": False, "vin": "VIN_A"}
        assert master.isVehicleStopPending("VIN_A") is True
        master.doneUrgentStop(stop_task)

        normal_task = master.getBackgroundTask()
        assert normal_task == {"cmd": "saveSettings"}
        master.doneBackgroundTask(normal_task)

    def test_stop_urgent_lane_supersedes_queued_start_for_same_vin(self, master):
        master.queue_background_task({"cmd": "saveSettings"})
        master.queue_background_task({"cmd": "charge", "charge": True, "vin": "VIN_A"})

        master.stopCarsCharging("VIN_A")

        stop_task = master.getUrgentStop()
        assert stop_task == {"cmd": "charge", "charge": False, "vin": "VIN_A"}
        master.doneUrgentStop(stop_task)

        normal_task = master.getBackgroundTask()
        assert normal_task == {"cmd": "saveSettings"}
        master.doneBackgroundTask(normal_task)

    def test_stop_runs_while_start_is_active(self, master):
        master.queue_background_task({"cmd": "charge", "charge": True, "vin": "VIN_A"})
        active_start = master.getBackgroundTask()

        master.stopCarsCharging("VIN_A")

        stop_task = master.getUrgentStop()
        assert stop_task == {"cmd": "charge", "charge": False, "vin": "VIN_A"}
        master.doneUrgentStop(stop_task)
        master.doneBackgroundTask(active_start)

    def test_requeued_stop_survives_completion_of_cancelled_active_stop(self, master):
        master.queueUrgentStop("VIN_A")
        first_stop = master.getUrgentStop()

        master.cancelVehicleStop("VIN_A")
        master.queueUrgentStop("VIN_A")
        master.doneUrgentStop(first_stop)

        assert master.isVehicleStopPending("VIN_A") is True
        second_stop = master.getUrgentStop()
        assert second_stop is not first_stop
        master.doneUrgentStop(second_stop)

    def test_prolonged_zero_current_policy_requests_stop_and_soc_fallback(self, master):
        from TWCManager.Policy.Policy import Policy

        master.config["config"].update(
            {
                "chargeNowLimit": 100,
                "scheduledLimit": 80,
                "greenEnergyLimit": 60,
                "nonScheduledLimit": 50,
            }
        )
        master.config["policy"] = {
            "override": [
                {
                    "name": "Stop",
                    "match": [],
                    "condition": [],
                    "value": [],
                    "charge_amps": 0,
                    "charge_limit": 80,
                }
            ]
        }
        vehicle_api = Mock(minBatteryLevelAtHome=75)
        vehicle_api.getCarApiVehicles.return_value = []
        master.registerModule(
            {"name": "TeslaAPI", "type": "Vehicle", "ref": vehicle_api}
        )
        policy = Policy(master)
        master.registerModule({"name": "Policy", "type": "Policy", "ref": policy})
        start = datetime(2026, 1, 1)

        for elapsed in (0, 11, 60, 3600):
            with patch("TWCManager.TWCMaster.datetime") as clock:
                clock.max = datetime.max
                clock.now.return_value = start + timedelta(seconds=elapsed)
                policy.applyPolicyImmediately()
                master.stopCarsCharging("VIN_A")
                policy.applyPolicyImmediately()

            assert master.getMaxAmpsToDivideAmongSlaves() == 0
            assert master.urgentStopQueue.qsize() == 1
            stop_task = master.getUrgentStop()
            assert stop_task == {"cmd": "charge", "charge": False, "vin": "VIN_A"}
            master.doneUrgentStop(stop_task)
            tasks = []
            while not master.backgroundTasksQueue.empty():
                task = master.getBackgroundTask()
                tasks.append(task)
                master.doneBackgroundTask(task)
            assert {"cmd": "updateStatus"} in tasks
            assert {
                "cmd": "applyChargeLimit",
                "limit": 80 if elapsed == 0 else 74,
            } in tasks


class TestGracefulShutdown:
    """Test restart handoff while vehicles are charging."""

    @pytest.fixture
    def master(self):
        from TWCManager.TWCMaster import TWCMaster

        config = {
            "config": {
                "debugOutputToFile": False,
                "subtractChargerLoad": False,
                "treatGenerationAsGridDelivery": False,
                "wiringMaxAmpsAllTWCs": 32,
                "maxAmpsAllowedFromGrid": None,
            }
        }
        return TWCMaster("AB", config)

    def test_shutdown_forces_zero_offer_without_losing_policy_limit(self, master):
        master.setMaxAmpsToDivideAmongSlaves(16)

        with patch("TWCManager.TWCMaster.time.time", return_value=100):
            master.beginGracefulShutdown()

        assert master.getMaxAmpsToDivideAmongSlaves() == 0
        assert master.maxAmpsToDivideAmongSlaves == 16

    def test_shutdown_waits_for_current_to_stop_and_settle(self, master):
        slave = Mock(
            reportedAmpsActual=7,
            lastAmpsOffered=16,
            reportedAmpsMax=16,
            minAmpsTWCSupports=6,
        )
        master.addSlaveTWC(slave)
        master.shutdownRequested = True
        master.shutdownRequestedAt = 100

        assert master.gracefulShutdownComplete(now=105) is False

        slave.reportedAmpsActual = 0
        assert master.gracefulShutdownComplete(now=106) is False
        assert master.gracefulShutdownComplete(now=108) is True

    def test_shutdown_accepts_zero_offer_at_twc_minimum_current(self, master):
        slave = Mock(
            reportedAmpsActual=6.5,
            lastAmpsOffered=0,
            reportedAmpsMax=6,
            minAmpsTWCSupports=6,
        )
        master.addSlaveTWC(slave)
        master.shutdownRequested = True
        master.shutdownRequestedAt = 100

        assert master.gracefulShutdownComplete(now=105) is False
        assert master.gracefulShutdownComplete(now=107) is True

    def test_shutdown_timeout_prevents_hung_restart(self, master):
        master.addSlaveTWC(
            Mock(
                reportedAmpsActual=7,
                lastAmpsOffered=16,
                reportedAmpsMax=16,
                minAmpsTWCSupports=6,
            )
        )
        master.shutdownRequested = True
        master.shutdownRequestedAt = 100

        assert master.gracefulShutdownComplete(now=144) is False
        assert master.gracefulShutdownComplete(now=145) is True


class TestTWCMasterVehicleIdentityLifecycle:
    def test_charge_session_end_retains_connected_vehicle_identity(self):
        from TWCManager.TWCMaster import TWCMaster

        slave = Mock(
            TWCID=bytearray(b"AB"),
            reportedAmpsActual=0,
            reportedState=3,
            isCharging=1,
            chargingDroppedBelowThresholdTime=90,
            currentVIN="TESTVIN",
            lastVIN="OLDVIN",
            VINData=["TESTVIN", "", ""],
            lastVINQuery=42,
            vinQueryAttempt=3,
            lastChargingStart=80,
        )
        master = Mock()
        master.getSlaveTWCs.return_value = [slave]
        master.getModulesByType.return_value = []

        with patch("TWCManager.TWCMaster.time.time", return_value=100):
            result = TWCMaster.num_cars_charging_now(master)

        assert result == 0
        assert slave.isCharging == 0
        assert slave.currentVIN == "TESTVIN"

        assert slave.lastVIN == "TESTVIN"
        assert slave.VINData == ["TESTVIN", "", ""]
        assert slave.lastVINQuery == 42
        assert slave.vinQueryAttempt == 3
        master.recordVehicleSessionEnd.assert_called_once_with(slave)
        master.updateVINStatus.assert_called_once_with()

    def test_vin_query_retries_while_connected_but_not_charging(self):
        from TWCManager.TWCMaster import TWCMaster

        slave = Mock(
            TWCID=bytearray(b"AB"),
            isCharging=0,
            lastVINQuery=39,
            vinQueryAttempt=1,
            currentVIN="",
        )
        slave._vehicle_present_for_api_control.return_value = True
        master = Mock()
        master.getSlaveTWCs.return_value = [slave]

        with patch("TWCManager.TWCMaster.time.time", return_value=100):
            TWCMaster.retryVINQuery(master)

        master.queue_background_task.assert_called_once_with(
            {
                "cmd": "getVehicleVIN",
                "slaveTWC": slave.TWCID,
                "vinPart": 0,
            }
        )
        assert slave.vinQueryAttempt == 2
        assert slave.lastVINQuery == 100

    def test_vin_query_state_resets_when_charger_is_empty(self):
        from TWCManager.TWCMaster import TWCMaster

        slave = Mock(lastVINQuery=39, vinQueryAttempt=3, currentVIN="")
        slave._vehicle_present_for_api_control.return_value = False
        master = Mock()
        master.getSlaveTWCs.return_value = [slave]

        TWCMaster.retryVINQuery(master)

        master.queue_background_task.assert_not_called()
        assert slave.lastVINQuery == 0
        assert slave.vinQueryAttempt == 0


class TestEVSEPowerDistribution:
    def test_duplicate_vin_claims_keep_both_physical_loads(self, master):
        from TWCManager.TWCMaster import TWCMaster

        local_a, local_b, remote = self.EVSE(), self.EVSE(), self.EVSE()
        for evse in (local_a, local_b, remote):
            evse.currentVIN = 'same-vin'
        remote.isLocal = False
        master.getAllEVSEs = Mock(return_value=[local_a, local_b, remote])
        master.getDedupedEVSEs = lambda: TWCMaster.getDedupedEVSEs(master)
        master.getMaxAmpsToDivideAmongSlaves.return_value = 10

        master.distributeEVSEPower()

        assert local_a.target == 1200
        assert local_b.target == 1200
        assert remote.target is None

    class EVSE:
        def __init__(self, maximum=9600, minimum=1200, controllers=None):
            self.maxPower = maximum
            self.minPower = minimum
            self.controllers = controllers or ["TeslaAPIController"]
            self.isLocal = True
            self.wantsToCharge = True
            self.isReadOnly = False
            self.target = None
            self.currentVIN = ""

        def setTargetPower(self, watts):
            self.target = watts

    @pytest.fixture
    def master(self):
        from TWCManager.TWCMaster import TWCMaster

        master = TWCMaster(
            "AB", {"config": {"defaultVoltage": 240, "wiringMaxAmpsAllTWCs": 80}}
        )
        master.getModulesByType = Mock(
            return_value=[
                {"name": "TeslaAPIController", "ref": Mock(maxPower=float("inf"))},
            ]
        )
        master.getMaxAmpsToDivideAmongSlaves = Mock(return_value=40)
        master.getDedupedEVSEs = Mock()
        return master

    def test_every_evse_receives_fair_share(self, master):
        evses = [self.EVSE() for _ in range(3)]
        master.getDedupedEVSEs.return_value = evses

        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [3200, 3200, 3200]

    def test_unused_capacity_is_redistributed(self, master):
        evses = [self.EVSE(), self.EVSE(maximum=2400), self.EVSE()]
        master.getDedupedEVSEs.return_value = evses
        master.getMaxAmpsToDivideAmongSlaves.return_value = 50

        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [4800, 2400, 4800]

    @pytest.mark.parametrize("reduced_amps, expected", [(10, 1200), (0, 0)])
    def test_budget_reduction_replaces_all_old_targets(
        self, master, reduced_amps, expected
    ):
        evses = [self.EVSE(), self.EVSE()]
        master.getDedupedEVSEs.return_value = evses
        master.distributeEVSEPower()
        assert [evse.target for evse in evses] == [4800, 4800]

        master.getMaxAmpsToDivideAmongSlaves.return_value = reduced_amps
        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [expected, expected]

    def test_insufficient_budget_preserves_existing_selection_order(self, master):
        evses = [self.EVSE(), self.EVSE()]
        master.getDedupedEVSEs.return_value = evses
        master.getMaxAmpsToDivideAmongSlaves.return_value = 5

        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [1200, 0]

    @pytest.mark.parametrize("limiting_budget", ["site", "Gen2TWCs", "TeslaAPIController"])
    def test_two_local_cars_follow_minimum_aware_budget_transitions(
        self, master, limiting_budget
    ):
        controllers = [
            {"name": "Gen2TWCs", "ref": Mock(maxPower=3840)},
            {"name": "TeslaAPIController", "ref": Mock(maxPower=3840)},
        ]
        master.getModulesByType.return_value = controllers
        evses = [
            self.EVSE(maximum=3840, minimum=1440, controllers=[
                "Gen2TWCs", "TeslaAPIController"
            ]),
            self.EVSE(maximum=3840, minimum=1440, controllers=["Gen2TWCs"]),
        ]
        # Give both cars both memberships when testing the API controller's
        # shared cap, as happens when both local VINs have API views.
        if limiting_budget == "TeslaAPIController":
            evses[1].controllers.append("TeslaAPIController")
        master.getDedupedEVSEs.return_value = evses

        for amps, targets in [
            (16, [1920, 1920]),
            (6, [1440, 0]),
            (11, [2640, 0]),
            (12, [1440, 1440]),
        ]:
            master.getMaxAmpsToDivideAmongSlaves.return_value = (
                amps if limiting_budget == "site" else 16
            )
            for controller in controllers:
                controller["ref"].maxPower = (
                    amps * 240 if controller["name"] == limiting_budget else 3840
                )

            master.distributeEVSEPower()

            assert [evse.target for evse in evses] == targets

    def test_fair_share_preserves_later_cars_larger_minimum(self, master):
        evses = [
            self.EVSE(maximum=2400, minimum=1200),
            self.EVSE(maximum=4800, minimum=3600),
        ]
        master.getDedupedEVSEs.return_value = evses
        master.getMaxAmpsToDivideAmongSlaves.return_value = 20

        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [1200, 3600]

    def test_below_minimum_capacity_cannot_make_a_small_api_offer(self, master):
        # A merged API view can report a stale pilot ceiling below the local
        # connector's minimum. Never offer that unusable positive capacity.
        evses = [
            self.EVSE(maximum=240, minimum=1440),
            self.EVSE(maximum=3840, minimum=1440),
        ]
        master.getDedupedEVSEs.return_value = evses
        master.getMaxAmpsToDivideAmongSlaves.return_value = 6

        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [0, 1440]

    def test_unselected_controller_member_does_not_take_other_controllers_budget(
        self, master
    ):
        evses = [
            self.EVSE(minimum=1440, controllers=["Gen2TWCs"]),
            self.EVSE(minimum=1440, controllers=["Gen2TWCs"]),
            self.EVSE(minimum=1440),
        ]
        master.getModulesByType.return_value.append(
            {"name": "Gen2TWCs", "ref": Mock(maxPower=1440)}
        )
        master.getDedupedEVSEs.return_value = evses
        master.getMaxAmpsToDivideAmongSlaves.return_value = 12

        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [1440, 0, 1440]

    def test_controller_limits_account_for_all_memberships(self, master):
        evses = [
            self.EVSE(controllers=["Gen2TWCs", "TeslaAPIController"]),
            self.EVSE(controllers=["Gen2TWCs"]),
            self.EVSE(),
        ]
        master.getDedupedEVSEs.return_value = evses
        master.getModulesByType.return_value.append(
            {"name": "Gen2TWCs", "ref": Mock(maxPower=3600)}
        )

        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [1800, 1800, 6000]

        master.getModulesByType.return_value[1]["ref"].maxPower = 0
        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [0, 0, 9600]

    def test_excluded_evse_target_is_cleared(self, master):
        evses = [self.EVSE(), self.EVSE()]
        master.getDedupedEVSEs.return_value = evses
        master.distributeEVSEPower()

        evses[1].wantsToCharge = False
        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [9600, 0]

        evses[0].wantsToCharge = False
        master.distributeEVSEPower()

        assert [evse.target for evse in evses] == [0, 0]


class TestChargeLimitDurability:
    @pytest.mark.parametrize("failure", ["fsync", "replace", "directory_fsync"])
    def test_failed_durability_never_writes_vehicle_and_retry_restores_owner(
        self, tmp_path, failure
    ):
        import os
        import threading
        from TWCManager.TWCMaster import TWCMaster

        def restarted_master():
            master = TWCMaster.__new__(TWCMaster)
            master.config = {"config": {"settingsPath": str(tmp_path)}}
            master.settings = {}
            master.chargeLimitLock = threading.Lock()
            return master

        live = [80]
        writes = []

        def write_limit(value):
            writes.append(value)
            live[0] = value
            return True

        real_fsync = os.fsync
        calls = [0]

        def failing_sync(fd):
            calls[0] += 1
            if failure == "fsync" or calls[0] == 2:
                raise OSError("Simulated durability failure")
            return real_fsync(fd)

        operation = "replace" if failure == "replace" else "fsync"
        effect = (
            OSError("Simulated replace failure")
            if failure == "replace"
            else failing_sync
        )
        with patch("TWCManager.TWCMaster.os." + operation, side_effect=effect):
            assert not restarted_master().applyChargeLimitTransaction(
                "VIN", 50, lambda: live[0], write_limit
            )
        assert live[0] == 80
        assert writes == []

        assert restarted_master().applyChargeLimitTransaction(
            "VIN", 50, lambda: live[0], write_limit
        )
        assert live[0] == 50
        assert restarted_master().applyChargeLimitTransaction(
            "VIN", -1, lambda: live[0], write_limit
        )
        assert live[0] == 80
        assert writes == [50, 80]


def test_managed_and_manual_stops_survive_heartbeat_cancel():
    import queue
    import threading
    from TWCManager.TWCMaster import TWCMaster

    master = TWCMaster.__new__(TWCMaster)
    master.urgentStopTasks = {}
    master.urgentStopQueue = queue.Queue()
    master.backgroundTasksLock = threading.RLock()
    master.chargingPriorityBlocksStart = Mock(return_value=False)

    master.queueUrgentStop("VIN", reason="schedule")
    scheduled = master.urgentStopTasks["VIN"]
    master.cancelVehicleStop("VIN")
    assert master.urgentStopTasks["VIN"] is scheduled

    master.cancelScheduleStop("VIN")
    assert "VIN" not in master.urgentStopTasks

    master.queueUrgentStop("VIN", reason="manual")
    manual = master.urgentStopTasks["VIN"]
    master.cancelVehicleStop("VIN")
    assert master.urgentStopTasks["VIN"] is manual

    master.queueUrgentStop("OTHER")
    master.cancelVehicleStop("OTHER")
    assert "OTHER" not in master.urgentStopTasks
