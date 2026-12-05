"""Final current offers must obey the live shared budget."""

from unittest.mock import Mock
import time

from TWCManager.TWCSlave import TWCSlave


def charger(budget=10):
    master = Mock()
    master.settings = {}
    master.chargingPriorityHolds = {}
    master.chargingPriorityRevoked = set()
    master.chargingPrioritySelected = None
    master.chargingPriorityTarget.side_effect = lambda slave, requested: requested
    master.chargingPriorityReservation.side_effect = lambda slave: max(
        0, slave.lastAmpsOffered, slave.reportedAmpsActual,
        slave.reportedAmpsMax if isinstance(slave, TWCSlave) else 0)
    master.hex_str.return_value = "8499"
    master.getMaxAmpsToDivideAmongSlaves.return_value = budget
    master.getMasterHeartbeatOverride.return_value = []
    master.getFakeTWCID.return_value = bytearray.fromhex("7777")
    master.getModuleByName.return_value = None
    transport = Mock()
    master.getModulesByType.side_effect = lambda kind: (
        [{"ref": transport}] if kind == "Interface" else []
    )
    config = {
        "config": {
            "wiringMaxAmpsPerTWC": 16,
            "wiringMaxAmpsAllTWCs": 16,
            "minAmpsPerTWC": 6,
        }
    }
    slave = TWCSlave(bytearray.fromhex("8499"), 32, config, master)
    slave.reportedState = 9
    slave.reportedAmpsActual = 0
    slave.lastAmpsOffered = 0
    slave.chargingHeartbeatMonotonic = time.monotonic()
    master.getSlaveTWCs.return_value = [slave]
    return slave, master, transport


def test_spike_and_unchanged_offer_obey_reduced_live_budget():
    slave, master, _ = charger()
    assert slave.set_last_amps_offered(16) == 10
    master.getMaxAmpsToDivideAmongSlaves.return_value = 7
    assert slave.set_last_amps_offered(10) == 7
    master.getMaxAmpsToDivideAmongSlaves.return_value = 5
    assert slave.set_last_amps_offered(7) == 0


def test_other_offers_and_ramping_draw_reserve_shared_budget():
    slave, master, _ = charger(16)
    other = Mock(
        TWCID=bytearray.fromhex("7610"), lastAmpsOffered=10, reportedAmpsActual=0
    )
    master.getSlaveTWCs.return_value = [slave, other]
    assert slave.set_last_amps_offered(16) == 6
    other.lastAmpsOffered = 0
    other.reportedAmpsActual = 11
    assert slave.set_last_amps_offered(16) == 0


def test_unknown_connector_gets_only_budgeted_minimum():
    slave, master, _ = charger()
    slave.reportedState = 0
    assert slave.set_last_amps_offered(16) == 6
    assert not slave._vehicle_identity_verified_for_api_control()
    master.getMaxAmpsToDivideAmongSlaves.return_value = 5
    assert slave.set_last_amps_offered(16) == 0


def test_empty_connector_yields_to_other_unknown_after_bounded_turn(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    first, master, _ = charger(6)
    second = TWCSlave(bytearray.fromhex("9999"), 32, first.config, master)
    for slave in (first, second):
        slave.reportedState = 0
        slave.reportedAmpsActual = 0
        slave.lastAmpsOffered = 0
        slave.chargingHeartbeatMonotonic = clock[0]
    master.getSlaveTWCs.return_value = [first, second]
    assert first.set_last_amps_offered(16) == 6
    assert second.set_last_amps_offered(16) == 0
    clock[0] += 59
    for slave in (first, second):
        slave.chargingHeartbeatMonotonic = clock[0]
    assert first.set_last_amps_offered(16) == 6
    clock[0] += 1
    # Until the previous offer is revoked, the new turn cannot spend it.
    assert second.set_last_amps_offered(16) == 0
    assert first.set_last_amps_offered(16) == 0
    assert second.set_last_amps_offered(16) == 6
    second.reportedState = 1  # The other socket really has a car.
    assert first.set_last_amps_offered(16) == 0
    assert second.set_last_amps_offered(16) == 6


def test_known_present_connector_has_priority_before_first_offer():
    unknown, master, _ = charger(10)
    known = TWCSlave(bytearray.fromhex("9999"), 32, unknown.config, master)
    known.reportedState = 1
    known.reportedAmpsActual = known.lastAmpsOffered = 0
    known.chargingHeartbeatMonotonic = time.monotonic()
    unknown.reportedState = 0
    master.getSlaveTWCs.return_value = [unknown, known]
    assert unknown.set_last_amps_offered(16) == 0
    assert known.set_last_amps_offered(16) == 10


def test_discovery_fails_closed_on_stale_error_shutdown_or_disabled_responses():
    slave, master, _ = charger()
    slave.reportedState = 0
    slave.chargingHeartbeatMonotonic = time.monotonic() - 26
    assert slave.set_last_amps_offered(16) == 0
    slave.chargingHeartbeatMonotonic = time.monotonic()
    slave.reportedState = 2
    slave.reportedAmpsActual = 10
    assert slave.set_last_amps_offered(16) == 0
    slave.reportedState = 0
    slave.reportedAmpsActual = 0
    master.isShuttingDown.return_value = True
    assert slave.set_last_amps_offered(16) == 0
    master.isShuttingDown.return_value = False
    master.settings["respondToSlaves"] = 0
    assert slave.set_last_amps_offered(16) == 0


def test_cached_heartbeat_cannot_send_old_offer_after_budget_reduction():
    slave, master, transport = charger(7)
    slave.protocolVersion = 1
    slave.lastAmpsOffered = 16
    slave.masterHeartbeatData = bytearray([5, 6, 64, 0, 0, 0, 0])
    slave.send_master_heartbeat()
    message = transport.send.call_args.args[0]
    assert message[6] == 5
    assert int.from_bytes(message[7:9], "big") == 700
    master.getMaxAmpsToDivideAmongSlaves.return_value = 0
    slave.masterHeartbeatData = bytearray(7)
    slave.send_master_heartbeat()
    message = transport.send.call_args.args[0]
    assert message[6] == 5
    assert int.from_bytes(message[7:9], "big") == 0


def test_local_recovery_ignores_stale_api_pilot_limit_and_away_vehicle():
    from TWCManager.TWCMaster import TWCMaster
    from TWCManager.EVSEInstance.Gen2TWC import Gen2TWC
    from TWCManager.EVSEInstance.MergedEVSE import MergedEVSE
    import time

    _, master, _ = charger(10)
    master.settings = {"chargeRateControl": 3}
    master.config = {
        "config": {
            "numberOfPhases": 3,
            "defaultVoltage": 240,
            "wiringMaxAmpsPerTWC": 16,
        }
    }
    local = Gen2TWC(bytearray.fromhex("8499"), 32, master.config, master)
    local.reportedState = 9
    local.timeLastRx = time.time()
    local.chargingHeartbeatMonotonic = time.monotonic()
    master.getSlaveTWCs.return_value = [local]
    api = Mock(
        isLocal=False,
        isReadOnly=False,
        wantsToCharge=True,
        minPower=2400,
        maxPower=2880,
        controllers=["TeslaAPIController"],
    )
    merged = MergedEVSE(master, local, api)
    away = Mock(isLocal=False, wantsToCharge=True, isReadOnly=False)
    controller = Mock(maxPower=11520)
    master.getModulesByType.return_value = []
    master.getModulesByType.side_effect = lambda kind: [
        {"name": "Gen2TWCs", "ref": controller},
        {"name": "TeslaAPIController", "ref": controller},
    ]
    master.getDedupedEVSEs.return_value = [merged, away]
    TWCMaster.distributeEVSEPower(master)
    assert local._evseTargetAmps == 10
    away.setTargetPower.assert_not_called()
    local.reportedState = 0
    assert merged.wantsToCharge  # Electrical discovery, not cached VIN authority.


def test_discovery_reserves_outstanding_pilot_and_ramping_draw():
    unknown, master, _ = charger(16)
    known = TWCSlave(bytearray.fromhex("9999"), 32, unknown.config, master)
    unknown.reportedState = 0
    known.reportedState = 9
    known.chargingHeartbeatMonotonic = time.monotonic()
    known.lastAmpsOffered = 0
    known.reportedAmpsActual = 10
    known.reportedAmpsMax = 0
    master.getSlaveTWCs.return_value = [unknown, known]
    assert unknown.set_last_amps_offered(16) == 6
    known.reportedAmpsActual = 11
    assert unknown.set_last_amps_offered(16) == 0
    known.reportedAmpsActual = 0
    known.reportedAmpsMax = 11  # Zero command not acknowledged by heartbeat yet.
    assert unknown.set_last_amps_offered(16) == 0


def test_central_distributor_offers_discovery_minimum_without_api_commands():
    from TWCManager.TWCMaster import TWCMaster
    from TWCManager.EVSEInstance.Gen2TWC import Gen2TWC

    template, master, _ = charger(10)
    master.config = template.config
    local = Gen2TWC(bytearray.fromhex("8499"), 32, master.config, master)
    local.reportedState = 0
    local.chargingHeartbeatMonotonic = time.monotonic()
    master.getSlaveTWCs.return_value = [local]
    master.getDedupedEVSEs.return_value = [local]
    controller = Mock(maxPower=3840)
    master.getModulesByType.side_effect = lambda kind: [
        {"name": "Gen2TWCs", "ref": controller},
        {"name": "TeslaAPIController", "ref": controller},
    ]
    TWCMaster.distributeEVSEPower(master)
    assert local._evseTargetAmps == 6
    assert local.set_last_amps_offered(local._evseTargetAmps) == 6
    assert not local._queue_vehicle_rate(6)
    master.queue_background_task.assert_not_called()


def test_idle_pilot_reserves_capacity_until_withdrawal_is_reported():
    first, master, transport = charger(11)
    second = TWCSlave(bytearray.fromhex("7610"), 32, first.config, master)
    for slave in (first, second):
        slave.protocolVersion = 2
        slave.reportedState = 9
        slave.reportedAmpsActual = 0
        slave.reportedAmpsMax = 6
        slave.lastAmpsOffered = 0
        slave.chargingHeartbeatMonotonic = time.monotonic()
        slave.masterHeartbeatData = bytearray([9, 0, 0, 0, 0, 0, 0])
    master.getSlaveTWCs.return_value = [first, second]
    assert first.safeAmpsOffer(11) == 0
    assert first.safeAmpsOffer(11) == 0  # Idle is not pilot withdrawal.
    second.reportedAmpsMax = 0
    assert first.safeAmpsOffer(11) == 11
    second.reportedAmpsActual = 6.5
    assert first.safeAmpsOffer(11) == 0  # Ramp-down draw still reserves capacity.


