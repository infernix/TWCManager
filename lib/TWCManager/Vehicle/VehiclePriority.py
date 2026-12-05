# This module acts as a superclass which determines the priority of Vehicle modules
# and sends commands to the higher priority modules first, before falling-back to lower
# priority modules on failure.
#
# Read-only methods retain priority-based retries. State-changing backends own
# their retry policy so a failed BLE command can fall back to TeslaAPI promptly.
import logging
import math
import threading
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from TWCManager.Logging.LoggerFactory import LoggerFactory

logger = LoggerFactory.get_logger("VehiclePriority", "Vehicle")


class VehiclePriority:
    master = None
    VALID_COMMAND_POLICIES = ("prefer_ble", "ble_only", "api_only")
    configPolicy = None

    # State-changing (command) methods. The commandPolicy setting restricts
    # which modules may execute these; read-only methods are unaffected and
    # always use the full priority fallback.
    COMMAND_METHODS = frozenset(
        [
            "car_api_charge",
            "setChargeRate",
            "applyChargeLimit",
            "startCharging",
            "stopCharging",
            "wakeVehicle",
            "setManagedChargeSchedule",
            "setManagedChargeSchedules",
            "clearManagedChargeSchedule",
            "getManagedChargeScheduleState",
        ]
    )

    def __init__(self, master):
        self.master = master
        self._schedule_lock = threading.RLock()
        self._session_lock = threading.RLock()
        self._session_state = {}
        self._watchdog_dispatch = threading.local()
        self._relaxed_schedule = threading.local()
        self._supervised_charge_telemetry = {}
        # commandPolicy in config.json is a hard override. When it is not set
        # there, the policy is runtime-configurable from the Settings page and
        # persisted in settings.json.
        policy = master.config.get("vehicle", {}).get("commandPolicy", None)
        if policy:
            policy = str(policy).lower()
            if policy not in self.VALID_COMMAND_POLICIES:
                logger.error(
                    f"Invalid vehicle commandPolicy '{policy}' in config.json; ignoring override"
                )
                policy = None
        self.configPolicy = policy
    def enabled(self):
        return True


    @property
    def commandPolicy(self):
        if self.configPolicy:
            return self.configPolicy
        policy = str(self.master.settings.get("commandPolicy", "prefer_ble")).lower()
        if policy not in self.VALID_COMMAND_POLICIES:
            return "prefer_ble"
        return policy

    @property
    def commandPolicyOverridden(self):
        # True when config.json pins the policy, disabling the UI control.
        return bool(self.configPolicy)

    def updateSettings(self):
        # Need to catch this one to avoid an exception
        return True

    def _skip_module_for_command(self, module_name, method_name):
        """Return True if commandPolicy excludes this module from executing a
        state-changing method. Fleet API commands are billed per call, so
        ble_only prevents any API spend on commands; api_only is the inverse
        for setups without working Bluetooth."""
        if method_name not in self.COMMAND_METHODS:
            return False
        if self.commandPolicy == "ble_only" and module_name == "TeslaAPI":
            return True
        if self.commandPolicy == "api_only" and module_name == "TeslaBLE":
            return True
        return False

    def _calculate_retries(self, priority):
        """Calculate number of retries based on priority level.
        For every 10 priority points, we get 1 retry.
        Example: priority 20 = 2 retries, priority 10 = 1 retry, priority 5 = 0 retries
        """
        return max(0, priority // 10)

    def _scheduleTimezone(self):
        timezone_name = self.master.settings.get(
            "managedChargeScheduleTimezone"
        ) or self.master.config.get("config", {}).get("managedChargeScheduleTimezone")
        if timezone_name:
            try:
                return ZoneInfo(timezone_name)
            except ZoneInfoNotFoundError:
                logger.error(
                    "Unknown managed charge schedule timezone: %s", timezone_name
                )
        return datetime.now().astimezone().tzinfo

    def managedScheduleBlocksStart(self, vin, now=None):
        """Enforce confirmed windows and persistent per-window watchdog holds."""
        if self.master.chargingPriorityBlocksStart(vin) is True:
            return True
        with self._session_lock:
            state = self._session_state.get(vin)
            if state is not None and state.get("obligation"):
                return True
        if self._chargeNowActive(vin):
            return False
        with self._schedule_lock:
            vehicle_settings = self.master.settings.get("Vehicles", {}).get(vin, {})
            if not vehicle_settings.get("managedChargeSchedulingEnabled", False):
                return False
            if vehicle_settings.get("managedChargeSchedulesUnconfirmed", False):
                return True
            window = self._activeManagedWindow(vin, now)
            if window is None and self._activeManagedWindow(
                vin, now, schedules_key="desiredChargeSchedules"
            ):
                return True
            if window is None and getattr(self._watchdog_dispatch, "vin", None) == vin:
                return True
            supervisor = vehicle_settings.get("chargingSupervisor", {})
            if window:
                if supervisor.get("pausedDate") == window.split("T")[0]:
                    return True
                if getattr(self._watchdog_dispatch, "vin", None) == vin:
                    started = self._watchdog_dispatch.started
                    if (self._watchdog_dispatch.window != window
                            or self._watchdog_dispatch.telemetryAge + time.monotonic() - started > 900
                            or not self._watchdogPowerReady(
                                vin,
                                getattr(self._watchdog_dispatch, "relaxed", False),
                            )):
                        return True
                if supervisor.get("enabled") and getattr(self._watchdog_dispatch, "vin", None) != vin:
                    return True
            if not self.master.config.get("config", {}).get("respectVehicleSchedule", True):
                return False
            return window is None

    def _activeManagedWindow(self, vin, now=None, schedules_key="managedChargeSchedules"):
        vehicle_settings = self.master.settings.get("Vehicles", {}).get(vin, {})
        if not vehicle_settings.get("managedChargeSchedulingEnabled", False):
            return None
        schedules = vehicle_settings.get(schedules_key, {})
        local_now = now or datetime.now(self._scheduleTimezone())
        if local_now.tzinfo is not None:
            local_now = local_now.astimezone(self._scheduleTimezone()).replace(
                tzinfo=None
            )

        expired_dates = []
        for date_key, schedule in list(schedules.items()):
            try:
                schedule_day = datetime.strptime(schedule["date"], "%Y-%m-%d").date()
                start_clock = datetime.strptime(schedule["startTime"], "%H:%M").time()
                end_clock = datetime.strptime(schedule["endTime"], "%H:%M").time()
            except (KeyError, TypeError, ValueError):
                logger.warning(
                    "Removing invalid managed charge schedule metadata for %s", vin
                )
                expired_dates.append(date_key)
                continue

            start_at = datetime.combine(schedule_day, start_clock)
            end_at = datetime.combine(schedule_day, end_clock)
            if end_at <= start_at:
                end_at += timedelta(days=1)
            if start_at <= local_now < end_at:
                return f"{schedule['date']}T{schedule['startTime']}/{schedule['endTime']}"
            if end_at <= local_now:
                expired_dates.append(date_key)

        for date_key in expired_dates:
            schedules.pop(date_key, None)
        if expired_dates:
            self.master.queue_background_task({"cmd": "saveSettings"})

        return None

    def _chargeNowActive(self, vin, now=None):
        settings = self.master.settings.get("Vehicles", {}).get(vin, {})
        override = settings.get("chargeNow") or {}
        expires_at = override.get("expiresAt") if isinstance(override, dict) else None
        current = time.time() if now is None else now
        return isinstance(expires_at, (int, float)) and expires_at > current

    def _sessionAuthorization(self, vin, wall_now=None):
        """Return the running-session authorization kind for a VIN.

        Only a confirmed active window or an explicit, unexpired chargeNow
        grant authorizes charging. A future window does not: vehicles can
        draw briefly at plug-in even while waiting. Unconfirmed or absent
        schedules provide no authorization.
        """
        vehicle_settings = self.master.settings.get("Vehicles", {}).get(vin, {})
        if not vehicle_settings.get("managedChargeSchedulingEnabled", False):
            return "disabled"
        if not self.master.config.get("config", {}).get("respectVehicleSchedule", True):
            return "disabled"
        if self._chargeNowActive(vin):
            return "manual"
        local_now = wall_now or datetime.now(self._scheduleTimezone())
        if local_now.tzinfo is not None:
            local_now = local_now.astimezone(self._scheduleTimezone()).replace(
                tzinfo=None
            )
        if (
            self._activeManagedWindow(vin, local_now) is not None
            or self._activeManagedWindow(
                vin, local_now, schedules_key="desiredChargeSchedules"
            )
            is not None
        ):
            return "window"
        return None

    def observeManagedCharging(self, vin, amps, monotonic=None, wall=None):
        """Enforce managed windows on an already-running charging session.

        Called from the charger heartbeat with the freshly verified VIN and
        measured current. The authorization is sampled when a session starts;
        a schedule installed later never discharges an active stop obligation.
        """
        if not vin:
            return
        now = time.monotonic() if monotonic is None else monotonic
        with self._session_lock:
            state = self._session_state.get(vin)
            if state is None:
                state = {
                    "draw_since": None,
                    "draw_epoch": 0,
                    "provenance_pending": False,
                    "provenance_since": None,
                    "provenance_checked": False,
                    "authorized": None,
                    "lost_kind": None,
                    "lost_since": None,
                    "obligation": False,
                    "last_seen": now,
                    "zero_since": None,
                    "last_stop": 0.0,
                    "attempts": 0,
                    "alerted": False,
                }
                self._session_state[vin] = state
            elif now - state["last_seen"] > 60:
                # Missing heartbeat evidence is not continuity, but it must not
                # erase an active stop obligation. Restart the timers only.
                state["draw_since"] = None
                state["zero_since"] = None
            state["last_seen"] = now

            if amps < 1.0:
                state["draw_since"] = None
                state["provenance_pending"] = False
                state["provenance_since"] = None
                state["lost_since"] = None
                state["lost_kind"] = None
                if state["zero_since"] is None:
                    state["zero_since"] = now
                if now - state["zero_since"] >= 30:
                    if state["obligation"]:
                        self.master.cancelScheduleStop(vin)
                        logger.info(
                            "Managed charging stop confirmed for %s; session ended", vin
                        )
                    self._session_state.pop(vin, None)
                return

            state["zero_since"] = None
            if state["draw_since"] is None:
                state["draw_since"] = now
                state["draw_epoch"] = state.get("draw_epoch", 0) + 1
                state["provenance_pending"] = False
                state["provenance_since"] = None
                state["provenance_checked"] = False
                state["authorized"] = None
                if state["lost_since"] is None:
                    state["lost_kind"] = None

            kind = self._sessionAuthorization(vin, wall)
            if kind == "disabled":
                if state["obligation"]:
                    state["obligation"] = False
                    state["attempts"] = 0
                    self.master.cancelScheduleStop(vin)
                    logger.info("Managed charging enforcement released for %s", vin)
                state["authorized"] = "disabled"
                state["draw_since"] = now
                return

            if kind in ("window", "manual"):
                if state["authorized"] != kind:
                    logger.info(
                        "Managed charging session for %s authorized (%s)", vin, kind
                    )
                state["authorized"] = kind
                state["lost_kind"] = None
                state["lost_since"] = None
                if state["obligation"]:
                    state["obligation"] = False
                    state["attempts"] = 0
                    self.master.cancelScheduleStop(vin)
                    logger.info(
                        "Managed charging stop released for %s (%s active)", vin, kind
                    )
                return

            if state["authorized"] in ("window", "manual"):
                state["lost_kind"] = state["authorized"]
                state["lost_since"] = now
                state["authorized"] = None
                logger.info(
                    "Managed charging authorization ended for %s (%s); grace before stop",
                    vin,
                    state["lost_kind"],
                )

            if (
                not state["provenance_pending"]
                and not state["provenance_checked"]
                and not state["obligation"]
                and state["lost_since"] is None
            ):
                state["provenance_pending"] = True
                state["provenance_checked"] = True
                state["provenance_since"] = now
                self._startProvenanceRead(vin, state["draw_epoch"])
            if state["provenance_pending"]:
                if now - state["provenance_since"] < 15:
                    return
                state["provenance_pending"] = False
            if state["authorized"] in ("manual", "app"):
                return

            grace = 120 if state["lost_kind"] == "window" else 30
            start = (
                state["lost_since"]
                if state["lost_since"] is not None
                else state["draw_since"]
            )
            if now - start < grace:
                return

            charging_state, synced_at = self._vehicle_charging_state(vin)
            if (
                synced_at is not None
                and time.time() - synced_at <= 120
                and charging_state is not None
                and str(charging_state).lower() not in ("charging", "starting")
            ):
                logger.info(
                    "Managed charging skip for %s: vehicle state %s is not charging",
                    vin,
                    charging_state,
                )
                return

            if not state["obligation"]:
                state["obligation"] = True
                state["last_stop"] = now
                state["attempts"] = 1
                self.master.queueUrgentStop(vin, reason="schedule")
                logger.warning(
                    "Charging for %s persisted outside a confirmed window; stop queued",
                    vin,
                )
                return

            delay = (
                300 if state["attempts"] >= 10 else min(300, 20 * state["attempts"])
            )
            if now - state["last_stop"] >= delay:
                state["last_stop"] = now
                state["attempts"] += 1
                self.master.queueUrgentStop(vin, reason="schedule")
                logger.warning(
                    "Charging for %s still outside a confirmed window; stop queued (attempt %d)",
                    vin,
                    state["attempts"],
                )
            if state["attempts"] >= 10 and not state["alerted"]:
                state["alerted"] = True
                logger.error(
                    "Charging for %s did not stop after %d attempts; manual intervention required",
                    vin,
                    state["attempts"],
                )

    def _startProvenanceRead(self, vin, epoch):
        def run():
            charge_state = None
            try:
                ble = self.master.getModuleByName("TeslaBLE")
                if ble is not None:
                    charge_state = ble.get_charge_state(vin)
            except Exception as exc:
                logger.warning(
                    "App-start provenance read failed for %s: %s",
                    vin,
                    type(exc).__name__,
                )
            self._applyProvenance(vin, charge_state, epoch)

        threading.Thread(target=run, daemon=True).start()

    def _applyProvenance(self, vin, charge_state, epoch):
        with self._session_lock:
            state = self._session_state.get(vin)
            if (
                state is None
                or state.get("draw_epoch") != epoch
                or not state.get("provenance_pending")
            ):
                return
            state["provenance_pending"] = False
            if not isinstance(charge_state, dict):
                return
            user_request = charge_state.get("userChargeEnableRequest")
            charging = str(charge_state.get("chargingState", "")).lower() in (
                "charging",
                "starting",
            )
            if user_request is True and charging:
                state["authorized"] = "app"
                state["lost_kind"] = None
                state["lost_since"] = None
                state["obligation"] = False
                self.master.cancelScheduleStop(vin)
                self._clearStartSuppression(vin)
                self.master.queue_background_task(
                    {"cmd": "setChargeRate", "charge_rate": 6, "vehicle": vin}
                )
                logger.info(
                    "Managed charging session for %s authorized (app start)", vin
                )
            else:
                logger.info(
                    "Managed charging session for %s has no app-start request (user=%s)",
                    vin,
                    user_request,
                )

    def _vehicle_charging_state(self, vin):
        api = self.master.getModuleByName("TeslaAPI")
        if api is None:
            return None, None
        try:
            vehicles = api.getCarApiVehicles()
        except Exception:
            return None, None
        for vehicle in vehicles:
            if getattr(vehicle, "VIN", None) == vin:
                return (
                    getattr(vehicle, "chargingState", None),
                    getattr(vehicle, "syncTimestamp", None),
                )
        return None, None

    def _getVehicleSettings(self, vin):
        vehicles = self.master.settings.get("Vehicles", {})
        if vin not in vehicles:
            raise ValueError("Unknown vehicle VIN")
        return vehicles[vin]

    def isSupervisedRecovery(self, vin):
        return getattr(self._watchdog_dispatch, "vin", None) == vin

    def _recoveryTWC(self, vin):
        """Resolve a recovery connector, allowing a missing VIN by elimination."""
        timeout = (
            self.master.config.get("interfaces", {})
            .get("RS485", {})
            .get("slaveTimeout", 26)
        )
        tcws = self.master.getSlaveTWCs()

        def usable(twc):
            return (
                twc._vehicle_present_for_api_control()
                and 0 <= time.time() - twc.timeLastRx < timeout
            )

        seen = set()
        for twc in tcws:
            identity = getattr(twc, "currentVIN", None) or getattr(twc, "lastVIN", None)
            if identity:
                seen.add(identity)
            if identity == vin and usable(twc):
                return twc

        known = set(self.master.settings.get("Vehicles", {}))
        others = known - {vin}
        if vin in seen or not others or not others <= seen:
            return None
        for twc in tcws:
            if getattr(twc, "currentVIN", None) or getattr(twc, "lastVIN", None):
                continue
            if usable(twc):
                return twc
        return None

    def _recoveryIdentityMatches(self, vin):
        """A recovery start may use the charger VIN plus a fresh heartbeat.

        Schedule writes still require full vehicleIdentityVerified. A car that
        is asleep can display no VIN at all, which otherwise deadlocks recovery
        inside an active window. In a two-car setup, a missing VIN on the only
        unaccounted connector is attributable to the other configured car.
        """
        return self._recoveryTWC(vin) is not None

    def _isDrawing(self, vin):
        twc = self.master.getTWCbyVIN(vin)
        try:
            if twc is None or float(getattr(twc, "reportedAmpsActual", 0)) < 1:
                return False
            since = getattr(twc, "chargingCurrentSinceMonotonic", None)
            return since is not None and time.monotonic() - since >= 30
        except (TypeError, ValueError):
            return False

    def _watchdogPowerReady(self, vin, relaxed=False):
        if relaxed:
            if not self._recoveryIdentityMatches(vin):
                return False
        else:
            try:
                self._requireHomeChargerConnection(vin)
            except RuntimeError:
                return False
        twc = self.master.getTWCbyVIN(vin)
        if twc is None and relaxed:
            twc = self._recoveryTWC(vin)
        if twc is None:
            return False
        minimum = max(twc.minAmpsTWCSupports,
                      self.master.config.get("config", {}).get("minAmpsPerTWC", 6))
        return (
            not self.master.isVehicleStopPending(vin)
            and not self.master.isShuttingDown()
            and self.master.settings.get("respondToSlaves", 1) != 0
            and min(twc.safeAmpsOffer(twc.lastAmpsOffered), twc.reportedAmpsMax) >= minimum
        )

    def _saveChargingSupervisor(self):
        self.master.saveSettings()
        if self.master.lastSaveFailed:
            raise RuntimeError("Charging supervisor state could not be persisted")

    def _readSupervisedChargeTelemetry(self, vin, window):
        """Reuse only bounded, complete observations from direct vehicle reads."""
        cached = self._supervised_charge_telemetry.get(vin)
        if cached is not None:
            cached_window, observed_at, soc, limit = cached
            age = time.monotonic() - observed_at
            if cached_window == window and 0 <= age <= 900:
                return {"soc": soc, "chargeLimit": limit, "telemetryAge": age}
            self._supervised_charge_telemetry.pop(vin, None)
        ble = self.master.getModuleByName("TeslaBLE")
        if ble is None:
            return None
        started = time.monotonic()
        try:
            state = ble.get_charge_state(vin)
        except Exception as exc:
            logger.warning("Supervised charge telemetry read failed for %s: %s",
                           vin, type(exc).__name__)
            return None
        if not isinstance(state, dict):
            return None
        soc, limit = state.get("batteryLevel"), state.get("chargeLimit")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or not 0 <= value <= 100
               for value in (soc, limit)):
            return None
        # The direct vehicle query is the observation, not an MQTT publish or
        # an update_charge() success that may retain old individual fields.
        age = time.monotonic() - started
        if not 0 <= age <= 900:
            return None
        self._supervised_charge_telemetry[vin] = (window, started, soc, limit)
        return {"soc": soc, "chargeLimit": limit, "telemetryAge": age}

    def checkVehicleCharging(self, vin, action="check", soc=None, chargeLimit=None,
                             telemetryAge=None, supervise=False):
        """HA owns retry timing/budgets; this boundary owns physical safety only."""
        if not isinstance(vin, str) or not vin:
            raise ValueError("vin must be a non-empty string")
        vehicle_settings = self._getVehicleSettings(vin)
        if action not in ("check", "recover", "pause", "resume", "release"):
            raise ValueError("action must be check, recover, pause, resume or release")
        if not isinstance(supervise, bool):
            raise ValueError("supervise must be a boolean")
        for name, value, maximum in (("soc", soc, 100), ("chargeLimit", chargeLimit, 100),
                                      ("telemetryAge", telemetryAge, float("inf"))):
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not math.isfinite(value) or not 0 <= value <= maximum):
                raise ValueError(f"{name} must be a non-negative finite number or null")
        telemetry_received = time.monotonic()
        relaxed_identity = False
        with self._schedule_lock:
            window = self._activeManagedWindow(vin)
            desired_window = self._activeManagedWindow(
                vin, schedules_key="desiredChargeSchedules"
            )
            unconfirmed = vehicle_settings.get("managedChargeSchedulesUnconfirmed", False)
            if unconfirmed or window is None:
                window = desired_window or window
            charge_now_window = None
            if window is None and self._chargeNowActive(vin):
                override = vehicle_settings.get("chargeNow") or {}
                try:
                    tz = self._scheduleTimezone()
                    start_dt = datetime.fromtimestamp(float(override["grantedAt"]), tz)
                    end_dt = datetime.fromtimestamp(float(override["expiresAt"]), tz)
                    charge_now_window = (
                        f"{start_dt.date().isoformat()}T"
                        f"{start_dt.strftime('%H:%M')}/{end_dt.strftime('%H:%M')}"
                    )
                    window = charge_now_window
                except (KeyError, TypeError, ValueError):
                    charge_now_window = None
            supervisor = vehicle_settings.get("chargingSupervisor", {})
            changed = False
            if supervise or action == "release":
                enabled = action != "release"
                changed = supervisor.get("enabled", False) != enabled
                supervisor["enabled"] = enabled
            if action in ("pause", "resume") and window:
                supervisor["pausedDate"] = window.split("T")[0] if action == "pause" else None
                changed = True
            if changed:
                vehicle_settings["chargingSupervisor"] = supervisor
                self._saveChargingSupervisor()
            data = {"vin": vin, "window": window, "date": None, "start": None,
                    "end": None, "currentAmps": None, "heartbeatAge": None,
                    "sustainedSeconds": None, "powerReady": False, "telemetry": None}
            if window:
                data["date"], clocks = window.split("T")
                data["start"], data["end"] = clocks.split("/")

            def result(status, detail):
                if data["telemetry"] is not None:
                    data["telemetry"]["telemetryAge"] = telemetryAge + time.monotonic() - telemetry_received
                return dict(data, status=status, detail=detail)

            needs_confirmation = bool(window and not charge_now_window and (
                unconfirmed or self._activeManagedWindow(vin) is None))
            data['scheduleConfirmed'] = bool(
                window and (charge_now_window or not needs_confirmation))
            if window is None:
                return result("outside_window", "No confirmed active managed window")
            if (not charge_now_window
                    and supervisor.get("pausedDate") == data["date"]):
                return result("paused", "Automatic starts paused for this window")
            try:
                self._requireHomeChargerConnection(vin)
            except RuntimeError:
                relaxed_identity = (
                    action == "recover"
                    and supervise
                    and soc is not None
                    and chargeLimit is not None
                    and telemetryAge is not None
                    and 0 <= telemetryAge <= 900
                    and self._recoveryIdentityMatches(vin)
                )
                if not relaxed_identity:
                    return result("unverified", "Fresh physical VIN identity is unavailable")
                logger.warning(
                    "Recovery identity relaxed for %s: charger VIN matches with fresh heartbeat",
                    vin,
                )
            if (soc is None or chargeLimit is None or telemetryAge is None or telemetryAge > 900):
                if supervise and action in ("check", "recover"):
                    telemetry = self._readSupervisedChargeTelemetry(vin, window)
                    if telemetry is not None:
                        soc, chargeLimit, telemetryAge = (telemetry["soc"],
                            telemetry["chargeLimit"], telemetry["telemetryAge"])
                        telemetry_received = time.monotonic()
            if (soc is None or chargeLimit is None or telemetryAge is None or telemetryAge > 900):
                # The TeslaMate charge-limit/SOC entities update only on change
                # and can be hours stale. The Wall Connector heartbeat carries
                # the same car-reported values; use them while fresh.
                twc_fallback = self.master.getTWCbyVIN(vin)
                soc_value = limit_value = age = None
                if twc_fallback is not None:
                    try:
                        soc_value = float(getattr(twc_fallback, "lastBatterySOC", None))
                        limit_value = float(getattr(twc_fallback, "lastChargeLimit", None))
                        since = getattr(twc_fallback, "chargingHeartbeatMonotonic", None)
                        age = time.monotonic() - since if since is not None else None
                    except (TypeError, ValueError):
                        pass
                if (soc_value is not None and limit_value is not None
                        and 0 <= soc_value <= 100 and 0 <= limit_value <= 100
                        and age is not None and 0 <= age <= 900):
                    soc, chargeLimit, telemetryAge = soc_value, limit_value, age
                    telemetry_received = time.monotonic()
            if soc is not None and chargeLimit is not None and telemetryAge is not None:
                telemetryAge += time.monotonic() - telemetry_received
                telemetry_received = time.monotonic()
                if telemetryAge <= 900:
                    data["telemetry"] = {"soc": soc, "chargeLimit": chargeLimit,
                                         "telemetryAge": telemetryAge}
                    self._supervised_charge_telemetry[vin] = (
                        window, telemetry_received - telemetryAge, soc, chargeLimit)
            if needs_confirmation:
                if data['telemetry'] is None:
                    return result('unverified', 'Fresh SOC and charge limit telemetry is required; intended schedule is unconfirmed')
                if soc >= chargeLimit:
                    return result('target_reached', 'Vehicle has reached its existing charge limit; intended schedule remains unconfirmed')
                if action != 'recover' or not supervisor.get('enabled'):
                    return result('schedule_unconfirmed', 'Intended managed window is not confirmed on the vehicle')
                # This is a single HA-budgeted recovery, never an autonomous retry.
                # Reconciliation retains the physical-identity checks at every I/O.
                if relaxed_identity:
                    logger.warning(
                        "Recovery for %s cannot reconcile schedules without verified identity; starting with the desired window",
                        vin,
                    )
                else:
                    intended = list(vehicle_settings.get('desiredChargeSchedules', {}).values())
                    if not intended:
                        return result('schedule_unconfirmed', 'No persistent intended schedule is available')
                    try:
                        self.setManagedChargeSchedules(vin, intended)
                    except RuntimeError:
                        return result('schedule_unconfirmed', 'Budgeted schedule reconciliation could not confirm the intended window')
                    data['scheduleConfirmed'] = True
            if telemetryAge is not None:
                telemetryAge += time.monotonic() - telemetry_received
                telemetry_received = time.monotonic()
                if telemetryAge > 900:
                    data['telemetry'] = None
            # A synchronous vehicle read can outlive identity or the window.
            if not charge_now_window and self._activeManagedWindow(vin) != window:
                return result("outside_window", "Managed window ended during telemetry read")
            try:
                self._requireHomeChargerConnection(vin)
            except RuntimeError:
                relaxed_identity = relaxed_identity or (
                    action == "recover"
                    and supervise
                    and soc is not None
                    and chargeLimit is not None
                    and telemetryAge is not None
                    and 0 <= telemetryAge <= 900
                    and self._recoveryIdentityMatches(vin)
                )
                if not relaxed_identity:
                    return result("unverified", "Fresh physical VIN identity is unavailable")
                logger.warning(
                    "Recovery identity relaxed for %s: charger VIN matches with fresh heartbeat",
                    vin,
                )
            twc = self.master.getTWCbyVIN(vin)
            if twc is None and relaxed_identity:
                twc = self._recoveryTWC(vin)
            if twc is None:
                return result("unverified", "Home Wall Connector is unavailable")
            measured_at = getattr(twc, "chargingHeartbeatMonotonic", None)
            age = time.monotonic() - measured_at if measured_at is not None else None
            timeout = self.master.config.get("interfaces", {}).get("RS485", {}).get("slaveTimeout", 26)
            if (age is None or not 0 <= age < timeout
                    or (not relaxed_identity
                        and getattr(twc, "chargingMeasurementVIN", None) != vin)):
                return result("unverified", "Fresh VIN-associated current measurement is unavailable")
            data["heartbeatAge"] = age
            data["currentAmps"] = twc.reportedAmpsActual
            since = twc.chargingCurrentSinceMonotonic
            # Duration ends at the last actual heartbeat, not at request time.
            data["sustainedSeconds"] = max(0, measured_at - since) if since is not None else 0
            if (relaxed_identity and twc.reportedAmpsActual < 1
                    and self.master.isVehicleStopPending(vin)):
                self.master.cancelVehicleStop(vin, reason="manual")
                logger.info("Cleared stale recovery stop for %s", vin)
            data["powerReady"] = self._watchdogPowerReady(vin, relaxed_identity)
            if twc.reportedAmpsActual >= 1:
                if data["sustainedSeconds"] >= 30:
                    return result("charging", "Fresh heartbeats confirm sustained current draw")
                return result("verifying", "Waiting for 30 seconds of sustained current draw")
            if soc is None or chargeLimit is None or telemetryAge is None or telemetryAge > 900:
                return result("unverified", "Fresh SOC and charge limit telemetry is required")
            if soc >= chargeLimit:
                return result("target_reached", "Vehicle has reached its existing charge limit")
            if not data["powerReady"]:
                return result("waiting_for_power", "No live per-car allocation or a stop is pending")
            if action != "recover":
                return result("idle", "Eligible for HA-supervised recovery")
            if not supervisor.get("enabled"):
                return result("unverified", "Explicit HA supervision is required for recovery")
            self._saveChargingSupervisor()
            if ((not charge_now_window and self._activeManagedWindow(vin) != window)
                    or not self._watchdogPowerReady(vin, relaxed_identity)):
                return result("waiting_for_power", "Window or allocation changed before dispatch")
            self._watchdog_dispatch.window = window
            self._watchdog_dispatch.started = time.monotonic()
            self._watchdog_dispatch.telemetryAge = telemetryAge
            self._watchdog_dispatch.relaxed = relaxed_identity
            self._watchdog_dispatch.vin = vin
            self._clearStartSuppression(vin)
            try:
                accepted = self.car_api_charge({"charge": True, "vin": vin})
            finally:
                self._watchdog_dispatch.vin = None
                self._watchdog_dispatch.relaxed = False
            if not accepted or accepted == "error":
                return result("failed", "Recovery command was not accepted")
            return result("recovering", "Recovery requested; current draw remains unconfirmed")

    @staticmethod
    def _normalizeScheduleTime(value):
        try:
            return datetime.strptime(str(value), "%H:%M").strftime("%H:%M")
        except (TypeError, ValueError) as exc:
            raise ValueError("Time must use HH:MM in 24-hour format") from exc

    @staticmethod
    def _vehicleChargeSchedules(vehicle_state):
        if not isinstance(vehicle_state, dict):
            return None
        schedule_state = vehicle_state.get("chargeScheduleState")
        if not isinstance(schedule_state, dict):
            return None
        schedules = schedule_state.get("chargeSchedules", [])
        return schedules if isinstance(schedules, list) else None

    @staticmethod
    def _chargeScheduleMatches(
        schedule, schedule_day, start_time, end_time, latitude, longitude
    ):
        if not isinstance(schedule, dict):
            return False
        try:
            expected_day = 1 << ((schedule_day.weekday() + 1) % 7)
            start_hour, start_minute = map(int, start_time.split(":"))
            end_hour, end_minute = map(int, end_time.split(":"))
            expected_start = start_hour * 60 + start_minute
            expected_end = end_hour * 60 + end_minute
            return (
                int(schedule["daysOfWeek"]) == expected_day
                and schedule.get("startEnabled") is True
                and int(schedule.get("startTime", 0)) == expected_start
                and schedule.get("endEnabled") is True
                and int(schedule.get("endTime", 0)) == expected_end
                and schedule.get("oneTime") is True
                and schedule.get("enabled") is True
                and abs(float(schedule["latitude"]) - latitude) <= 0.001
                and abs(float(schedule["longitude"]) - longitude) <= 0.001
            )
        except (KeyError, TypeError, ValueError):
            return False

    def setManagedChargeScheduleMode(self, vin, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        with self._schedule_lock:
            vehicle_settings = self._getVehicleSettings(vin)
            changed = (
                vehicle_settings.get("managedChargeSchedulingEnabled", False) != enabled
            )
            vehicle_settings["managedChargeSchedulingEnabled"] = enabled
            if changed:
                self.master.queue_background_task({"cmd": "saveSettings"})
        if not enabled:
            with self._session_lock:
                self._session_state.pop(vin, None)
            self.master.cancelVehicleStop(vin)
        return {
            "vin": vin,
            "enabled": enabled,
            "status": "updated" if changed else "unchanged",
        }

    def _clearStartSuppression(self, vin):
        ble = self.master.getModuleByName("TeslaBLE")
        if ble is not None:
            suppression = getattr(ble, "_stopAskingToStartCharging", None)
            if isinstance(suppression, dict):
                suppression.pop(vin, None)
        api = self.master.getModuleByName("TeslaAPI")
        if api is not None:
            try:
                for vehicle in api.getCarApiVehicles():
                    if getattr(vehicle, "VIN", None) == vin:
                        vehicle.stopAskingToStartCharging = False
            except Exception:
                pass

    def setManagedChargeNow(self, vin, enabled, duration_minutes=240):
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        if (
            isinstance(duration_minutes, bool)
            or not isinstance(duration_minutes, (int, float))
            or not 0 < duration_minutes <= 720
        ):
            raise ValueError("durationMinutes must be between 1 and 720")
        now = time.time()
        with self._session_lock:
            vehicle_settings = self._getVehicleSettings(vin)
            if enabled:
                expires_at = now + duration_minutes * 60
                vehicle_settings["chargeNow"] = {
                    "grantedAt": now,
                    "expiresAt": expires_at,
                }
            else:
                expires_at = None
                vehicle_settings.pop("chargeNow", None)
            self.master.settings.pop("chargeNowPolicyBackup", None)
            self._session_state.pop(vin, None)
            self.master.queue_background_task({"cmd": "saveSettings"})
            self.master.cancelScheduleStop(vin)
            self.master.cancelStopCarsCharging(vin)
        if enabled:
            self._clearStartSuppression(vin)
            twc = self.master.getTWCbyVIN(vin) or self._recoveryTWC(vin)
            if twc is not None:
                self.master.queue_background_task(
                    {"cmd": "charge", "charge": True, "vin": vin}
                )
        else:
            # An explicit cancel is a user command: stop the named car even if
            # the charger currently lacks a fresh VIN for it.
            self.master.queueUrgentStop(vin, reason="manual")
        logger.info(
            "Charge-now %s for %s until %s",
            "granted" if enabled else "revoked",
            vin,
            expires_at,
        )
        return {
            "vin": vin,
            "enabled": enabled,
            "expiresAt": expires_at,
            "status": "updated",
        }

    def _scheduleDiagnostics(self, vin, action, date=None, start=None, end=None):
        context = {
            "operationID": uuid.uuid4().hex,
            "vin": vin,
            "action": action,
            "date": date,
            "start": start,
            "end": end,
            "backend": None,
            "started": time.monotonic(),
        }
        self._logSchedule(context, "start")
        return context

    @staticmethod
    def _logSchedule(context, phase, status="pending", reason=None):
        context["phase"] = phase
        log = logger.warning if status == "failed" else logger.info
        log(
            "Charge schedule operationID=%s vin=%s action=%s date=%s "
            "start=%s end=%s backend=%s phase=%s status=%s elapsed=%.3fs reason=%s",
            context["operationID"],
            context["vin"],
            context["action"],
            context["date"],
            context["start"],
            context["end"],
            context["backend"],
            phase,
            status,
            time.monotonic() - context["started"],
            reason,
        )

    def _scheduleConnection(self, vin, context):
        try:
            self._requireHomeChargerConnection(vin)
        except Exception as exc:
            self._logSchedule(
                context,
                "connection",
                "failed",
                (
                    "home_charger_ineligible"
                    if type(exc) is RuntimeError
                    else type(exc).__name__
                ),
            )
            raise
        self._logSchedule(context, "connection", "eligible")

    def _requireHomeChargerConnection(self, vin):
        """Use live Wall Connector identity, never cached vehicle location."""
        if getattr(self._relaxed_schedule, "vin", None) == vin:
            return
        twc = self.master.getTWCbyVIN(vin)
        timeout = (
            self.master.config.get("interfaces", {})
            .get("RS485", {})
            .get("slaveTimeout", 26)
        )
        if (
            twc is None
            or twc.currentVIN != vin
            or getattr(twc, "vehicleIdentityVerified", True) is False
            or not twc._vehicle_present_for_api_control()
            or not 0 <= time.time() - twc.timeLastRx < timeout
        ):
            raise RuntimeError("Vehicle is not connected to a home Wall Connector")

    def _scheduleOperation(self, vin, method_name, operation, context):
        """Retry a whole reconciliation, never a stale individual write."""
        priority = 100
        errors = []
        while priority > 0:
            name, backend, priority = self.master.getModuleByPriority(
                "Vehicle", priority
            )
            if not backend or not name:
                break
            context["backend"] = name
            if self._skip_module_for_command(name, method_name):
                self._logSchedule(context, "backend", "skipped", "command_policy")
                continue
            if not callable(getattr(backend, "getChargeSchedules", None)):
                self._logSchedule(
                    context, "backend", "skipped", "schedule_read_unsupported"
                )
                continue
            self._scheduleConnection(vin, context)
            self._logSchedule(context, "backend", "attempt")
            try:
                result = operation(backend)
            except Exception as exc:
                failures = self.master.stats["moduleFailures"]
                failures[name] = failures.get(name, 0) + 1
                errors.append(f"{name}: {exc}")
                self._logSchedule(
                    context, context["phase"], "failed", type(exc).__name__
                )
                continue
            successes = self.master.stats["moduleSuccess"]
            successes[name] = successes.get(name, 0) + 1
            result["backend"] = name
            result["operationID"] = context["operationID"]
            self._logSchedule(context, "complete", result.get("status", "read"))
            return result
        detail = "; ".join(errors) or "no permitted schedule backend is available"
        self._logSchedule(context, "complete", "failed", "backends_exhausted")
        raise RuntimeError(f"Vehicle charge schedule operation failed ({detail})")

    def _readChargeSchedules(self, backend, vin, context, phase="read"):
        self._scheduleConnection(vin, context)
        self._logSchedule(context, phase)
        state = backend.getChargeSchedules(vin)
        schedules = self._vehicleChargeSchedules(state)
        if schedules is None:
            self._logSchedule(context, phase, "failed", "schedule_state_unreadable")
            raise RuntimeError("Vehicle charge schedules could not be read")
        return state, schedules

    @staticmethod
    def _scheduleIDs(schedules):
        try:
            ids = [int(schedule["id"]) for schedule in schedules]
            if any(schedule_id <= 0 for schedule_id in ids):
                raise ValueError
            return ids
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Vehicle charge schedule has no valid ID") from exc

    def setManagedChargeSchedules(self, vin, schedules, allow_relaxed=False):
        vehicle_settings = self._getVehicleSettings(vin)
        if not isinstance(schedules, list) or not schedules:
            raise ValueError("schedules must be a non-empty list")
        today = datetime.now(self._scheduleTimezone()).date()
        try:
            latitude = float(self.master.settings["homeLat"])
            longitude = float(self.master.settings["homeLon"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("TWCManager home location is not configured") from exc
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("TWCManager home location is invalid")

        desired = []
        dates = set()
        for index, schedule in enumerate(schedules):
            if not isinstance(schedule, dict):
                raise ValueError("Each schedule must be an object")
            try:
                schedule_day = datetime.strptime(
                    str(schedule["date"]), "%Y-%m-%d"
                ).date()
                start_time = self._normalizeScheduleTime(schedule["startTime"])
                end_time = self._normalizeScheduleTime(schedule["endTime"])
            except KeyError as exc:
                raise ValueError(f"Missing schedule field: {exc.args[0]}") from exc
            active_intent = self._activeManagedWindow(vin, schedules_key='desiredChargeSchedules')
            overnight_intent = f'{schedule_day.isoformat()}T{start_time}/{end_time}'
            if (schedule_day < today and active_intent != overnight_intent) or schedule_day > today + timedelta(days=7):
                raise ValueError('Schedule date must be within the next seven days or the active intended overnight window')
            if schedule_day in dates:
                raise ValueError("Only one schedule per date is allowed")
            dates.add(schedule_day)
            start_hour, start_minute = map(int, start_time.split(":"))
            end_hour, end_minute = map(int, end_time.split(":"))
            desired.append(
                {
                    "date": schedule_day,
                    "startTime": start_time,
                    "endTime": end_time,
                    "vehicle": {
                        "id": int(time.time()) + index,
                        "daysOfWeek": 1 << ((schedule_day.weekday() + 1) % 7),
                        "startEnabled": True,
                        "startTime": start_hour * 60 + start_minute,
                        "endEnabled": True,
                        "endTime": end_hour * 60 + end_minute,
                        "oneTime": True,
                        "enabled": True,
                        "latitude": latitude,
                        "longitude": longitude,
                    },
                }
            )

        context = self._scheduleDiagnostics(
            vin,
            "set",
            ",".join(day.isoformat() for day in sorted(dates)),
            desired[0]["startTime"] if len(desired) == 1 else None,
            desired[0]["endTime"] if len(desired) == 1 else None,
        )

        def match_desired(current, requested):
            matches = {}
            used = set()
            for item in requested:
                for position, schedule in enumerate(current):
                    if position in used:
                        continue
                    if ("id" not in item or int(schedule["id"]) == item["id"]) and self._chargeScheduleMatches(
                        schedule,
                        item["date"],
                        item["startTime"],
                        item["endTime"],
                        latitude,
                        longitude,
                    ):
                        matches[item["date"].isoformat()] = (position, schedule)
                        used.add(position)
                        break
            return matches, used

        def reconcile(backend):
            _, current = self._readChargeSchedules(backend, vin, context)
            self._logSchedule(context, "validate_schedule_ids")
            self._scheduleIDs(current)
            # A replan must not move the active window while the car is drawing:
            # the new start would be future and the current session would lose
            # authorization. An idle car still accepts the planner's future start.
            effective = desired
            now = datetime.now(self._scheduleTimezone())
            date_key = now.date().isoformat()
            saved = vehicle_settings.get("managedChargeSchedules", {}).get(date_key)
            if (scheduling_was_enabled and isinstance(saved, dict)
                    and saved.get("date") == date_key):
                try:
                    start = datetime.combine(
                        now.date(), datetime.strptime(saved["startTime"], "%H:%M").time(),
                        tzinfo=now.tzinfo,
                    )
                    end = datetime.combine(
                        now.date(), datetime.strptime(saved["endTime"], "%H:%M").time(),
                        tzinfo=now.tzinfo,
                    )
                    if end <= start:
                        end += timedelta(days=1)
                    active = start <= now < end
                    confirmed = active and any(
                        int(schedule["id"]) == int(saved["id"])
                        and self._chargeScheduleMatches(
                            schedule, now.date(), saved["startTime"],
                            saved["endTime"], latitude, longitude,
                        )
                        for schedule in current
                    )
                except (KeyError, TypeError, ValueError):
                    confirmed = False
                if confirmed and (
                    self._isDrawing(vin)
                    or now - start < timedelta(minutes=15)
                ):
                    pinned = {
                        "date": now.date(), "startTime": saved["startTime"],
                        "endTime": saved["endTime"],
                        "id": int(saved["id"]),
                    }
                    effective = [
                        pinned if item["date"] == now.date() else item
                        for item in desired
                    ]
                    if not any(item["date"] == now.date() for item in desired):
                        effective.insert(0, pinned)
                    self._logSchedule(context, "pin_active", "confirmed")
            matched, used = match_desired(current, effective)
            removed_ids = []
            for position, schedule in enumerate(current):
                if position in used:
                    continue
                schedule_id = int(schedule["id"])
                self._scheduleConnection(vin, context)
                self._logSchedule(context, "remove")
                vehicle_settings["managedChargeSchedulesUnconfirmed"] = True
                self.master.queue_background_task({"cmd": "saveSettings"})
                if not backend.removeChargeSchedule(vin, schedule_id):
                    self._logSchedule(
                        context, "remove", "failed", "remove_not_acknowledged"
                    )
                    raise RuntimeError(
                        f"Vehicle did not remove charge schedule {schedule_id}"
                    )
                removed_ids.append(schedule_id)

            added_ids = []
            for item in effective:
                date_key = item["date"].isoformat()
                if date_key in matched:
                    continue
                self._scheduleConnection(vin, context)
                self._logSchedule(context, "add")
                vehicle_settings["managedChargeSchedulesUnconfirmed"] = True
                self.master.queue_background_task({"cmd": "saveSettings"})
                schedule_id = backend.addChargeSchedule(vin, item["vehicle"])
                if not schedule_id:
                    self._logSchedule(context, "add", "failed", "add_not_acknowledged")
                    raise RuntimeError("Vehicle did not accept charge schedule command")
                added_ids.append(schedule_id)

            _, confirmed = self._readChargeSchedules(
                backend, vin, context, "confirm_authoritative_schedules"
            )
            confirmed_matches, confirmed_used = match_desired(confirmed, effective)
            if len(confirmed_matches) != len(effective) or len(confirmed_used) != len(
                confirmed
            ):
                self._logSchedule(
                    context, "confirm", "failed", "schedule_readback_mismatch"
                )
                raise RuntimeError(
                    "Vehicle did not confirm the authoritative charge schedules"
                )

            managed = {}
            for item in effective:
                date_key = item["date"].isoformat()
                schedule_id = int(confirmed_matches[date_key][1]["id"])
                managed[date_key] = {
                    "id": schedule_id,
                    "date": date_key,
                    "startTime": item["startTime"],
                    "endTime": item["endTime"],
                }
            self._logSchedule(context, "confirm", "confirmed")
            vehicle_settings["managedChargeSchedules"] = managed
            vehicle_settings['desiredChargeSchedules'] = {
                day: {key: value for key, value in schedule.items() if key != 'id'}
                for day, schedule in managed.items()
            }
            vehicle_settings["managedChargeSchedulesUnconfirmed"] = False
            self.master.queue_background_task({"cmd": "saveSettings"})
            return {
                "vin": vin,
                "schedules": list(managed.values()),
                "removedSchedules": len(removed_ids),
                "status": "unchanged" if not removed_ids and not added_ids else "updated",
            }

        self._logSchedule(context, "lock", "waiting")
        with self._schedule_lock:
            self._logSchedule(context, "lock", "acquired")
            scheduling_was_enabled = vehicle_settings.get(
                "managedChargeSchedulingEnabled", False
            )
            # Preserve today's open plan only when the planner omitted it. Never
            # rewrite a planner-provided today schedule: the planner installs a
            # future start, while pinning an active start is always in the past
            # and Tesla will not fire it.
            active_intent = self._activeManagedWindow(vin, schedules_key='desiredChargeSchedules')
            if active_intent:
                active_date, clocks = active_intent.split('T')
                active_start, active_end = clocks.split('/')
                active_day = datetime.strptime(active_date, '%Y-%m-%d').date()
                today_item = next(
                    (item for item in desired if item['date'] == active_day), None
                )
                if today_item is None:
                    now_local = datetime.now(self._scheduleTimezone())
                    start_dt = now_local + timedelta(
                        minutes=15 - (now_local.minute % 15)
                    )
                    start_clock = start_dt.strftime('%H:%M')
                    if start_clock < active_end:
                        pinned = {
                            'date': active_day,
                            'startTime': start_clock,
                            'endTime': active_end,
                            'vehicle': dict(desired[0]['vehicle']),
                        }
                        pinned['vehicle']['id'] = int(time.time()) + len(desired)
                        pinned['vehicle'].update(
                            daysOfWeek=1 << ((active_day.weekday() + 1) % 7),
                            startTime=sum(int(part) * factor for part, factor in zip(start_clock.split(':'), (60, 1))),
                            endTime=sum(int(part) * factor for part, factor in zip(active_end.split(':'), (60, 1))),
                        )
                        desired.insert(0, pinned)
            vehicle_settings["desiredChargeSchedules"] = {
                item["date"].isoformat(): {
                    "date": item["date"].isoformat(),
                    "startTime": item["startTime"],
                    "endTime": item["endTime"],
                }
                for item in desired
            }
            vehicle_settings["managedChargeSchedulingEnabled"] = True
            confirmed = vehicle_settings.get('managedChargeSchedules', {})
            if any(confirmed.get(day, {}).get(key) != value
                   for day, schedule in vehicle_settings['desiredChargeSchedules'].items()
                   for key, value in schedule.items()) or set(confirmed) != set(vehicle_settings['desiredChargeSchedules']):
                vehicle_settings['managedChargeSchedulesUnconfirmed'] = True
            self._saveChargingSupervisor()
            self._relaxed_schedule.vin = vin if allow_relaxed else None
            try:
                return self._scheduleOperation(
                    vin, "setManagedChargeSchedules", reconcile, context
                )
            finally:
                self._relaxed_schedule.vin = None

    def setManagedChargeSchedule(self, vin, schedule_date, start_time, end_time):
        result = self.setManagedChargeSchedules(
            vin,
            [
                {
                    "date": schedule_date,
                    "startTime": start_time,
                    "endTime": end_time,
                }
            ],
        )
        requested = next(
            schedule for schedule in result["schedules"]
            if schedule["date"] == str(schedule_date)
        )
        result["date"] = requested["date"]
        result["scheduleID"] = requested["id"]
        return result

    def clearManagedChargeSchedule(self, vin):
        vehicle_settings = self._getVehicleSettings(vin)
        removed_ids = []
        context = self._scheduleDiagnostics(vin, "clear")

        def reconcile(backend):
            _, current = self._readChargeSchedules(backend, vin, context)
            self._logSchedule(context, "validate_schedule_ids")
            schedule_ids = self._scheduleIDs(current)
            for schedule_id in schedule_ids:
                self._scheduleConnection(vin, context)
                self._logSchedule(context, "remove")
                vehicle_settings["managedChargeSchedulesUnconfirmed"] = True
                self.master.queue_background_task({"cmd": "saveSettings"})
                if not backend.removeChargeSchedule(vin, schedule_id):
                    self._logSchedule(
                        context, "remove", "failed", "remove_not_acknowledged"
                    )
                    raise RuntimeError(
                        f"Vehicle did not remove charge schedule {schedule_id}"
                    )
                removed_ids.append(schedule_id)
            if schedule_ids:
                _, confirmed = self._readChargeSchedules(
                    backend, vin, context, "confirm_all_schedules_cleared"
                )
                if confirmed:
                    self._logSchedule(context, "confirm", "failed", "schedules_remain")
                    raise RuntimeError("Vehicle did not confirm all schedules cleared")
            self._logSchedule(context, "confirm", "confirmed")
            vehicle_settings["managedChargeSchedules"] = {}
            vehicle_settings["desiredChargeSchedules"] = {}
            vehicle_settings["managedChargeSchedulesUnconfirmed"] = False
            self.master.queue_background_task({"cmd": "saveSettings"})
            return {
                "vin": vin,
                "removedScheduleIDs": removed_ids,
                "status": "cleared",
            }

        self._logSchedule(context, "lock", "waiting")
        with self._schedule_lock:
            self._logSchedule(context, "lock", "acquired")
            return self._scheduleOperation(
                vin, "clearManagedChargeSchedule", reconcile, context
            )

    def getManagedChargeScheduleState(self, vin):
        vehicle_settings = self._getVehicleSettings(vin)
        context = self._scheduleDiagnostics(vin, "get")

        def read_state(backend):
            state, _ = self._readChargeSchedules(backend, vin, context)
            return {
                "vin": vin,
                "enabled": vehicle_settings.get(
                    "managedChargeSchedulingEnabled", False
                ),
                "managedSchedules": vehicle_settings.get("managedChargeSchedules", {}),
                "desiredSchedules": vehicle_settings.get("desiredChargeSchedules", {}),
                "scheduleUnconfirmed": vehicle_settings.get(
                    "managedChargeSchedulesUnconfirmed", False
                ),
                "vehicleState": state,
            }

        self._logSchedule(context, "lock", "waiting")
        with self._schedule_lock:
            self._logSchedule(context, "lock", "acquired")
            return self._scheduleOperation(
                vin, "getManagedChargeScheduleState", read_state, context
            )

    def getVehicleChargeState(self, vin):
        self._getVehicleSettings(vin)
        ble = self.master.getModuleByName("TeslaBLE")
        if ble is None:
            raise RuntimeError("Tesla BLE is unavailable")
        state = ble.get_charge_state(vin)
        if state is None:
            raise RuntimeError("Vehicle charge state could not be read")
        return {"vin": vin, "state": state}

    def __getattr__(self, name):
        def method(*args, **kwargs):
            start_vin = (args[0].get("vin") if name == "car_api_charge" and args
                         and isinstance(args[0], dict) and args[0].get("charge") is True
                         else args[0] if name == "startCharging" and args else None)
            if ((name == "startCharging" or name == "car_api_charge" and args
                 and isinstance(args[0], dict) and args[0].get("charge") is True)
                    and self.master.chargingPriorityBlocksStart(start_vin) is True):
                return False
            ret = False
            priority = 100
            module_name = None
            module_ref = None

            logger.debug(
                f"VehiclePriority: Attempting to call {name} with priority fallback"
            )

            # Try each module in priority order
            while priority > 0:
                module_name, module_ref, priority = self.master.getModuleByPriority(
                    "Vehicle", priority
                )

                # If no module found at this priority level, we've exhausted all options
                if not module_ref or not module_name:
                    logger.debug(
                        f"VehiclePriority: No more modules available for {name}"
                    )
                    break

                if self._skip_module_for_command(module_name, name):
                    logger.log(
                        logging.INFO2,
                        f"VehiclePriority: commandPolicy {self.commandPolicy} excludes {module_name} for {name}",
                    )
                    continue

                if (
                    name == "car_api_charge"
                    and args
                    and isinstance(args[0], dict)
                    and args[0].get("charge") is True
                    and isinstance(self.master.settings, dict)
                    and args[0].get("vin") in self.master.settings.get("Vehicles", {})
                    and self.managedScheduleBlocksStart(args[0]["vin"])
                ):
                    return False

                if (
                    name == "car_api_charge"
                    and args
                    and isinstance(args[0], dict)
                    and args[0].get("charge") is True
                    and self.master.isVehicleStopPending(args[0].get("vin")) is True
                ):
                    logger.info(
                        "VehiclePriority: suppressing stale charge start while stop is pending"
                    )
                    return False

                # Command backends already implement their own bounded retries.
                # Retrying here multiplies BLE timeouts and delays API fallback.
                retries = (
                    0
                    if name in self.COMMAND_METHODS
                    else self._calculate_retries(priority)
                )
                max_attempts = retries + 1

                logger.debug(
                    f"VehiclePriority: Trying {module_name} for {name} (priority {priority}, {max_attempts} attempts)"
                )

                # Try this module up to max_attempts times
                for attempt in range(max_attempts):
                    try:
                        # Check if module has the requested method
                        if (name == "car_api_charge" and args and isinstance(args[0], dict)
                                and args[0].get("charge") is True
                                and getattr(self._watchdog_dispatch, "vin", None)):
                            vin = self._watchdog_dispatch.vin
                            if (self.managedScheduleBlocksStart(vin)
                                    or not self._watchdogPowerReady(
                                        vin,
                                        getattr(self._watchdog_dispatch, "relaxed", False),
                                    )):
                                return False
                        if hasattr(module_ref, name):
                            if attempt > 0:
                                logger.debug(
                                    f"VehiclePriority: Retry {attempt}/{retries} for {module_name}.{name}()"
                                )

                            module_method = getattr(module_ref, name)
                            ret = module_method(*args, **kwargs)

                            # Track success/failure
                            # TeslaAPI returns "success"/"error" strings; treat
                            # "error" as failure so the priority fallback works.
                            if ret and ret != "error":
                                logger.debug(
                                    f"VehiclePriority: {module_name}.{name}() succeeded on attempt {attempt + 1}"
                                )
                                self.master.stats["moduleSuccess"][module_name] = (
                                    self.master.stats["moduleSuccess"].get(
                                        module_name, 0
                                    )
                                    + 1
                                )
                                return ret  # Success, return immediately
                            else:
                                # Failed, but we might retry
                                if attempt < retries:
                                    logger.debug(
                                        f"VehiclePriority: {module_name}.{name}() failed, retrying ({attempt + 1}/{retries})"
                                    )
                                else:
                                    logger.debug(
                                        f"VehiclePriority: {module_name}.{name}() failed after {max_attempts} attempts, trying next module"
                                    )
                                    self.master.stats["moduleFailures"][module_name] = (
                                        self.master.stats["moduleFailures"].get(
                                            module_name, 0
                                        )
                                        + 1
                                    )
                        else:
                            logger.debug(
                                f"VehiclePriority: {module_name} does not have method {name}"
                            )
                            break  # Method doesn't exist, don't retry
                    except Exception as e:
                        # Log failure and continue to next attempt or module
                        if attempt < retries:
                            logger.debug(
                                f"VehiclePriority: Exception in {module_name}.{name}() on attempt {attempt + 1}: {str(e)}, retrying"
                            )
                        else:
                            logger.debug(
                                f"VehiclePriority: Exception in {module_name}.{name}() after {max_attempts} attempts: {str(e)}, trying next module"
                            )
                            self.master.stats["moduleFailures"][module_name] = (
                                self.master.stats["moduleFailures"].get(module_name, 0)
                                + 1
                            )
                        continue

            logger.debug(
                f"VehiclePriority: All modules exhausted for {name}, returning {ret}"
            )
            return ret

        return method
