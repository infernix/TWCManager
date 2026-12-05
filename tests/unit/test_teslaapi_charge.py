import json
import subprocess
import time

import jwt
import requests
import pytest
from unittest.mock import Mock, patch


def make_vehicle(vin):
    vehicle = Mock()
    vehicle.VIN = vin
    vehicle.name = vin
    vehicle.ready.return_value = True
    vehicle.update_charge.return_value = True
    vehicle.update_location.return_value = True
    vehicle.batteryLevel = 70
    vehicle.chargeLimit = 80
    vehicle.atHome = True
    vehicle.chargingState = "Charging"
    vehicle.scheduledChargingPending = False
    vehicle.stopAskingToStartCharging = False
    vehicle.firstChargeNeededTime = 1
    vehicle.firstWakeAttemptTime = 1
    vehicle.delayNextWakeAttempt = 1
    return vehicle


def make_api(vehicles, last_command_time=0):
    from TWCManager.Vehicle.TeslaAPI import TeslaAPI

    api = TeslaAPI.__new__(TeslaAPI)
    api.master = Mock()
    api.master.chargingPriorityBlocksStart.return_value = False
    api.master.priorityStopDispatchAllowed.return_value = True
    api.master.isVehicleStopPending.return_value = False
    api.getLastStartOrStopChargeTime = Mock(return_value=last_command_time)
    api.car_api_available = Mock(return_value=True)
    api.getCarApiVehicles = Mock(return_value=vehicles)
    api.minChargeLevel = 20
    api.updateLastStartOrStopChargeTime = Mock()
    api.baseURL = "https://fleet-api.example/vehicles"
    api.getCarApiBearerToken = Mock(return_value="token")
    api.verifyCert = True
    api.session = Mock()
    api.config = {"config": {"respectVehicleSchedule": True}}
    api.resetCarApiLastErrorTime = Mock()
    api.updateCarApiLastErrorTime = Mock()
    return api


def test_stop_targets_only_requested_vin_and_bypasses_start_cooldown():
    target = make_vehicle("VIN_A")
    other = make_vehicle("VIN_B")
    api = make_api([target, other], last_command_time=90)
    response = Mock(text=json.dumps({"response": {"result": True, "reason": ""}}))
    api.session.post.return_value = response

    with patch("TWCManager.Vehicle.TeslaAPI.time.time", return_value=100), patch(
        "TWCManager.Vehicle.TeslaAPI.time.sleep"
    ):
        result = api.car_api_charge({"cmd": "charge", "charge": False, "vin": "VIN_A"})

    assert result == "success"
    api.car_api_available.assert_called_once_with(charge=False, vin="VIN_A")
    api.session.post.assert_called_once()
    assert "/VIN_A/command/charge_stop" in api.session.post.call_args.args[0]
    target.update_charge.assert_called_once()
    other.update_charge.assert_not_called()
    assert target.firstChargeNeededTime == 0
    assert other.firstChargeNeededTime == 1


def test_targeted_stop_fails_when_api_has_no_matching_vin():
    api = make_api([make_vehicle("VIN_B")])

    with patch("TWCManager.Vehicle.TeslaAPI.time.time", return_value=100):
        result = api.car_api_charge({"cmd": "charge", "charge": False, "vin": "VIN_A"})

    assert result == "error"


def test_targeted_stop_reports_error_when_vehicle_is_not_ready():
    target = make_vehicle("VIN_A")
    target.ready.return_value = False
    api = make_api([target])

    with patch("TWCManager.Vehicle.TeslaAPI.time.time", return_value=100):
        result = api.car_api_charge({"cmd": "charge", "charge": False, "vin": "VIN_A"})

    assert result == "error"


def test_start_and_stop_send_only_charge_state_commands(requests_mock):
    vehicle = make_vehicle("VIN_A")
    vehicle.chargingState = "Stopped"
    api = make_api([vehicle])
    api.master = Mock()
    api.master.isVehicleStopPending.return_value = False
    api.master.getModuleByName.return_value = None
    api.session = requests.Session()
    start_url = api.baseURL + "/VIN_A/command/charge_start"
    stop_url = api.baseURL + "/VIN_A/command/charge_stop"
    response = {"response": {"result": True, "reason": ""}}
    requests_mock.post(start_url, json=response)
    requests_mock.post(stop_url, json=response)

    with patch("TWCManager.Vehicle.TeslaAPI.time.sleep"):
        assert api.car_api_charge({"charge": True, "vin": "VIN_A"}) == "success"
        vehicle.chargingState = "Charging"
        assert api.car_api_charge({"charge": False, "vin": "VIN_A"}) == "success"

    assert [request.url for request in requests_mock.request_history] == [
        start_url,
        stop_url,
    ]


def make_owner_api():
    from TWCManager.Vehicle.TeslaAPI import TeslaAPI

    master = Mock()
    master.config = {"config": {"teslaOwnerControlPath": "/test/tesla-owner-command"}}
    master.settings = {
        "Vehicles": {
            "VIN_A": {"privKey": "test-key-a"},
            "VIN_B": {"privKey": "test-key-b"},
        }
    }
    master.tokenSyncEnabled.return_value = False
    api = TeslaAPI(master)
    api.setCarApiBearerToken(
        jwt.encode(
            {
                "aud": ["https://owner-api.teslamotors.com"],
                "exp": int(time.time()) + 7200,
            },
            key="",
            algorithm="none",
        )
    )
    return api


def test_owner_products_map_requested_vin_to_numeric_id_and_its_key(requests_mock):
    api = make_owner_api()
    requests_mock.get(
        "https://owner-api.teslamotors.com/api/1/products",
        json={
            "response": [
                {"energy_site_id": 123, "id": "battery-id"},
                {"id": 10, "vin": "VIN_A"},
                {"id_s": "9007199254740993", "vin": "VIN_B"},
            ]
        },
    )
    state = {"chargeScheduleState": {"chargeSchedules": [{"id": "42"}]}}
    with patch("TWCManager.Vehicle.TeslaAPI.Thread"), patch(
        "TWCManager.Vehicle.TeslaAPI.subprocess.run",
        return_value=subprocess.CompletedProcess([], 0, json.dumps(state), ""),
    ) as run:
        assert api.getChargeSchedules("VIN_B") == state

    request = json.loads(run.call_args.kwargs["input"])
    assert request["vehicleID"] == "9007199254740993"
    assert request["vin"] == "VIN_B"
    assert request["privateKey"] == "test-key-b"
    assert "test-key-a" not in run.call_args.kwargs["input"]
    assert run.call_args.args == (["/test/tesla-owner-command"],)
    assert [car.VIN for car in api.getCarApiVehicles()] == ["VIN_A", "VIN_B"]


@pytest.mark.parametrize(
    "response,expected",
    [
        ({"result": True, "id": 42}, 42),
        ({"result": False, "id": 42}, None),
        ({"result": True, "id": True}, None),
        ({"result": True, "id": 0}, None),
        ({"error": "rejected", "result": True, "id": 42}, None),
    ],
)
def test_owner_add_requires_success_and_positive_numeric_id(response, expected):
    api = make_owner_api()
    api.carApiVehicles = [Mock(VIN="VIN_A", ID=10)]
    with patch(
        "TWCManager.Vehicle.TeslaAPI.subprocess.run",
        return_value=subprocess.CompletedProcess([], 0, json.dumps(response), ""),
    ):
        assert api.addChargeSchedule("VIN_A", {"id": 42}) == expected


@pytest.mark.parametrize(
    "response,expected",
    [
        ({"result": True}, True),
        ({"result": False}, False),
        ({}, False),
        ({"result": "true"}, False),
    ],
)
def test_owner_remove_preserves_uint64_id_and_requires_success(response, expected):
    api = make_owner_api()
    api.carApiVehicles = [Mock(VIN="VIN_A", ID=10)]
    with patch(
        "TWCManager.Vehicle.TeslaAPI.subprocess.run",
        return_value=subprocess.CompletedProcess([], 0, json.dumps(response), ""),
    ) as run:
        assert api.removeChargeSchedule("VIN_A", "9007199254740993") is expected
    assert json.loads(run.call_args.kwargs["input"])["scheduleID"] == 9007199254740993


@pytest.mark.parametrize(
    "failure",
    [
        subprocess.CompletedProcess([], 1, '{"error":"test-key-a"}', "test-key-a"),
        subprocess.CompletedProcess([], 0, "not json", ""),
        subprocess.CompletedProcess([], 0, "null", ""),
        subprocess.CompletedProcess([], 0, '{"chargeScheduleState":null}', ""),
        subprocess.TimeoutExpired(
            ["/test/tesla-owner-command"], 100, output="test-key-a"
        ),
        OSError("test-key-a"),
    ],
)
def test_owner_get_failures_are_not_empty_schedule_success(failure, caplog):
    api = make_owner_api()
    api.carApiVehicles = [Mock(VIN="VIN_A", ID=10)]
    kwargs = (
        {"side_effect": failure}
        if isinstance(failure, Exception)
        else {"return_value": failure}
    )
    with patch("TWCManager.Vehicle.TeslaAPI.subprocess.run", **kwargs):
        assert api.getChargeSchedules("VIN_A") is None
    assert "test-key-a" not in caplog.text


def test_owner_schedule_refuses_unknown_vin_without_using_another_vehicle():
    api = make_owner_api()
    api.carApiVehicles = [Mock(VIN="VIN_B", ID=20)]
    with patch("TWCManager.Vehicle.TeslaAPI.subprocess.run") as run:
        assert api.getChargeSchedules("VIN_A") is None
    run.assert_not_called()


def test_owner_schedule_refuses_fleet_token_before_discovery():
    api = make_owner_api()
    api.setCarApiBearerToken(
        jwt.encode(
            {
                "aud": ["https://fleet-api.prd.eu.vn.cloud.tesla.com"],
                "ou_code": "EU",
            },
            key="",
            algorithm="none",
        )
    )
    with patch.object(api, "car_api_available") as available, patch(
        "TWCManager.Vehicle.TeslaAPI.subprocess.run"
    ) as run:
        assert api.getChargeSchedules("VIN_A") is None
    available.assert_not_called()
    run.assert_not_called()


def test_managed_schedule_blocks_owner_start_without_blocking_stop():
    target = make_vehicle("VIN_A")
    target.chargingState = "Stopped"
    api = make_api([target])
    api.master = Mock()
    api.master.isVehicleStopPending.return_value = False
    priority = api.master.getModuleByName.return_value
    priority.managedScheduleBlocksStart.return_value = True
    api.session.post.return_value = Mock(
        text=json.dumps({"response": {"result": True, "reason": ""}})
    )
    with patch("TWCManager.Vehicle.TeslaAPI.time.time", return_value=100), patch(
        "TWCManager.Vehicle.TeslaAPI.time.sleep"
    ):
        api.car_api_charge({"charge": True, "vin": "VIN_A"})
        api.session.post.assert_not_called()
        assert target.stopAskingToStartCharging is False
        assert api.car_api_charge({"charge": False, "vin": "VIN_A"}) == "success"
    assert "/VIN_A/command/charge_stop" in api.session.post.call_args.args[0]
