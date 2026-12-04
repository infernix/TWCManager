# HTTP Control Module

## Introduction

The HTTP Control module allows control of the TWCManager Tesla Wall Charger controller via an in-built HTTP web server.

The web-server is multi-threaded (ie, it can be managed by multiple clients simultaneously), but does not support HTTPS encryption. It listens on Port 8080. As of release v1.1.5, it does not currently have any configurable options (but will in the future).

### HTTP Control Module vs IPC Web Interface

There are two separate interfaces for managing TWCManager via web browser. These are:

   * WebIPC - The original web interface bundled with TWCManager
   * HTTPControl - The new in-built web interface
   
**Benefits of HTTPControl**

   * Tightly integrated with the TWCManager controller. Less development lead-time to add functions.

**Drawbacks of HTTPControl**

   * Does not support HTTPS encryption.

### Status

| Detail          | Value          |
| --------------- | -------------- |
| **Module Name** | HTTPControl    |
| **Module Type** | Status         |
| **Status**      | In Development |

## Configuration

The following table shows the available configuration parameters for the MQTT Control module.

| Parameter   | Value         |
| ----------- | ------------- |
| enabled     | *required* Boolean value, ```true``` or ```false```. Determines whether we will enable HTTP control. |
| listenPort | *optional* HTTP Web Server port. Defaults to port 8080. |

### JSON Configuration Example

```
"control": {
  "HTTP": {
    "enabled": true,
    "listenPort": 8080
  }
}
```

## Using the HTTP Web Interface

If you have enabled HTTPControl, access it via the specified port. For example if your TWCManager machine is 192.168.1.1 and listenPort is 8080, access the HTTP interface with the following URL:

<a href="http://192.168.1.1:8080/">http://192.168.1.1:8080/</a>

## Using the API Interface

The HTTPControl web server provides an API interface under the /api URL root. The following methods are used when interacting with the API interface:

   * GET requests for requesting information or parameters
   * POST requests for performing actions or providing data

The following API endpoints exist:

| Endpoint                    | Method | Description                                       |
| --------------------------- | ------ | ------------------------------------------------- |
| [addConsumptionOffset](control_HTTP_API/addConsumptionOffset.md) | POST | Add or Edit a Consumption Offset value | 
| [cancelChargeNow](control_HTTP_API/cancelChargeNow.md) | POST | Cancels active chargeNow configuration        |
| [chargeNow](control_HTTP_API/chargeNow.md)             | POST  | Instructs charger to start charging at specified rate |
| [deleteConsumptionOffset](control_HTTP_API/deleteConsumptionOffset.md) | POST | Delete a Consumption Offset value |
| getConfig                | GET    | Provides the current configuration                |
| [getConsumptionOffsets](control_HTTP_API/getConsumptionOffsets.md) | GET | List configured offsets               |
| getPolicy                | GET  | Provides the policy configuration                 |
| getSlaveTWCs             | GET  | Provides a list of connected Slave TWCs and their state |
| getStatus                | GET  | Provides the current status (Charge Rate, Policy) |
| getUUID                  | GET  | Provides a unique ID for this particular master, based on the physical MAC address |
| [saveSettings](control_HTTP_API/saveSettings.md)         | POST | Saves settings to settings file |
| [sendStartCommand](control_HTTP_API/sendStartCommand.md) | POST | Sends the Start command to all Slave TWCs    |
| [setSetting](control_HTTP_API/setSetting.md)             | POST | Set settings directly via API |
| [sendStopCommand](control_HTTP_API/sendStopCommand.md)   | POST | Sends the Stop command to all Slave TWCs     |
| [setScheduledChargingSettings](control_HTTP_API/setScheduledChargingSettings.md)  | POST | Saves Scheduled Charging settings --> can be retrieved with getStatus |
| getVehicleChargeSchedules | GET | Read vehicle charging schedules; requires `?vin=...` |
| setVehicleChargeSchedule | POST | Reconcile a vehicle to an authoritative set of enabled charging schedules |
| clearVehicleChargeSchedule | POST | Remove all charging schedules from a vehicle |
| setVehicleChargeScheduleMode | POST | Enable or disable TWCManager's charging-start guard |
| setVehicleChargeNow | POST | Grant or revoke a time-limited per-VIN tariff bypass |

### Authoritative vehicle charging schedules

These endpoints use `VehiclePriority` and an enrolled vehicle key. Under the default
`prefer_ble` policy, TeslaBLE is tried first; Tesla Owner API is the fallback.
`ble_only` and `api_only` also apply, including schedule reads because they wake the car.
`setVehicleChargeSchedule` accepts either the legacy single-window fields `vin`, `date`
(`YYYY-MM-DD`, within seven days), `startTime`, and `endTime`, or `vin` plus a
non-empty `schedules` list whose entries contain those three window fields. At most one
window per date is accepted. Times use `HH:MM` in the configured home timezone. The
request owns **all charging schedules** in the selected vehicle, including disabled,
untracked, and other-location schedules. Preconditioning schedules are not changed.
An end time at or before the start time belongs to the following day. In particular,
`00:00` to `00:00` represents a whole local day, not an empty window.

Set, clear, and schedule-read operations require the VIN to be physically connected
to a managed home Wall Connector. Eligibility uses `currentVIN`, heartbeat presence,
and a heartbeat younger than `interfaces.RS485.slaveTimeout` (default 26 seconds).
`lastVIN`, a home geofence, or the vehicle's generic plugged-in status are not sufficient.
Connection is rechecked before each schedule transport operation and before fallback.
Disconnected requests return HTTP 503 without waking the car; a request rejected
before reconciliation also leaves its stored schedule metadata unchanged.

The Home Assistant planner triggers on the two chargers' `currentVehicleVIN` MQTT
topics and verifies the current connections through the read-only `getSlaveTWCs`
endpoint. Only connected cars receive schedule updates or clears. Waking is allowed
while connected. VIN events bypass telemetry rate limiting so rapid unplug/replug
cannot lose the connection trigger. If scheduling is disabled while a car is away,
its in-car schedule is left alone and cleared when it reconnects.

The planner uses the tax-inclusive Zonneplan quarter-hour forecast. Its adjustable
`input_number.twc_charge_price_allowance` is in **cents/kWh**, initialized to `1`.
It finds each complete local day's minimum and expands through adjacent quarters
priced at or below **minimum + allowance**. This is an absolute allowance, not a
percentage, so zero and negative tariffs work without a special pricing rule.
Battery capacity, state of charge, and assumed charging power do not determine
the window; each car's own charge limit stops charging when it is full.
When today still has an eligible window, the planner retains it and independently adds
tomorrow's window once tomorrow's complete forecast is published. Both one-time dated
windows are stored in the car, so tomorrow survives Home Assistant or TWCManager being
offline at midnight. After today's eligible windows end, reconciliation removes the
expired window and keeps tomorrow. Separated tied minima remain separate candidate
runs; expensive quarters are never bridged. If today's tariff forecast is unavailable,
the planner clears vehicle schedules so normal unscheduled charging can continue and
raises a Home Assistant alert.

Forecast publication, allowance changes, startup, enabling, and charger VIN events
trigger planning, with quarter-hourly reconciliation for window rollover.
Missing, invalid, duplicated, or noncontiguous prices in today's forecast prevent
schedule changes rather than treating missing prices as free. Day completeness
uses local-midnight timestamps, including 92- and 100-quarter daylight-saving days.

The exact authoritative set of enabled schedules is retained. Matching schedules are
preserved, missing schedules are added, and schedules outside the desired set are
removed. Success requires vehicle readback confirming exactly that set. A read/write/
confirmation failure retries the entire reconciliation through the next permitted
backend, starting with a fresh vehicle read. If no backend confirms success, it returns
HTTP 503; removal may already have occurred when a later command fails. Successful
set/clear/read responses include `backend` (`TeslaBLE` or `TeslaAPI`).

`clearVehicleChargeSchedule` accepts only `vin` and confirms that no charging schedules
remain. `setVehicleChargeScheduleMode` accepts `vin` and a boolean `enabled`; it changes
TWCManager's guard, not the vehicle schedule. When managed mode and `respectVehicleSchedule`
are enabled, TWCManager does not issue charging-start commands outside the managed
window, including when no valid window exists. Disabling the guard does not delete
vehicle schedules; use the clear endpoint separately.

Running-session enforcement observes a verified vehicle's measured current. A draw must
persist for 30 seconds before it is treated as a charging session, so normal plug-in
transients are ignored. A confirmed active window permits the session; any other
sustained draw is stopped via a targeted urgent stop, and the stop obligation persists
until measured current ceases and is not discharged by a later schedule installation.
A confirmed future window does not authorize charging: vehicles can draw briefly while
waiting, so schedule presence is not proof of manual intent. Enforcement is disabled
when managed scheduling is disabled or `respectVehicleSchedule` is false, and it cannot
prevent draw while the physical VIN is unknown. An active window allows the session;
if it ends while the car keeps drawing, a 120-second grace applies before the stop. An
unauthorized draw gets a 30-second grace. Preconditioning is not stopped: fresh vehicle
telemetry must report `Charging` before a stop is queued. Stop attempts use bounded
backoff and are logged as an error if draw persists; they are not silently abandoned.

`setVehicleChargeNow` accepts `vin`, `enabled`, and optional `durationMinutes` (1-720,
default 240). Enabling grants a time-limited per-VIN tariff bypass without changing the
in-car schedule set, clears any schedule-owned stop, and queues an immediate start when
the car is connected. Disabling revokes the grant and queues an explicit stop for that
VIN, even when the charger lacks a fresh VIN. The grant is persisted with an absolute
expiry; expiry re-applies enforcement. There is no automatic manual-intent inference:
an un-granted Tesla-app Start outside a window is stopped after the grace period.
Disabling managed scheduling remains a global maintenance bypass and still clears
schedules.

#### Tesla Owner API fallback

The fallback uses the **Owner/private API**, not Fleet API. It reuses the existing Owner
access/refresh tokens and the selected vehicle's enrolled BLE key. Authentication uses
TLS 1.3; vehicle discovery uses `/api/1/products`. Schedule operations require signed
Vehicle Command Protocol messages, with the numeric vehicle ID in the Owner URL and
the VIN in the signature. Ordinary unsigned schedule commands are not sufficient.

Build the helper with Go 1.23 or newer from `tools/tesla-owner-command`:

```sh
go build -trimpath -o /home/gerben/gobin/tesla-owner-command .
```

Set `config.teslaOwnerControlPath` to that executable. Leave `teslaApiClientID` unset
or set it to `ownerapi`; no Fleet registration, client secret, or billing setup is needed.
The helper accepts credentials only through stdin, keeps the private key in memory,
and refuses any HTTP destination other than `https://owner-api.teslamotors.com`.
Each helper invocation has a 90-second deadline. Allow clients enough time for BLE
failure plus Owner read/remove/add/readback; the Home Assistant requests use 600 seconds.
