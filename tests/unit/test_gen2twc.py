"""Allocation safety regressions for Gen2 Wall Connectors."""

from unittest.mock import Mock, patch

import pytest

from TWCManager.EVSEInstance.Gen2TWC import Gen2TWC


@pytest.fixture
def slave():
    master = Mock()
    master.getModuleByName.return_value = None
    config = {
        "config": {
            "wiringMaxAmpsPerTWC": 32,
            "numberOfPhases": 3,
            "defaultVoltage": 230,
        },
        "interfaces": {"RS485": {"slaveTimeout": 26}},
    }
    twc = Gen2TWC(bytearray(b"AB"), 32, config, master)
    twc.timeLastRx = 100
    return twc


def test_reconnect_without_voltage_preserves_three_phase_amp_budget(slave):
    slave.reportedAmpsActual = 10
    assert slave.currentPower == 6900
    assert slave.minPower == 4140
    assert slave.maxPower == 22080

    slave.setTargetPower(6900)
    assert slave._evseTargetAmps == 10

    slave.voltsPhaseA = slave.voltsPhaseB = slave.voltsPhaseC = 230
    slave.setTargetPower(6900)
    assert slave._evseTargetAmps == 10


def test_partial_voltage_fills_only_missing_supply_phases(slave):
    slave.voltsPhaseA = 231
    slave.voltsPhaseC = 229
    slave.reportedAmpsActual = 10
    assert slave.currentVoltage == [231, 230, 229]
    assert slave.currentPower == 6900
    slave.setTargetPower(6900)
    assert slave._evseTargetAmps == 10


def test_single_phase_fallback_does_not_invent_extra_phases(slave):
    slave.configConfig["numberOfPhases"] = 1
    slave.setTargetPower(2300)
    assert slave._evseTargetAmps == 10
    assert slave.currentVoltage == [230, 0, 0]


def test_complete_measured_phases_are_preserved(slave):
    slave.configConfig["numberOfPhases"] = 1
    slave.voltsPhaseA, slave.voltsPhaseB, slave.voltsPhaseC = 231, 232, 233
    slave.setTargetPower(6960)
    assert slave._evseTargetAmps == 10


@pytest.mark.parametrize("state", [0x00, 0x02])
def test_empty_or_error_connector_ignores_capacity_and_cached_identity(slave, state):
    slave.reportedState = state
    slave.reportedAmpsMax = 32
    slave.reportedAmpsActual = 0
    slave.currentVIN = "STALE_CURRENT_VIN"
    slave.lastVIN = "HISTORICAL_VIN"
    with patch("TWCManager.EVSEInstance.Gen2TWC.time.time", return_value=101):
        assert not slave.wantsToCharge


def test_attached_idle_vehicle_is_eligible_before_vin_arrives(slave):
    slave.reportedState = 0x01
    slave.reportedAmpsMax = 0
    slave.reportedAmpsActual = 0
    slave.currentVIN = ""
    with patch("TWCManager.EVSEInstance.Gen2TWC.time.time", return_value=101):
        assert slave.wantsToCharge


def test_current_draw_proves_presence_even_with_idle_state(slave):
    slave.reportedState = 0x00
    slave.reportedAmpsActual = 1
    with patch("TWCManager.EVSEInstance.Gen2TWC.time.time", return_value=101):
        assert slave.wantsToCharge
        slave.reportedAmpsActual = 0.99
        assert not slave.wantsToCharge


@pytest.mark.parametrize(
    "age, eligible", [(-1, False), (0, True), (25, True), (26, False)]
)
def test_presence_requires_fresh_heartbeat(slave, age, eligible):
    slave.reportedState = 0x01
    with patch("TWCManager.EVSEInstance.Gen2TWC.time.time", return_value=100 + age):
        assert slave.wantsToCharge is eligible


def test_presence_uses_configured_slave_timeout(slave):
    slave.config["interfaces"]["RS485"]["slaveTimeout"] = 5
    slave.reportedState = 0x01
    with patch("TWCManager.EVSEInstance.Gen2TWC.time.time", return_value=105):
        assert not slave.wantsToCharge
