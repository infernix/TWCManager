"""
Unit tests for TWCManager Vehicle Priority module.

Tests vehicle module priority selection and fallback logic.
"""

import pytest
from unittest.mock import Mock, MagicMock, patch


class TestVehiclePriorityInitialization:
    """Test VehiclePriority initialization."""

    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.stats = {"moduleSuccess": {}, "moduleFailures": {}, "moduleDispatch": {}}
        return master

    def test_vehicle_priority_initialization(self, mock_master):
        """Test VehiclePriority initializes correctly."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        priority = VehiclePriority(mock_master)

        assert priority.master == mock_master

    def test_update_settings_returns_true(self, mock_master):
        """Test updateSettings returns True."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        priority = VehiclePriority(mock_master)
        result = priority.updateSettings()

        assert result is True


class TestRetryCalculation:
    """Test retry calculation logic."""

    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.stats = {"moduleSuccess": {}, "moduleFailures": {}, "moduleDispatch": {}}
        return master

    @pytest.fixture
    def priority(self, mock_master):
        """Create a VehiclePriority instance."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        return VehiclePriority(mock_master)

    def test_calculate_retries_priority_20(self, priority):
        """Test retry calculation for priority 20."""
        retries = priority._calculate_retries(20)

        assert retries == 2

    def test_calculate_retries_priority_10(self, priority):
        """Test retry calculation for priority 10."""
        retries = priority._calculate_retries(10)

        assert retries == 1

    def test_calculate_retries_priority_5(self, priority):
        """Test retry calculation for priority 5."""
        retries = priority._calculate_retries(5)

        assert retries == 0

    def test_calculate_retries_priority_0(self, priority):
        """Test retry calculation for priority 0."""
        retries = priority._calculate_retries(0)

        assert retries == 0

    def test_calculate_retries_priority_30(self, priority):
        """Test retry calculation for priority 30."""
        retries = priority._calculate_retries(30)

        assert retries == 3

    def test_calculate_retries_priority_100(self, priority):
        """Test retry calculation for priority 100."""
        retries = priority._calculate_retries(100)

        assert retries == 10


class TestMethodDelegation:
    """Test method delegation to vehicle modules."""

    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.stats = {"moduleSuccess": {}, "moduleFailures": {}, "moduleDispatch": {}}
        return master

    @pytest.fixture
    def priority(self, mock_master):
        """Create a VehiclePriority instance."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        return VehiclePriority(mock_master)

    def test_method_delegation_success(self, priority):
        """Test successful method delegation."""
        module = Mock()
        module.test_method = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        result = priority.test_method()

        assert result is True
        module.test_method.assert_called_once()

    def test_method_delegation_failure_fallback(self, priority):
        """Test method delegation with fallback on failure."""
        module1 = Mock()
        module1.test_method = Mock(return_value=False)

        module2 = Mock()
        module2.test_method = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("Module1", module1, 20),
                ("Module2", module2, 10),
                (None, None, 0),
            ]
        )

        result = priority.test_method()

        assert result is True
        # Module1 at priority 20 gets 3 attempts (2 retries) before fallback
        assert module1.test_method.call_count == 3
        module2.test_method.assert_called_once()

    def test_method_delegation_no_module(self, priority):
        """Test method delegation when no module available."""
        priority.master.getModuleByPriority = Mock(return_value=(None, None, 0))

        result = priority.test_method()

        assert result is False

    def test_method_delegation_module_missing_method(self, priority):
        """Test method delegation when module doesn't have method."""
        module = Mock(spec=[])  # Empty spec means no methods

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        result = priority.test_method()

        assert result is False


class TestRetryLogic:
    """Test retry logic for failed attempts."""

    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.stats = {"moduleSuccess": {}, "moduleFailures": {}, "moduleDispatch": {}}
        return master

    @pytest.fixture
    def priority(self, mock_master):
        """Create a VehiclePriority instance."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        return VehiclePriority(mock_master)

    def test_retry_on_failure(self, priority):
        """Test that failed attempts are retried."""
        module = Mock()
        module.test_method = Mock(side_effect=[False, False, True])

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        result = priority.test_method()

        assert result is True
        assert module.test_method.call_count == 3

    def test_exception_handling_with_retry(self, priority):
        """Test that exceptions trigger retries."""
        module = Mock()
        module.test_method = Mock(
            side_effect=[Exception("Test error"), Exception("Test error"), True]
        )

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        result = priority.test_method()

        assert result is True
        assert module.test_method.call_count == 3


class TestStatisticsTracking:
    """Test statistics tracking for module success/failure."""

    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.stats = {"moduleSuccess": {}, "moduleFailures": {}, "moduleDispatch": {}}
        return master

    @pytest.fixture
    def priority(self, mock_master):
        """Create a VehiclePriority instance."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        return VehiclePriority(mock_master)

    def test_success_statistics_tracked(self, priority):
        """Test that successful calls are tracked."""
        module = Mock()
        module.test_method = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        priority.test_method()

        assert priority.master.stats["moduleSuccess"]["TestModule"] == 1

    def test_failure_statistics_tracked(self, priority):
        """Test that failed calls are tracked."""
        module = Mock()
        module.test_method = Mock(return_value=False)

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        priority.test_method()

        assert priority.master.stats["moduleFailures"]["TestModule"] == 1

    def test_multiple_successes_tracked(self, priority):
        """Test that multiple successes are accumulated."""
        module = Mock()
        module.test_method = Mock(return_value=True)

        # Each call to priority.test_method() consumes one getModuleByPriority
        # entry (success returns immediately; the None sentinel is never reached)
        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("TestModule", module, 20),
                ("TestModule", module, 20),
            ]
        )

        priority.test_method()
        priority.test_method()

        assert priority.master.stats["moduleSuccess"]["TestModule"] == 2


class TestPriorityOrdering:
    """Test that modules are tried in priority order."""

    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.stats = {"moduleSuccess": {}, "moduleFailures": {}, "moduleDispatch": {}}
        return master

    @pytest.fixture
    def priority(self, mock_master):
        """Create a VehiclePriority instance."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        return VehiclePriority(mock_master)

    def test_higher_priority_tried_first(self, priority):
        """Test that higher priority modules are tried first."""
        call_order = []

        module_high = Mock()
        module_high.test_method = Mock(
            side_effect=lambda *a, **kw: call_order.append("high") or False
        )

        module_low = Mock()
        module_low.test_method = Mock(
            side_effect=lambda *a, **kw: call_order.append("low") or True
        )

        # Use priority 5 (0 retries) so each module is attempted exactly once
        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("HighPriority", module_high, 5),
                ("LowPriority", module_low, 5),
                (None, None, 0),
            ]
        )

        result = priority.test_method()

        assert result is True
        assert call_order == ["high", "low"]


class TestMethodArguments:
    """Test that method arguments are passed correctly."""

    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.stats = {"moduleSuccess": {}, "moduleFailures": {}, "moduleDispatch": {}}
        return master

    @pytest.fixture
    def priority(self, mock_master):
        """Create a VehiclePriority instance."""
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        return VehiclePriority(mock_master)

    def test_positional_arguments_passed(self, priority):
        """Test that positional arguments are passed to module."""
        module = Mock()
        module.test_method = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        priority.test_method("arg1", "arg2")

        module.test_method.assert_called_with("arg1", "arg2")

    def test_keyword_arguments_passed(self, priority):
        """Test that keyword arguments are passed to module."""
        module = Mock()
        module.test_method = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        priority.test_method(key1="value1", key2="value2")

        module.test_method.assert_called_with(key1="value1", key2="value2")

    def test_mixed_arguments_passed(self, priority):
        """Test that mixed arguments are passed to module."""
        module = Mock()
        module.test_method = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[("TestModule", module, 20), (None, None, 0)]
        )

        priority.test_method("arg1", key1="value1")

        module.test_method.assert_called_with("arg1", key1="value1")


class TestBLENotLoaded:
    """Backwards compatibility: VehiclePriority with only TeslaAPI (no BLE)."""

    @pytest.fixture
    def mock_master(self):
        master = Mock()
        master.stats = {
            "moduleSuccess": {},
            "moduleFailures": {},
            "moduleDispatch": {},
        }
        return master

    @pytest.fixture
    def priority(self, mock_master):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        return VehiclePriority(mock_master)

    def test_car_api_charge_only_api_loaded(self, priority):
        """car_api_charge succeeds when only TeslaAPI is loaded (no BLE)."""
        tesla_api = Mock()
        tesla_api.car_api_charge = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("TeslaAPI", tesla_api, 10),
                (None, None, 0),
            ]
        )

        task = {"cmd": "charge", "charge": True}
        result = priority.car_api_charge(task)

        assert result is True
        tesla_api.car_api_charge.assert_called_once_with(task)

    def test_car_api_charge_task_dict_passed_through(self, priority):
        """Task dict is forwarded intact to TeslaAPI when BLE is absent."""
        tesla_api = Mock()
        tesla_api.car_api_charge = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("TeslaAPI", tesla_api, 10),
                (None, None, 0),
            ]
        )

        task = {"cmd": "charge", "charge": False, "vin": "5YJ3E1EA1KF000001"}
        priority.car_api_charge(task)

        tesla_api.car_api_charge.assert_called_once_with(task)

    def test_car_api_charge_no_modules_loaded(self, priority):
        """car_api_charge returns False when no vehicle modules are loaded."""
        priority.master.getModuleByPriority = Mock(return_value=(None, None, 0))

        task = {"cmd": "charge", "charge": True}
        result = priority.car_api_charge(task)

        assert result is False

    def test_pending_stop_suppresses_stale_start_api_fallback(self, priority):
        ble_module = Mock()
        ble_module.car_api_charge = Mock(return_value=False)
        tesla_api = Mock()
        tesla_api.car_api_charge = Mock(return_value=True)
        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("TeslaBLE", ble_module, 20),
                ("TeslaAPI", tesla_api, 10),
            ]
        )
        priority.master.isVehicleStopPending = Mock(side_effect=[False, True])

        task = {"cmd": "charge", "charge": True, "vin": "VIN_A"}
        result = priority.car_api_charge(task)

        assert result is False
        ble_module.car_api_charge.assert_called_once_with(task)
        tesla_api.car_api_charge.assert_not_called()

    def test_ble_tried_before_api_when_both_loaded(self, priority):
        """When BLE and TeslaAPI are both loaded, BLE is tried first."""
        ble_module = Mock()
        ble_module.car_api_charge = Mock(return_value=False)

        tesla_api = Mock()
        tesla_api.car_api_charge = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("TeslaBLE", ble_module, 20),
                ("TeslaAPI", tesla_api, 10),
                (None, None, 0),
            ]
        )

        task = {"cmd": "charge", "charge": True}
        result = priority.car_api_charge(task)

        # Command backends own their retries; fallback must not multiply BLE timeouts.
        assert result is True
        ble_module.car_api_charge.assert_called_once_with(task)
        tesla_api.car_api_charge.assert_called_once_with(task)

    def test_ble_success_does_not_call_api(self, priority):
        """When BLE succeeds, TeslaAPI is not called."""
        ble_module = Mock()
        ble_module.car_api_charge = Mock(return_value=True)

        tesla_api = Mock()
        tesla_api.car_api_charge = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("TeslaBLE", ble_module, 20),
                (None, None, 0),
            ]
        )

        task = {"cmd": "charge", "charge": True}
        priority.car_api_charge(task)

        ble_module.car_api_charge.assert_called_once()
        tesla_api.car_api_charge.assert_not_called()

    def test_stop_charge_only_api_loaded(self, priority):
        """Stop-charge command works when only TeslaAPI is loaded."""
        tesla_api = Mock()
        tesla_api.car_api_charge = Mock(return_value=True)

        priority.master.getModuleByPriority = Mock(
            side_effect=[
                ("TeslaAPI", tesla_api, 10),
                (None, None, 0),
            ]
        )

        task = {"cmd": "charge", "charge": False}
        result = priority.car_api_charge(task)

        assert result is True
        tesla_api.car_api_charge.assert_called_once_with(task)


class TestCommandPolicy:
    """Test commandPolicy restrictions on state-changing methods."""

    def make_master(self, policy=None, configPolicy=None):
        master = Mock()
        master.stats = {
            "moduleSuccess": {},
            "moduleFailures": {},
            "moduleDispatch": {},
        }
        master.config = (
            {"vehicle": {"commandPolicy": configPolicy}} if configPolicy else {}
        )
        master.settings = {"commandPolicy": policy} if policy else {}
        return master

    def make_modules(self, master, ble_result=False, api_result=True):
        ble = Mock()
        ble.startCharging = Mock(return_value=ble_result)
        ble.updateChargeAtHome = Mock(return_value=ble_result)
        api = Mock()
        api.startCharging = Mock(return_value=api_result)
        api.updateChargeAtHome = Mock(return_value=api_result)
        master.getModuleByPriority = Mock(
            side_effect=[
                ("TeslaBLE", ble, 20),
                ("TeslaAPI", api, 10),
                ("", None, 0),
            ]
        )
        return ble, api

    def test_default_policy_is_prefer_ble(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        priority = VehiclePriority(self.make_master())
        assert priority.commandPolicy == "prefer_ble"

    def test_invalid_policy_falls_back_to_prefer_ble(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        priority = VehiclePriority(self.make_master("banana"))
        assert priority.commandPolicy == "prefer_ble"

    def test_policy_from_settings(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        priority = VehiclePriority(self.make_master("ble_only"))
        assert priority.commandPolicy == "ble_only"
        assert priority.commandPolicyOverridden is False

    def test_settings_change_applies_at_runtime(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        master = self.make_master("prefer_ble")
        priority = VehiclePriority(master)
        assert priority.commandPolicy == "prefer_ble"

        master.settings["commandPolicy"] = "ble_only"
        assert priority.commandPolicy == "ble_only"

    def test_config_overrides_settings(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        priority = VehiclePriority(
            self.make_master(policy="ble_only", configPolicy="api_only")
        )
        assert priority.commandPolicy == "api_only"
        assert priority.commandPolicyOverridden is True

    def test_invalid_config_override_is_ignored(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        priority = VehiclePriority(
            self.make_master(policy="ble_only", configPolicy="banana")
        )
        assert priority.commandPolicy == "ble_only"
        assert priority.commandPolicyOverridden is False

    def test_prefer_ble_falls_back_to_api_on_command(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        master = self.make_master("prefer_ble")
        ble, api = self.make_modules(master, ble_result=False, api_result=True)
        priority = VehiclePriority(master)

        assert priority.startCharging("VIN123") is True
        assert ble.startCharging.called
        assert api.startCharging.called

    def test_ble_only_blocks_api_for_commands(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        master = self.make_master("ble_only")
        ble, api = self.make_modules(master, ble_result=False, api_result=True)
        priority = VehiclePriority(master)

        assert priority.startCharging("VIN123") is False
        assert ble.startCharging.called
        assert not api.startCharging.called

    def test_ble_only_allows_api_for_reads(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        master = self.make_master("ble_only")
        ble, api = self.make_modules(master, ble_result=False, api_result=True)
        priority = VehiclePriority(master)

        assert priority.updateChargeAtHome() is True
        assert api.updateChargeAtHome.called

    def test_api_only_blocks_ble_for_commands(self):
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        master = self.make_master("api_only")
        ble, api = self.make_modules(master, ble_result=False, api_result=True)
        priority = VehiclePriority(master)

        assert priority.startCharging("VIN123") is True
        assert not ble.startCharging.called
        assert api.startCharging.called


@pytest.fixture
def charging_supervisor(monkeypatch):
    from datetime import datetime
    from TWCManager.Vehicle.VehiclePriority import VehiclePriority
    from TWCManager.TWCSlave import TWCSlave

    master = Mock()
    master.chargingPriorityTarget.side_effect = lambda twc, requested: requested
    master.chargingPriorityReservation.side_effect = lambda twc: max(
        0, twc.lastAmpsOffered, twc.reportedAmpsActual, twc.reportedAmpsMax)
    master.config = {"config": {"minAmpsPerTWC": 6, "wiringMaxAmpsAllTWCs": 16}}
    master.settings = {"Vehicles": {"VIN": {
        "managedChargeSchedulingEnabled": True,
        "managedChargeSchedules": {"2026-10-15": {
            "date": "2026-10-15", "startTime": "23:00", "endTime": "02:00"}}}}}
    master.lastSaveFailed = 0
    master.isVehicleStopPending.return_value = False
    master.isShuttingDown.return_value = False
    master.getMaxAmpsToDivideAmongSlaves.return_value = 16
    master.stats = {"moduleSuccess": {}, "moduleFailures": {}}
    twc = TWCSlave(bytearray(b"AB"), 16, master.config, master)
    twc.currentVIN = "VIN"
    twc.vehicleIdentityVerified = True
    twc.reportedState = 3
    twc.reportedAmpsActual = 0
    twc.reportedAmpsMax = twc.lastAmpsOffered = 6
    twc.wiringMaxAmps = 16
    twc.minAmpsTWCSupports = 6
    master.getTWCbyVIN.return_value = twc
    master.getSlaveTWCs.return_value = [twc]
    controller = VehiclePriority(master)
    backend = Mock()
    backend.car_api_charge.return_value = True
    master.getModuleByPriority.side_effect = lambda kind, ceiling: (
        ("TeslaBLE", backend, 10) if ceiling == 100 else (None, None, 0))
    master.getModuleByName.side_effect = lambda name: controller if name == "VehiclePriority" else None
    real_window = controller._activeManagedWindow
    monkeypatch.setattr(controller, "_activeManagedWindow",
                        lambda vin, now=None, schedules_key="managedChargeSchedules": real_window(
                            vin, now or datetime(2026, 10, 16, 1), schedules_key))
    clock = {"mono": 100.0, "wall": 1000.0}
    monkeypatch.setattr("time.monotonic", lambda: clock["mono"])
    monkeypatch.setattr("time.time", lambda: clock["wall"])
    twc.timeLastRx = clock["wall"]
    twc._record_charging_measurement()
    return controller, master, twc, backend, clock


def supervisor_request(controller, **kwargs):
    return controller.checkVehicleCharging("VIN", soc=40, chargeLimit=80, telemetryAge=0, **kwargs)


def test_supervision_is_explicit_persistent_and_releaseable(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    assert supervisor_request(controller)["status"] == "idle"
    assert not controller.managedScheduleBlocksStart("VIN")
    supervisor_request(controller, supervise=True)
    assert controller.managedScheduleBlocksStart("VIN")
    from TWCManager.Vehicle.VehiclePriority import VehiclePriority
    restarted = VehiclePriority(master)
    assert restarted.managedScheduleBlocksStart("VIN", __import__("datetime").datetime(2026, 10, 16, 1))
    assert supervisor_request(controller, action="recover")["status"] == "recovering"
    assert controller.managedScheduleBlocksStart("VIN")
    supervisor_request(controller, action="release")
    assert not controller.managedScheduleBlocksStart("VIN")


def test_recovery_starts_with_matching_charger_vin_when_verification_is_stale(
    charging_supervisor,
):
    controller, master, twc, backend, clock = charging_supervisor
    twc.vehicleIdentityVerified = False
    twc.chargingMeasurementVIN = None

    response = supervisor_request(controller, action="recover", supervise=True)

    assert response["status"] == "recovering", response
    backend.car_api_charge.assert_called_once()


def test_check_uses_fresh_wall_connector_soc_when_ha_telemetry_stale(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    twc.lastBatterySOC = 33
    twc.lastChargeLimit = 80
    twc.chargingHeartbeatMonotonic = clock["mono"] - 5
    backend.get_charge_state.return_value = None

    response = controller.checkVehicleCharging(
        "VIN", action="check", supervise=True,
        soc=None, chargeLimit=None, telemetryAge=None,
    )

    assert response["status"] == "idle"
    assert response["telemetry"] == {
        "soc": 33, "chargeLimit": 80, "telemetryAge": 5,
    }


def test_charge_now_is_reported_as_watchdog_window_and_recoverable(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    settings = master.settings["Vehicles"]["VIN"]
    settings["managedChargeSchedules"] = {}
    settings["desiredChargeSchedules"] = {}
    settings["chargeNow"] = {
        "grantedAt": clock["wall"] - 60,
        "expiresAt": clock["wall"] + 3600,
    }
    twc.lastBatterySOC = 33
    twc.lastChargeLimit = 80
    twc.chargingHeartbeatMonotonic = clock["mono"] - 5

    check = controller.checkVehicleCharging(
        "VIN", action="check", supervise=True,
        soc=None, chargeLimit=None, telemetryAge=None,
    )
    assert check["status"] == "idle"
    assert check["window"]
    assert check["scheduleConfirmed"] is True
    assert check["telemetry"]["soc"] == 33

    recover = controller.checkVehicleCharging(
        "VIN", action="recover", supervise=True,
        soc=None, chargeLimit=None, telemetryAge=None,
    )
    assert recover["status"] == "recovering"
    backend.car_api_charge.assert_called_once()


def test_check_does_not_relax_identity_without_recovery(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    twc.vehicleIdentityVerified = False

    response = supervisor_request(controller)

    assert response["status"] == "unverified"
    backend.car_api_charge.assert_not_called()


def test_pause_survives_same_date_replan_but_not_next_date(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    supervisor_request(controller, action="pause", supervise=True)
    schedule = master.settings["Vehicles"]["VIN"]["managedChargeSchedules"]["2026-10-15"]
    schedule["startTime"] = "22:30"
    assert supervisor_request(controller, action="recover")["status"] == "paused"
    backend.car_api_charge.assert_not_called()
    supervisor_request(controller, action="resume")
    assert supervisor_request(controller, action="recover")["status"] == "recovering"


@pytest.mark.parametrize("guard, expected", [
    ("identity", "unverified"), ("heartbeat", "unverified"),
    ("unverified_identity", "unverified"),
    ("allocation", "waiting_for_power"), ("pending_stop", "waiting_for_power"),
    ("headroom", "waiting_for_power"), ("telemetry", "unverified"),
    ("target", "target_reached"),
])
def test_recovery_safety_guards(charging_supervisor, guard, expected):
    controller, master, twc, backend, clock = charging_supervisor
    supervisor_request(controller, supervise=True)
    if guard == "identity":
        twc.currentVIN = "OTHER"
    elif guard == "unverified_identity":
        twc.vehicleIdentityVerified = False
    elif guard == "heartbeat":
        clock["mono"] += 27
    elif guard == "allocation":
        twc.lastAmpsOffered = 0
    elif guard == "pending_stop":
        master.isVehicleStopPending.return_value = True
    elif guard == "headroom":
        master.getMaxAmpsToDivideAmongSlaves.return_value = 0
    response = controller.checkVehicleCharging("VIN", action="recover", soc=80 if guard == "target" else 40,
                                              chargeLimit=80, telemetryAge=901 if guard == "telemetry" else 0)
    assert response["status"] == expected
    backend.car_api_charge.assert_not_called()


def test_supervised_check_reads_complete_live_charge_tuple(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    master.getModuleByName.side_effect = lambda name: backend if name == "TeslaBLE" else controller

    def read_state(vin):
        clock["mono"] += 2
        return {"batteryLevel": 42, "chargeLimit": 80}

    backend.get_charge_state.side_effect = read_state
    response = controller.checkVehicleCharging("VIN", supervise=True,
        soc=40, chargeLimit=80, telemetryAge=3600)
    assert response["status"] == "idle"
    assert response["telemetry"] == {"soc": 42, "chargeLimit": 80, "telemetryAge": 2}
    backend.car_api_charge.assert_not_called()
    assert controller.checkVehicleCharging("VIN", action="recover", supervise=True)["status"] == "recovering"


@pytest.mark.parametrize("state", [
    {"batteryLevel": 42}, {"chargeLimit": 80},
    {"batteryLevel": 42, "chargeLimit": True},
    {"batteryLevel": 42, "chargeLimit": float("nan")},
    RuntimeError("read failed"),
])
def test_live_read_cannot_refresh_incomplete_or_failed_tuple(charging_supervisor, state):
    controller, master, twc, backend, clock = charging_supervisor
    master.getModuleByName.side_effect = lambda name: backend if name == "TeslaBLE" else controller
    if isinstance(state, Exception):
        backend.get_charge_state.side_effect = state
    else:
        backend.get_charge_state.return_value = state
    response = controller.checkVehicleCharging("VIN", action="recover", supervise=True,
        soc=40, chargeLimit=80, telemetryAge=3600)
    assert response["status"] == "unverified"
    assert response["telemetry"] is None
    backend.car_api_charge.assert_not_called()


def test_live_read_requires_explicit_supervision_and_rechecks_identity(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    master.getModuleByName.side_effect = lambda name: backend if name == "TeslaBLE" else controller
    assert controller.checkVehicleCharging("VIN")["status"] == "unverified"
    backend.get_charge_state.assert_not_called()

    def disconnect_during_read(vin):
        twc.currentVIN = "OTHER"
        return {"batteryLevel": 42, "chargeLimit": 80}

    backend.get_charge_state.side_effect = disconnect_during_read
    response = controller.checkVehicleCharging("VIN", action="recover", supervise=True)
    assert response["status"] == "unverified"
    backend.car_api_charge.assert_not_called()
    twc.currentVIN = "VIN"
    clock["mono"] += 10
    twc._record_charging_measurement()
    response = controller.checkVehicleCharging("VIN", supervise=True)
    assert response["status"] == "idle"
    assert response["telemetry"]["telemetryAge"] == 10
    backend.get_charge_state.assert_called_once_with("VIN")


def test_live_observation_cache_ages_and_expires(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    master.getModuleByName.side_effect = lambda name: backend if name == "TeslaBLE" else controller
    backend.get_charge_state.return_value = {"batteryLevel": 42, "chargeLimit": 80}
    assert controller.checkVehicleCharging("VIN", supervise=True)["telemetry"]["telemetryAge"] == 0
    clock["mono"] += 500
    twc._record_charging_measurement()
    response = controller.checkVehicleCharging("VIN", supervise=True)
    assert response["status"] == "idle"
    assert response["telemetry"]["telemetryAge"] == 500
    backend.get_charge_state.assert_called_once_with("VIN")
    clock["mono"] += 401
    twc._record_charging_measurement()
    backend.get_charge_state.return_value = None
    response = controller.checkVehicleCharging("VIN", action="recover", supervise=True)
    assert response["status"] == "unverified"
    assert response["telemetry"] is None
    assert backend.get_charge_state.call_count == 2
    backend.car_api_charge.assert_not_called()


def test_live_observation_cache_does_not_cross_managed_windows(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    master.getModuleByName.side_effect = lambda name: backend if name == "TeslaBLE" else controller
    backend.get_charge_state.return_value = {"batteryLevel": 42, "chargeLimit": 80}
    controller.checkVehicleCharging("VIN", supervise=True)
    schedule = master.settings["Vehicles"]["VIN"]["managedChargeSchedules"]["2026-10-15"]
    schedule["startTime"] = "22:30"
    backend.get_charge_state.return_value = None
    response = controller.checkVehicleCharging("VIN", action="recover", supervise=True)
    assert response["status"] == "unverified"
    assert response["telemetry"] is None
    assert backend.get_charge_state.call_count == 2
    backend.car_api_charge.assert_not_called()


def test_live_read_preserves_existing_target_guard(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    master.getModuleByName.side_effect = lambda name: backend if name == "TeslaBLE" else controller
    backend.get_charge_state.return_value = {"batteryLevel": 80, "chargeLimit": 80}
    assert controller.checkVehicleCharging("VIN", action="recover", supervise=True)["status"] == "target_reached"
    backend.car_api_charge.assert_not_called()


def test_ack_is_not_charging_and_samples_must_be_fresh_continuous(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    supervisor_request(controller, supervise=True)
    assert supervisor_request(controller, action="recover")["status"] == "recovering"
    assert supervisor_request(controller)["status"] == "idle"
    twc.reportedAmpsActual = 6
    twc._record_charging_measurement()
    for seconds in (10, 20, 30):
        clock["mono"] = 100 + seconds
        twc._record_charging_measurement()
    assert supervisor_request(controller)["status"] == "charging"
    clock["mono"] += 27
    assert supervisor_request(controller)["status"] == "unverified"
    twc._record_charging_measurement()
    assert supervisor_request(controller)["status"] == "verifying"


def test_recovery_rechecks_allocation_after_backend_wake(charging_supervisor):
    from TWCManager.Vehicle.TeslaBLE import TeslaBLE
    controller, master, twc, backend, clock = charging_supervisor
    ble = TeslaBLE.__new__(TeslaBLE)
    ble.master = master
    ble.wakeVehicle = Mock(side_effect=lambda vin: master.getMaxAmpsToDivideAmongSlaves.configure_mock(return_value=0))
    ble.sendCommand = Mock()
    backend.car_api_charge.side_effect = lambda task: ble.startCharging(task["vin"])
    supervisor_request(controller, supervise=True)
    assert supervisor_request(controller, action="recover")["status"] == "failed"
    ble.sendCommand.assert_not_called()


def test_failed_persistence_cannot_dispatch(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    master.lastSaveFailed = 1
    with pytest.raises(RuntimeError):
        supervisor_request(controller, action="recover", supervise=True)
    backend.car_api_charge.assert_not_called()


def test_concurrent_settings_saves_keep_valid_supervisor_state(tmp_path):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from TWCManager.TWCMaster import TWCMaster

    master = TWCMaster.__new__(TWCMaster)
    master.config = {"config": {"settingsPath": str(tmp_path)}}
    master.settings = {"Vehicles": {"VIN": {"chargingSupervisor": {
        "enabled": True, "pausedDate": "2026-10-15"}}}}
    api = Mock()
    api.getCarApiBearerToken.return_value = ""
    api.getCarApiRefreshToken.return_value = ""
    api.getCarApiTokenExpireTime.return_value = 0
    master.getModuleByName = Mock(return_value=api)
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda _: master.saveSettings(), range(12)))
    assert master.lastSaveFailed == 0
    persisted = json.loads((tmp_path / "settings.json").read_text())
    assert persisted["Vehicles"]["VIN"]["chargingSupervisor"] == {
        "enabled": True, "pausedDate": "2026-10-15"}


def test_supervised_recovery_ignores_stale_ble_start_suppression(charging_supervisor):
    from TWCManager.Vehicle.TeslaBLE import TeslaBLE
    controller, master, twc, backend, clock = charging_supervisor
    ble = TeslaBLE.__new__(TeslaBLE)
    ble.master = master
    ble._stopAskingToStartCharging = {"VIN": True}
    ble.startCharging = Mock(return_value=True)
    backend.car_api_charge.side_effect = ble.car_api_charge
    supervisor_request(controller, supervise=True)
    assert supervisor_request(controller, action="recover")["status"] == "recovering"
    ble.startCharging.assert_called_once_with("VIN")
    ble.startCharging.reset_mock()
    supervisor_request(controller, action="pause")
    assert supervisor_request(controller, action="recover")["status"] == "paused"
    ble.startCharging.assert_not_called()


@pytest.mark.parametrize("history", [False, True])
def test_unconfirmed_schedule_reports_intended_window_without_recovery(charging_supervisor, history):
    controller, master, twc, backend, clock = charging_supervisor
    settings = master.settings["Vehicles"]["VIN"]
    settings["desiredChargeSchedules"] = {"2026-10-15": {
        "date": "2026-10-15", "startTime": "23:30", "endTime": "02:30"}}
    settings["managedChargeSchedulesUnconfirmed"] = True
    if not history:
        settings["managedChargeSchedules"] = {}

    snapshot = supervisor_request(controller, supervise=True)

    assert snapshot["status"] == "schedule_unconfirmed"
    assert snapshot["window"] == "2026-10-15T23:30/02:30"
    assert (snapshot["date"], snapshot["start"], snapshot["end"]) == (
        "2026-10-15", "23:30", "02:30")
    master.config["config"]["respectVehicleSchedule"] = False
    assert controller.managedScheduleBlocksStart("VIN")
    backend.car_api_charge.assert_not_called()


def test_missing_confirmation_is_not_outside_window(charging_supervisor):
    controller, master, twc, backend, clock = charging_supervisor
    settings = master.settings["Vehicles"]["VIN"]
    settings["desiredChargeSchedules"] = settings.pop("managedChargeSchedules")
    assert supervisor_request(controller)["status"] == "schedule_unconfirmed"
    settings["desiredChargeSchedules"]["2026-10-15"]["endTime"] = "00:30"
    snapshot = supervisor_request(controller)
    assert snapshot["status"] == "outside_window"
    assert snapshot["window"] is None
    backend.car_api_charge.assert_not_called()


@pytest.mark.parametrize('confirmed', [False, True])
def test_budgeted_recovery_reconciles_before_start(charging_supervisor, monkeypatch, confirmed):
    controller, master, twc, backend, clock = charging_supervisor
    settings = master.settings['Vehicles']['VIN']
    intended = settings.pop('managedChargeSchedules')
    settings['desiredChargeSchedules'] = intended
    settings['managedChargeSchedulesUnconfirmed'] = True
    calls = []

    def reconcile(vin, schedules):
        calls.append((vin, schedules))
        backend.car_api_charge.assert_not_called()
        if not confirmed:
            raise RuntimeError('readback unavailable')
        settings['managedChargeSchedules'] = intended.copy()
        settings['managedChargeSchedulesUnconfirmed'] = False

    monkeypatch.setattr(controller, 'setManagedChargeSchedules', reconcile)
    result = supervisor_request(controller, action='recover', supervise=True)
    assert calls == [('VIN', list(intended.values()))]
    assert result['status'] == ('recovering' if confirmed else 'schedule_unconfirmed')
    assert result['scheduleConfirmed'] is confirmed
    assert backend.car_api_charge.called is confirmed


def test_unconfirmed_target_reached_never_reconciles_or_starts(charging_supervisor, monkeypatch):
    controller, master, twc, backend, clock = charging_supervisor
    settings = master.settings['Vehicles']['VIN']
    settings['desiredChargeSchedules'] = settings.pop('managedChargeSchedules')
    reconcile = Mock()
    monkeypatch.setattr(controller, 'setManagedChargeSchedules', reconcile)
    result = controller.checkVehicleCharging('VIN', action='recover', supervise=True,
                                             soc=81, chargeLimit=80, telemetryAge=0)
    assert result['status'] == 'target_reached'
    assert result['scheduleConfirmed'] is False
    reconcile.assert_not_called()
    backend.car_api_charge.assert_not_called()


def test_reconciliation_time_expires_recovery_telemetry(charging_supervisor, monkeypatch):
    controller, master, twc, backend, clock = charging_supervisor
    settings = master.settings['Vehicles']['VIN']
    intended = settings.pop('managedChargeSchedules')
    settings['desiredChargeSchedules'] = intended
    settings['managedChargeSchedulesUnconfirmed'] = True

    def reconcile(vin, schedules):
        clock['mono'] += 10
        twc._record_charging_measurement()
        settings['managedChargeSchedules'] = intended.copy()
        settings['managedChargeSchedulesUnconfirmed'] = False

    monkeypatch.setattr(controller, 'setManagedChargeSchedules', reconcile)
    result = controller.checkVehicleCharging('VIN', action='recover', supervise=True,
                                             soc=40, chargeLimit=80, telemetryAge=895)
    assert result['status'] == 'unverified'
    assert result['telemetry'] is None
    backend.car_api_charge.assert_not_called()


class TestManagedRunningSession:
    VIN = "TESTVIN"

    @pytest.fixture
    def enforcement(self):
        from datetime import datetime
        from TWCManager.Vehicle.VehiclePriority import VehiclePriority

        master = Mock()
        master.settings = {
            "Vehicles": {
                self.VIN: {
                    "managedChargeSchedulingEnabled": True,
                    "managedChargeSchedules": {},
                    "managedChargeSchedulesUnconfirmed": False,
                }
            }
        }
        master.config = {"config": {}}
        master.queueUrgentStop = Mock()
        master.cancelScheduleStop = Mock()
        master.queue_background_task = Mock()
        master.cancelVehicleStop = Mock()
        master.getModuleByName = Mock(return_value=None)
        controller = VehiclePriority(master)
        controller._startProvenanceRead = Mock(
            side_effect=lambda vin, epoch: controller._applyProvenance(vin, None, epoch)
        )
        return controller, master, datetime(2026, 12, 4, 12, 0)

    @staticmethod
    def schedule(date, start, end):
        return {"date": date, "startTime": start, "endTime": end}

    def set_schedule(self, master, start, end, date="2026-12-04"):
        master.settings["Vehicles"][self.VIN]["managedChargeSchedules"] = {
            date: self.schedule(date, start, end)
        }

    def sustain(self, controller, wall):
        for monotonic in (1000, 1020, 1031):
            controller.observeManagedCharging(
                self.VIN, 6.0, monotonic=monotonic, wall=wall
            )

    def test_transient_draw_is_ignored(self, enforcement):
        controller, master, wall = enforcement

        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1000, wall=wall)
        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1010, wall=wall)
        controller.observeManagedCharging(self.VIN, 0.0, monotonic=1015, wall=wall)
        controller.observeManagedCharging(self.VIN, 0.0, monotonic=1046, wall=wall)

        master.queueUrgentStop.assert_not_called()
        assert self.VIN not in controller._session_state

    def test_sustained_draw_without_schedule_is_stopped(self, enforcement):
        controller, master, wall = enforcement

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_called_once_with(self.VIN, reason="schedule")

    def test_sustained_draw_with_future_schedule_is_stopped(self, enforcement):
        controller, master, wall = enforcement
        self.set_schedule(master, "14:00", "15:00")

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_called_once_with(self.VIN, reason="schedule")

    def test_sustained_draw_in_active_window_is_scheduled(self, enforcement):
        controller, master, wall = enforcement
        self.set_schedule(master, "11:00", "13:00")

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_not_called()

    def test_unconfirmed_schedule_is_stopped(self, enforcement):
        controller, master, wall = enforcement
        self.set_schedule(master, "14:00", "15:00")
        master.settings["Vehicles"][self.VIN][
            "managedChargeSchedulesUnconfirmed"
        ] = True

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_called_once_with(self.VIN, reason="schedule")

    def test_disabled_scheduling_is_not_enforced(self, enforcement):
        controller, master, wall = enforcement
        master.settings["Vehicles"][self.VIN][
            "managedChargeSchedulingEnabled"
        ] = False

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_not_called()

    def test_installed_schedule_does_not_clear_stop_obligation(self, enforcement):
        controller, master, wall = enforcement
        self.sustain(controller, wall)
        assert master.queueUrgentStop.call_count == 1

        self.set_schedule(master, "14:00", "15:00")
        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1040, wall=wall)
        assert master.queueUrgentStop.call_count == 1

        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1091, wall=wall)
        assert master.queueUrgentStop.call_count == 2

    def test_obligation_clears_after_sustained_zero(self, enforcement):
        controller, master, wall = enforcement
        self.sustain(controller, wall)
        assert master.queueUrgentStop.call_count == 1

        controller.observeManagedCharging(self.VIN, 0.0, monotonic=1040, wall=wall)
        controller.observeManagedCharging(self.VIN, 0.0, monotonic=1071, wall=wall)
        assert self.VIN not in controller._session_state

        self.set_schedule(master, "14:00", "15:00")
        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1080, wall=wall)
        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1100, wall=wall)
        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1111, wall=wall)
        assert master.queueUrgentStop.call_count == 2

    def test_window_end_grace_then_stop(self, enforcement):
        controller, master, wall = enforcement
        self.set_schedule(master, "11:00", "13:00")
        self.sustain(controller, wall)
        assert master.queueUrgentStop.call_count == 0

        controller.observeManagedCharging(
            self.VIN, 6.0, monotonic=1040, wall=wall.replace(hour=14)
        )
        assert master.queueUrgentStop.call_count == 0

        controller.observeManagedCharging(
            self.VIN, 6.0, monotonic=1161, wall=wall.replace(hour=14)
        )
        assert master.queueUrgentStop.call_count == 1

    def test_manual_override_permits_sustained_draw(self, enforcement):
        import time

        controller, master, wall = enforcement
        master.settings["Vehicles"][self.VIN]["chargeNow"] = {
            "expiresAt": time.time() + 3600
        }

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_not_called()

    def test_app_start_provenance_authorizes_session(self, enforcement):
        controller, master, wall = enforcement
        controller._startProvenanceRead = Mock(
            side_effect=lambda vin, epoch: controller._applyProvenance(
                vin,
                {"userChargeEnableRequest": True, "chargingState": "Charging"},
                epoch,
            )
        )

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_not_called()
        assert controller._session_state[self.VIN]["authorized"] == "app"

    def test_app_start_false_provenance_stops(self, enforcement):
        controller, master, wall = enforcement
        controller._startProvenanceRead = Mock(
            side_effect=lambda vin, epoch: controller._applyProvenance(
                vin,
                {"userChargeEnableRequest": False, "chargingState": "Charging"},
                epoch,
            )
        )

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_called_once_with(self.VIN, reason="schedule")

    def test_stale_provenance_does_not_authorize(self, enforcement):
        controller, master, wall = enforcement
        controller._startProvenanceRead = Mock()

        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1000, wall=wall)
        epoch = controller._session_state[self.VIN]["draw_epoch"]
        controller._applyProvenance(
            self.VIN,
            {"userChargeEnableRequest": True, "chargingState": "Charging"},
            epoch + 1,
        )

        assert controller._session_state[self.VIN]["authorized"] is None

    def test_charge_now_grant_starts_and_periodically_expires(self, enforcement):
        controller, master, wall = enforcement

        result = controller.setManagedChargeNow(self.VIN, True, 60)

        assert result["enabled"] is True
        assert "chargeNow" in master.settings["Vehicles"][self.VIN]
        assert any(
            call.args[0].get("cmd") == "charge"
            and call.args[0].get("charge") is True
            for call in master.queue_background_task.call_args_list
        )
        self.sustain(controller, wall)
        master.queueUrgentStop.assert_not_called()

        master.settings["Vehicles"][self.VIN]["chargeNow"]["expiresAt"] = 0
        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1100, wall=wall)
        controller.observeManagedCharging(self.VIN, 6.0, monotonic=1131, wall=wall)
        assert master.queueUrgentStop.call_count == 1

    def test_charge_now_revoke_restores_enforcement(self, enforcement):
        controller, master, wall = enforcement
        controller.setManagedChargeNow(self.VIN, True, 60)

        controller.setManagedChargeNow(self.VIN, False)

        assert "chargeNow" not in master.settings["Vehicles"][self.VIN]
        assert self.VIN not in controller._session_state
        master.cancelScheduleStop.assert_called_with(self.VIN)
        master.queueUrgentStop.assert_called_once_with(self.VIN, reason="manual")

    def test_charge_now_allows_start_guard(self, enforcement):
        controller, master, wall = enforcement
        assert controller.managedScheduleBlocksStart(self.VIN, wall) is True

        controller.setManagedChargeNow(self.VIN, True, 60)

        assert controller.managedScheduleBlocksStart(self.VIN, wall) is False

    def test_charge_now_duration_and_type_validation(self, enforcement):
        controller, master, wall = enforcement

        with pytest.raises(ValueError):
            controller.setManagedChargeNow(self.VIN, True, 0)
        with pytest.raises(ValueError):
            controller.setManagedChargeNow(self.VIN, True, 721)
        with pytest.raises(ValueError):
            controller.setManagedChargeNow(self.VIN, "yes", 60)

    def test_get_vehicle_charge_state_returns_provenance(self, enforcement):
        controller, master, wall = enforcement
        ble = Mock()
        ble.get_charge_state.return_value = {
            "chargingState": "Charging",
            "userChargeEnableRequest": True,
            "chargeEnableRequest": True,
        }
        master.getModuleByName = Mock(return_value=ble)

        result = controller.getVehicleChargeState(self.VIN)

        assert result["state"]["userChargeEnableRequest"] is True
        ble.get_charge_state.assert_called_once_with(self.VIN)

    def test_unconfirmed_tomorrow_does_not_stop_active_window(self, enforcement):
        controller, master, wall = enforcement
        self.set_schedule(master, "11:00", "13:00")
        master.settings["Vehicles"][self.VIN][
            "managedChargeSchedulesUnconfirmed"
        ] = True

        self.sustain(controller, wall)

        master.queueUrgentStop.assert_not_called()

    def test_disabling_scheduling_clears_obligation(self, enforcement):
        controller, master, wall = enforcement
        self.sustain(controller, wall)
        assert self.VIN in controller._session_state

        controller.setManagedChargeScheduleMode(self.VIN, False)

        assert self.VIN not in controller._session_state
        master.cancelVehicleStop.assert_called_once_with(self.VIN)
