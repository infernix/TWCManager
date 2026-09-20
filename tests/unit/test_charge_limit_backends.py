"""Charge-limit ownership across transports, retries and process restarts."""

import json
import threading
from types import SimpleNamespace

import pytest

from TWCManager.TWCMaster import TWCMaster
from TWCManager.Vehicle.HomeAssistant import HomeAssistant
from TWCManager.Vehicle.TeslaAPI import CarApiVehicle, TeslaAPI
from TWCManager.Vehicle.TeslaBLE import TeslaBLE


@pytest.fixture(params=["ble", "api", "ha"])
def limits(request, tmp_path):
    state = SimpleNamespace(
        limit=80, read_ok=True, write_ok=True, connected=True, writes=[]
    )

    def make_master():
        master = TWCMaster.__new__(TWCMaster)
        master.config = {"config": {"settingsPath": str(tmp_path)}}
        master.settings = {"Vehicles": {"TESTVIN": {"configured": True}}}
        master.chargeLimitLock = threading.Lock()
        master.getTWCbyVIN = lambda vin: (
            object() if vin == "TESTVIN" and state.connected else None
        )
        return master

    def write(value):
        state.writes.append(value)
        if not state.write_ok:
            return False
        state.limit = value
        return True

    def create():
        master = make_master()
        if request.param == "ble":
            backend = TeslaBLE.__new__(TeslaBLE)
            backend._dbus_session_pid = None
            backend.master = master
            backend.get_charge_state = lambda vin: (
                {"chargeLimit": state.limit} if state.read_ok else None
            )
            backend.sendCommand = lambda vin, command, target: (
                "ok" if write(target) else None
            )
        elif request.param == "api":
            backend = TeslaAPI.__new__(TeslaAPI)
            backend.master = master
            backend.car_api_available = lambda: True
            backend.getCarApiBaseURL = lambda: "https://invalid.example/vehicles"
            backend.getCarApiBearerToken = lambda: "test"
            backend.getCarApiRetryRemaining = lambda vehicle: 0
            backend.resetCarApiLastErrorTime = lambda vehicle: None
            backend.updateCarApiLastErrorTime = lambda vehicle: None
            vehicle = CarApiVehicle.__new__(CarApiVehicle)
            vehicle.carapi = backend
            vehicle.VIN = "TESTVIN"
            vehicle.verifyCert = True
            vehicle.ready = lambda: True
            vehicle.get_car_api = lambda url: (
                (True, {"charge_state": {"charge_limit_soc": state.limit}})
                if state.read_ok
                else (False, None)
            )
            backend.carApiVehicles = [vehicle]

            def post(url, **kwargs):
                ok = write(kwargs["json"]["percent"])
                return SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {"response": {"result": ok}},
                )

            backend.session = SimpleNamespace(post=post)
        else:
            backend = HomeAssistant.__new__(HomeAssistant)
            backend.master = master
            backend._enabled = True
            backend.carApiVehicles = [
                SimpleNamespace(
                    vin="TESTVIN", entity_ids={"charge_limit_number": "number.limit"}
                )
            ]
            backend._get_state = lambda entity: (
                {"state": str(state.limit)} if state.read_ok else None
            )
            backend._call_service = lambda domain, service, data: write(data["value"])
        return backend

    return state, create, tmp_path / "charge-limit-transactions.json"


def test_restore_uses_original_after_repeat_and_restart(limits):
    state, create, journal = limits
    backend = create()
    backend.applyChargeLimit(50)
    assert state.limit == 50
    assert json.loads(journal.read_text())["TESTVIN"]["original"] == 80
    backend.applyChargeLimit(50)
    create().applyChargeLimit(-1)
    assert state.limit == 80
    assert state.writes == [50, 80]
    assert "TESTVIN" not in json.loads(journal.read_text())


def test_owner_change_is_not_rolled_back_or_reapplied(limits):
    state, create, journal = limits
    create().applyChargeLimit(50)
    state.limit = 90
    create().applyChargeLimit(50)
    create().applyChargeLimit(-1)
    assert state.limit == 90
    assert state.writes == [50]


def test_failed_fresh_read_never_writes_or_captures_target(limits):
    state, create, journal = limits
    state.read_ok = False
    create().applyChargeLimit(50)
    assert state.limit == 80
    assert state.writes == []
    assert not journal.exists() or "TESTVIN" not in json.loads(journal.read_text())


def test_failed_restore_retains_original_for_retry(limits):
    state, create, journal = limits
    create().applyChargeLimit(50)
    state.write_ok = False
    create().applyChargeLimit(-1)
    assert state.limit == 50
    assert json.loads(journal.read_text())["TESTVIN"]["original"] == 80
    state.write_ok = True
    create().applyChargeLimit(-1)
    assert state.limit == 80


def test_disconnected_car_keeps_pending_restore(limits):
    state, create, journal = limits
    create().applyChargeLimit(50)
    state.connected = False
    create().applyChargeLimit(-1)
    assert state.limit == 50
    assert state.writes == [50]
    assert json.loads(journal.read_text())["TESTVIN"]["original"] == 80
    state.connected = True
    create().applyChargeLimit(-1)
    assert state.limit == 80


def test_disconnected_vehicle_is_not_temporarily_overridden(limits):
    state, create, journal = limits
    state.connected = False
    create().applyChargeLimit(50)
    assert state.limit == 80
    assert state.writes == []


def test_existing_target_is_not_saved_as_false_original(limits):
    state, create, journal = limits
    state.limit = 50
    create().applyChargeLimit(50)
    create().applyChargeLimit(-1)
    assert state.writes == []
    assert not journal.exists() or "TESTVIN" not in json.loads(journal.read_text())


def test_acknowledged_restore_without_readback_keeps_recovery(limits):
    state, create, journal = limits
    backend = create()
    backend.applyChargeLimit(50)
    original_transaction = backend.master.applyChargeLimitTransaction

    def lose_readback(vin, target, read_limit, write_limit):
        def write_then_disconnect(value):
            result = write_limit(value)
            state.read_ok = False
            return result

        return original_transaction(vin, target, read_limit, write_then_disconnect)

    backend.master.applyChargeLimitTransaction = lose_readback
    backend.applyChargeLimit(-1)
    assert state.limit == 80
    assert json.loads(journal.read_text())["TESTVIN"]["original"] == 80
    state.read_ok = True
    create().applyChargeLimit(-1)
    assert "TESTVIN" not in json.loads(journal.read_text())
