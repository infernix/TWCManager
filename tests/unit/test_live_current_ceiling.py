"""Final current offers must obey the live shared budget."""

from unittest.mock import Mock

from TWCManager.TWCSlave import TWCSlave


def charger(budget=10):
    master = Mock()
    master.settings = {}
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


def test_empty_connector_cannot_reserve_power():
    slave, _, _ = charger()
    slave.reportedState = 0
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
    assert not merged.wantsToCharge
