#! /usr/bin/python3

from TWCManager.EVSEController.Gen2TWCs import Gen2TWCs
from TWCManager.EVSEInstance.Gen2TWC import Gen2TWC as TWCSlave
from datetime import datetime, timedelta
import json
import logging
import os.path
import queue
from sys import modules
import threading
import time
import math
import random
import requests
import bisect
from TWCManager.Logging.LoggerFactory import LoggerFactory

logger = LoggerFactory.get_logger("Master", "Master")


class TWCMaster:
    allowed_flex = 0
    backgroundTasksQueue = queue.PriorityQueue()
    backgroundTasksCmds = {}
    backgroundTasksActive = {}
    backgroundTasksLock = threading.Lock()
    settingsSaveLock = threading.Lock()
    backgroundTasksDelayed = []
    urgentStopQueue = queue.Queue()
    urgentStopTasks = {}
    config = None
    consumptionValues = {}
    consumptionAmpsValues = {}
    debugOutputToFile = False
    generationValues = {}
    lastChargeLimitApplied = 0
    stopTimeout = datetime.max
    lastkWhMessage = time.time()
    lastkWhPoll = 0
    lastTeslaTokenRefreshCheck = 0
    lastSaveFailed = 0
    lastTWCResponseMsg = None
    lastUpdateCheck = 0
    limitAmpsToDivideAmongSlaves = 0
    masterTWCID = ""
    maxAmpsToDivideAmongSlaves = 0
    modules = {}
    nextHistorySnap = 0
    overrideMasterHeartbeatData = b""
    protocolVersion = 2
    releasedModules = []
    settings = {
        "chargeNowAmps": 0,
        "chargeStopMode": "1",
        "chargeNowTimeEnd": 0,
        "homeLat": 10000,
        "homeLon": 10000,
        "hourResumeTrackGreenEnergy": -1,
        "kWhDelivered": 119,
        "nonScheduledAmpsMax": 0,
        "respondToSlaves": 1,
        "scheduledAmpsDaysBitmap": 0x7F,
        "scheduledAmpsEndHour": -1,
        "scheduledAmpsMax": 0,
        "scheduledAmpsStartHour": -1,
        "sendServerTime": 0,
    }
    slaveHeartbeatData = bytearray(
        [0x01, 0x0F, 0xA0, 0x0F, 0xA0, 0x00, 0x00, 0x00, 0x00]
    )
    slaveTWCs = {}
    slaveTWCRoundRobin = []
    stats = {"moduleDispatch": {}, "moduleFailures": {}, "moduleSuccess": {}}
    spikeAmpsToCancel6ALimit = 16
    subtractChargerLoad = False
    treatGenerationAsGridDelivery = False
    TWCID = None
    updateVersion = False
    version = "1.3.4"

    # TWCs send a seemingly-random byte after their 2-byte TWC id in a number of
    # messages. I call this byte their "Sign" for lack of a better term. The byte
    # never changes unless the TWC is reset or power cycled. We use hard-coded
    # values for now because I don't know if there are any rules to what values can
    # be chosen. I picked 77 because it's easy to recognize when looking at logs.
    # These shouldn't need to be changed.
    masterSign = bytearray(b"\x77")
    slaveSign = bytearray(b"\x77")

    def __init__(self, TWCID, config):
        self.config = config
        self.debugOutputToFile = config["config"].get("debugOutputToFile", False)
        self.TWCID = TWCID
        self.subtractChargerLoad = config["config"].get("subtractChargerLoad", False)
        self.treatGenerationAsGridDelivery = config["config"].get(
            "treatGenerationAsGridDelivery", False
        )
        # Instance-level mutable state (class-level definitions are defaults only)
        self.modules = {}
        self.slaveTWCRoundRobin = []
        self.slaveTWCs = {}
        self.stats = {"moduleDispatch": {}, "moduleFailures": {}, "moduleSuccess": {}}
        self.backgroundTasksQueue = queue.PriorityQueue()
        self.backgroundTasksCmds = {}
        self.backgroundTasksActive = {}
        self.backgroundTasksLock = threading.Lock()
        self.backgroundTasksDelayed = []
        self.backgroundTaskSequence = 0
        self.urgentStopQueue = queue.Queue()
        self.urgentStopTasks = {}
        self.chargingPriorityLock = threading.RLock()
        self.chargingPriorityHolds = {}
        self.chargingPriorityReleases = {}
        self.chargingPriorityRevoked = set()
        self.chargingPriorityDispatch = threading.local()
        self.chargingPrioritySelected = None
        self.chargeLimitLock = threading.Lock()
        self.stopTimeout = datetime.max
        self.lastChargeLimitApplied = 0
        self.settings = {
            "chargeNowAmps": 0,
            "chargeStopMode": "1",
            "chargeNowTimeEnd": 0,
            "homeLat": 10000,
            "homeLon": 10000,
            "hourResumeTrackGreenEnergy": -1,
            "kWhDelivered": 119,
            "nonScheduledAmpsMax": 0,
            "respondToSlaves": 1,
            "scheduledAmpsDaysBitmap": 0x7F,
            "scheduledAmpsEndHour": -1,
            "scheduledAmpsMax": 0,
            "scheduledAmpsStartHour": -1,
            "sendServerTime": 0,
        }
        self.shutdownRequested = False
        self.shutdownRequestedAt = 0
        self.shutdownZeroSince = None
        self.advanceHistorySnap()
        if config["config"].get("maxAmpsAllowedFromGrid", None) is None:
            self.setLimitAmpsToDivideAmongSlaves(
                self.config["config"]["wiringMaxAmpsAllTWCs"]
            )

        # Register ourself as a module, allows lookups via the Module architecture
        self.registerModule({"name": "master", "ref": self, "type": "Master"})

        # Register the Gen2TWCs EVSEController so power distribution can
        # discover RS485 slaves through the unified EVSEController interface
        self.registerModule(
            {"name": "Gen2TWCs", "ref": Gen2TWCs(self), "type": "EVSEController"}
        )

    def addkWhDelivered(self, kWh):
        self.settings["kWhDelivered"] = self.settings.get("kWhDelivered", 0) + kWh

    def addSlaveTWC(self, slaveTWC):
        # Adds the Slave TWC to the Round Robin list
        return self.slaveTWCRoundRobin.append(slaveTWC)

    def advanceHistorySnap(self):
        try:
            futureSnap = datetime.now().astimezone() + timedelta(minutes=5)
            self.nextHistorySnap = futureSnap.replace(
                minute=math.floor(futureSnap.minute / 5) * 5, second=0, microsecond=0
            )
        except ValueError as e:
            logger.debug("Exception in advanceHistorySnap: " + str(e))

    def calculateModulePriority(self, type, name):
        # Currently implements a static priority for Vehicle modules, can be dynamic in future
        if type == "Vehicle":
            if name == "TeslaBLE":
                return 20
            if name == "TeslaAPI":
                return 10
        else:
            return 0

    def setChargingPriority(self, vin):
        if not isinstance(vin, str) or (vin != "equal" and vin not in self.settings.get("Vehicles", {})):
            raise ValueError("Unknown charging priority")
        with self.chargingPriorityLock:
            if self.settings.get("chargingPriorityVIN") == vin:
                return
            self.settings["chargingPriorityVIN"] = vin
            self.getBackgroundTasksLock()
            try:
                for key, task in list(self.urgentStopTasks.items()):
                    if task.get("priorityOwned"):
                        del self.urgentStopTasks[key]
            finally:
                self.releaseBackgroundTasksLock()
            self.chargingPriorityHolds.clear()
            self.chargingPriorityReleases.clear()
            self.chargingPriorityRevoked.clear()
        self.queue_background_task({"cmd": "saveSettings"})

    def priorityStopDispatchAllowed(self, vin):
        task = getattr(self.chargingPriorityDispatch, "task", None)
        if task is None or not task.get("priorityOwned"):
            return True
        self.updateChargingPriority()
        with self.chargingPriorityLock:
            state = self.chargingPriorityHolds.get(vin)
            return state is not None and state["task"] is task



    def updateChargingPriority(self):
        """Allocate by live consumption only; scheduling guards starts elsewhere."""
        priority = self.settings.get("chargingPriorityVIN", "equal")
        now = time.monotonic()
        with self.chargingPriorityLock:
            slaves = [s for s in self.getSlaveTWCs()
                      if s._electrical_offer_eligible()
                      and s._vehicle_identity_verified_for_api_control()
                      and s.chargingMeasurementVIN == s.currentVIN]
            preferred = next((s for s in slaves
                              if s.currentVIN == priority and s.reportedAmpsActual >= 1), None)
            self.chargingPrioritySelected = preferred.currentVIN if preferred else None
            held = {s.currentVIN: s for s in slaves
                    if preferred is not None and s is not preferred}
            for vin in list(self.chargingPriorityHolds):
                if vin not in held:
                    state = self.chargingPriorityHolds.pop(vin)
                    self.getBackgroundTasksLock()
                    try:
                        if self.urgentStopTasks.get(vin) is state["task"]:
                            self.urgentStopTasks.pop(vin, None)
                    finally:
                        self.releaseBackgroundTasksLock()
                    if state.get("stopped") is not None:
                        self.chargingPriorityReleases[vin] = {
                            "at": now, "retryAt": now, "attempts": 0,
                        }
            for vin, slave in held.items():
                state = self.chargingPriorityHolds.get(vin)
                identity = (bytes(slave.TWCID), slave.vehicleIdentityVerified,
                            slave.vehicleIdentityEpoch)
                if state is None or state["identity"] != identity:
                    state = {"identity": identity, "slave": slave, "task": None,
                             "stopped": None, "zeroSince": None, "proven": False,
                             "retryAt": 0, "sample": None}
                    self.chargingPriorityHolds[vin] = state
                state["sample"] = slave.chargingHeartbeatMonotonic
                # Idle cars consume nothing: no stop/readback or reserved amps.
                # Stop only a lower-priority car actually competing for power.
                if slave.reportedAmpsActual >= 1 and now >= state["retryAt"] and not self.isVehicleStopPending(vin):
                    self.delete_background_task_by_key({"cmd": "setChargeRate", "vin": vin})
                    self.delete_background_task({"cmd": "charge", "charge": True, "vin": vin})
                    self.queueUrgentStop(vin, priorityOwned=True)
                    state["task"] = self.urgentStopTasks.get(vin)
                    state["retryAt"] = now + 30
            # A priority stop is not a permanent stop. Once the preferred car is
            # idle and the held car's own managed window is still open, resume it.
            for vin, state in list(self.chargingPriorityReleases.items()):
                if state["attempts"] >= 3 or now - state["at"] > 900:
                    self.chargingPriorityReleases.pop(vin, None)
                    continue
                if preferred is not None or now < state["retryAt"] or self.isVehicleStopPending(vin):
                    continue
                slave = next((s for s in slaves if s.currentVIN == vin), None)
                if slave is None or slave.reportedAmpsActual >= 1:
                    self.chargingPriorityReleases.pop(vin, None)
                    continue
                vehicle_settings = self.settings.get("Vehicles", {}).get(vin, {})
                if vehicle_settings.get("managedChargeSchedulesUnconfirmed", False):
                    state["retryAt"] = now + 30
                    continue
                vehicle = self.getModuleByName("VehiclePriority")
                if vehicle is None or vehicle._activeManagedWindow(vin) is None:
                    self.chargingPriorityReleases.pop(vin, None)
                    continue
                self.queue_background_task({"cmd": "charge", "charge": True, "vin": vin})
                state["attempts"] += 1
                state["retryAt"] = now + 60

    def chargingPriorityStopResult(self, task, success):
        with self.chargingPriorityLock:
            state = self.chargingPriorityHolds.get(task.get("vin"))
            if success:
                self.chargingPriorityRevoked.discard(task.get("vin"))
            if state is not None and state["task"] is task:
                state["stopped"] = time.monotonic() if success else None
                state["zeroSince"] = None
                state["proven"] = False

    def chargingPriorityBlocksStart(self, vin=None):
        self.updateChargingPriority()
        with self.chargingPriorityLock:
            return bool(self.chargingPriorityHolds or self.chargingPriorityRevoked) if vin is None else (
                vin in self.chargingPriorityHolds or vin in self.chargingPriorityRevoked)

    def chargingPriorityReservation(self, slave):
        # Live consumption, never an idle pilot or an unused offer, reduces
        # another charging car's available electrical headroom.
        return max(0, slave.reportedAmpsActual)

    def chargingPriorityTarget(self, slave, requested):
        self.updateChargingPriority()
        with self.chargingPriorityLock:
            if (slave.currentVIN in self.chargingPriorityHolds
                    or slave.currentVIN in self.chargingPriorityRevoked):
                return 0
            active = [s for s in self.getSlaveTWCs()
                      if s._electrical_offer_eligible() and s.reportedAmpsActual >= 1
                      and s.currentVIN not in self.chargingPriorityHolds]
            if slave in active:
                return self.getMaxAmpsToDivideAmongSlaves() / len(active)
            return requested

    def getChargingPriorityStatus(self):
        self.updateChargingPriority()
        with self.chargingPriorityLock:
            vehicle = self.getModuleByName("VehiclePriority")
            preferred = next((s for s in self.getSlaveTWCs()
                              if s.currentVIN == self.settings.get("chargingPriorityVIN")), None)
            eligible = bool(preferred is not None and preferred._electrical_offer_eligible()
                            and preferred.reportedAmpsActual >= 1)
            return {"vin": self.settings.get("chargingPriorityVIN", "equal"),
                    "mode": "equal" if self.settings.get("chargingPriorityVIN", "equal") == "equal" else "exclusive",
                    "selectedVIN": self.chargingPrioritySelected,
                    "eligible": eligible,
                    "eligibilityReason": "actively_charging" if eligible else "idle_or_unverified",
                    "held": {
                vin: {"stopSucceeded": state["stopped"] is not None,
                      "stopPending": self.isVehicleStopPending(vin),
                      "zeroConfirmed": state["proven"],
                      "currentAmps": state["slave"].reportedAmpsActual,
                      "heartbeatAge": max(0, time.monotonic() - state["sample"])
                      if state["sample"] is not None else None,
                      "zeroSeconds": max(0, (state["sample"] or 0) - state["zeroSince"])
                      if state["zeroSince"] is not None else 0}
                for vin, state in self.chargingPriorityHolds.items()}}

    def cancelStopCarsCharging(self, vin=None):
        if self.chargingPriorityBlocksStart(vin):
            return
        self.delete_background_task({"cmd": "charge", "charge": False, "vin": vin})
        self.cancelVehicleStop(vin)

    def checkForUpdates(self):
        # This function is used by the Web UI and later on will be used by the console to detect TWCManager Updates
        # It runs a maximum of once per hour, and queries the current PyPi package version vs the current version
        # If they match, it returns false. If there's a different version available, we alert the user
        if time.time() > self.lastUpdateCheck + (60 * 60):
            self.lastUpdateCheck = time.time()

            # Fetch the JSON data from PyPi for our package
            url = "https://pypi.org/pypi/twcmanager/json"
            req = None
            pkgInfo = None

            try:
                req = requests.get(url)
                logger.log(logging.INFO8, "Requesting PyPi package info " + str(req))
                pkgInfo = json.loads(req.text)
            except requests.exceptions.RequestException:
                logger.info("Failed to fetch package details: " + url)
                if req:
                    logger.log(logging.INFO6, "Response: " + req.text)
                pass
            except json.decoder.JSONDecodeError:
                logger.info("Could not parse JSON result from " + url)
                logger.log(logging.INFO6, "Response: " + req.text)
                pass

            if pkgInfo and pkgInfo.get("info", {}).get("version", None):
                if pkgInfo["info"]["version"] != self.version:
                    # Versions don't match. Let's make sure the new one really is newer
                    current_arr = [int(v) for v in self.version.split(".")]
                    avail_arr = [int(v) for v in pkgInfo["info"]["version"].split(".")]
                    for i in range(max(len(current_arr), len(avail_arr))):
                        v1 = current_arr[i] if i < len(current_arr) else 0
                        v2 = avail_arr[i] if i < len(avail_arr) else 0

                        # If any element of current version in order from first to last is lower than available version,
                        # advertise newer version
                        if v1 < v2:
                            self.updateVersion = pkgInfo["info"]["version"]
                            break

                        # If current version is greater than available version, do not advertise newer version
                        if v1 > v2:
                            break

        return self.updateVersion

    def checkModuleCapability(self, type, capability):
        # For modules which advertise capabilities, scan all loaded modules of a certain type and
        # report on if any of those modules advertise the reported capability
        match = False

        for module in self.getModulesByType(type):
            if module["ref"].getCapabilities(capability):
                match = True

        return match

    def checkScheduledCharging(self):
        # Check if we're within the hours we must use scheduledAmpsMax instead
        # of nonScheduledAmpsMax
        blnUseScheduledAmps = 0
        ltNow = time.localtime()
        hourNow = ltNow.tm_hour + (ltNow.tm_min / 60)
        timeSettings = self.getScheduledAmpsTimeFlex()
        startHour = timeSettings[0]
        endHour = timeSettings[1]
        daysBitmap = timeSettings[2]

        if (
            self.getScheduledAmpsMax() > 0
            and startHour > -1
            and endHour > -1
            and daysBitmap > 0
        ):
            if startHour > endHour:
                # We have a time like 8am to 7am which we must interpret as the
                # 23-hour period after 8am or before 7am. Since this case always
                # crosses midnight, we only ensure that scheduledAmpsDaysBitmap
                # is set for the day the period starts on. For example, if
                # scheduledAmpsDaysBitmap says only schedule on Monday, 8am to
                # 7am, we apply scheduledAmpsMax from Monday at 8am to Monday at
                # 11:59pm, and on Tuesday at 12am to Tuesday at 6:59am.
                yesterday = ltNow.tm_wday - 1
                if yesterday < 0:
                    yesterday += 7
                if (hourNow >= startHour and (daysBitmap & (1 << ltNow.tm_wday))) or (
                    hourNow < endHour and (daysBitmap & (1 << yesterday))
                ):
                    blnUseScheduledAmps = 1
            else:
                # We have a time like 7am to 8am which we must interpret as the
                # 1-hour period between 7am and 8am.
                hourNow = ltNow.tm_hour + (ltNow.tm_min / 60)
                if (
                    hourNow >= startHour
                    and hourNow < endHour
                    and (daysBitmap & (1 << ltNow.tm_wday))
                ):
                    blnUseScheduledAmps = 1
        return blnUseScheduledAmps

    def checkVINEntitlement(self, subTWC):
        # When provided with the TWC that has had the VIN reported for a vehicle
        # we check the policy for charging and determine if it is allowed or not

        if not subTWC.currentVIN:
            # No VIN supplied. We can't make any decision other than allow
            return 1

        if str(self.settings.get("chargeAuthorizationMode", "1")) == "1":
            # In this mode, we allow all vehicles to charge unless they
            # are explicitly banned from charging
            if (
                subTWC.currentVIN
                in self.settings["VehicleGroups"]["Deny Charging"]["Members"]
            ):
                return 0
            else:
                return 1

        elif str(self.settings.get("chargeAuthorizationMode", "1")) == "2":
            # In this mode, vehicles may only charge if they are listed
            # in the Allowed VINs list
            if (
                subTWC.currentVIN
                in self.settings["VehicleGroups"]["Allow Charging"]["Members"]
            ):
                return 1
            else:
                return 0

    def convertAmpsToWatts(self, amps):
        voltage, phases = self.getVoltageMeasurement()
        return phases * voltage * amps

    def convertWattsToAmps(self, watts):
        voltage, phases = self.getVoltageMeasurement()
        return watts / (phases * voltage)

    def countSlaveTWC(self):
        return int(len(self.slaveTWCRoundRobin))

    @staticmethod
    def _background_task_key(task):
        if task["cmd"] in ("charge", "setChargeRate") and task.get("vin"):
            return (task["cmd"], task["vin"])
        return task["cmd"]

    @staticmethod
    def _background_task_priority(task):
        if task["cmd"] == "charge" and task.get("charge") is False:
            return 0
        return 10

    def delete_background_task(self, task):
        key = self._background_task_key(task)
        self.getBackgroundTasksLock()
        try:
            if self.backgroundTasksCmds.get(key) == task:
                del self.backgroundTasksCmds[key]
        finally:
            self.releaseBackgroundTasksLock()

    def delete_background_task_by_key(self, task):
        key = self._background_task_key(task)
        self.getBackgroundTasksLock()
        try:
            self.backgroundTasksCmds.pop(key, None)
        finally:
            self.releaseBackgroundTasksLock()

    def doneBackgroundTask(self, task):
        key = self._background_task_key(task)
        self.getBackgroundTasksLock()
        try:
            if self.backgroundTasksActive.get(key) is task:
                del self.backgroundTasksActive[key]
        finally:
            self.releaseBackgroundTasksLock()

        # task_done() must be called to let the queue know the task is finished.
        self.backgroundTasksQueue.task_done()

    def getAllowedFlex(self):
        return self.allowed_flex

    def getBackgroundTask(self):
        while True:
            # Insert any delayed tasks
            while (
                self.backgroundTasksDelayed
                and self.backgroundTasksDelayed[0][0] <= datetime.now()
            ):
                self.queue_background_task(self.backgroundTasksDelayed.pop(0)[1])

            try:
                _priority, _sequence, task = self.backgroundTasksQueue.get(timeout=30)
            except queue.Empty:
                continue

            key = self._background_task_key(task)
            self.getBackgroundTasksLock()
            try:
                if self.backgroundTasksCmds.get(key) is task:
                    del self.backgroundTasksCmds[key]
                    self.backgroundTasksActive[key] = task
                    return task
            finally:
                self.releaseBackgroundTasksLock()

            # A queued task can be superseded or cancelled before execution.
            self.backgroundTasksQueue.task_done()

    @staticmethod
    def _urgent_stop_key(vin):
        return vin or "*"

    def queueUrgentStop(self, vin=None, priorityOwned=False, reason=None):
        key = self._urgent_stop_key(vin)
        task = {"cmd": "charge", "charge": False, "vin": vin}
        if priorityOwned:
            task["priorityOwned"] = True
        if reason:
            task["reason"] = reason
        self.getBackgroundTasksLock()
        try:
            existing = self.urgentStopTasks.get(key)
            if existing is not None:
                if not priorityOwned:
                    existing.pop("priorityOwned", None)
                if reason and not existing.get("reason"):
                    existing["reason"] = reason
                return
            self.urgentStopTasks[key] = task
        finally:
            self.releaseBackgroundTasksLock()
        self.urgentStopQueue.put(task)

    def getUrgentStop(self):
        while True:
            task = self.urgentStopQueue.get()
            key = self._urgent_stop_key(task.get("vin"))
            if task.get("priorityOwned"):
                self.updateChargingPriority()
            self.getBackgroundTasksLock()
            try:
                current = self.urgentStopTasks.get(key) is task
            finally:
                self.releaseBackgroundTasksLock()
            if current:
                return task
            self.urgentStopQueue.task_done()

    def doneUrgentStop(self, task):
        key = self._urgent_stop_key(task.get("vin"))
        self.getBackgroundTasksLock()
        try:
            if self.urgentStopTasks.get(key) is task:
                del self.urgentStopTasks[key]
        finally:
            self.releaseBackgroundTasksLock()
        self.urgentStopQueue.task_done()

    def isVehicleStopPending(self, vin=None):
        key = self._urgent_stop_key(vin)
        self.getBackgroundTasksLock()
        try:
            return "*" in self.urgentStopTasks or key in self.urgentStopTasks
        finally:
            self.releaseBackgroundTasksLock()

    def cancelVehicleStop(self, vin=None, reason=None):
        key = self._urgent_stop_key(vin)
        if self.chargingPriorityBlocksStart(vin):
            return
        self.getBackgroundTasksLock()
        try:
            for task_key in (key, "*"):
                task = self.urgentStopTasks.get(task_key)
                if task is None:
                    continue
                if task.get("reason") in ("schedule", "manual") and reason not in (
                    "schedule",
                    "manual",
                ):
                    continue
                self.urgentStopTasks.pop(task_key, None)
        finally:
            self.releaseBackgroundTasksLock()

    def cancelScheduleStop(self, vin=None):
        key = self._urgent_stop_key(vin)
        self.getBackgroundTasksLock()
        try:
            task = self.urgentStopTasks.get(key)
            if task is not None and task.get("reason") == "schedule":
                self.urgentStopTasks.pop(key, None)
        finally:
            self.releaseBackgroundTasksLock()

    def getBackgroundTasksLock(self):
        self.backgroundTasksLock.acquire()

    def getChargeNowAmps(self):
        # Returns the currently configured Charge Now Amps setting
        chargenow = int(self.settings.get("chargeNowAmps", 0))
        if chargenow > 0:
            return chargenow
        else:
            return 0

    def getConsumptionOffset(self):
        # Start by reading the offset value from config, if it exists
        # This is a legacy value but it doesn't hurt to keep it
        offset = self.convertAmpsToWatts(
            self.config["config"].get("greenEnergyAmpsOffset", 0)
        )

        # Iterate through the offsets listed in settings
        for offsetName in self.settings.get("consumptionOffset", {}).keys():
            if self.settings["consumptionOffset"][offsetName]["unit"] == "W":
                offset += self.settings["consumptionOffset"][offsetName]["value"]
            else:
                offset += self.convertAmpsToWatts(
                    self.settings["consumptionOffset"][offsetName]["value"]
                )
        return offset

    def getHourResumeTrackGreenEnergy(self):
        return self.settings.get("hourResumeTrackGreenEnergy", -1)

    def getMasterTWCID(self):
        # This is called when TWCManager is in Slave mode, to track the
        # master's TWCID
        return self.masterTWCID

    def getkWhDelivered(self):
        return self.settings["kWhDelivered"]

    def getMaxAmpsToDivideAmongSlaves(self):
        if self.shutdownRequested:
            return 0
        if self.maxAmpsToDivideAmongSlaves > self.limitAmpsToDivideAmongSlaves:
            return self.limitAmpsToDivideAmongSlaves
        elif self.maxAmpsToDivideAmongSlaves > 0:
            return self.maxAmpsToDivideAmongSlaves
        else:
            return 0

    def beginGracefulShutdown(self):
        if self.shutdownRequested:
            return
        self.shutdownRequested = True
        self.shutdownRequestedAt = time.time()
        self.shutdownZeroSince = None
        logger.info(
            "Graceful shutdown requested; reducing chargers to a safe handoff level."
        )

    def isShuttingDown(self):
        return self.shutdownRequested

    def gracefulShutdownComplete(self, now=None, timeout=45, settleTime=2):
        if not self.shutdownRequested:
            return False

        now = time.time() if now is None else now
        if now - self.shutdownRequestedAt >= timeout:
            logger.warning("Graceful shutdown timed out after %ss.", timeout)
            return True

        slaves = self.getSlaveTWCs()
        if not slaves:
            return True

        handoffReady = all(
            slave.reportedAmpsActual < 1.0
            or (
                slave.lastAmpsOffered == 0
                and slave.reportedAmpsMax <= slave.minAmpsTWCSupports
                and slave.reportedAmpsActual <= slave.minAmpsTWCSupports + 1
            )
            for slave in slaves
        )
        if not handoffReady:
            self.shutdownZeroSince = None
            return False

        if self.shutdownZeroSince is None:
            self.shutdownZeroSince = now
            return False

        return now - self.shutdownZeroSince >= settleTime

    def getModuleByName(self, name):
        module = self.modules.get(name)
        if not module:
            return None

        ref = module.get("ref")

        enabled_fn = getattr(ref, "enabled", None)

        if callable(enabled_fn):
            if not enabled_fn():
                return None

        # If no enabled() method, assume module is usable
        return ref

    def getModuleByPriority(self, type, priority):
        # Takes a priority, finds the next lowest priority module
        # Returns this module and associated priority

        modules_matched = self.getModulesByType(type)
        high_pri = 0
        high_ref = None
        high_name = ""

        for module in modules_matched:
            if (
                module["priority"]
                and module["priority"] < priority
                and module["priority"] > high_pri
            ):
                high_pri = module["priority"]
                high_ref = module["ref"]
                high_name = module["name"]

        self.stats["moduleDispatch"][high_name] = (
            self.stats["moduleDispatch"].get(high_name, 0) + 1
        )
        return high_name, high_ref, high_pri

    def getModulesByType(self, type):
        matched = []
        for module in self.modules:
            modinfo = self.modules[module]
            if modinfo["type"] == type:
                matched.append(
                    {
                        "name": module,
                        "ref": modinfo["ref"],
                        "priority": modinfo["priority"],
                    }
                )
        return matched

    def getAllEVSEs(self) -> list:
        """Return all EVSEInstance objects from every registered EVSEController."""
        evses = []
        for module in self.getModulesByType("EVSEController"):
            evses.extend(module["ref"].allEVSEs)
        return evses

    def getDedupedEVSEs(self) -> list:
        """Return EVSEInstances deduplicated by VIN.

        When the same vehicle appears in multiple controllers (e.g. plugged into
        a Gen2 TWC *and* accessible via the Tesla API), a MergedEVSE proxy is
        returned in place of the individual instances so the power distribution
        loop allocates power to the vehicle exactly once.
        """
        from TWCManager.EVSEInstance.MergedEVSE import MergedEVSE

        all_evses = self.getAllEVSEs()
        by_vin: dict = {}
        no_vin: list = []

        for evse in all_evses:
            vin = evse.currentVIN
            if vin:
                by_vin.setdefault(vin, []).append(evse)
            else:
                no_vin.append(evse)

        result = []
        for evses in by_vin.values():
            local = [evse for evse in evses if evse.isLocal]
            if len(local) > 1:
                # Conflicting VIN claims do not make two electrical loads one.
                # Leave each physical connector accounted for; an API view
                # cannot safely choose which connector it represents.
                result.extend(local)
            elif len(evses) == 1:
                result.append(evses[0])
            else:
                result.append(MergedEVSE(self, *evses))
        result.extend(no_vin)
        return result

    def distributeEVSEPower(self) -> None:
        """Centralized watt-based power distribution across all EVSE types.

        Replaces the per-slave fair-share amps calculation in send_master_heartbeat
        with a controller-agnostic algorithm that treats Gen2 TWC devices and
        Tesla API vehicles uniformly.  After this method runs:
        - Gen2TWC._evseTargetAmps is set; the RS485 heartbeat then sends it.
        - TeslaAPIEVSE.setTargetPower() has been called (→ setChargeRate API call).

        Only runs when a controller other than Gen2TWCs is registered. Pure Gen2
        deployments use the per-slave heartbeat distribution instead.

        Ported from ngardiner/TWCManager#483 (MikeBishop).
        """
        controllers = self.getModulesByType("EVSEController")
        if not controllers:
            return

        # Keep pure Gen2 deployments on the per-slave heartbeat distributor.
        non_gen2 = [c for c in controllers if c["name"] != "Gen2TWCs"]
        if not non_gen2:
            return

        evses = self.getDedupedEVSEs()
        # A Gen2 site's shared allowance belongs to its physical connectors.
        # An API-only vehicle at home is not proof of a plugged-in load.
        if any(c["name"] == "Gen2TWCs" for c in controllers):
            evses = [e for e in evses if e.isLocal]
        self.updateChargingPriority()
        wants_power = [e for e in evses if e.wantsToCharge and not e.isReadOnly
                       and e.currentVIN not in self.chargingPriorityHolds]
        # Unknown Gen2 connectors receive only leftover minimum capacity, never
        # a fair-share slice ahead of a physically known-present car.
        discovery = []
        for evse in wants_power:
            views = getattr(evse, "evses", None)
            local = [e for e in views if isinstance(e, TWCSlave)] if isinstance(views, list) else (
                [evse] if isinstance(evse, TWCSlave) else []
            )
            if local and not any(e._vehicle_present_for_api_control() for e in local):
                discovery.append(evse)

        if not wants_power:
            for evse in evses:
                if not evse.isReadOnly:
                    evse.setTargetPower(0)
            return

        # Total watts available from EMS/policy
        cfg = self.config["config"]
        voltage = cfg.get("defaultVoltage", 240)
        phases = cfg.get("numberOfPhases", 1)
        available_watts = self.getMaxAmpsToDivideAmongSlaves() * voltage * phases

        # Select a feasible set before dividing capacity. Dividing among every
        # requester first can strand all cars below their minimum, or let the
        # last car take capacity ahead of the existing stable priority order.
        controller_budgets = {
            mod["name"]: max(0, mod["ref"].maxPower) for mod in controllers
        }
        remaining_watts = max(0, available_watts)
        selection_watts = remaining_watts
        selection_budgets = controller_budgets.copy()
        selected = []
        minimum_watts = 0
        controller_minima = {name: 0 for name in controller_budgets}
        controller_counts = {name: 0 for name in controller_budgets}
        pending = sorted(
            (e for e in wants_power if e not in discovery),
            key=lambda e: (e.currentVIN != self.chargingPrioritySelected, e.maxPower)
        )
        for evse in pending:
            minimum = evse.minPower
            maximum = evse.maxPower
            memberships = [name for name in evse.controllers if name in controller_budgets]
            if (
                maximum < minimum
                or selection_watts < minimum
                or any(selection_budgets[name] < minimum for name in memberships)
            ):
                evse.setTargetPower(0)
                continue
            selected.append((evse, minimum, maximum, memberships))
            selection_watts -= minimum
            minimum_watts += minimum
            for name in memberships:
                selection_budgets[name] -= minimum
                controller_minima[name] += minimum
                controller_counts[name] += 1

        # Share the remaining capacity, but preserve every selected car's
        # minimum in both the site budget and each controller it belongs to.
        for index, (evse, minimum, maximum, memberships) in enumerate(selected):
            minimum_watts -= minimum
            offer = min(
                maximum,
                max(minimum, remaining_watts / (len(selected) - index)),
                remaining_watts - minimum_watts,
            )
            for name in memberships:
                controller_minima[name] -= minimum
                offer = min(
                    offer,
                    max(minimum, controller_budgets[name] / controller_counts[name]),
                    controller_budgets[name] - controller_minima[name],
                )
            evse.setTargetPower(offer)
            remaining_watts -= offer
            for name in memberships:
                controller_budgets[name] -= offer
                controller_counts[name] -= 1

        # Discovery never reduces a known-present car's allocation. It gets
        # only a complete minimum from capacity left after the fair shares.
        for evse in discovery:
            minimum = evse.minPower
            offer = min(remaining_watts, minimum, evse.maxPower)
            for name in evse.controllers:
                if name in controller_budgets:
                    offer = min(offer, controller_budgets[name])
            if offer < minimum:
                offer = 0
            evse.setTargetPower(offer)
            remaining_watts -= offer
            for name in evse.controllers:
                if name in controller_budgets:
                    controller_budgets[name] -= offer

        # Zero out EVSEs that don't want power
        for evse in evses:
            if evse not in wants_power and not evse.isReadOnly:
                evse.setTargetPower(0)

    def getInterfaceModule(self):
        return self.getModulesByType("Interface")[0]["ref"]

    def getScheduledAmpsDaysBitmap(self):
        return self.settings.get("scheduledAmpsDaysBitmap", 0x7F)

    def getScheduledAmpsBatterySize(self):
        return self.settings.get("scheduledAmpsBatterySize", 100)

    def getNonScheduledAmpsMax(self):
        nschedamps = int(self.settings.get("nonScheduledAmpsMax", 0))
        if nschedamps > 0:
            return nschedamps
        else:
            return 0

    def getSendServerTime(self):
        sendservertime = int(self.settings.get("sendServerTime", 0))
        if sendservertime > 0:
            return 1
        else:
            return 0

    def getScheduledAmpsMax(self):
        schedamps = int(self.settings.get("scheduledAmpsMax", 0))
        if schedamps > 0:
            return schedamps
        else:
            return 0

    def getScheduledAmpsStartHour(self):
        return int(self.settings.get("scheduledAmpsStartHour", -1))

    def getScheduledAmpsTimeFlex(self):
        startHour = self.getScheduledAmpsStartHour()
        days = self.getScheduledAmpsDaysBitmap()
        if (
            startHour >= 0
            and self.getScheduledAmpsFlexStart()
            and self.countSlaveTWC() == 1
        ):
            # Try to charge at the end of the scheduled time
            slave = next(iter(self.slaveTWCs.values()))
            vehicle = slave.getLastVehicle()
            if vehicle != None:
                amps = self.getScheduledAmpsMax()
                watts = self.convertAmpsToWatts(amps) * self.getRealPowerFactor(amps)
                hoursForFullCharge = self.getScheduledAmpsBatterySize() / (watts / 1000)
                realChargeFactor = (vehicle.chargeLimit - vehicle.batteryLevel) / 100
                # calculating startHour with a max Battery size - so it starts charging and then it has the time
                startHour = round(
                    self.getScheduledAmpsEndHour()
                    - (hoursForFullCharge * realChargeFactor),
                    2,
                )
                # Always starting a quarter of a hour earlier
                startHour -= 0.25
                # adding half an hour if battery should be charged over 98%
                if vehicle.chargeLimit >= 98:
                    startHour -= 0.5
                if startHour < 0:
                    startHour = startHour + 24
                # if startHour is smaller than the intial startHour, then it should begin beginn charging a day later
                # (if starting usually at 9pm and it calculates to start at 4am - it's already the next day)
                if startHour < self.getScheduledAmpsDaysBitmap():
                    days = self.rotl(days, 7)
        return (startHour, self.getScheduledAmpsEndHour(), days)

    def getScheduledAmpsEndHour(self):
        return self.settings.get("scheduledAmpsEndHour", -1)

    def getScheduledAmpsFlexStart(self):
        return int(self.settings.get("scheduledAmpsFlexStart", False))

    def getSlaveLifetimekWh(self):
        # This function is called from a Scheduled Task
        # If it's been at least 1 minute, then query all known Slave TWCs
        # to determine their lifetime kWh and per-phase voltages
        now = time.time()
        if now >= self.lastkWhPoll + 60:
            for slaveTWC in self.getSlaveTWCs():
                self.getInterfaceModule().send(
                    bytearray(b"\xfb\xeb")
                    + self.TWCID
                    + slaveTWC.TWCID
                    + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
                )
            self.lastkWhPoll = now

    def getSlaveSign(self):
        return self.slaveSign

    def getMasterSign(self):
        return self.masterSign

    def getStatus(self):
        chargerLoad = float(self.getChargerLoad())
        data = {
            "carsCharging": self.num_cars_charging_now(),
            "chargerLoadWatts": "%.2f" % chargerLoad,
            "chargerLoadAmps": ("%.2f" % self.convertWattsToAmps(chargerLoad),),
            "currentPolicy": str(self.getModuleByName("Policy").active_policy),
            "maxAmpsToDivideAmongSlaves": "%.2f"
            % float(self.getMaxAmpsToDivideAmongSlaves()),
        }
        data["chargingPriority"] = self.getChargingPriorityStatus()
        if self.settings.get("sendServerTime", "0") == 1:
            data["currentServerTime"] = datetime.now().strftime(
                "%Y-%m-%d, %H:%M&nbsp;|&nbsp;"
            )
        consumption = float(self.getConsumption())
        if consumption:
            data["consumptionAmps"] = ("%.2f" % self.convertWattsToAmps(consumption),)
            data["consumptionWatts"] = "%.2f" % consumption
        else:
            data["consumptionAmps"] = "%.2f" % 0
            data["consumptionWatts"] = "%.2f" % 0
        generation = float(self.getGeneration())
        if generation:
            data["generationAmps"] = ("%.2f" % self.convertWattsToAmps(generation),)
            data["generationWatts"] = "%.2f" % generation
        else:
            data["generationAmps"] = "%.2f" % 0
            data["generationWatts"] = "%.2f" % 0
        if self.getModuleByName("Policy").policyIsGreen():
            data["isGreenPolicy"] = "Yes"
        else:
            data["isGreenPolicy"] = "No"

        data["scheduledChargingStartHour"] = self.getScheduledAmpsStartHour()
        data["scheduledChargingFlexStart"] = self.getScheduledAmpsTimeFlex()[0]
        data["scheduledChargingEndHour"] = self.getScheduledAmpsEndHour()
        scheduledChargingDays = self.getScheduledAmpsDaysBitmap()
        scheduledFlexTime = self.getScheduledAmpsTimeFlex()

        data["ScheduledCharging"] = {
            "enabled": data["scheduledChargingStartHour"] >= 0
            and data["scheduledChargingEndHour"] >= 0
            and scheduledChargingDays > 0
            and self.getScheduledAmpsMax() > 0,
            "amps": self.getScheduledAmpsMax(),
            "startingMinute": (
                int(data["scheduledChargingStartHour"] * 60)
                if data["scheduledChargingStartHour"] >= 0
                else -1
            ),
            "endingMinute": (
                int(data["scheduledChargingEndHour"] * 60)
                if data["scheduledChargingEndHour"] >= 0
                else -1
            ),
            "monday": (scheduledChargingDays & 1) == 1,
            "tuesday": (scheduledChargingDays & 2) == 2,
            "wednesday": (scheduledChargingDays & 4) == 4,
            "thursday": (scheduledChargingDays & 8) == 8,
            "friday": (scheduledChargingDays & 16) == 16,
            "saturday": (scheduledChargingDays & 32) == 32,
            "sunday": (scheduledChargingDays & 64) == 64,
            "flexStartEnabled": self.getScheduledAmpsFlexStart(),
            "flexStartingMinute": (
                int(scheduledFlexTime[0] * 60) if scheduledFlexTime[0] >= 0 else -1
            ),
            "flexEndingMinute": (
                int(scheduledFlexTime[1] * 60) if scheduledFlexTime[1] >= 0 else -1
            ),
            "flexMonday": (scheduledFlexTime[2] & 1) == 1,
            "flexTuesday": (scheduledFlexTime[2] & 2) == 2,
            "flexWednesday": (scheduledFlexTime[2] & 4) == 4,
            "flexThursday": (scheduledFlexTime[2] & 8) == 8,
            "flexFriday": (scheduledFlexTime[2] & 16) == 16,
            "flexSaturday": (scheduledFlexTime[2] & 32) == 32,
            "flexSunday": (scheduledFlexTime[2] & 64) == 64,
            "flexBatterySize": self.getScheduledAmpsBatterySize(),
        }
        if self.settings["chargeNowTimeEnd"] > 0:
            chargingEndDTM = datetime.fromtimestamp(self.settings["chargeNowTimeEnd"])
            if chargingEndDTM > datetime.now():
                diff = chargingEndDTM - datetime.now()
                diffMinutes = int(round(diff.total_seconds() / 60))
                data["chargeNowTimeEnd"] = datetime.timestamp(chargingEndDTM)
        if self.settings["chargeNowAmps"] > 0:
            data["chargeNowAmps"] = self.settings["chargeNowAmps"]
        return data

    def getSpikeAmps(self):
        return self.spikeAmpsToCancel6ALimit

    def getTimeLastTx(self):
        return self.getInterfaceModule().timeLastTx

    def getTWCbyVIN(self, vin):
        twc = None
        for slaveTWC in self.getSlaveTWCs():
            if slaveTWC.currentVIN == vin:
                twc = slaveTWC
        return twc

    def getVehicleVIN(self, slaveID, part):
        prefixByte = None
        if int(part) == 0:
            prefixByte = bytearray(b"\xfb\xee")
        if int(part) == 1:
            prefixByte = bytearray(b"\xfb\xef")
        if int(part) == 2:
            prefixByte = bytearray(b"\xfb\xf1")

        if prefixByte:
            self.getInterfaceModule().send(
                prefixByte
                + self.TWCID
                + slaveID
                + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
            )

    def deleteSlaveTWC(self, deleteSlaveID):
        for i in range(0, len(self.slaveTWCRoundRobin)):
            if self.slaveTWCRoundRobin[i].TWCID == deleteSlaveID:
                del self.slaveTWCRoundRobin[i]
                break
        try:
            del self.slaveTWCs[deleteSlaveID]
        except KeyError:
            pass

    def getChargerLoad(self):
        # Calculate in watts the load that the charger is generating so
        # that we can exclude it from the consumption if necessary
        amps = self.getTotalAmpsInUse()
        return self.convertAmpsToWatts(amps) * self.getRealPowerFactor(amps)

    def getConsumption(self):
        consumptionVal = 0

        for key in self.consumptionValues:
            consumptionVal += float(self.consumptionValues[key])

        if consumptionVal < 0:
            consumptionVal = 0

        offset = self.getConsumptionOffset()
        if offset > 0:
            consumptionVal += offset

        return float(consumptionVal)

    def getConsumptionAmps(self):
        consumptionAmpsVal = 0

        for key in self.consumptionAmpsValues:
            consumptionAmpsVal += float(self.consumptionAmpsValues[key])

        if consumptionAmpsVal < 0:
            consumptionAmpsVal = 0

        return float(consumptionAmpsVal)

    def getFakeTWCID(self):
        return self.TWCID

    def getGeneration(self):
        generationVal = 0

        # Currently, our only logic is to add all of the values together
        for key in self.generationValues:
            generationVal += float(self.generationValues[key])

        if generationVal < 0:
            generationVal = 0

        offset = self.getConsumptionOffset()
        if offset < 0:
            generationVal -= offset

        return float(generationVal)

    def getGenerationOffset(self):
        # Returns the number of watts to subtract from the solar generation stats
        # This is consumption + charger load if subtractChargerLoad is enabled
        # Or simply consumption if subtractChargerLoad is disabled
        generationOffset = self.getConsumption()
        if self.subtractChargerLoad:
            generationOffset -= self.getChargerLoad()
        # Allow negative offset when EMS reports grid delivery instead of
        # generation. This means the offset increases the total generation.
        if generationOffset < 0 and not self.treatGenerationAsGridDelivery:
            generationOffset = 0
        return float(generationOffset)

    def getHomeLatLon(self):
        # Returns Lat/Lon coordinates to check if car location is
        # at home
        latlon = [10000, 10000]
        latlon[0] = float(self.settings.get("homeLat", 10000))
        latlon[1] = float(self.settings.get("homeLon", 10000))
        return latlon

    def getMasterHeartbeatOverride(self):
        return self.overrideMasterHeartbeatData

    def getMaxAmpsForTargetGridUsage(self, targetA=0):
        # Calculate our current generation and consumption in amps
        generationA = float(self.convertWattsToAmps(self.getGeneration()))
        consumptionA = float(self.getConsumptionAmps())

        # Use consumption on all phases when the target is 0 or consumptionA
        # is not available
        if targetA == 0 or not consumptionA:
            consumptionA = float(self.convertWattsToAmps(self.getConsumption()))

        # When subtractChargerLoad is enabled, remove the charger's own draw
        # from consumptionA here (incremental step), consistent with what
        # getGenerationOffset() does for the de-novo step below.  Without this,
        # the spike-to-cancel-6A-limit temporarily drives consumptionA far above
        # generationA, making newOffer go deeply negative and clamping the result
        # to 0 A even though net available power is still positive.
        if self.subtractChargerLoad:
            chargerA = float(self.convertWattsToAmps(self.getChargerLoad()))
            consumptionA = max(0.0, consumptionA - chargerA)

        availableA = generationA + targetA - consumptionA

        # Calculate what we should offer to match the target (0 for green)
        #
        # The current offered shouldn't increase more than / must
        # decrease at least the current gap between available power and
        # consumption.

        currentOffer = max(
            int(self.getMaxAmpsToDivideAmongSlaves()),
            self.num_cars_charging_now() * self.config["config"]["minAmpsPerTWC"],
        )
        newOffer = currentOffer + availableA

        # This is the *de novo* calculation of how much we can offer
        generationOffsetA = self.convertWattsToAmps(self.getGenerationOffset())
        availableA = float(generationA + targetA - generationOffsetA)

        # Offer the smaller of the two, but not less than zero.
        amps = max(min(newOffer, availableA / self.getRealPowerFactor(availableA)), 0)
        return round(amps, 2)

    def getSlaveByID(self, twcid):
        return self.slaveTWCs[twcid]

    def getSlaveTWCID(self, twc):
        return self.slaveTWCRoundRobin[twc].TWCID

    def getSlaveTWC(self, id):
        return self.slaveTWCRoundRobin[id]

    def getSlaveTWCs(self):
        # Returns a list of all Slave TWCs
        return self.slaveTWCRoundRobin

    def getTotalAmpsInUse(self):
        # Returns the number of amps currently in use by all TWCs
        totalAmps = 0
        for slaveTWC in self.getSlaveTWCs():
            totalAmps += slaveTWC.reportedAmpsActual

        logger.debug("Total amps all slaves are using: " + str(totalAmps))
        return totalAmps

    def getVoltageMeasurement(self):
        slavesWithVoltage = [
            slave
            for slave in self.getSlaveTWCs()
            if (slave.voltsPhaseA > 0 or slave.voltsPhaseB > 0 or slave.voltsPhaseC > 0)
        ]
        if len(slavesWithVoltage) == 0:
            # No slaves support returning voltage
            return (
                self.config["config"].get("defaultVoltage", 240),
                self.config["config"].get("numberOfPhases", 1),
            )

        total = 0
        phases = 0

        # Detect number of active phases
        for slave in slavesWithVoltage:
            localPhases = 0
            if slave.voltsPhaseA:
                localPhases += 1
            if slave.voltsPhaseB:
                localPhases += 1
            if slave.voltsPhaseC:
                localPhases += 1

            if phases:
                if localPhases != phases:
                    logger.info(
                        "FATAL:  Mix of multi-phase TWC configurations not currently supported."
                    )
                    return (
                        self.config["config"].get("defaultVoltage", 240),
                        self.config["config"].get("numberOfPhases", 1),
                    )
            else:
                phases = localPhases

        total = sum(
            [
                (slave.voltsPhaseA + slave.voltsPhaseB + slave.voltsPhaseC)
                for slave in slavesWithVoltage
            ]
        )

        return (total / (phases * len(slavesWithVoltage)), phases)

    def hex_str(self, s: str):
        return " ".join("{:02X}".format(ord(c)) for c in s)

    def hex_str(self, ba: bytearray):
        return " ".join("{:02X}".format(c) for c in ba)

    def loadSettings(self):
        # Loads the volatile application settings (such as charger timings,
        # API credentials, etc) from a JSON file

        # Step 1 - Load settings from JSON file
        fileName = self.config["config"]["settingsPath"] + "/settings.json"
        backupFileName = fileName + ".backup"

        if not os.path.exists(fileName):
            # Initialize with class defaults if file doesn't exist
            self.settings = {
                "chargeNowAmps": 0,
                "chargeStopMode": "1",
                "chargeNowTimeEnd": 0,
                "homeLat": 10000,
                "homeLon": 10000,
                "hourResumeTrackGreenEnergy": -1,
                "kWhDelivered": 119,
                "nonScheduledAmpsMax": 0,
                "respondToSlaves": 1,
                "scheduledAmpsDaysBitmap": 0x7F,
                "scheduledAmpsEndHour": -1,
                "scheduledAmpsMax": 0,
                "scheduledAmpsStartHour": -1,
                "sendServerTime": 0,
            }
            return

        # Try to load the main settings file
        loadSuccess = False
        with open(fileName, "r") as inconfig:
            try:
                self.settings = json.load(inconfig)
                loadSuccess = True
            except Exception as e:
                logger.info(
                    "There was an exception whilst loading settings file " + fileName
                )
                logger.log(logging.DEBUG2, str(e))

        # If main file failed to load, try the backup
        if not loadSuccess and os.path.exists(backupFileName):
            logger.info(
                "Attempting to restore settings from backup file: " + backupFileName
            )
            try:
                with open(backupFileName, "r") as inconfig:
                    self.settings = json.load(inconfig)
                    loadSuccess = True
                logger.info("Successfully restored settings from backup file")
                # Restore the backup to the main file
                try:
                    import shutil

                    shutil.copy2(backupFileName, fileName)
                    logger.info("Restored backup to main settings file")
                except Exception as restore_error:
                    logger.info(
                        f"Could not restore backup to main file: {restore_error}"
                    )
            except Exception as backup_error:
                logger.info("Failed to load backup settings file: " + str(backup_error))

        # If both files failed, show helpful message
        if not loadSuccess:
            logger.info(
                "Some data may have been loaded. This may be because the file is being created for the first time."
            )
            logger.info(
                "It may also be because you are upgrading from a TWCManager version prior to v1.1.4, which used the old settings file format."
            )
            logger.info(
                "If this is the case, you may need to locate the old config file and migrate some settings manually."
            )

        # Step 1b - Merge loaded settings with defaults to ensure all required keys exist
        defaults = {
            "chargeNowAmps": 0,
            "chargeStopMode": "1",
            "chargeNowTimeEnd": 0,
            "homeLat": 10000,
            "homeLon": 10000,
            "hourResumeTrackGreenEnergy": -1,
            "kWhDelivered": 119,
            "nonScheduledAmpsMax": 0,
            "respondToSlaves": 1,
            "scheduledAmpsDaysBitmap": 0x7F,
            "scheduledAmpsEndHour": -1,
            "scheduledAmpsMax": 0,
            "scheduledAmpsStartHour": -1,
            "sendServerTime": 0,
        }
        for key, value in defaults.items():
            if key not in self.settings:
                self.settings[key] = value

        # Step 2 - Send settings to other modules
        carapi = self.getModuleByName("TeslaAPI")
        carapi.restoreApiTokens(
            self.settings.get("carApiBearerToken", ""),
            self.settings.get("carApiRefreshToken", ""),
            self.settings.get("carApiTokenExpireTime", 0),
        )

        # We start with vehicles, but this should be templated in future for all modules to both remove the above logic,
        # and to push settings logic out to the individual modules
        mods = self.getModulesByType("Vehicle")
        for mod in mods:
            mod["ref"].updateSettings()

        # If particular details are missing from the Settings dict, create them
        if not self.settings.get("VehicleGroups", None):
            self.settings["VehicleGroups"] = {}
        if not self.settings["VehicleGroups"].get("Allow Charging", None):
            self.settings["VehicleGroups"]["Allow Charging"] = {
                "Description": "Built-in Group - Vehicles in this Group can charge on managed TWCs",
                "Built-in": 1,
                "Members": [],
            }
        if not self.settings["VehicleGroups"].get("Deny Charging", None):
            self.settings["VehicleGroups"]["Deny Charging"] = {
                "Description": "Built-in Group - Vehicles in this Group cannot charge on managed TWCs",
                "Built-in": 1,
                "Members": [],
            }
        # Fill in old defaults as bridge
        if not self.settings.get("sunrise", None):
            self.settings["sunrise"] = 6
        if not self.settings.get("sunset", None):
            self.settings["sunset"] = 20

    def master_id_conflict(self):
        # We're playing fake slave, and we got a message from a master with our TWCID.
        # By convention, as a slave we must change our TWCID because a master will not.
        self.TWCID[0] = random.randint(0, 0xFF)
        self.TWCID[1] = random.randint(0, 0xFF)

        # Real slaves change their sign during a conflict, so we do too.
        self.slaveSign[0] = random.randint(0, 0xFF)

        logger.info(
            "Master's TWCID matches our fake slave's TWCID.  "
            "Picked new random TWCID %02X%02X with sign %02X"
            % (self.TWCID[0], self.TWCID[1], self.slaveSign[0])
        )

    def newSlave(self, newSlaveID, maxAmps):
        try:
            slaveTWC = self.slaveTWCs[newSlaveID]
            # We didn't get KeyError exception, so this slave is already in
            # slaveTWCs and we can simply return it.
            return slaveTWC
        except KeyError:
            pass

        slaveTWC = TWCSlave(newSlaveID, maxAmps, self.config, self)
        self.slaveTWCs[newSlaveID] = slaveTWC
        self.addSlaveTWC(slaveTWC)

        if self.countSlaveTWC() > 3:
            logger.info(
                "WARNING: More than 3 slave TWCs seen on network. Dropping oldest: "
                + self.hex_str(self.getSlaveTWCID(0))
                + "."
            )
            self.deleteSlaveTWC(self.getSlaveTWCID(0))

        return slaveTWC

    def num_cars_charging_now(self):
        carsCharging = 0
        for slaveTWC in self.getSlaveTWCs():
            if slaveTWC.reportedAmpsActual >= 1.0:
                # Amps are flowing — cancel any pending session-end debounce
                slaveTWC.chargingDroppedBelowThresholdTime = 0

                if slaveTWC.isCharging == 0:
                    # We have detected that a vehicle has started charging on this Slave TWC
                    # Attempt to request the vehicle's VIN
                    slaveTWC.isCharging = 1
                    slaveTWC.lastChargingStart = time.time()
                    self.queue_background_task(
                        {
                            "cmd": "getVehicleVIN",
                            "slaveTWC": slaveTWC.TWCID,
                            "vinPart": 0,
                        }
                    )

                    # Record our VIN query timestamp
                    slaveTWC.lastVINQuery = time.time()
                    slaveTWC.vinQueryAttempt = 1

                    # Record start of current charging session
                    self.recordVehicleSessionStart(slaveTWC)
            else:
                if slaveTWC.isCharging == 1:
                    # Amps have dropped below threshold. Start debounce timer to
                    # avoid bouncing session events during charge negotiation at
                    # startup (car can briefly drop to 0A before settling).
                    if slaveTWC.chargingDroppedBelowThresholdTime == 0:
                        slaveTWC.chargingDroppedBelowThresholdTime = time.time()

                    if time.time() - slaveTWC.chargingDroppedBelowThresholdTime >= 5:
                        # Amps have been below threshold for 5+ seconds — confirmed stop
                        slaveTWC.chargingDroppedBelowThresholdTime = 0

                        # A charge session can end while the vehicle remains
                        # connected. Preserve its current identity so a later
                        # charge request can safely target the same VIN. The
                        # heartbeat presence transition clears it on departure.
                        if slaveTWC.currentVIN:
                            slaveTWC.lastVIN = slaveTWC.currentVIN
                            self.updateVINStatus()

                        # Close off the current charging session
                        self.recordVehicleSessionEnd(slaveTWC)
                        slaveTWC.isCharging = 0
                        slaveTWC.lastChargingStart = 0
            carsCharging += slaveTWC.isCharging
            for module in self.getModulesByType("Status"):
                module["ref"].setStatus(
                    slaveTWC.TWCID,
                    "cars_charging",
                    "carsCharging",
                    slaveTWC.isCharging,
                    "",
                )
        logger.debug("Number of cars charging now: " + str(carsCharging))

        if carsCharging == 0:
            self.stopTimeout = datetime.max

        return carsCharging

    def queue_background_task(self, task, delay=0):
        if delay > 0:
            bisect.insort(
                self.backgroundTasksDelayed,
                (datetime.now() + timedelta(seconds=delay), task),
            )
            return

        key = self._background_task_key(task)
        priority = self._background_task_priority(task)
        self.getBackgroundTasksLock()
        try:
            queuedTask = self.backgroundTasksCmds.get(key)
            if queuedTask is not None:
                if priority >= self._background_task_priority(queuedTask):
                    # Repeated tasks for the same operation and vehicle update
                    # the queued task. Different VINs remain independent.
                    queuedTask.update(task)
                    return
                # A stop supersedes a queued start. Replace the registry entry;
                # getBackgroundTask will discard the stale queue item.
            elif self.backgroundTasksActive.get(key) == task:
                return

            self.backgroundTasksCmds[key] = task
            self.backgroundTaskSequence += 1
            sequence = self.backgroundTaskSequence
        finally:
            self.releaseBackgroundTasksLock()

        self.backgroundTasksQueue.put((priority, sequence, task))

    def registerModule(self, module):
        # This function is used during module instantiation to either reference a
        # previously loaded module, or to instantiate a module for the first time
        if not module["ref"] and not module["modulename"]:
            logger.log(
                logging.INFO2,
                "registerModule called for module %s without an existing reference or a module to instantiate.",
                module["name"],
                extra={"colored": "red"},
            )
        elif module["ref"]:
            # If the reference is passed, it means this module has already been
            # instantiated and we should just refer to the existing instance

            # Check this module has not already been instantiated
            if not self.modules.get(module["name"], None):
                if not module["name"] in self.releasedModules:
                    logger.log(
                        logging.INFO7,
                        "Registered module %s",
                        module["name"],
                        extra={"colored": "red"},
                    )
                    self.modules[module["name"]] = {
                        "ref": module["ref"],
                        "type": module["type"],
                    }
                    # Assign a module priority where a module meets certain criteria
                    # The intention of this is to allow us to prioritise local vehicle control
                    # over API control going forward, with a uniform interface to do os
                    self.modules[module["name"]]["priority"] = (
                        self.calculateModulePriority(module["type"], module["name"])
                    )
            else:
                logger.log(
                    logging.INFO7,
                    "Avoided re-registration of module %s, which has already been loaded",
                    module["name"],
                    extra={"colored": "red"},
                )

    def recordVehicleSessionEnd(self, slaveTWC):
        # This function is called when a vehicle charge session ends.
        # If we have a last vehicle VIN set, close off the charging session
        # for this vehicle and save the settings.
        if not self.settings.get("Vehicles", None):
            self.settings["Vehicles"] = {}
        if self.settings["Vehicles"].get(slaveTWC.lastVIN, None):
            if self.settings["Vehicles"][slaveTWC.lastVIN].get("startkWh", 0) > 0:
                # End current session
                delta = (
                    slaveTWC.lifetimekWh
                    - self.settings["Vehicles"][slaveTWC.lastVIN]["startkWh"]
                )
                self.settings["Vehicles"][slaveTWC.lastVIN]["startkWh"] = 0
                self.settings["Vehicles"][slaveTWC.lastVIN]["totalkWh"] += delta
                self.queue_background_task({"cmd": "saveSettings"})

        # Update Charge Session details in logging modules
        logger.info(
            "Charge Session Stopped for Slave TWC %02X%02X",
            slaveTWC.TWCID[0],
            slaveTWC.TWCID[1],
            extra={
                "logtype": "charge_sessions",
                "chargestate": "stop",
                "TWCID": slaveTWC.TWCID,
                "endkWh": slaveTWC.lifetimekWh,
                "endTime": int(time.time()),
                "endFormat": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )

    def recordVehicleSessionStart(self, slaveTWC):
        # Update Charge Session details in logging modules
        logger.info(
            "Charge Session Started for Slave TWC %02X%02X",
            slaveTWC.TWCID[0],
            slaveTWC.TWCID[1],
            extra={
                "logtype": "charge_sessions",
                "chargestate": "start",
                "TWCID": slaveTWC.TWCID,
                "startkWh": slaveTWC.lifetimekWh,
                "startTime": int(time.time()),
                "startFormat": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )

    def recordVehicleVIN(self, slaveTWC):
        # Record Slave TWC ID as being capable of reporting VINs, if it is not
        # already.
        twcid = "%02X%02X" % (slaveTWC.TWCID[0], slaveTWC.TWCID[1])
        if not self.settings.get("SlaveTWCs", None):
            self.settings["SlaveTWCs"] = {}
        if not self.settings["SlaveTWCs"].get(twcid, None):
            self.settings["SlaveTWCs"][twcid] = {}
        if not self.settings["SlaveTWCs"][twcid].get("supportsVINQuery", 0):
            self.settings["SlaveTWCs"][twcid]["supportsVINQuery"] = 1
            self.queue_background_task({"cmd": "saveSettings"})

        # Increment sessions counter for this VIN in persistent settings file
        if not self.settings.get("Vehicles", None):
            self.settings["Vehicles"] = {}
        if not self.settings["Vehicles"].get(slaveTWC.currentVIN, None):
            self.settings["Vehicles"][slaveTWC.currentVIN] = {
                "chargeSessions": 1,
                "startkWh": slaveTWC.lifetimekWh,
                "totalkWh": 0,
            }
        else:
            self.settings["Vehicles"][slaveTWC.currentVIN]["chargeSessions"] += 1
            self.settings["Vehicles"][slaveTWC.currentVIN][
                "startkWh"
            ] = slaveTWC.lifetimekWh
            if not self.settings["Vehicles"][slaveTWC.currentVIN].get("totalkWh", None):
                self.settings["Vehicles"][slaveTWC.currentVIN]["totalkWh"] = 0
        self.queue_background_task({"cmd": "saveSettings"})

        # Update Charge Session details in logging modules
        logger.info(
            "Charge Session updated for Slave TWC %02X%02X",
            slaveTWC.TWCID[0],
            slaveTWC.TWCID[1],
            extra={
                "logtype": "charge_sessions",
                "chargestate": "update",
                "TWCID": slaveTWC.TWCID,
                "vehicleVIN": slaveTWC.currentVIN,
            },
        )

        # If vehicle is charging, it's at home no matter what we previously thought.
        tesla_api = self.getModuleByName("TeslaAPI")
        if tesla_api:
            tesla_api.vehicleIsDefinitelyHome(slaveTWC.currentVIN)

    def releaseBackgroundTasksLock(self):
        self.backgroundTasksLock.release()

    def releaseModule(self, path, module):
        # Removes a module from the modules dict
        # This ensures we do not continue to call the module if it is
        # inoperable
        deleted = False
        self.releasedModules.append(module)
        if self.modules.get(module, None):
            del self.modules[module]
            deleted = True

        # Remove from python sys.modules as well
        fullname = path + "." + module
        if modules.get(fullname, None):
            del modules[fullname]
            deleted = True

        if deleted:
            logger.log(
                logging.INFO7, "Released module %s", module, extra={"colored": "red"}
            )
        else:
            logger.warning("Tried to released module %s that was not loaded", module)

    def resetChargeNowAmps(self):
        # Sets chargeNowAmps back to zero, so we follow the green energy
        # tracking again
        self.settings["chargeNowAmps"] = 0
        self.settings["chargeNowTimeEnd"] = 0
        self.queue_background_task({"cmd": "saveSettings"})

    def retryVINQuery(self):
        # For each Slave TWC, check if it's been more than 60 seconds since the last
        # VIN query without a VIN. Connected idle vehicles still need retries because
        # an exact VIN is required before vehicle-side charging can start.
        for slaveTWC in self.getSlaveTWCs():
            if slaveTWC._vehicle_present_for_api_control():
                if (
                    slaveTWC.lastVINQuery > 0
                    and slaveTWC.vinQueryAttempt < 6
                    and (not slaveTWC.currentVIN
                         or slaveTWC.vehicleIdentityVerified is False)
                ):
                    if (time.time() - slaveTWC.lastVINQuery) >= 60:
                        slaveTWC.VINData = ["", "", ""]
                        slaveTWC.expectedVINPart = 0
                        self.queue_background_task(
                            {
                                "cmd": "getVehicleVIN",
                                "slaveTWC": slaveTWC.TWCID,
                                "vinPart": 0,
                            }
                        )
                        slaveTWC.vinQueryAttempt += 1
                        slaveTWC.lastVINQuery = time.time()
            else:
                slaveTWC.lastVINQuery = 0
                slaveTWC.vinQueryAttempt = 0

    def applyChargeLimitTransaction(self, vin, target, read_limit, write_limit):
        """Apply a temporary limit without losing the freshly observed owner limit.

        A separate durable journal avoids races with queued settings/token saves.
        Callbacks must bypass caches; failed/uncertain writes retain their journal.
        Legacy settings records are deliberately not trusted as owner originals.
        """
        if target != -1 and (type(target) is not int or not 50 <= target <= 100):
            return False
        with self.chargeLimitLock:
            path = os.path.join(
                self.config["config"]["settingsPath"], "charge-limit-transactions.json"
            )
            try:
                try:
                    with open(path) as source:
                        journal = json.load(source)
                except FileNotFoundError:
                    journal = {}
                if not isinstance(journal, dict):
                    raise ValueError("Invalid charge-limit journal")
                key = str(vin)
                record = journal.get(key)
                if record is not None:
                    if (
                        not isinstance(record, dict)
                        or record.get("version") != 1
                        or type(record.get("original")) is not int
                        or not 50 <= record["original"] <= 100
                        or not isinstance(record.get("expected"), list)
                        or not record["expected"]
                        or any(
                            type(value) is not int or not 50 <= value <= 100
                            for value in record["expected"]
                        )
                    ):
                        raise ValueError("Untrusted charge-limit transaction")
                elif target == -1:
                    return not bool(self.settings.get("chargeLimits"))
                elif self.settings.get("chargeLimits"):
                    logger.warning(
                        "Legacy charge limits require owner reconciliation before overrides"
                    )
                    return False

                live = read_limit()
                if type(live) is not int or not 50 <= live <= 100:
                    return False
                if record is not None:
                    # An observed owner change wins for the whole override episode.
                    # Keep a tombstone until policy releases the temporary limit.
                    if record.get("owner_override") or live not in record["expected"]:
                        if target == -1:
                            del journal[key]
                        else:
                            record["owner_override"] = True
                        return self._saveChargeLimitJournal(path, journal)
                    if target == -1 and live == record["original"]:
                        del journal[key]
                        return self._saveChargeLimitJournal(path, journal)
                if target == live:
                    return True
                if record is None:
                    record = {"version": 1, "original": live, "expected": [live]}
                    journal[key] = record
                desired = record["original"] if target == -1 else target
                # Save both sides of an uncertain write. Never replace original.
                record["expected"] = list(dict.fromkeys([live, desired]))
                if not self._saveChargeLimitJournal(path, journal):
                    return False
                # Re-read after persistence, immediately before mutation. A human
                # adjustment during fsync must not be overwritten either.
                before_write = read_limit()
                if type(before_write) is not int or not 50 <= before_write <= 100:
                    return False
                if before_write != live:
                    record["owner_override"] = True
                    self._saveChargeLimitJournal(path, journal)
                    return False
                if not write_limit(desired):
                    return False
                verified = read_limit()
                if type(verified) is not int or verified != desired:
                    return False
                if target == -1:
                    del journal[key]
                else:
                    record["expected"] = [desired]
                return self._saveChargeLimitJournal(path, journal)
            except Exception:
                logger.exception(
                    "Charge-limit transaction failed for %s; retaining recovery state",
                    vin,
                )
                return False

    def _saveChargeLimitJournal(self, path, journal):
        """Durably replace the journal before permitting any vehicle mutation."""
        temporary = path + ".tmp"
        try:
            with open(temporary, "w") as destination:
                json.dump(journal, destination)
                destination.flush()
                os.fsync(destination.fileno())
            os.replace(temporary, path)
            descriptor = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            return True
        except (OSError, TypeError, ValueError):
            logger.exception(
                "Cannot durably save charge-limit recovery state; refusing mutation"
            )
            return False

    def saveSettings(self):
        with self.settingsSaveLock:
            return self._saveSettingsLocked()

    def _saveSettingsLocked(self):
        # Saves the volatile application settings (such as charger timings,
        # API credentials, etc) to a JSON file
        fileName = self.config["config"]["settingsPath"] + "/settings.json"
        tempFileName = fileName + ".tmp"
        backupFileName = fileName + ".backup"

        # Step 1 - Merge any config from other modules
        carapi = self.getModuleByName("TeslaAPI")
        self.settings["carApiBearerToken"] = carapi.getCarApiBearerToken()
        self.settings["carApiRefreshToken"] = carapi.getCarApiRefreshToken()
        self.settings["carApiTokenExpireTime"] = carapi.getCarApiTokenExpireTime()

        # Step 2 - Write the settings dict to a JSON file atomically
        # Use temp file + rename to ensure atomic write and prevent corruption
        try:
            # Write to temp file first
            with open(tempFileName, "w") as outconfig:
                json.dump(self.settings, outconfig)
                outconfig.flush()
                os.fsync(outconfig.fileno())

            # Create backup of existing file if it exists
            if os.path.exists(fileName):
                try:
                    os.replace(fileName, backupFileName)
                except OSError:
                    # If backup creation fails, continue anyway
                    pass

            # Atomically move temp to final location
            os.replace(tempFileName, fileName)

            self.lastSaveFailed = 0
        except PermissionError as e:
            logger.info(
                "Permission Denied trying to save to settings.json. Please check the permissions of the file and try again."
            )
            self.lastSaveFailed = 1
            # Clean up temp file if it exists
            if os.path.exists(tempFileName):
                try:
                    os.remove(tempFileName)
                except:
                    pass
        except (TypeError, OSError, IOError) as e:
            logger.info("Exception raised while attempting to save settings file:")
            logger.info(str(e))
            self.lastSaveFailed = 1
            # Clean up temp file if it exists
            if os.path.exists(tempFileName):
                try:
                    os.remove(tempFileName)
                except:
                    pass

    def getSetting(self, key, default=None):
        """Get a setting value by key.

        Args:
            key: The setting key to retrieve
            default: Default value if key doesn't exist

        Returns:
            The setting value or default if not found
        """
        return self.settings.get(key, default)

    def setSetting(self, key, value):
        """Set a setting value by key.

        Args:
            key: The setting key to set
            value: The value to set
        """
        self.settings[key] = value

    def send_master_linkready1(self):
        logger.log(logging.INFO8, "Send master linkready1")

        # When master is powered on or reset, it sends 5 to 7 copies of this
        # linkready1 message followed by 5 copies of linkready2 (I've never seen
        # more or less than 5 of linkready2).
        #
        # This linkready1 message advertises master's TWCID to other slaves on the
        # network.
        # If a slave happens to have the same id as master, it will pick a new
        # random TWCID. Other than that, slaves don't seem to respond to linkready1.

        # linkready1 and linkready2 are identical except FC E1 is replaced by FB E2
        # in bytes 2-3. Both messages will cause a slave to pick a new id if the
        # slave's id conflicts with master.
        # If a slave stops sending heartbeats for awhile, master may send a series
        # of linkready1 and linkready2 messages in seemingly random order, which
        # means they don't indicate any sort of startup state.

        # linkready1 is not sent again after boot/reset unless a slave sends its
        # linkready message.
        # At that point, linkready1 message may start sending every 1-5 seconds, or
        # it may not be sent at all.
        # Behaviors I've seen:
        #   Not sent at all as long as slave keeps responding to heartbeat messages
        #   right from the start.
        #   If slave stops responding, then re-appears, linkready1 gets sent
        #   frequently.

        # One other possible purpose of linkready1 and/or linkready2 is to trigger
        # an error condition if two TWCs on the network transmit those messages.
        # That means two TWCs have rotary switches setting them to master mode and
        # they will both flash their red LED 4 times with top green light on if that
        # happens.

        # Also note that linkready1 starts with FC E1 which is similar to the FC D1
        # message that masters send out every 4 hours when idle. Oddly, the FC D1
        # message contains all zeros instead of the master's id, so it seems
        # pointless.

        # I also don't understand the purpose of having both linkready1 and
        # linkready2 since only two or more linkready2 will provoke a response from
        # a slave regardless of whether linkready1 was sent previously. Firmware
        # trace shows that slaves do something somewhat complex when they receive
        # linkready1 but I haven't been curious enough to try to understand what
        # they're doing. Tests show neither linkready1 or 2 are necessary. Slaves
        # send slave linkready every 10 seconds whether or not they got master
        # linkready1/2 and if a master sees slave linkready, it will start sending
        # the slave master heartbeat once per second and the two are then connected.
        self.getInterfaceModule().send(
            bytearray(b"\xfc\xe1")
            + self.TWCID
            + self.masterSign
            + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
        )

    def send_master_linkready2(self):
        logger.log(logging.INFO8, "Send master linkready2")

        # This linkready2 message is also sent 5 times when master is booted/reset
        # and then not sent again if no other TWCs are heard from on the network.
        # If the master has ever seen a slave on the network, linkready2 is sent at
        # long intervals.
        # Slaves always ignore the first linkready2, but respond to the second
        # linkready2 around 0.2s later by sending five slave linkready messages.
        #
        # It may be that this linkready2 message that sends FB E2 and the master
        # heartbeat that sends fb e0 message are really the same, (same FB byte
        # which I think is message type) except the E0 version includes the TWC ID
        # of the slave the message is intended for whereas the E2 version has no
        # recipient TWC ID.
        #
        # Once a master starts sending heartbeat messages to a slave, it
        # no longer sends the global linkready2 message (or if it does,
        # they're quite rare so I haven't seen them).
        self.getInterfaceModule().send(
            bytearray(b"\xfb\xe2")
            + self.TWCID
            + self.masterSign
            + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
        )

    def send_slave_linkready(self):
        # In the message below, \x1F\x40 (hex 0x1f40 or 8000 in base 10) refers to
        # this being a max 80.00Amp charger model.
        # EU chargers are 32A and send 0x0c80 (3200 in base 10).
        #
        # I accidentally changed \x1f\x40 to \x2e\x69 at one point, which makes the
        # master TWC immediately start blinking its red LED 6 times with top green
        # LED on. Manual says this means "The networked Wall Connectors have
        # different maximum current capabilities".
        msg = (
            bytearray(b"\xfd\xe2")
            + self.TWCID
            + self.slaveSign
            + bytearray(b"\x1f\x40\x00\x00\x00\x00\x00\x00")
        )
        if self.protocolVersion == 2:
            msg += bytearray(b"\x00\x00")

        self.getInterfaceModule().send(msg)

    def sendStartCommand(self):
        # This function will loop through each of the Slave TWCs, and send them the start command.
        for slaveTWC in self.getSlaveTWCs():
            self.getInterfaceModule().send(
                bytearray(b"\xfc\xb1")
                + self.TWCID
                + slaveTWC.TWCID
                + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00\x00")
            )

    def sendStopCommand(self, subTWC=None):
        # This function will loop through each of the Slave TWCs, and send them the stop command.
        # If the subTWC parameter is supplied, we only stop the specified TWC
        for slaveTWC in self.getSlaveTWCs():
            if (not subTWC) or (subTWC == slaveTWC.TWCID):
                self.getInterfaceModule().send(
                    bytearray(b"\xfc\xb2")
                    + self.TWCID
                    + slaveTWC.TWCID
                    + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00\x00")
                )

    def setAllowedFlex(self, amps):
        self.allowed_flex = amps if amps >= 0 else 0

    def setChargeNowAmps(self, amps):
        # Accepts a number of amps to define the amperage at which we
        # should charge
        if amps > self.config["config"]["wiringMaxAmpsAllTWCs"]:
            logger.info(
                "setChargeNowAmps failed because specified amps are above wiringMaxAmpsAllTWCs"
            )
        elif amps < 0:
            logger.info("setChargeNowAmps failed as specified amps is less than 0")
        else:
            self.settings["chargeNowAmps"] = amps

    def setChargeNowTimeEnd(self, timeadd):
        self.settings["chargeNowTimeEnd"] = time.time() + timeadd

    def setConsumption(self, source, value):
        # Accepts consumption values from one or more data sources
        # For now, this gives a sum value of all, but in future we could
        # average across sources perhaps, or do a primary/secondary priority
        self.consumptionValues[source] = value

    def setConsumptionAmps(self, source, value):
        self.consumptionAmpsValues[source] = value

    def setGeneration(self, source, value):
        # Some EMS modules report generation as a negative value (e.g. -5000W
        # means 5000W generated). Negate such values so the rest of the code
        # always works with positive generation watts (closes #442).
        if value < 0:
            value = -value
        self.generationValues[source] = value

    def setHomeLat(self, lat):
        self.settings["homeLat"] = lat

    def setHomeLon(self, lon):
        self.settings["homeLon"] = lon

    def setHourResumeTrackGreenEnergy(self, hour):
        self.settings["hourResumeTrackGreenEnergy"] = hour

    def setkWhDelivered(self, kWh):
        self.settings["kWhDelivered"] = kWh
        return True

    def setMasterTWCID(self, twcid):
        # This is called when TWCManager is in Slave mode, to track the
        # master's TWCID
        self.masterTWCID = twcid

    def setLimitAmpsToDivideAmongSlaves(self, amps):
        # Use backgroundTasksLock to prevent changing limitAmpsToDivideAmongSlaves
        # if the main thread is in the middle of examining and later using
        # that value.
        self.getBackgroundTasksLock()

        if amps > self.config["config"]["wiringMaxAmpsAllTWCs"]:
            # Never tell the slaves
            # to draw more amps than the physical charger wiring can handle.
            amps = self.config["config"]["wiringMaxAmpsAllTWCs"]

        self.limitAmpsToDivideAmongSlaves = amps

        self.releaseBackgroundTasksLock()

    def setMaxAmpsToDivideAmongSlaves(self, amps):
        # Use backgroundTasksLock to prevent changing maxAmpsToDivideAmongSlaves
        # if the main thread is in the middle of examining and later using
        # that value.
        self.getBackgroundTasksLock()

        if amps > self.config["config"]["wiringMaxAmpsAllTWCs"]:
            # Never tell the slaves to draw more amps than the physical charger
            # wiring can handle.
            logger.error(
                "ERROR: specified maxAmpsToDivideAmongSlaves "
                + str(amps)
                + " > wiringMaxAmpsAllTWCs "
                + str(self.config["config"]["wiringMaxAmpsAllTWCs"])
                + ".\nSee notes above wiringMaxAmpsAllTWCs in the 'Configuration parameters' section."
            )
            amps = self.config["config"]["wiringMaxAmpsAllTWCs"]

        self.maxAmpsToDivideAmongSlaves = amps

        self.releaseBackgroundTasksLock()

        # Now that we have updated the maxAmpsToDivideAmongSlaves, send update
        # to console / MQTT / etc
        self.queue_background_task({"cmd": "updateStatus"})

    def setNonScheduledAmpsMax(self, amps):
        self.settings["nonScheduledAmpsMax"] = amps

    def setSendServerTime(self, val):
        self.settings["sendServerTime"] = val

    def setScheduledAmpsDaysBitmap(self, bitmap):
        self.settings["scheduledAmpsDaysBitmap"] = bitmap

    def setScheduledAmpsBatterySize(self, batterySize):
        if batterySize > 40:
            self.settings["scheduledAmpsBatterySize"] = batterySize

    def setScheduledAmpsMax(self, amps):
        self.settings["scheduledAmpsMax"] = amps

    def setScheduledAmpsStartHour(self, hour):
        self.settings["scheduledAmpsStartHour"] = hour

    def setScheduledAmpsEndHour(self, hour):
        self.settings["scheduledAmpsEndHour"] = hour

    def setScheduledAmpsFlexStart(self, enabled):
        self.settings["scheduledAmpsFlexStart"] = enabled

    def setSpikeAmps(self, amps):
        self.spikeAmpsToCancel6ALimit = amps

    def snapHistoryData(self):
        snaptime = self.nextHistorySnap
        avgCurrent = 0

        now = None
        try:
            now = datetime.now().astimezone()
            if now < snaptime:
                return
        except ValueError as e:
            logger.debug(str(e))
            return

        for slave in self.getSlaveTWCs():
            avgCurrent += slave.historyAvgAmps
            slave.historyAvgAmps = 0
            slave.historyNumSamples = 0
        self.advanceHistorySnap()

        if avgCurrent > 0:
            periodTimestamp = snaptime - timedelta(minutes=5)

            if not "history" in self.settings:
                self.settings["history"] = []

            self.settings["history"].append(
                (
                    periodTimestamp.isoformat(timespec="seconds"),
                    self.convertAmpsToWatts(avgCurrent)
                    * self.getRealPowerFactor(avgCurrent),
                )
            )
            self.settings["history"] = [
                e
                for e in self.settings["history"]
                if datetime.fromisoformat(e[0]) >= (now - timedelta(days=2))
            ]
            self.queue_background_task({"cmd": "saveSettings"})

    def startCarsCharging(self, vin=None):
        if self.chargingPriorityBlocksStart(vin):
            return
        # This function is the opposite functionality to the stopCarsCharging function
        # below
        self.stopTimeout = datetime.max
        self.getModuleByName("Policy").clearOverride()
        stopMode = int(self.settings.get("chargeStopMode", 1))
        if stopMode == 1:
            self.queue_background_task({"cmd": "charge", "charge": True, "vin": vin})
        elif stopMode == 2:
            self.settings["respondToSlaves"] = 1
        elif stopMode == 3:
            self.queue_background_task({"cmd": "charge", "charge": True, "vin": vin})

    def stopCarsCharging(self, vin=None):
        # This is called by components (mainly TWCSlave) who want to signal to us to
        # call our configured routine for stopping vehicles from charging.
        # The default setting is to use the Tesla API. Some people may not want to do
        # this, as it only works for Tesla vehicles and requires logging in with your
        # Tesla credentials. The alternate option is to stop responding to slaves

        # 1 = Stop the car(s) charging via the Tesla API
        # 2 = Stop the car(s) charging by refusing to respond to slave TWCs
        # 3 = Send TWC Stop command to each slave
        stopMode = int(self.settings.get("chargeStopMode", 1))
        if stopMode == 1:
            if vin:
                self.delete_background_task_by_key({"cmd": "setChargeRate", "vin": vin})
            self.delete_background_task({"cmd": "charge", "charge": True, "vin": vin})
            self.queueUrgentStop(vin)
            if self.stopTimeout == datetime.max:
                self.stopTimeout = datetime.now() + timedelta(seconds=10)
            elif datetime.now() > self.stopTimeout:
                self.getModuleByName("Policy").overrideLimit()
        if stopMode == 2:
            self.settings["respondToSlaves"] = 0
            self.settings["respondToSlavesExpiry"] = time.time() + 60
        if stopMode == 3:
            self.sendStopCommand()

    def time_now(self):
        return datetime.now().strftime(
            "%H:%M:%S" + (".%f" if self.config["config"]["displayMilliseconds"] else "")
        )

    def tokenSyncEnabled(self):
        # TODO: Should not be hardcoded
        # Check if any modules are performing token sync from other projects or interfaces
        # if so, we do not prompt locally for authentication and we don't use our own settings
        tokenSync = False

        if self.getModuleByName("TeslaMateVehicle"):
            if self.getModuleByName("TeslaMateVehicle").syncTokens:
                tokenSync = True

        return tokenSync

    def translateModuleNameToConfig(self, modulename):
        # This function takes a module name (eg. EMS.Fronius) and returns a config section (Sources.Fronius)
        # It makes it easier for us to determine where a module's config should be
        configloc = ["", ""]
        if modulename[0] == "Control":
            configloc[0] = "control"
            configloc[1] = str(modulename[1]).replace("Control", "")
        elif modulename[0] == "EMS":
            configloc[0] = "sources"
            configloc[1] = modulename[1]
        elif modulename[0] == "Interface":
            configloc[0] = "interface"
            configloc[1] = modulename[1]
        elif modulename[0] == "Logging":
            configloc[0] = "logging"
            configloc[1] = str(modulename[1]).replace("Logging", "")
        elif modulename[0] == "Status":
            configloc[0] = "status"
            configloc[1] = str(modulename[1]).replace("Status", "")
        else:
            return modulename

        return configloc

    def updateSlaveLifetime(self, sender, kWh, vPA, vPB, vPC):
        for slaveTWC in self.getSlaveTWCs():
            if slaveTWC.TWCID == sender:
                slaveTWC.setLifetimekWh(kWh)
                slaveTWC.setVoltage(vPA, vPB, vPC)

    def updateVINStatus(self):
        # update current and last VIN IDs for each Slave to all Status modules
        for slaveTWC in self.getSlaveTWCs():
            for module in self.getModulesByType("Status"):
                module["ref"].setStatus(
                    slaveTWC.TWCID,
                    "current_vehicle_vin",
                    "currentVehicleVIN",
                    slaveTWC.currentVIN,
                    "",
                )
            for module in self.getModulesByType("Status"):
                module["ref"].setStatus(
                    slaveTWC.TWCID,
                    "last_vehicle_vin",
                    "lastVehicleVIN",
                    slaveTWC.lastVIN,
                    "",
                )

    def refreshingTotalAmpsInUseStatus(self):
        for module in self.getModulesByType("Status"):
            module["ref"].setStatus(
                bytes("all", "UTF-8"),
                "total_amps_in_use",
                "totalAmpsInUse",
                self.getTotalAmpsInUse(),
                "A",
            )

    def getRealPowerFactor(self, amps):
        realPowerFactorMinAmps = self.config["config"].get("realPowerFactorMinAmps", 1)
        realPowerFactorMaxAmps = self.config["config"].get("realPowerFactorMaxAmps", 1)
        minAmps = self.config["config"]["minAmpsPerTWC"]
        maxAmps = self.config["config"]["wiringMaxAmpsAllTWCs"]
        if minAmps == maxAmps:
            return realPowerFactorMaxAmps
        else:
            return (
                (amps - minAmps)
                / (maxAmps - minAmps)
                * (realPowerFactorMaxAmps - realPowerFactorMinAmps)
            ) + realPowerFactorMinAmps

    def rotl(self, num, bits):
        bit = num & (1 << (bits - 1))
        num <<= 1
        if bit:
            num |= 1
        num &= 2**bits - 1

        return num
