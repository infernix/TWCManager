# Charge Scheduling

## What's changing?

In v1.2.1, we (finally) introduce a new Charge Scheduling UI, and with it a few new Charge Scheduling features.

Unfortunately, these features are not directly backwards compatible. For this reason, the approach involves taking 3 key steps towards a migration to the new scheduling functions:

   * Step 1: Introduce UI and gather feedback, with previous functionality level available

      * In this stage, features such as setting Charge Times per Day, and scheduling charges down to the minute are exposed in the new UI and can be configured, but will be written in a backwards-compatible format as well as a new format, with only the current level of Charge Scheduling support (single schedule across multiple days) being implemented.

      * This allows configuration of Charge Schedule using the new Web UI, but also allows us to structure the new UI in a way that takes advantage of new features. It will still be compatible with the old Web UI, and allows configuration of scheduling with a partial feature set from the new Web UI.

   * Step 2: Migration of existing Charge Schedule settings to new configuration structure

      * Step 2 will occur sometime after the initial Step 1 implementation, but will only occur in instances where the new UI has not been used - existing deployments. This will migrate current settings to the new structure on a once-off basis

   * Step 3: Deprecation of old interface

      * Step 3 involves the Charge Policy code being switched from the old configuration parameters to the new configuration parameters, and the enabling of new functionality. At this point, the legacy Web UI will no longer be capable of configuring Charge Scheduling.

## Home Assistant supervised vehicle recovery

`POST /api/checkVehicleCharging` accepts a JSON object with `vin`, optional
`action` (`check`, `recover`, `pause`, `resume`, or `release`; default `check`),
optional boolean `supervise` (default false), and nullable numeric `soc`,
`chargeLimit` (0–100), and `telemetryAge` (seconds).

`check` never wakes or commands a vehicle. `supervise: true` explicitly persists
per-VIN Home Assistant ownership and suppresses legacy automatic vehicle starts.
`release` disables that ownership. `pause` persists the active confirmed schedule
date; it survives same-date replanning and blocks all automatic starts until
`resume` or a different confirmed schedule date. These actions do not stop an
already charging vehicle. State is stored under each vehicle's
`chargingSupervisor` settings key; no backend retry counters or timers exist.

Home Assistant owns grace, recovery attempt budgets, minimum retry spacing,
verification and notifications. It must persist its attempt before requesting
`recover`. Recovery requires explicit ownership, a confirmed active local managed
window, fresh physical currentVIN identity and heartbeat, fresh SOC/limit telemetry
(at most 900 seconds old), an unmet existing charge limit, no pending stop or
shutdown, and sufficient live per-car allocation under the existing electrical
clamp. Commands use the normal VehiclePriority policy path. Guards are rechecked
after wake and before start; no new power budget or battery limit is set.

Responses contain `vin`, `status`, `detail`, `window`, `date`, `start`, `end`,
`currentAmps`, `heartbeatAge`, `sustainedSeconds`, and `powerReady`. Window identity
is `YYYY-MM-DDTHH:MM/HH:MM`; date is the starting schedule date, including for an
overnight window. Date/start/end are null outside any known active window.
Measurement fields are null without fresh same-VIN heartbeat evidence. `charging` requires
at least 30 seconds of consecutive received heartbeats drawing at least 1 A,
with no stale gaps; request-time passage alone never counts as sustained draw.
`recovering` means command acknowledgement, not measured success.

Operational statuses return HTTP 200: `outside_window`, `paused`, `charging`,
`verifying`, `target_reached`, `waiting_for_power`, `unverified`, `idle`,
`recovering`, `failed`, `schedule_unconfirmed`. Malformed inputs return 400; unavailable vehicle control
or failed supervisor-state persistence returns 503. A passive `release` returns
the ordinary snapshot status after disabling ownership.

Validated schedule requests persist `desiredChargeSchedules` separately from the
last authoritative `managedChargeSchedules` readback. Failed connection, write,
or readback never discards the last confirmation or promotes intent to confirmed
state. `managedChargeSchedulesUnconfirmed` is set immediately before a vehicle
write and blocks starts until a complete set or clear reconciliation confirms
vehicle state. Pre-write connection/read failures retain usable confirmation.
Successful clear empties both maps; a failed mutating clear retains both with
the uncertainty marker. A read-only query does not resolve that marker.
`getManagedChargeScheduleState` exposes these as `desiredSchedules`,
`managedSchedules`, and `scheduleUnconfirmed`.

An intended active window lacking trustworthy confirmation returns
`schedule_unconfirmed`, with window/date/start/end identifying that intended
window (or the last confirmed active window after a failed clear). It never
dispatches recovery and provides no physical measurement claims. Home Assistant
must alert without consuming or resetting its recovery budget; only a confirmed
window can authorize recovery. Re-submit the desired set or clear after physical
connection returns to reconcile; no retry wakes a disconnected vehicle.

An enabled, already-active local-today confirmed window is retained during set
reconciliation only when its exact ID and boundaries still match authoritative
vehicle readback. Reduced energy demand cannot postpone its start mid-window;
future days remain optimized. Explicit clear and target-reached clearing are
unchanged. Requested intent and the returned confirmed set may therefore differ.

Connector electrical discovery is distinct from vehicle-command authority. A
fresh non-error connector in ambiguous ready state may receive a reserved minimum
offer, with one unknown connector taking a 60-second fair turn. Existing offers,
reported pilot limits and actual draw remain reserved; known vehicles have priority.
Discovery never permits targeting a historical VIN. Vehicle commands still require
a fresh verified identity and the managed-window and electrical guards above.

The MQTT `all/currentMeasurement` companion contains actual-heartbeat timestamps,
aggregate current, validity and at most 90 seconds/100 samples of current history.
Unchanged actual measurements publish without the ordinary telemetry rate limit;
cached polls and retained-message replay do not create fresh observations. HA uses
this history to pair meter and charger observations before subtracting charger load.
Every watchdog endpoint response is journaled with sanitized SOC/limit/age and full
result detail; no access tokens or configuration credentials enter this audit record.
