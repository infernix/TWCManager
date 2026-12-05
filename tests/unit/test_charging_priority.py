import time
from unittest.mock import Mock

import pytest

from TWCManager.TWCMaster import TWCMaster
from TWCManager.TWCSlave import TWCSlave
from TWCManager.Vehicle.VehiclePriority import VehiclePriority


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    master = TWCMaster(bytearray(b"AB"), {"config": {
        "wiringMaxAmpsAllTWCs": 32, "minAmpsPerTWC": 6,
        "maxAmpsAllowedFromGrid": None, "debugOutputToFile": False,
    }})
    master.settings["Vehicles"] = {"A": {}, "B": {}}
    module = VehiclePriority(master)
    module._activeManagedWindow = Mock(return_value=None)
    master.registerModule({"name": "VehiclePriority", "ref": module, "type": "Vehicle"})
    for vin in ("A", "B"):
        slave = object.__new__(TWCSlave)
        slave.master = master
        slave.config = master.config
        slave.TWCID = vin.encode()
        slave.currentVIN = vin
        slave.vehicleIdentityVerified = True
        slave.vehicleIdentityEpoch = 0
        slave.chargingMeasurementVIN = vin
        slave.chargingHeartbeatMonotonic = 100
        slave.reportedState = 4
        slave.reportedAmpsActual = 0
        slave.reportedAmpsMax = 6
        slave.lastAmpsOffered = 0
        slave.minAmpsTWCSupports = 6
        slave.wiringMaxAmps = 32
        master.addSlaveTWC(slave)
    master.setChargingPriority("A")
    master.setMaxAmpsToDivideAmongSlaves(16)
    return master, module, master.getSlaveTWCs()


def test_manual_charging_gets_full_allowance_without_schedule_or_soc(site):
    master, module, (a, b) = site
    a.reportedAmpsActual = 8
    b.lastAmpsOffered = 8
    assert a.safeAmpsOffer(8) == 16
    assert master.chargingPriorityBlocksStart("B")
    assert master.urgentStopTasks == {}
    module._activeManagedWindow.assert_not_called()


def test_single_charging_car_gets_capacity_even_when_not_selected(site):
    master, _, (a, b) = site
    b.reportedAmpsActual = 8
    assert b.safeAmpsOffer(8) == 16
    assert master.urgentStopTasks == {}


def test_live_second_start_splits_and_idle_transition_restores_capacity(site):
    master, _, (a, b) = site
    master.setChargingPriority("equal")
    a.reportedAmpsActual = 8
    b.reportedAmpsActual = 6
    assert a.safeAmpsOffer(16) == 8
    assert b.safeAmpsOffer(16) == 8
    b.reportedAmpsActual = 0
    assert a.safeAmpsOffer(8) == 16
    assert master.urgentStopTasks == {}


def test_existing_draw_is_not_ignored_during_reduction(site):
    master, _, (a, b) = site
    master.setChargingPriority("equal")
    a.reportedAmpsActual = 12
    b.reportedAmpsActual = 6
    assert a.safeAmpsOffer(16) == 8
    assert b.safeAmpsOffer(16) == 0


def test_insufficient_capacity_stops_only_lower_priority_active_car(site):
    master, _, (a, b) = site
    master.setMaxAmpsToDivideAmongSlaves(10)
    a.reportedAmpsActual = b.reportedAmpsActual = 6
    master.updateChargingPriority()
    assert master.chargingPriorityBlocksStart("B")
    assert not master.chargingPriorityBlocksStart("A")
    assert b.safeAmpsOffer(16) == 0


def test_single_car_still_obeys_site_and_connector_limits(site):
    master, _, (a, b) = site
    a.reportedAmpsActual = 8
    a.wiringMaxAmps = 10
    assert a.safeAmpsOffer(16) == 10
    master.setMaxAmpsToDivideAmongSlaves(7)
    assert a.safeAmpsOffer(16) == 7


def test_stale_active_connector_cannot_receive_offer(site):
    _, _, (a, b) = site
    a.reportedAmpsActual = 8
    a.chargingHeartbeatMonotonic = 0
    assert a.safeAmpsOffer(16) == 0


def test_priority_held_car_resumes_after_preferred_idle(site):
    master, module, (a, b) = site
    module._activeManagedWindow.return_value = "2026-12-05T03:00/08:15"
    master.queue_background_task = Mock()
    a.reportedAmpsActual = b.reportedAmpsActual = 6
    master.updateChargingPriority()
    task = master.urgentStopTasks.get("B")
    assert task is not None
    master.chargingPriorityStopResult(task, True)
    master.urgentStopTasks.clear()
    b.reportedAmpsActual = 0

    # The preferred car is still drawing: the held car must stay stopped.
    master.updateChargingPriority()
    master.queue_background_task.assert_not_called()

    # Preferred car idle, held car's managed window still open: resume it.
    a.reportedAmpsActual = 0
    master.updateChargingPriority()
    master.queue_background_task.assert_any_call(
        {"cmd": "charge", "charge": True, "vin": "B"}
    )


@pytest.mark.parametrize("priority,winner", [("A", 0), ("B", 1)])
def test_exclusive_mode_stops_competitor_and_allocates_all_after_draw_stops(site, priority, winner):
    master, _, slaves = site
    master.setChargingPriority(priority)
    for slave in slaves:
        slave.reportedAmpsActual = 6
    master.updateChargingPriority()
    chosen, other = slaves[winner], slaves[1 - winner]
    assert other.safeAmpsOffer(16) == 0
    assert chosen.safeAmpsOffer(16) == 10
    other.reportedAmpsActual = 0
    assert chosen.safeAmpsOffer(8) == 16
    master.setChargingPriority("equal")
    assert not master.chargingPriorityBlocksStart(other.currentVIN)
    assert master.urgentStopTasks == {}
