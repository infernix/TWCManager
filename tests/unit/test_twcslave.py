"""
Unit tests for TWCManager TWCSlave module.

Tests slave TWC state management and heartbeat handling.
"""

import pytest
import time
from unittest.mock import Mock, MagicMock, patch


class TestTWCSlaveInitialization:
    """Test TWCSlave initialization."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.getModuleByName = Mock(return_value=None)
        return master
    
    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
    
    def test_slave_initialization(self, mock_master, mock_config):
        """Test TWCSlave initializes correctly."""
        from TWCManager.TWCSlave import TWCSlave
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
        
        assert slave.TWCID == bytearray(b"AB")
        assert slave.maxAmps == 80
        assert slave.master == mock_master
    
    def test_slave_default_protocol_version(self, mock_master, mock_config):
        """Test slave defaults to protocol version 1."""
        from TWCManager.TWCSlave import TWCSlave
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
        
        assert slave.protocolVersion == 1
    
    def test_slave_min_amps_supported(self, mock_master, mock_config):
        """Test slave minimum amps supported."""
        from TWCManager.TWCSlave import TWCSlave
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
        
        assert slave.minAmpsTWCSupports == 6
    
    def test_slave_wiring_max_amps_from_config(self, mock_master, mock_config):
        """Test slave wiring max amps from configuration."""
        from TWCManager.TWCSlave import TWCSlave
        
        mock_config["config"]["wiringMaxAmpsPerTWC"] = 32
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
        
        assert slave.wiringMaxAmps == 32
    
    def test_slave_start_stop_delay_from_config(self, mock_master, mock_config):
        """Test slave start/stop delay from configuration."""
        from TWCManager.TWCSlave import TWCSlave
        
        mock_config["config"]["startStopDelay"] = 120
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
        
        assert slave.startStopDelay == 120


class TestTWCSlaveState:
    """Test TWCSlave state management."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.getModuleByName = Mock(return_value=None)
        return master
    
    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
    
    @pytest.fixture
    def slave(self, mock_master, mock_config):
        """Create a TWCSlave instance."""
        from TWCManager.TWCSlave import TWCSlave
        return TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
    
    def test_slave_reported_amps_max(self, slave):
        """Test slave reported max amps."""
        slave.reportedAmpsMax = 80
        
        assert slave.reportedAmpsMax == 80
    
    def test_slave_reported_amps_actual(self, slave):
        """Test slave reported actual amps."""
        slave.reportedAmpsActual = 32
        
        assert slave.reportedAmpsActual == 32
    
    def test_slave_reported_state(self, slave):
        """Test slave reported state."""
        slave.reportedState = 1
        
        assert slave.reportedState == 1
    
    def test_slave_is_charging(self, slave):
        """Test slave charging state."""
        slave.isCharging = 1
        
        assert slave.isCharging == 1
    
    def test_slave_lifetime_kwh(self, slave):
        """Test slave lifetime kWh."""
        slave.lifetimekWh = 1234.56
        
        assert slave.lifetimekWh == 1234.56
    
    def test_slave_voltage_phases(self, slave):
        """Test slave voltage readings."""
        slave.voltsPhaseA = 240
        slave.voltsPhaseB = 240
        slave.voltsPhaseC = 240
        
        assert slave.voltsPhaseA == 240
        assert slave.voltsPhaseB == 240
        assert slave.voltsPhaseC == 240


class TestTWCSlaveHeartbeat:
    """Test TWCSlave heartbeat handling."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.getModuleByName = Mock(return_value=None)
        return master
    
    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
    
    @pytest.fixture
    def slave(self, mock_master, mock_config):
        """Create a TWCSlave instance."""
        from TWCManager.TWCSlave import TWCSlave
        return TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
    
    def test_slave_heartbeat_data_default(self, slave):
        """Test slave default heartbeat data."""
        assert slave.masterHeartbeatData == bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00\x00")
    
    def test_slave_time_last_rx(self, slave):
        """Test slave last receive time."""
        initial_time = slave.timeLastRx
        
        assert initial_time > 0
        assert isinstance(initial_time, float)
    
    def test_slave_last_heartbeat_debug_output(self, slave):
        """Test slave last heartbeat debug output."""
        slave.lastHeartbeatDebugOutput = "Test output"
        
        assert slave.lastHeartbeatDebugOutput == "Test output"

    @pytest.mark.parametrize("protocol,command", [(1, 0x05), (2, 0x09)])
    def test_starting_resends_matching_pilot_then_stable_state_goes_quiet(
        self, slave, protocol, command
    ):
        slave.protocolVersion = protocol
        slave.reportedAmpsMax = 16
        slave.reportedAmpsActual = 6.16
        slave.reportedState = 0x08
        assert slave._amps_heartbeat(16) == bytearray([command, 6, 64, 0, 0, 0, 0, 0, 0])
        slave.reportedState = 0x01
        assert slave._amps_heartbeat(16) == bytearray(9)

    @pytest.mark.parametrize("state", [0x00, 0x01, 0x03, 0x04, 0x09])
    def test_matching_pilot_is_not_resent_outside_starting(self, slave, state):
        slave.reportedState = state
        slave.reportedAmpsMax = 16
        assert slave._amps_heartbeat(16) == bytearray(9)
        assert slave._amps_heartbeat(0)[0] == 0x05


class TestTWCSlaveVehicleModule:
    """Test TWCSlave vehicle module selection."""
    
    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
    
    def test_get_vehicle_module_priority(self, mock_config):
        """Test vehicle module selection with VehiclePriority."""
        from TWCManager.TWCSlave import TWCSlave
        
        master = Mock()
        vehicle_priority = Mock()
        master.getModuleByName = Mock(side_effect=lambda name: 
            vehicle_priority if name == "VehiclePriority" else None)
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, master)
        
        assert slave.vehicleModule == vehicle_priority
    
    def test_get_vehicle_module_hass_fallback(self, mock_config):
        """Test vehicle module selection falls back to HomeAssistant."""
        from TWCManager.TWCSlave import TWCSlave
        
        master = Mock()
        hass = Mock()
        master.getModuleByName = Mock(side_effect=lambda name: 
            hass if name == "HomeAssistant" else None)
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, master)
        
        assert slave.vehicleModule == hass
    
    def test_get_vehicle_module_ble_fallback(self, mock_config):
        """Test vehicle module selection falls back to TeslaBLE."""
        from TWCManager.TWCSlave import TWCSlave
        
        master = Mock()
        ble = Mock()
        master.getModuleByName = Mock(side_effect=lambda name: 
            ble if name == "TeslaBLE" else None)
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, master)
        
        assert slave.vehicleModule == ble
    
    def test_get_vehicle_module_api_fallback(self, mock_config):
        """Test vehicle module selection falls back to TeslaAPI."""
        from TWCManager.TWCSlave import TWCSlave
        
        master = Mock()
        api = Mock()
        master.getModuleByName = Mock(side_effect=lambda name: 
            api if name == "TeslaAPI" else None)
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, master)
        
        assert slave.vehicleModule == api
    
    def test_get_vehicle_module_none(self, mock_config):
        """Test vehicle module returns None when no module available."""
        from TWCManager.TWCSlave import TWCSlave
        
        master = Mock()
        master.getModuleByName = Mock(return_value=None)
        
        slave = TWCSlave(bytearray(b"AB"), 80, mock_config, master)
        
        assert slave.vehicleModule is None


class TestTWCSlaveVIN:
    """Test TWCSlave VIN handling."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.getModuleByName = Mock(return_value=None)
        return master
    
    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
    
    @pytest.fixture
    def slave(self, mock_master, mock_config):
        """Create a TWCSlave instance."""
        from TWCManager.TWCSlave import TWCSlave
        return TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
    
    def test_slave_vin_data_default(self, slave):
        """Test slave default VIN data."""
        assert slave.VINData == ["", "", ""]
    
    def test_slave_current_vin(self, slave):
        """Test slave current VIN."""
        slave.currentVIN = "5TDJKRFH4LS123456"
        
        assert slave.currentVIN == "5TDJKRFH4LS123456"
    
    def test_slave_last_vin(self, slave):
        """Test slave last VIN."""
        slave.lastVIN = "5TDJKRFH4LS654321"
        
        assert slave.lastVIN == "5TDJKRFH4LS654321"
    
    def test_slave_last_vin_query(self, slave):
        """Test slave last VIN query time."""
        slave.lastVINQuery = time.time()
        
        assert slave.lastVINQuery > 0
    
    def test_slave_vin_query_attempt(self, slave):
        """Test slave VIN query attempt counter."""
        slave.vinQueryAttempt = 3
        
        assert slave.vinQueryAttempt == 3


class TestTWCSlaveAmpsTracking:
    """Test TWCSlave amperage tracking."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.getModuleByName = Mock(return_value=None)
        return master
    
    @pytest.fixture
    def mock_config(self):
        """Create a mock configuration."""
        return {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
    
    @pytest.fixture
    def slave(self, mock_master, mock_config):
        """Create a TWCSlave instance."""
        from TWCManager.TWCSlave import TWCSlave
        return TWCSlave(bytearray(b"AB"), 80, mock_config, mock_master)
    
    def test_slave_last_amps_offered(self, slave):
        """Test slave last amps offered."""
        slave.lastAmpsOffered = 32
        
        assert slave.lastAmpsOffered == 32
    
    def test_slave_last_amps_desired(self, slave):
        """Test slave last amps desired."""
        slave.lastAmpsDesired = 16
        
        assert slave.lastAmpsDesired == 16
    
    def test_slave_history_avg_amps(self, slave):
        """Test slave history average amps."""
        slave.historyAvgAmps = 25.5
        
        assert slave.historyAvgAmps == 25.5
    
    def test_slave_history_num_samples(self, slave):
        """Test slave history number of samples."""
        slave.historyNumSamples = 100
        
        assert slave.historyNumSamples == 100
    
    def test_slave_reported_amps_actual_significant_change_monitor(self, slave):
        """Test slave amps actual significant change monitor."""
        slave.reportedAmpsActualSignificantChangeMonitor = 30.5
        
        assert slave.reportedAmpsActualSignificantChangeMonitor == 30.5
    
    def test_slave_time_reported_amps_actual_changed_significantly(self, slave):
        """Test slave time amps changed significantly."""
        current_time = time.time()
        slave.timeReportedAmpsActualChangedSignificantly = current_time
        
        assert slave.timeReportedAmpsActualChangedSignificantly == current_time


class TestTWCSlaveConfiguration:
    """Test TWCSlave configuration handling."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.getModuleByName = Mock(return_value=None)
        return master
    
    def test_slave_use_flex_amps_to_start_charge(self, mock_master):
        """Test useFlexAmpsToStartCharge configuration."""
        from TWCManager.TWCSlave import TWCSlave
        
        config = {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": True,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
        
        slave = TWCSlave(bytearray(b"AB"), 80, config, mock_master)
        
        assert slave.useFlexAmpsToStartCharge is True
    
    def test_slave_api_control_default(self, mock_master):
        """Test slave API control defaults to False."""
        from TWCManager.TWCSlave import TWCSlave
        
        config = {
            "config": {
                "wiringMaxAmpsPerTWC": 6,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
        
        slave = TWCSlave(bytearray(b"AB"), 80, config, mock_master)
        
        assert slave.APIcontrol is False


class TestTWCSlaveVehicleRateControl:
    """Test switching between TWC and vehicle-side charge control."""

    @pytest.fixture
    def slave(self):
        from TWCManager.TWCSlave import TWCSlave

        master = Mock()
        vehicle_module = Mock()
        master.getModuleByName = Mock(
            side_effect=lambda name: vehicle_module
            if name == "VehiclePriority"
            else None
        )
        config = {
            "config": {
                "wiringMaxAmpsPerTWC": 16,
                "useFlexAmpsToStartCharge": False,
                "startStopDelay": 60,
                "fakeMaster": False,
            }
        }
        slave = TWCSlave(bytearray(b"AB"), 32, config, master)
        slave.currentVIN = "TESTVIN"
        slave.vehicleIdentityVerified = True
        slave.reportedState = 3
        return slave

    @pytest.mark.parametrize("charge_rate_control", [2, 3])
    def test_zero_target_stops_charging_vehicle_and_keeps_twc_at_zero(
        self, slave, charge_rate_control
    ):
        slave.reportedAmpsActual = 8

        result = slave._apply_vehicle_rate_control(0, charge_rate_control)

        assert result == 0
        slave.master.stopCarsCharging.assert_called_once_with("TESTVIN")
        slave.vehicleModule.setChargeRate.assert_not_called()

    def test_zero_target_does_not_repeat_stop_for_idle_vehicle(self, slave):
        slave.reportedAmpsActual = 0

        result = slave._apply_vehicle_rate_control(0, 3)

        assert result == 0
        slave.master.stopCarsCharging.assert_not_called()
        slave.vehicleModule.setChargeRate.assert_not_called()

    def test_shutdown_zero_target_does_not_queue_vehicle_command(self, slave):
        slave.master.isShuttingDown = Mock(return_value=True)
        slave.reportedAmpsActual = 8

        result = slave._apply_vehicle_rate_control(0, 3)

        assert result == 0
        assert slave.APIcontrol is False
        slave.master.stopCarsCharging.assert_not_called()
        slave.vehicleModule.setChargeRate.assert_not_called()

    def test_vehicle_rate_is_queued_for_known_vin(self, slave):
        vehicle = Mock()
        vehicle.VIN = "TESTVIN"
        slave.getCurrentVehicle = Mock(return_value=vehicle)

        result = slave._queue_vehicle_rate(16)

        assert result is True
        slave.master.queue_background_task.assert_called_once_with(
            {
                "cmd": "setChargeRate",
                "charge_rate": 16,
                "vehicle": vehicle,
                "vin": "TESTVIN",
            }
        )

    @pytest.mark.parametrize("rate", [0, 1])
    def test_subminimum_vehicle_rate_is_not_translated_to_stop(self, slave, rate):
        vehicle = Mock()
        vehicle.VIN = "TESTVIN"
        slave.getCurrentVehicle = Mock(return_value=vehicle)

        result = slave._queue_vehicle_rate(rate)

        assert result is False
        slave.master.queue_background_task.assert_not_called()


    def test_vehicle_rate_waits_for_known_vin(self, slave):
        slave.getCurrentVehicle = Mock(return_value=None)

        result = slave._queue_vehicle_rate(16)

        assert result is False
        slave.master.queue_background_task.assert_not_called()

    def test_hybrid_mode_leaves_six_amps_under_twc_control(self, slave):
        result = slave._apply_vehicle_rate_control(6, 3)

        assert result is None
        slave.master.stopCarsCharging.assert_not_called()
        slave.vehicleModule.setChargeRate.assert_not_called()

    def test_ready_state_without_current_does_not_target_historical_vehicle(
        self, slave
    ):
        slave.reportedState = 0
        slave.reportedAmpsActual = 0
        slave.getCurrentVehicle = Mock(return_value=Mock(VIN="UNPLUGGED"))

        result = slave._apply_vehicle_rate_control(4, 3)

        assert result is None
        slave.master.queue_background_task.assert_not_called()
        slave.getCurrentVehicle.assert_not_called()

    def test_connected_state_queries_vin_before_vehicle_control(self, slave):
        slave.currentVIN = ""
        slave.lastVIN = "UNPLUGGED"
        slave.reportedState = 3
        slave.reportedAmpsActual = 0
        slave.lastVINQuery = 0

        result = slave._queue_current_vehicle_vin_query()

        assert result is True
        slave.master.queue_background_task.assert_called_once_with(
            {
                "cmd": "getVehicleVIN",
                "slaveTWC": slave.TWCID,
                "vinPart": 0,
            }
        )
        assert slave.lastVINQuery > 0
        assert slave.vinQueryAttempt == 1

    def test_positive_vehicle_rate_control_is_queued_off_heartbeat(self, slave):
        vehicle = Mock(VIN="TESTVIN")
        slave.getCurrentVehicle = Mock(return_value=vehicle)
        slave._TWCSlave__lastAPIAmpsRequest = 0

        result = slave._apply_vehicle_rate_control(4, 3)

        assert result == 16
        slave.master.queue_background_task.assert_called_once_with(
            {
                "cmd": "setChargeRate",
                "charge_rate": 4,
                "vehicle": vehicle,
                "vin": "TESTVIN",
            }
        )
        slave.vehicleModule.setChargeRate.assert_not_called()

    def test_positive_vehicle_rate_control_uses_twc_until_current_vin_known(
        self, slave
    ):
        slave.currentVIN = ""
        slave.lastVIN = "UNPLUGGED"
        slave.getCurrentVehicle = Mock(return_value=None)
        slave._TWCSlave__lastAPIAmpsRequest = 0

        result = slave._apply_vehicle_rate_control(4, 3)

        assert result is None
        slave.master.queue_background_task.assert_not_called()


    def test_presence_transition_queries_vin_for_connected_idle_vehicle(self, slave):
        slave.currentVIN = ""
        slave.lastVINQuery = 0
        slave.reportedState = 3
        slave.reportedAmpsActual = 0

        slave._handle_vehicle_presence_transition(vehicle_was_present=False)

        slave.master.queue_background_task.assert_called_once_with(
            {
                "cmd": "getVehicleVIN",
                "slaveTWC": slave.TWCID,
                "vinPart": 0,
            }
        )

    def test_departure_moves_current_vin_to_history_after_continuous_absence(self, slave):
        slave.lastVIN = "OLDVIN"
        slave.VINData = ["TESTVIN", "", ""]
        slave.lastVINQuery = 42
        slave.vinQueryAttempt = 3
        slave.reportedState = 0
        slave.reportedAmpsActual = 0

        with patch("TWCManager.TWCSlave.time.monotonic", return_value=100):
            slave._handle_vehicle_presence_transition(vehicle_was_present=True)
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=125.99):
            slave._handle_vehicle_presence_transition(vehicle_was_present=False)
        assert slave.currentVIN == "TESTVIN"
        slave.master.updateVINStatus.assert_not_called()
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=126):
            slave._handle_vehicle_presence_transition(vehicle_was_present=False)

        assert slave.currentVIN == ""
        assert slave.lastVIN == "TESTVIN"
        assert slave.VINData == ["", "", ""]
        assert slave.lastVINQuery == 0
        assert slave.vinQueryAttempt == 0
        slave.master.updateVINStatus.assert_called_once_with()

    def test_ready_chatter_retains_display_identity_but_requires_fresh_vin(self, slave):
        slave.reportedState = 0
        slave.reportedAmpsActual = 0
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=100):
            slave._handle_vehicle_presence_transition(True)
        assert slave.currentVIN == "TESTVIN"
        assert slave._apply_vehicle_rate_control(4, 3) is None
        assert not slave._vehicle_identity_verified_for_api_control()
        slave.master.queue_background_task.assert_not_called()
        slave.reportedState = 9
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=102):
            slave._handle_vehicle_presence_transition(False)
        assert slave.currentVIN == "TESTVIN"
        slave.master.updateVINStatus.assert_not_called()
        assert not slave._vehicle_identity_verified_for_api_control()
        assert slave.master.queue_background_task.call_args[0][0]["cmd"] == "getVehicleVIN"
        for part, data in enumerate((b"TESTVIN", b"", b"")):
            assert slave._accept_vehicle_vin_part(part, data)
        assert slave._confirm_current_vehicle_identity("TESTVIN")
        assert slave._vehicle_identity_verified_for_api_control()
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=130):
            slave._handle_vehicle_presence_transition(True)
        assert slave.currentVIN == "TESTVIN"
        slave.master.updateVINStatus.assert_not_called()

    def test_fast_swap_never_targets_retained_previous_vin(self, slave):
        slave.config["config"].update(
            wiringMaxAmpsAllTWCs=16, minAmpsPerTWC=6
        )
        slave.master.settings = {}
        slave.master.chargingPriorityTarget.side_effect = lambda twc, requested: requested
        slave.master.chargingPriorityReservation.side_effect = lambda twc: max(
            0, twc.lastAmpsOffered, twc.reportedAmpsActual, twc.reportedAmpsMax)
        slave.master.hex_str.return_value = "4142"
        slave.master.getModulesByType.return_value = []
        slave.master.getMaxAmpsToDivideAmongSlaves.return_value = 16
        slave.master.getSlaveTWCs.return_value = [slave]
        slave.lastAmpsOffered = 0
        slave.reportedAmpsMax = 0
        slave.VINData = ["OLDPART", "", ""]
        slave.reportedState = 0
        slave.reportedAmpsActual = 0
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=100):
            slave._handle_vehicle_presence_transition(True)
            slave.chargingHeartbeatMonotonic = 100
            assert slave.set_last_amps_offered(16) == 6
            assert not slave._queue_vehicle_rate(6)
            assert slave.getCurrentVehicle() is None
        assert not slave._accept_vehicle_vin_part(2, b"OLD")
        slave.reportedState = 9
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=102):
            slave._handle_vehicle_presence_transition(False)
        assert slave.currentVIN == "TESTVIN"
        assert slave._apply_vehicle_rate_control(4, 3) is None
        assert not slave._queue_vehicle_rate(4)
        assert slave.getCurrentVehicle() is None
        assert not slave._accept_vehicle_vin_part(1, b"STALE")
        assert not slave._confirm_current_vehicle_identity("TESTVIN")
        assert slave._accept_vehicle_vin_part(0, b"NEWVEHI")
        assert slave._accept_vehicle_vin_part(1, b"CLE1234")
        assert slave._accept_vehicle_vin_part(2, b"567")
        assert slave._confirm_current_vehicle_identity("NEWVEHICLE1234567")
        assert slave.currentVIN == "NEWVEHICLE1234567"
        assert slave._vehicle_identity_verified_for_api_control()
        assert all(call.args[0]["cmd"] != "setChargeRate"
                   for call in slave.master.queue_background_task.call_args_list)

    def test_error_clears_identity_immediately(self, slave):
        slave.reportedState = 2
        slave.reportedAmpsActual = 0
        slave._handle_vehicle_presence_transition(True)
        assert slave.currentVIN == ""
        assert slave.lastVIN == "TESTVIN"
        assert not slave._vehicle_identity_verified_for_api_control()
        slave.master.updateVINStatus.assert_called_once_with()

    def test_return_after_long_absence_queries_new_identity(self, slave):
        slave.reportedState = 0
        slave.reportedAmpsActual = 0
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=100):
            slave._handle_vehicle_presence_transition(True)
        slave.reportedState = 9
        with patch("TWCManager.TWCSlave.time.monotonic", return_value=126):
            slave._handle_vehicle_presence_transition(False)
        assert slave.currentVIN == ""
        assert slave.lastVIN == "TESTVIN"
        assert slave.master.queue_background_task.call_args[0][0]["cmd"] == "getVehicleVIN"

    def test_retained_unverified_identity_retries_full_vin_query(self, slave):
        from TWCManager.TWCMaster import TWCMaster

        slave.vehicleIdentityVerified = False
        slave.lastVINQuery = 39
        slave.vinQueryAttempt = 1
        slave.VINData = ["PARTIAL", "", ""]
        slave.expectedVINPart = 1
        slave.master.getSlaveTWCs.return_value = [slave]
        with patch("TWCManager.TWCMaster.time.time", return_value=100):
            TWCMaster.retryVINQuery(slave.master)
        assert slave.currentVIN == "TESTVIN"
        assert not slave._vehicle_identity_verified_for_api_control()
        slave.master.queue_background_task.assert_called_once_with(
            {"cmd": "getVehicleVIN", "slaveTWC": slave.TWCID, "vinPart": 0}
        )
        assert slave._accept_vehicle_vin_part(0, b"NEWVEHI")
        assert slave._accept_vehicle_vin_part(1, b"CLE1234")
        assert slave._accept_vehicle_vin_part(2, b"567")
        assert slave._confirm_current_vehicle_identity("NEWVEHICLE1234567")
        assert slave.currentVIN == "NEWVEHICLE1234567"
