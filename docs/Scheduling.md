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
state. Changed intent is persisted synchronously and marked unconfirmed before
vehicle I/O; persistence failure prevents dispatch. Starts remain blocked until
a complete authoritative set or clear reconciliation confirms vehicle state.
Successful clear empties both maps; a failed mutating clear retains both with
the uncertainty marker. A read-only query does not resolve that marker.
`getManagedChargeScheduleState` exposes these as `desiredSchedules`,
`managedSchedules`, and `scheduleUnconfirmed`.

An intended active window lacking trustworthy confirmation returns
`schedule_unconfirmed` after physical identity and fresh target evidence are checked.
`scheduleConfirmed` distinguishes intended boundaries from confirmed permission.
Home Assistant may spend an existing same-date recovery reservation to reconcile
the desired set, requiring exact authoritative readback before the ordinary start
guards run. A failed reconciliation consumes that reservation but never starts.
An unresolved later intended date cannot replenish the date-scoped budget.
Reconciliation time counts toward the 900-second telemetry freshness bound.

A requested today window is installed with the planner's future start. An
already-active intended window is not pinned to a past start: if the planner
omits today, an idle car gets the next quarter start with the active end,
while a car already drawing keeps its session through the charge guard.
Confirmed boundaries still require exact authoritative readback before reuse.
Successful reconciliation synchronizes desired and confirmed sets; explicit
clear/target-reached clearing remain authoritative. Missing demand telemetry
preserves schedules rather than being interpreted as zero demand. An expired
daily minimum no longer excludes remaining periods within the permitted price
ceiling.

Connector electrical discovery is distinct from vehicle-command authority. A
fresh non-error connector in ambiguous ready state may receive a reserved minimum
offer, with one unknown connector taking a 60-second fair turn. Existing offers,
reported pilot limits and actual draw remain reserved; known vehicles have priority.
Discovery never permits targeting a historical VIN. Vehicle commands still require
a fresh verified identity and the managed-window and electrical guards above.

The MQTT `all/currentMeasurement` companion contains aggregate current/freshness
and `connectors`, mapping connector IDs to genuine `[epoch, amps, valid]` heartbeat
samples bounded to 90 seconds/100 entries per connector. HA pairs each connector
independently with the meter report before summing charger subtraction. Mixed-time
current sums must not be assigned another connector's earlier timestamp. Cached
polls and retained-message replay do not create fresh observations.
Every watchdog endpoint response is journaled with sanitized SOC/limit/age and full
result detail; no access tokens or configuration credentials enter this audit record.

Explicit supervised checks/recovery may obtain missing SOC/limit evidence through
a complete direct BLE charge-state read after verified home identity and active
window checks. Reuse is in-memory, scoped to VIN/window, with age measured from the
original read start and a 900-second expiry. Reuse never refreshes observation age.
HA retains ownership of grace, attempt reservation and recovery spacing.

Verified connector identity establishes home presence without network latency.
GPS refresh/calibration runs on a dedicated worker, preserving stale-fix rejection,
fresh physical identity revalidation, and sunrise/settings updates. Neither the
RS485 heartbeat loop nor the VIN-query worker may wait for that network fetch.

## Home Assistant charging priority

Publish a configured vehicle VIN or `equal` to retained MQTT topic
`TWC/control/chargingPriority`. The preference is persisted as
`chargingPriorityVIN`; `/api/getStatus` exposes `chargingPriority` with selected
VIN, eligibility and held-vehicle stop/current confirmation. Unknown VINs are
rejected. This is capacity selection, not a start command or permission to
override managed windows, owner charge limits, pause or HA recovery budgets.

Electrical allocation is independent of scheduling, SOC and automatic-start
eligibility. A single car drawing at least 1 A receives the full available site
allowance, capped by its connector limit. In `equal` mode, both active cars share
the allowance. In VIN priority mode, the selected car gets all available current
while active; another active car is stopped through BLE/API and blocked from
restarting until the selected car is idle. If the selected car is idle, the other
car gets the allowance. An idle vehicle's unused pilot and outstanding offer do
not reserve a share. Existing actual consumption still reduces available headroom
during current reductions. Fresh electrical measurements remain mandatory.

The HA selector exposes Loki, Thor and Equal. Changing mode invalidates queued
priority-owned stops; dispatch rechecks the current policy. Idle cars are not
stopped merely to reclaim capacity, and no unused share is reserved.
Scheduling still guards automatic starts, not distribution to an already charging
vehicle. No load-balancing decision changes owner battery limits or recovery budgets.
This is feedback control, not electrical isolation: a second car can begin drawing
before the next heartbeat and current reduction. Site phase protection remains active.
