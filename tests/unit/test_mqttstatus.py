"""Wall Connector identity events must survive MQTT telemetry rate limiting."""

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
    ]
