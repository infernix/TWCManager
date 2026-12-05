"""MQTT safety measurements preserve the age of actual connector heartbeats."""

import json

import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode
from types import SimpleNamespace
from unittest.mock import Mock, patch

from TWCManager.Status.MQTTStatus import MQTTStatus


def test_rapid_unplug_and_replug_publish_every_current_vin_transition():
    status = MQTTStatus.__new__(MQTTStatus)
    status.status = True
    status.connected = True
    status.topicPrefix = "TWC"
    status.homeassistantDiscovery = False
    status._MQTTStatus__msgRate = {}
    status._MQTTStatus__msgRatePerTopic = 60
    received = []

    def receive(topic, payload, **kwargs):
        received.append((topic, payload))
        return SimpleNamespace(rc=0)

    status.client = Mock()
    status.client.publish.side_effect = receive
    twc = bytes.fromhex("8499")
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=100):
        for vin in ("VIN_A", "", "VIN_B"):
            status.setStatus(twc, "current_vehicle_vin", "currentVehicleVIN", vin, "")
        status.setStatus(twc, "amps_in_use", "ampsInUse", 0, "A")
        status.setStatus(twc, "amps_in_use", "ampsInUse", 6, "A")

    assert received == [
        ("TWC/8499/currentVehicleVIN", "VIN_A"),
        ("TWC/8499/currentVehicleVIN", ""),
        ("TWC/8499/currentVehicleVIN", "VIN_B"),
        ("TWC/8499/ampsInUse", 0),
        ("TWC/8499/ampsInUse", 6),
    ]


def measurement_status(slaves):
    master = SimpleNamespace(
        config={"status": {"MQTT": {
            "enabled": True, "brokerIP": "localhost", "topicPrefix": "TWC",
        }}},
        getSlaveTWCs=lambda: slaves,
    )
    with patch.object(MQTTStatus, "_init_mqtt_client"):
        status = MQTTStatus(master)
    status.connected = True
    status.client = Mock()
    status.client.publish.return_value = SimpleNamespace(rc=0)
    return status


def connector(twcid, epoch, monotonic, amps):
    return SimpleNamespace(
        TWCID=bytes.fromhex(twcid), chargingHeartbeatEpoch=epoch,
        chargingHeartbeatMonotonic=monotonic, reportedAmpsActual=amps,
    )


def measurements(status):
    return [
        json.loads(call.kwargs["payload"])
        for call in status.client.publish.call_args_list
        if call.args[0] == "TWC/all/currentMeasurement"
    ]


def publish_aggregate(status):
    status.setStatus(b"all", "total_amps_in_use", "totalAmpsInUse", 6, "A")


def test_unchanged_actual_heartbeats_publish_but_cached_reads_do_not():
    slave = connector("8499", 1000, 100, 6)
    status = measurement_status([slave])
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1000), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=100
    ):
        publish_aggregate(status)
        publish_aggregate(status)
        # A cached current change cannot claim a new measurement.
        slave.reportedAmpsActual = 7
        publish_aggregate(status)
    slave.reportedAmpsActual = 6
    slave.chargingHeartbeatEpoch = 1001
    slave.chargingHeartbeatMonotonic = 101
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1001), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=101
    ):
        publish_aggregate(status)
    assert measurements(status) == [
        {"amps": 6, "observedAt": 1000, "valid": True,
         "connectors": {"8499": [[1000, 6, True]]}},
        {"amps": 6, "observedAt": 1001, "valid": True,
         "connectors": {"8499": [[1000, 6, True], [1001, 6, True]]}},
    ]


@pytest.mark.parametrize("age,valid", [(25.999, True), (26, False), (-1, False)])
def test_aggregate_uses_oldest_registered_connector_age(age, valid):
    status = measurement_status([
        connector("8499", 1000, 100, 6),
        connector("5678", 1000 - age, 100 - age, 3),
    ])
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1000), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=100
    ):
        publish_aggregate(status)
    assert measurements(status) == [{
        "amps": 9, "observedAt": min(1000, 1000 - age), "valid": valid,
        "connectors": {
            "8499": [[1000, 6, True]],
            "5678": [[1000 - age, 3, valid]] if age >= 0 else [],
        },
    }]


def test_unsampled_registered_connector_invalidates_aggregate():
    status = measurement_status([
        connector("8499", 1000, 100, 6),
        connector("5678", None, None, 0),
    ])
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1000), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=100
    ):
        publish_aggregate(status)
    assert measurements(status) == [{
        "amps": 6, "observedAt": 0, "valid": False,
        "connectors": {"8499": [[1000, 6, True]], "5678": []},
    }]


def test_other_telemetry_keeps_its_rate_limit():
    status = measurement_status([])
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1000):
        status.setStatus(b"all", "power", "power", 1, "W")
        status.setStatus(b"all", "power", "power", 2, "W")
    assert [call.kwargs["payload"] for call in status.client.publish.call_args_list] == [1]


def test_real_paho_v2_disconnect_reason_code_does_not_crash_callback(caplog):
    status = measurement_status([])
    reason = ReasonCode(PacketTypes.DISCONNECT, "Unspecified error")
    status.mqttDisconnected(status.client, None, {}, reason, None)
    assert status.connected is False
    assert status.connectionState == 0
    assert "Unspecified error" in caplog.text


def test_measurement_history_expires_and_caps_actual_samples():
    slave = connector("8499", 1000, 100, 6)
    other = connector("5678", 1000, 100, 3)
    status = measurement_status([slave, other])
    for index in range(110):
        instant = 100 + index / 2
        slave.chargingHeartbeatMonotonic = instant
        slave.chargingHeartbeatEpoch = 900 + instant
        with patch("TWCManager.Status.MQTTStatus.time.time", return_value=900 + instant), patch(
            "TWCManager.Status.MQTTStatus.time.monotonic", return_value=instant
        ):
            publish_aggregate(status)
    history = measurements(status)[-1]["connectors"]["8499"]
    assert history == [[1000 + index / 2, 6, True] for index in range(10, 110)]
    assert measurements(status)[-1]["connectors"]["5678"] == [[1000, 3, True]]
    slave.chargingHeartbeatMonotonic = 300
    slave.chargingHeartbeatEpoch = 1200
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1200), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=300
    ):
        publish_aggregate(status)
    assert measurements(status)[-1]["connectors"]["8499"] == [[1200, 6, True]]
    assert measurements(status)[-1]["connectors"]["5678"] == []


def test_staggered_heartbeats_preserve_each_connectors_causal_current():
    first = connector("8499", 1000, 100, 6)
    second = connector("5678", 1000, 100, 3)
    status = measurement_status([first, second])
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1000), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=100
    ):
        publish_aggregate(status)
    first.chargingHeartbeatEpoch = 1008
    first.chargingHeartbeatMonotonic = 108
    first.reportedAmpsActual = 12
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1008), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=108
    ):
        publish_aggregate(status)
    # A cached mutation must not enter history when the other connector updates.
    first.reportedAmpsActual = 0
    second.chargingHeartbeatEpoch = 1010
    second.chargingHeartbeatMonotonic = 110
    second.reportedAmpsActual = 4
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1010), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=110
    ):
        publish_aggregate(status)
    histories = measurements(status)[-1]["connectors"]
    assert histories == {
        "8499": [[1000, 6, True], [1008, 12, True]],
        "5678": [[1000, 3, True], [1010, 4, True]],
    }
    # A meter reading before the first connector's update cannot see its 12 A.
    def causal_sum(meter_epoch):
        return sum(
            max(
                (sample for sample in entries
                 if sample[2] and 0 <= meter_epoch - sample[0] <= 10),
                key=lambda sample: sample[0],
            )[1]
            for entries in histories.values()
        )

    assert causal_sum(1005) == 9
    assert causal_sum(1009) == 15
    assert causal_sum(1010) == 16


@pytest.mark.parametrize("amps", [-1, float("nan"), float("inf")])
def test_invalid_connector_current_never_becomes_valid_history(amps):
    first = connector("8499", 1000, 100, amps)
    second = connector("5678", 1000, 100, 3)
    status = measurement_status([first, second])
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1000), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=100
    ):
        publish_aggregate(status)
    first.reportedAmpsActual = 6
    second.chargingHeartbeatEpoch = 1001
    second.chargingHeartbeatMonotonic = 101
    with patch("TWCManager.Status.MQTTStatus.time.time", return_value=1001), patch(
        "TWCManager.Status.MQTTStatus.time.monotonic", return_value=101
    ):
        publish_aggregate(status)
    assert measurements(status)[-1]["connectors"]["8499"] == [[1000, 0, False]]
