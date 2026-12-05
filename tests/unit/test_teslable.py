"""Regression tests for Tesla BLE command result handling."""

from datetime import datetime, timedelta
import threading
import time
from zoneinfo import ZoneInfo

from unittest.mock import Mock, call, patch
import pytest

from TWCManager.Vehicle.TeslaBLE import TeslaBLE
from TWCManager.Vehicle.VehiclePriority import VehiclePriority


def make_ble(command_result):
    ble = TeslaBLE.__new__(TeslaBLE)
    ble._dbus_session_pid = None
    ble.master = Mock()
    ble.master.settings = {"Vehicles": {"TESTVIN": {"configured": True}}}
    ble.binaryPath = "/bin/true"
    ble.commandTimeout = 5
    ble.isDocker = Mock(return_value=False)
    ble.sendPrivateKey = Mock(return_value=True)
    ble._ensure_pipe_closed = Mock()
    ble._run_command_with_timeout = Mock(return_value=command_result)
    return ble


def test_nonzero_exit_is_a_failed_command():
    ble = make_ble((b"", b"device or resource busy", 1))

    result = ble._sendCommand_internal("TESTVIN", "charging-stop")

    assert result is None


def test_empty_success_output_is_accepted():
    ble = make_ble((b"", b"", 0))

    result = ble._sendCommand_internal("TESTVIN", "charging-set-amps", 6)

    assert result == "ok"
    command = ble._run_command_with_timeout.call_args.args[0]
    assert "-debug" not in command


def test_command_list_arguments_are_passed_as_individual_argv():
    ble = make_ble((b"1730000000\n", b"Command executed successfully", 0))

    result = ble._sendCommand_internal(
        "TESTVIN",
        "charging-schedule-add",
        ["Mon", "01:00-03:00", 51.0, 4.0, "once"],
    )

    command = ble._run_command_with_timeout.call_args.args[0]
    assert command[-6:] == [
        "charging-schedule-add",
        "Mon",
        "01:00-03:00",
        "51.0",
        "4.0",
        "once",
    ]
    assert "1730000000" in result
    assert "Command executed successfully" in result


def test_command_timeout_override_is_forwarded_to_runner():
    ble = make_ble((b"", b"", 0))

    result = ble._sendCommand_internal("TESTVIN", "charging-stop", timeout=3)

    assert result == "ok"
    assert ble._run_command_with_timeout.call_args.kwargs["timeout"] == 3


def test_set_charge_rate_converts_vehicle_object_to_vin():
    ble = TeslaBLE.__new__(TeslaBLE)
    ble._dbus_session_pid = None
    ble.wakeVehicle = Mock(return_value=True)
    ble.sendCommand = Mock(return_value="ok")
    ble.parseCommandOutput = Mock(return_value=True)
    vehicle = Mock()
    vehicle.VIN = "TESTVIN"

    result = ble.setChargeRate(16, vehicle)

    assert result is True
    ble.wakeVehicle.assert_called_once_with("TESTVIN")
    ble.sendCommand.assert_called_once_with("TESTVIN", "charging-set-amps", 16)


def test_stop_uses_one_short_ble_attempt_before_api_fallback():
    ble = TeslaBLE.__new__(TeslaBLE)
    ble._dbus_session_pid = None
    ble.stopCommandTimeout = 15
    ble.master = Mock()
    ble.master.chargingPriorityDispatch.task = None
    ble.sendCommand = Mock(return_value="ok")
    ble.parseCommandOutput = Mock(return_value=True)

    result = ble.stopCharging("TESTVIN")

    assert result is True
    ble.sendCommand.assert_called_once_with(
        "TESTVIN", "charging-stop", retries=0, timeout=15
    )


def test_untargeted_stop_fails_when_any_vehicle_stop_fails():
    ble = TeslaBLE.__new__(TeslaBLE)
    ble._dbus_session_pid = None
    ble.master = Mock()
    ble.master.settings = {"Vehicles": {"VIN_A": {}, "VIN_B": {}}}
    ble._stopAskingToStartCharging = {}
    ble.stopCharging = Mock(side_effect=[True, False])

    result = ble.car_api_charge({"charge": False})

    assert result is False
    assert ble.stopCharging.call_count == 2


def test_disconnected_vehicle_does_not_satisfy_start_request():
    ble = TeslaBLE.__new__(TeslaBLE)
    ble._dbus_session_pid = None
    ble._stopAskingToStartCharging = {}
    ble._isVehicleStopPending = Mock(return_value=False)
    ble.wakeVehicle = Mock(return_value=True)
    ble.sendCommand = Mock(return_value="car could not execute command: disconnected")

    result = ble.startCharging("UNPLUGGED")

    assert result is False
    assert "UNPLUGGED" not in ble._stopAskingToStartCharging


def test_untargeted_start_retries_deferred_vehicle_after_fresh_candidate_fails():
    ble = TeslaBLE.__new__(TeslaBLE)
    ble._dbus_session_pid = None
    ble.master = Mock()
    ble.master.settings = {"Vehicles": {"UNPLUGGED": {}, "PLUGGED": {}}}
    ble.master.config = {"config": {"respectVehicleSchedule": False}}
    ble._stopAskingToStartCharging = {"PLUGGED": True}
    ble.startCharging = Mock(side_effect=[False, True])

    result = ble.car_api_charge({"charge": True})

    assert result is True
    assert ble.startCharging.call_args_list == [
        call("UNPLUGGED"),
        call("PLUGGED"),
    ]
    assert "PLUGGED" not in ble._stopAskingToStartCharging


def make_managed_schedule_ble(schedule_date, start_time, end_time):
    ble = TeslaBLE.__new__(TeslaBLE)
    ble._dbus_session_pid = None
    ble.master = Mock()
    ble.master.config = {"config": {"respectVehicleSchedule": True}}
    ble.master.settings = {
        "homeLat": 51.0,
        "homeLon": 4.0,
        "Vehicles": {
            "TESTVIN": {
                "managedChargeSchedulingEnabled": True,
                "managedChargeSchedules": {
                    schedule_date: {
                        "id": 1720000000,
                        "date": schedule_date,
                        "startTime": start_time,
                        "endTime": end_time,
                    }
                },
            }
        },
    }
    ble.master.stats = {"moduleSuccess": {}, "moduleFailures": {}}
    ble.master.lastSaveFailed = 0
    twc = Mock(currentVIN="TESTVIN", timeLastRx=time.time())
    twc._vehicle_present_for_api_control.return_value = True
    ble.master.getTWCbyVIN.return_value = twc
    controller = VehiclePriority(ble.master)
    ble.master.getModuleByName = Mock(
        side_effect=lambda name: controller if name == "VehiclePriority" else None
    )
    ble.master.getModuleByPriority = Mock(
        side_effect=lambda kind, ceiling: (
            ("TeslaBLE", ble, 20) if ceiling > 20 else (None, None, 0)
        )
    )
    ble._command_lock = threading.RLock()
    ble.wakeVehicle = Mock(return_value=True)
    return ble


def test_managed_schedule_blocks_before_and_after_window():
    ble = make_managed_schedule_ble("2026-09-20", "01:00", "03:00")
    controller = ble.master.getModuleByName("VehiclePriority")

    assert controller.managedScheduleBlocksStart(
        "TESTVIN", datetime(2026, 9, 20, 0, 59)
    )
    assert not controller.managedScheduleBlocksStart(
        "TESTVIN", datetime(2026, 9, 20, 2, 0)
    )
    assert controller.managedScheduleBlocksStart("TESTVIN", datetime(2026, 9, 20, 3, 0))
    vehicle_settings = ble.master.settings["Vehicles"]["TESTVIN"]
    assert vehicle_settings["managedChargeSchedulingEnabled"] is True
    assert vehicle_settings["managedChargeSchedules"] == {}
    ble.master.queue_background_task.assert_called_with({"cmd": "saveSettings"})


def test_managed_schedule_window_can_cross_midnight():
    ble = make_managed_schedule_ble("2026-09-20", "23:00", "02:00")
    controller = ble.master.getModuleByName("VehiclePriority")

    assert not controller.managedScheduleBlocksStart(
        "TESTVIN", datetime(2026, 9, 21, 1, 0)
    )


def test_managed_schedule_uses_configured_local_timezone():
    ble = make_managed_schedule_ble("2026-09-20", "01:00", "03:00")
    ble.master.config["config"]["managedChargeScheduleTimezone"] = "Europe/Amsterdam"
    controller = ble.master.getModuleByName("VehiclePriority")
    london_time = datetime(2026, 9, 20, 0, 30, tzinfo=ZoneInfo("Europe/London"))

    assert not controller.managedScheduleBlocksStart("TESTVIN", london_time)


def vehicle_schedule(day, schedule_id, start=60, end=180, enabled=True):
    return {
        "id": str(schedule_id),
        "daysOfWeek": 1 << ((day.weekday() + 1) % 7),
        "startEnabled": True,
        "startTime": start,
        "endEnabled": True,
        "endTime": end,
        "oneTime": True,
        "enabled": enabled,
        "latitude": 51.0,
        "longitude": 4.0,
    }


@pytest.fixture
def schedule_car():
    day = datetime.now().astimezone().date() + timedelta(days=1)
    ble = make_managed_schedule_ble(day.isoformat(), "01:00", "03:00")
    vehicle = []

    def read_schedules(vin, state_type):
        # Protobuf JSON omits an empty repeated field.
        return {
            "chargeScheduleState": (
                {"chargeSchedules": [dict(schedule) for schedule in vehicle]}
                if vehicle
                else {"maxNumChargeSchedules": 100}
            )
        }

    def command(vin, name, args):
        if name == "charging-schedule-remove":
            vehicle[:] = [s for s in vehicle if s["id"] != str(args[1])]
            return "ok"
        assert name == "charging-schedule-add"
        days, window, latitude, longitude, repeat, requested_id, enabled = args
        start, end = window.split("-")
        start_hour, start_minute = map(int, start.split(":"))
        end_hour, end_minute = map(int, end.split(":"))
        requested_day = next(
            day + timedelta(days=offset)
            for offset in range(8)
            if ((day + timedelta(days=offset)).weekday() + 1) % 7
            == ("Sun", "Mon", "Tues", "Wed", "Thurs", "Fri", "Sat").index(days)
        )
        record = vehicle_schedule(
            requested_day,
            int(requested_id),
            start_hour * 60 + start_minute,
            end_hour * 60 + end_minute,
            enabled == "true",
        )
        record["latitude"] = latitude
        record["longitude"] = longitude
        record["oneTime"] = repeat == "once"
        vehicle.append(record)
        return record["id"]

    ble._fetch_state_json_unlocked = Mock(side_effect=read_schedules)
    ble.sendCommand = Mock(side_effect=command)
    return ble.master.getModuleByName("VehiclePriority"), ble, day, vehicle


def test_managed_schedule_removes_extras_even_when_desired_schedule_exists(
    schedule_car,
):
    controller, ble, day, vehicle = schedule_car
    vehicle.extend(
        [
            vehicle_schedule(day, 1720000000),
            vehicle_schedule(day, 1710000000, start=600, end=900, enabled=False),
        ]
    )

    result = controller.setManagedChargeSchedule(
        "TESTVIN", day.isoformat(), "01:00", "03:00"
    )

    assert vehicle == [vehicle_schedule(day, result["scheduleID"])]
    assert result["removedSchedules"] == 1
    assert result["status"] == "updated"


def test_managed_schedule_replaces_previous_day_instead_of_accumulating(
    schedule_car,
):
    controller, ble, day, vehicle = schedule_car
    vehicle.append(vehicle_schedule(day - timedelta(days=1), 1720000000))

    result = controller.setManagedChargeSchedule(
        "TESTVIN", day.isoformat(), "02:00", "04:00"
    )

    assert vehicle == [vehicle_schedule(day, result["scheduleID"], 120, 240)]
    assert result["removedSchedules"] == 1


def test_managed_schedules_retain_today_and_tomorrow(schedule_car):
    controller, ble, day, vehicle = schedule_car
    tomorrow = day + timedelta(days=1)

    result = controller.setManagedChargeSchedules(
        "TESTVIN",
        [
            {"date": day.isoformat(), "startTime": "01:00", "endTime": "03:00"},
            {
                "date": tomorrow.isoformat(),
                "startTime": "02:00",
                "endTime": "04:00",
            },
        ],
    )

    assert len(vehicle) == 2
    assert {schedule["daysOfWeek"] for schedule in vehicle} == {
        1 << ((day.weekday() + 1) % 7),
        1 << ((tomorrow.weekday() + 1) % 7),
    }
    assert [schedule["date"] for schedule in result["schedules"]] == [
        day.isoformat(),
        tomorrow.isoformat(),
    ]
    assert set(
        controller.master.settings["Vehicles"]["TESTVIN"]["managedChargeSchedules"]
    ) == {day.isoformat(), tomorrow.isoformat()}


def test_idle_active_window_is_replaced_by_future_start_and_explicit_clear(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    settings["managedChargeSchedules"][day.isoformat()].update(
        startTime="11:45", endTime="14:30"
    )
    vehicle.append(vehicle_schedule(day, 1720000000, 705, 870))
    clock = datetime.combine(day, datetime.min.time()).replace(hour=12)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.replace(tzinfo=tz)

    tomorrow = day + timedelta(days=1)
    settings["managedChargeSchedules"][tomorrow.isoformat()] = {
        "id": 1710000000, "date": tomorrow.isoformat(),
        "startTime": "01:00", "endTime": "03:00",
    }
    vehicle.append(vehicle_schedule(tomorrow, 1710000000))
    requested = [
        {"date": day.isoformat(), "startTime": "12:15", "endTime": "14:30"},
        {"date": tomorrow.isoformat(), "startTime": "02:00", "endTime": "04:00"},
    ]
    with patch("TWCManager.Vehicle.VehiclePriority.datetime", Clock):
        result = controller.setManagedChargeSchedules("TESTVIN", requested)

    active = next(s for s in result["schedules"] if s["date"] == day.isoformat())
    assert active["date"] == day.isoformat()
    assert active["startTime"] == "12:15"
    assert active["endTime"] == "14:30"
    assert vehicle_schedule(day, int(active["id"]), 735, 870) in vehicle
    assert settings['desiredChargeSchedules'][day.isoformat()]['startTime'] == '12:15'

    assert next(s for s in vehicle if s["daysOfWeek"] == 1 << ((tomorrow.weekday() + 1) % 7))["startTime"] == 120
    # At the exact end the former active window is no longer protected.
    clock = clock.replace(hour=14, minute=30)
    with patch("TWCManager.Vehicle.VehiclePriority.datetime", Clock):
        result = controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "15:00", "17:00"
        )
    assert vehicle == [vehicle_schedule(day, result["scheduleID"], 900, 1020)]

    # Explicit clearing bypasses pinning even while the replacement is active.
    clock = clock.replace(hour=15)
    with patch("TWCManager.Vehicle.VehiclePriority.datetime", Clock):
        controller.clearManagedChargeSchedule("TESTVIN")
    assert vehicle == []


def test_active_window_start_grace_pins_idle_car(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    saved = {"id": 1720000000, "date": day.isoformat(), "startTime": "11:45", "endTime": "14:30"}
    settings["managedChargeSchedules"] = {day.isoformat(): saved}
    settings["desiredChargeSchedules"] = {day.isoformat(): dict(saved)}
    vehicle.append(vehicle_schedule(day, 1720000000, 705, 870))
    clock = datetime.combine(day, datetime.min.time()).replace(hour=11, minute=46)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.replace(tzinfo=tz)

    with patch("TWCManager.Vehicle.VehiclePriority.datetime", Clock):
        result = controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "12:15", "14:30"
        )

    active = next(s for s in result["schedules"] if s["date"] == day.isoformat())
    assert active["startTime"] == "11:45"
    assert vehicle == [vehicle_schedule(day, 1720000000, 705, 870)]


def test_drawing_active_window_is_pinned_against_future_replan(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    saved = {"id": 1720000000, "date": day.isoformat(), "startTime": "11:45", "endTime": "14:30"}
    settings["managedChargeSchedules"] = {day.isoformat(): saved}
    settings["desiredChargeSchedules"] = {day.isoformat(): dict(saved)}
    vehicle.append(vehicle_schedule(day, 1720000000, 705, 870))
    wall = controller.master.getTWCbyVIN.return_value
    wall.reportedAmpsActual = 12.0
    wall.chargingCurrentSinceMonotonic = time.monotonic() - 60
    clock = datetime.combine(day, datetime.min.time()).replace(hour=12)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.replace(tzinfo=tz)

    with patch("TWCManager.Vehicle.VehiclePriority.datetime", Clock):
        result = controller.setManagedChargeSchedules(
            "TESTVIN", [{"date": day.isoformat(), "startTime": "12:15", "endTime": "14:30"}]
        )

    active = next(s for s in result["schedules"] if s["date"] == day.isoformat())
    assert active["startTime"] == "11:45"
    assert active["endTime"] == "14:30"
    assert vehicle == [vehicle_schedule(day, 1720000000, 705, 870)]


@pytest.mark.parametrize("missing_authority", ["intent_only", "id_changed", "time_changed", "disabled_mode", "yesterday"])
def test_active_intent_is_pinned_without_confusing_it_with_confirmation(
    schedule_car, missing_authority
):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    saved = {"id": 1720000000, "date": day.isoformat(), "startTime": "11:45", "endTime": "14:30"}
    settings["managedChargeSchedules"] = {day.isoformat(): saved}
    settings["desiredChargeSchedules"] = {day.isoformat(): dict(saved)}
    vehicle.append(vehicle_schedule(day, 1720000000, 705, 870))
    if missing_authority == "intent_only":
        settings["managedChargeSchedules"] = {}
    elif missing_authority == "id_changed":
        vehicle[0]["id"] = "1720000001"
    elif missing_authority == "time_changed":
        vehicle[0]["startTime"] = 690
    elif missing_authority == "disabled_mode":
        settings["managedChargeSchedulingEnabled"] = False
    else:
        yesterday = (day - timedelta(days=1)).isoformat()
        saved["date"] = yesterday
        settings["managedChargeSchedules"] = {yesterday: saved}
        settings['desiredChargeSchedules'] = {yesterday: dict(saved)}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.combine(day, datetime.min.time(), tzinfo=tz).replace(hour=12)

    with patch("TWCManager.Vehicle.VehiclePriority.datetime", Clock):
        result = controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "12:15", "14:30"
        )
    expected_start = 735
    assert vehicle == [vehicle_schedule(day, result['scheduleID'], expected_start, 870)]


def test_idle_uncertain_active_window_moves_to_future_start(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    settings["managedChargeSchedules"][day.isoformat()].update(startTime="11:45", endTime="14:30")
    settings["managedChargeSchedulesUnconfirmed"] = True
    vehicle.append(vehicle_schedule(day, 1720000000, 705, 870))
    zone = ZoneInfo("Europe/Amsterdam")
    controller.master.settings["managedChargeScheduleTimezone"] = zone.key

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.combine(day, datetime.min.time(), tzinfo=zone).replace(hour=12).astimezone(tz)

    with patch("TWCManager.Vehicle.VehiclePriority.datetime", Clock):
        result = controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "12:15", "14:30"
        )
    assert result["status"] == "updated"
    assert vehicle == [vehicle_schedule(day, result["scheduleID"], 735, 870)]
    assert settings["managedChargeSchedulesUnconfirmed"] is False
    assert ble.sendCommand.called



def test_managed_schedule_keeps_single_midnight_schedule_unchanged(schedule_car):
    controller, ble, day, vehicle = schedule_car
    current = vehicle_schedule(day, 1720000000, start=0)
    del current["startTime"]  # Protobuf JSON omits zero-valued scalars.
    vehicle.append(current)

    result = controller.setManagedChargeSchedule(
        "TESTVIN", day.isoformat(), "00:00", "03:00"
    )

    assert vehicle == [current]
    assert result["status"] == "unchanged"
    assert result["scheduleID"] == 1720000000
    ble.sendCommand.assert_not_called()


def test_managed_full_day_schedule_allows_whole_day_only(schedule_car):
    controller, ble, day, vehicle = schedule_car
    midnight = datetime.combine(day, datetime.min.time())

    controller.setManagedChargeSchedule("TESTVIN", day.isoformat(), "00:00", "00:00")

    assert controller.managedScheduleBlocksStart(
        "TESTVIN", midnight - timedelta(seconds=1)
    )
    assert not controller.managedScheduleBlocksStart("TESTVIN", midnight)
    assert not controller.managedScheduleBlocksStart(
        "TESTVIN", midnight + timedelta(hours=23, minutes=59)
    )
    assert controller.managedScheduleBlocksStart(
        "TESTVIN", midnight + timedelta(days=1)
    )


def test_managed_schedule_replaces_disabled_only_schedule(schedule_car):
    controller, ble, day, vehicle = schedule_car
    vehicle.append(vehicle_schedule(day, 1720000000, enabled=False))

    result = controller.setManagedChargeSchedule(
        "TESTVIN", day.isoformat(), "01:00", "03:00"
    )

    assert vehicle == [vehicle_schedule(day, result["scheduleID"])]
    assert result["status"] == "updated"


def test_failed_schedule_add_keeps_charging_blocked(schedule_car):
    controller, ble, day, vehicle = schedule_car
    ble.sendCommand = Mock(return_value=None)

    with pytest.raises(RuntimeError):
        controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "01:00", "03:00"
        )

    assert vehicle == []
    assert ble._scheduleBlocksStart("TESTVIN")


def test_disabled_readback_is_not_reported_as_success(schedule_car):
    controller, ble, day, vehicle = schedule_car
    execute = ble.sendCommand.side_effect

    def disable_after_write(vin, name, args):
        output = execute(vin, name, args)
        vehicle[-1]["enabled"] = False
        return output

    ble.sendCommand.side_effect = disable_after_write

    with pytest.raises(RuntimeError):
        controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "01:00", "03:00"
        )

    assert ble._scheduleBlocksStart("TESTVIN")


def test_unreadable_vehicle_schedule_does_not_erase_existing_schedule(schedule_car):
    controller, ble, day, vehicle = schedule_car
    current = vehicle_schedule(day, 1720000000)
    vehicle.append(current)
    ble._fetch_state_json_unlocked = Mock(return_value=None)

    with pytest.raises(RuntimeError):
        controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "02:00", "04:00"
        )

    assert vehicle == [current]
    ble.sendCommand.assert_not_called()


def test_clear_removes_all_vehicle_schedules_and_accepts_empty_proto(schedule_car):
    controller, ble, day, vehicle = schedule_car
    vehicle.extend(
        [
            vehicle_schedule(day, 1710000000, enabled=False),
            vehicle_schedule(day, 1720000000),
        ]
    )

    result = controller.clearManagedChargeSchedule("TESTVIN")

    assert vehicle == []
    assert result["removedScheduleIDs"] == [1710000000, 1720000000]
    assert result["status"] == "cleared"
    assert controller.clearManagedChargeSchedule("TESTVIN")["removedScheduleIDs"] == []


def test_clear_does_not_report_success_when_removal_is_ignored(schedule_car):
    controller, ble, day, vehicle = schedule_car
    vehicle.append(vehicle_schedule(day, 1720000000))
    ble.sendCommand = Mock(return_value="ok")

    with pytest.raises(RuntimeError):
        controller.clearManagedChargeSchedule("TESTVIN")


def add_owner_backend(controller, ble, vehicle):
    def add(vin, schedule):
        vehicle.append(dict(schedule, id=str(schedule["id"])))
        return schedule["id"]

    def remove(vin, schedule_id):
        vehicle[:] = [s for s in vehicle if int(s["id"]) != schedule_id]
        return True

    api = Mock()
    api.getChargeSchedules.side_effect = lambda vin: {
        "chargeScheduleState": {"chargeSchedules": [dict(s) for s in vehicle]}
    }
    api.addChargeSchedule.side_effect = add
    api.removeChargeSchedule.side_effect = remove
    controller.master.getModuleByPriority.side_effect = lambda kind, ceiling: (
        ("TeslaBLE", ble, 20)
        if ceiling > 20
        else ("TeslaAPI", api, 10) if ceiling > 10 else (None, None, 0)
    )
    return api


def test_ble_capacity_failure_falls_back_to_owner_schedule(schedule_car, caplog):
    controller, ble, day, vehicle = schedule_car
    api = add_owner_backend(controller, ble, vehicle)
    ble.wakeVehicle.return_value = False
    vehicle.append(vehicle_schedule(day, 1710000000, enabled=False))
    caplog.set_level("INFO")

    result = controller.setManagedChargeSchedule(
        "TESTVIN", day.isoformat(), "01:00", "03:00"
    )

    assert result["backend"] == "TeslaAPI"
    assert vehicle == [vehicle_schedule(day, result["scheduleID"])]
    assert not controller.managedScheduleBlocksStart(
        "TESTVIN", datetime.combine(day, datetime.strptime("02:00", "%H:%M").time())
    )
    assert api.getChargeSchedules.call_count == 2
    operation_id = result["operationID"]
    messages = [
        record.getMessage()
        for record in caplog.records
        if f"operationID={operation_id} " in record.getMessage()
    ]
    assert any(
        "backend=TeslaBLE" in message and "status=failed" in message
        for message in messages
    )
    assert any(
        "backend=TeslaAPI" in message and "phase=confirm status=confirmed" in message
        for message in messages
    )
    assert any(
        "backend=TeslaAPI" in message and "phase=complete status=updated" in message
        for message in messages
    )
    assert any(
        f"date={day.isoformat()} start=01:00 end=03:00" in message
        and "vin=TESTVIN" in message
        for message in messages
    )


def test_owner_reconciles_partial_ble_write_without_duplicate(schedule_car):
    controller, ble, day, vehicle = schedule_car
    api = add_owner_backend(controller, ble, vehicle)
    execute = ble.sendCommand.side_effect
    vehicle.append(vehicle_schedule(day, 1710000000, enabled=False))

    def lose_add_ack(vin, command, args):
        result = execute(vin, command, args)
        return None if command == "charging-schedule-add" else result

    ble.sendCommand.side_effect = lose_add_ack
    result = controller.setManagedChargeSchedule(
        "TESTVIN", day.isoformat(), "01:00", "03:00"
    )

    assert result["backend"] == "TeslaAPI"
    assert vehicle == [vehicle_schedule(day, result["scheduleID"])]
    api.addChargeSchedule.assert_not_called()


def test_owner_finishes_partial_ble_clear(schedule_car):
    controller, ble, day, vehicle = schedule_car
    add_owner_backend(controller, ble, vehicle)
    execute = ble.sendCommand.side_effect
    vehicle.extend(
        [vehicle_schedule(day, 1710000000), vehicle_schedule(day, 1720000000)]
    )

    def remove_once(vin, command, args):
        return execute(vin, command, args) if len(vehicle) == 2 else None

    ble.sendCommand.side_effect = remove_once
    result = controller.clearManagedChargeSchedule("TESTVIN")

    assert result["backend"] == "TeslaAPI"
    assert vehicle == []
    assert result["removedScheduleIDs"] == [1710000000, 1720000000]


def test_ble_only_never_uses_owner_for_schedule_writes(schedule_car):
    controller, ble, day, vehicle = schedule_car
    api = add_owner_backend(controller, ble, vehicle)
    controller.master.settings["commandPolicy"] = "ble_only"
    ble.wakeVehicle.return_value = False

    with pytest.raises(RuntimeError):
        controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "01:00", "03:00"
        )

    api.getChargeSchedules.assert_not_called()
    assert controller.managedScheduleBlocksStart("TESTVIN")


def test_api_only_reads_and_writes_without_ble(schedule_car):
    controller, ble, day, vehicle = schedule_car
    add_owner_backend(controller, ble, vehicle)
    controller.master.settings["commandPolicy"] = "api_only"

    result = controller.setManagedChargeSchedule(
        "TESTVIN", day.isoformat(), "01:00", "03:00"
    )
    state = controller.getManagedChargeScheduleState("TESTVIN")

    assert vehicle == [vehicle_schedule(day, result["scheduleID"])]
    assert state["vehicleState"]["chargeScheduleState"]["chargeSchedules"] == vehicle
    ble.wakeVehicle.assert_not_called()


def test_direct_ble_start_cannot_bypass_managed_window(schedule_car):
    controller, ble, day, vehicle = schedule_car
    ble.master.isVehicleStopPending.return_value = False
    ble.sendCommand = Mock()

    assert ble.startCharging("TESTVIN") is True

    ble.sendCommand.assert_not_called()
    ble.wakeVehicle.assert_not_called()


@pytest.mark.parametrize("operation", ["set", "clear", "get"])
@pytest.mark.parametrize("connection", ["absent", "historical", "empty", "stale"])
def test_schedule_operations_never_wake_a_disconnected_car(
    schedule_car, operation, connection
):
    controller, ble, day, vehicle = schedule_car
    api = add_owner_backend(controller, ble, vehicle)
    twc = controller.master.getTWCbyVIN.return_value
    if connection == "absent":
        controller.master.getTWCbyVIN.return_value = None
    elif connection == "historical":
        twc.currentVIN = ""
        twc.lastVIN = "TESTVIN"
    elif connection == "empty":
        twc._vehicle_present_for_api_control.return_value = False
    else:
        twc.timeLastRx = time.time() - 30
    previous = controller.master.settings["Vehicles"]["TESTVIN"][
        "managedChargeSchedules"
    ].copy()

    with pytest.raises(RuntimeError):
        if operation == "set":
            controller.setManagedChargeSchedule(
                "TESTVIN", day.isoformat(), "01:00", "03:00"
            )
        elif operation == "clear":
            controller.clearManagedChargeSchedule("TESTVIN")
        else:
            controller.getManagedChargeScheduleState("TESTVIN")

    ble.wakeVehicle.assert_not_called()
    ble.sendCommand.assert_not_called()
    api.getChargeSchedules.assert_not_called()
    assert (
        controller.master.settings["Vehicles"]["TESTVIN"]["managedChargeSchedules"]
        == previous
    )


def test_disconnect_during_ble_failure_prevents_owner_wake(schedule_car):
    controller, ble, day, vehicle = schedule_car
    api = add_owner_backend(controller, ble, vehicle)

    def disconnect(vin):
        controller.master.getTWCbyVIN.return_value = None
        return False

    ble.wakeVehicle.side_effect = disconnect
    with pytest.raises(RuntimeError):
        controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "01:00", "03:00"
        )

    api.getChargeSchedules.assert_not_called()
    assert vehicle == []


def test_disconnect_after_removal_prevents_schedule_add(schedule_car):
    controller, ble, day, vehicle = schedule_car
    api = add_owner_backend(controller, ble, vehicle)
    execute = ble.sendCommand.side_effect
    vehicle.append(vehicle_schedule(day, 1710000000, enabled=False))

    def disconnect_after_remove(vin, command, args):
        output = execute(vin, command, args)
        controller.master.getTWCbyVIN.return_value = None
        return output

    ble.sendCommand.side_effect = disconnect_after_remove
    with pytest.raises(RuntimeError):
        controller.setManagedChargeSchedule(
            "TESTVIN", day.isoformat(), "01:00", "03:00"
        )

    assert vehicle == []
    api.getChargeSchedules.assert_not_called()
    assert controller.managedScheduleBlocksStart("TESTVIN")


@pytest.mark.parametrize("operation", ["set", "clear"])
@pytest.mark.parametrize("failure", ["connection", "read", "write", "readback"])
def test_failed_schedule_reconciliation_preserves_confirmation(schedule_car, operation, failure):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    previous = {key: dict(value) for key, value in settings["managedChargeSchedules"].items()}
    settings["desiredChargeSchedules"] = {key: dict(value) for key, value in previous.items()}
    old_desired = settings["desiredChargeSchedules"].copy()
    vehicle.append(vehicle_schedule(day, 1720000000))
    if failure == "connection":
        controller.master.getTWCbyVIN.return_value = None
    elif failure == "read":
        ble.getChargeSchedules = Mock(return_value=None)
    elif failure == "write":
        ble.removeChargeSchedule = Mock(return_value=False)
    else:
        read = ble.getChargeSchedules
        calls = []

        def fail_readback(vin):
            calls.append(vin)
            return read(vin) if len(calls) == 1 else None

        ble.getChargeSchedules = Mock(side_effect=fail_readback)

    with pytest.raises(RuntimeError):
        if operation == "set":
            controller.setManagedChargeSchedule("TESTVIN", day.isoformat(), "02:00", "04:00")
        else:
            controller.clearManagedChargeSchedule("TESTVIN")

    assert settings["managedChargeSchedules"] == previous
    if operation == "set":
        assert settings["desiredChargeSchedules"][day.isoformat()]["startTime"] == "02:00"
    else:
        assert settings["desiredChargeSchedules"] == old_desired
    uncertain = operation == 'set' or failure in ('write', 'readback')
    assert settings.get("managedChargeSchedulesUnconfirmed", False) is uncertain
    active = datetime.combine(day, datetime.min.time()) + timedelta(hours=1, minutes=30)
    assert controller.managedScheduleBlocksStart("TESTVIN", active) is uncertain


def test_authoritative_confirmation_and_clear_resolve_uncertainty(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    settings["managedChargeSchedulesUnconfirmed"] = True

    controller.setManagedChargeSchedule("TESTVIN", day.isoformat(), "01:00", "03:00")

    active = datetime.combine(day, datetime.min.time()) + timedelta(hours=2)
    assert not controller.managedScheduleBlocksStart("TESTVIN", active)
    assert settings["managedChargeSchedulesUnconfirmed"] is False
    assert settings["managedChargeSchedules"][day.isoformat()]["id"] == int(vehicle[0]["id"])
    controller.clearManagedChargeSchedule("TESTVIN")
    assert vehicle == []
    assert settings["managedChargeSchedules"] == {}
    assert settings["desiredChargeSchedules"] == {}
    assert settings["managedChargeSchedulesUnconfirmed"] is False
    assert controller.managedScheduleBlocksStart("TESTVIN", active)


def test_invalid_schedule_does_not_replace_saved_intent(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    settings["desiredChargeSchedules"] = {"existing": {"date": "kept"}}
    with pytest.raises(ValueError):
        controller.setManagedChargeSchedule("TESTVIN", day.isoformat(), "invalid", "03:00")
    assert settings["desiredChargeSchedules"] == {"existing": {"date": "kept"}}
    ble.wakeVehicle.assert_not_called()


def test_failed_tomorrow_only_replan_retains_active_intent_without_command_authority(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings['Vehicles']['TESTVIN']
    settings['managedChargeSchedules'] = {}
    settings['desiredChargeSchedules'] = {day.isoformat(): {
        'date': day.isoformat(), 'startTime': '11:45', 'endTime': '14:30'}}
    controller.master.getTWCbyVIN.return_value = None

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.combine(day, datetime.min.time(), tzinfo=tz).replace(hour=12)

    tomorrow = day + timedelta(days=1)
    with patch('TWCManager.Vehicle.VehiclePriority.datetime', Clock):
        with pytest.raises(RuntimeError):
            controller.setManagedChargeSchedule('TESTVIN', tomorrow.isoformat(), '02:00', '04:00')
    assert settings['desiredChargeSchedules'][day.isoformat()]['startTime'] == '12:15'
    assert tomorrow.isoformat() in settings['desiredChargeSchedules']
    assert settings['managedChargeSchedulesUnconfirmed'] is True
    controller.master.saveSettings.assert_called()
    ble.wakeVehicle.assert_not_called()


def test_failed_intent_persistence_prevents_schedule_commands(schedule_car):
    controller, ble, day, vehicle = schedule_car
    controller.master.lastSaveFailed = 1
    with pytest.raises(RuntimeError, match='persisted'):
        controller.setManagedChargeSchedule('TESTVIN', day.isoformat(), '02:00', '04:00')
    ble.wakeVehicle.assert_not_called()


def test_relaxed_schedule_write_avoids_physical_identity(schedule_car):
    controller, ble, day, vehicle = schedule_car
    settings = controller.master.settings["Vehicles"]["TESTVIN"]
    controller.master.getTWCbyVIN.return_value = None

    result = controller.setManagedChargeSchedules(
        "TESTVIN",
        [{"date": day.isoformat(), "startTime": "02:00", "endTime": "04:00"}],
        allow_relaxed=True,
    )

    assert result["status"] == "updated"
    assert settings["desiredChargeSchedules"][day.isoformat()]["startTime"] == "02:00"
