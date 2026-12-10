# Configuration

Add the integration once (**Settings > Devices & services > Add integration > EV Charge and
Monitoring**). Then add **tariffs**, **locations** and **vehicles** from the integration page.
Each one can be changed later with **Reconfigure**.

## Tariffs

**Tariff type**:

- **Simple**: one price per kWh, fixed (**Price**) or read from an entity (**Price entity**).
- **Bi-hourly** or **tri-hourly**: a fixed price per ERSE period, in the **ERSE periods**
  section. Bi-hourly needs the **Vazio** and **Fora de vazio** prices; tri-hourly needs the
  **Vazio**, **Cheias** and **Ponta** prices. **Cycle**: daily or weekly, as in your contract.

The currency is the one set in Home Assistant.

A session at a bi- or tri-hourly tariff is split by ERSE period (the session's tariff split),
and its price is the average of that split. A session without a power timeline (imported,
added by hand, moved or discarded) is spread evenly from its start to its end.

**New ERSE periods from** (optional): ERSE changes the BTN periods; your grid operator switches
each meter between 1 July and 31 December 2027. Set the date the operator gives you. From
00:00 of that day (local time), sessions use the new periods; before it, and while the field is
empty, they use the old periods. From 1 July 2027 a bi- or tri-hourly tariff without this date
shows a repair issue. Stored sessions keep their cost: a change to the tariff does not re-price
them.

## Locations

| Field | Meaning |
| --- | --- |
| Zone | A session belongs to the location whose zone contains the car when charging starts. |
| Tariff | The tariff for sessions at this location. |
| Meter | No own meter, or **Own meter, manual reading** (see below). |

Sessions outside every location use **Price at other / public locations** (integration
**Configure** options).

The location sensors for this month (energy, cost, sessions, and the meter energy, losses and
divergent count) include all sessions of the month: live, imported and manual, and a charge in
progress once it is above the minimum session energy. An import, a manual session or a delete
changes them at once. Every location sensor has the attribute `location_id` (the same value as in the
`get_sessions` rows). The sensor **To complete** also has `missing`: for each session, `start`, `end` or
`both`. In the Energy dashboard, use only the location external statistic, not the
location **Energy this month** sensor. A charge that spans midnight at the end of a
month counts in the month in which it started: the location month sensors stop counting it at
the rollover, and the export and the statistics put all of it in the old month.

The vehicle sensors **Energy this month**, **Cost this month**, **Total energy** and **Total cost**
also include all sessions of that vehicle (live, imported and manual); an implausible session does
not count until it is accepted. An import, a manual session or a delete changes them at once, so
**Total energy** can go down (state class `total`). In the Energy dashboard, use only the vehicle
external statistic, not these sensors: they count an imported session in the hour of the import,
and a deleted session lowers them.

**Losses this month** is (meter energy − car energy) / car energy, in %, with 1 decimal, for
sessions with both readings. When the meter shows less than the car, the sensor shows 0; the
export keeps the negative value.

### Own meter (manual reading)

For a location with its own energy meter, the integration asks for the start and end readings of
each session and checks them against the car energy.

| Field | Meaning |
| --- | --- |
| Meter decimals | Decimals shown by the meter (default 1). |
| Initial reading | The meter reading when you set it up. |
| Phone for reading requests | A `notify.mobile_app_<device>` action. Empty: a persistent notification lists the sessions to complete. |
| Cross-check limit (% and kWh) | Meter energy above the car energy by more than this is divergent (default 20 %). |
| Allowed meter below car (%) | Meter energy below the car energy by more than this, or by more than one meter step, is divergent (default 3 %; 0 %: one meter step only; at most 50 %). |
| Remind after (hours) | One reminder when the end reading is still missing (default 12 h). |
| Create a Repairs issue on divergence | Also raise a Repairs issue for a divergent session. |

At each start of the integration, and so after each change to the meter decimals, the
cross-check limits or the allowed meter below car, the marks of the location's sessions are
checked again with the current values:

- A session that is now inside the limits becomes verified; one that is now outside them
  becomes divergent.
- A session that you accepted stays accepted.
- No phone notification is sent. But a live session that becomes divergent gets a Repairs issue
  when **Create a Repairs issue on divergence** is on. Imported and manual sessions never get one.

Readings can also be typed in the location's **Meter reading** box, then saved with **Register
start reading** or **Register end reading**.

## Vehicles

Only **Charging power** is required. The other sensors make detection more robust.

| Field | Meaning |
| --- | --- |
| Charging power | The car's charging power sensor (W or kW). |
| Charging status | Optional. **Status values that mean "charging"** are in the second step (default `Charging`). |
| Plug state | Optional. The connected / disconnected values are in the second step (default `Connected` / `Disconnected`). |
| State of charge | Optional. Gives the SoC gained and the energy-vs-SoC check. |
| Location tracker | Optional. Used only to find the zone when a session starts; coordinates are never stored. |
| Usable battery capacity | For the energy-vs-SoC check (kWh). |

When a charging status or a plug state is set, a second step asks for its values. For an enum
sensor the list shows the sensor's own states; for a binary sensor it shows `on` and `off`, and
`on` (charging, connected) and `off` (disconnected) are selected when no values are saved. You can
also type your own values. For another sensor, type the values. A list you leave empty uses the
default. When you remove the entity, its saved values stay.

### Advanced detection

| Field | Default |
| --- | --- |
| Minimum charging power | 200 W |
| Start after charging for | 1 min |
| End after no charging for | 3 min |
| Merge sessions closer than | 15 min |
| Ignore sessions below | 0.2 kWh |

Car sensors that update only about every 5 min: set **Start after charging for** and **End after
no charging for** to 6 min. One stale or short value then does not start a session or send a
"charging finished" alert.

### Savings vs diesel

Optional. With these settings, the vehicle gets an external statistic
`ev_charge_monitor:vehicle_<id>_savings`, in the Home Assistant currency.

| Field | Meaning |
| --- | --- |
| Diesel consumption | L/100 km of the diesel car to compare with. Default 5.5. |
| Fixed fuel price | Price per litre. |
| Fuel price entity | Optional. Its numeric state wins while it is available; otherwise the fixed price. |
| Odometer | The car's odometer sensor, in km. |

Each hour: km driven in that hour × consumption / 100 × fuel price − the EV cost of that hour
(the same value as the cost statistic). The km come from the odometer's hourly long-term
statistics, else from its state history. A lower odometer value (a reset), or a rise of more
than 300 km in one hour (for example a 0 at a restart, then the real value), gives 0 km for that
hour. The odometer and price values used are kept, so the past hours do not change when the
state history is purged. The series starts at the first stored session of the vehicle and is rebuilt every hour and
when the sessions change. There is no savings statistic without a consumption, a price (fixed or
entity) and an odometer.

### Charge ETA and alerts

The vehicle always has a **Charge ETA** sensor (a timestamp): while it charges, the time it
reaches the target charge. It uses the car's own time when one is set, else
(target − SoC) × usable capacity / (power × 0.95). It needs one of the two, and is empty when the car
does not charge.

| Field | Meaning |
| --- | --- |
| Target charge | Optional, %. Empty: the ETA is to 100 %, and there is no target or early-stop alert. |
| Car's time to full | Optional. The car's end time (a timestamp) or its remaining time (s, min, h or d). It counts as the time to the target, so leave the target empty or set it to the car's own limit. |
| Phone for alerts | Optional. A `notify.mobile_app_*` service. Without it there are no alerts. |
| Alert before the ETA | Default 15 min. 0: off. |
| Cable still connected alert after | Default 15 min after charging stopped. Only outside your locations (public chargers with idle fees) and only with a plug state. 0: off. |

Alerts, each at most once per session: **Charge almost done** (the ETA is within the set
minutes), **Target reached**, **Charging stopped** (paused or ended more than 2 % below the target with
the plug still connected; needs a plug state) and **Cable still connected**. They are checked
every minute, so one can come up to a minute late.

### Km limit (leasing / renting)

Optional. For a car with a km limit in its contract. It needs the **Odometer** of the savings
section. With a contract, the vehicle gets 7 more sensors.

| Field | Meaning |
| --- | --- |
| Contract start | The first day of the contract. |
| Contract end | The day the contract ends (not counted). |
| Km limit counts | **Per contract year** (from each anniversary of the start date) or **For the full contract**. |
| Km limit | The km allowed per contract year, or for the full contract. |
| Odometer at the contract start | The odometer value at the start date. |
| Price per excess km | Optional. Without it, the excess cost is unknown above the limit. |
| Credit per km under the limit | Optional. Only if the contract pays back the km not used. |
| Alert again every | Default 10 % of the limit. 0: the first alert only. |

The first four fields go together: fill all of them, or none (no contract).

| Sensor | Value |
| --- | --- |
| Contract km used | Km since the start of the period (the contract year, or the full contract). Attributes: period start and end, `limit` (the km limit of the period, in km), and `year_start_estimated`. |
| Contract km left | Limit − km used. Negative: above the limit. |
| Contract km forecast (90-day pace) | Km used + the km per day of the last 90 days × the days left. |
| Contract km forecast (average pace) | Km used + the km per day since the contract start × the days left. |
| Forecast excess km | The 90-day forecast above the limit; 0 under it. |
| Forecast excess cost | Excess km × price per excess km. Under the limit: − km under × credit, or 0. |
| Max km per day | The km left / the days left: the pace that keeps you on the limit. |

The paces need 7 days of data. Without an odometer value 90 days ago, the 90-day pace is the
average pace. A short last contract year has the limit prorated by days. The odometer at each
anniversary comes from the odometer's statistics or history, and is kept; with no value at the
anniversary, the first value after it is used and `year_start_estimated` is true. After the
contract end, the values stay at the end of the contract (unknown until the odometer at the end
is read from its statistics or history).

With a **Phone for alerts** (Charge ETA and alerts section), a push comes when the forecast
excess goes above 0 km, then again at each step (default 10 % of the limit). It gives the km
and, with a price, the cost. It is checked once per hour, and a level is sent at most once per
period. The contract values are not in diagnostics or logs.

## Card and side panel

The card (`custom:ev-charge-monitor-card`) and the side panel load with the integration; no
resource to add. They read the sessions with `get_sessions` and `get_monthly_totals`, so they
show what the actions return.

| Card option | Meaning |
| --- | --- |
| `vehicle` | Required. The vehicle device id. The card picker and the editor fill it. |
| `entry` | Optional. The config entry id. Default: the entry of the vehicle. |
| `tab` | Optional. The tab shown first: `month`, `sessions`, `chart` or `contract`. The Contract tab shows only for a vehicle with a contract; otherwise `contract` falls back to `month`. |

The panel has one `get_sessions` call for each config entry. Its period filter sets `start`:
**This month** is the first day of the month, **Last 30 days** is 30 days back, **This year** is 1 January;
**All** sends no `start`. The panel never sends `end`. Vehicle, location, source and status are
filters in the browser. The sidebar title follows the Home Assistant language: `pt` gives
**Carregamentos**, any other language gives **Charging**. The panel is open to all users
(`require_admin` is off); the edit and delete buttons show only for an administrator, and the
actions refuse everyone else (see below).

## Actions

| Action | What it does |
| --- | --- |
| `get_sessions` | Returns the sessions that match the filters (vehicle, location, `start` and `end` dates, limit), with totals. Each row has a `meter` object at a meter location (`start` and `end` readings, `kwh`, `status`, `missing`), else `null`. |
| `get_monthly_totals` | Returns, for each of the last `months` local months (1 to 36, default 12, the current month included), the sessions, energy and cost, in total and per location (also `other` and `unknown`). Optional `vehicle`. Each session counts in the month of its start, as in the month sensors; an implausible session does not count. A month with no session is listed with zeros. The values come from the recorder: if the recorder statistics are not available, the action fails (`recorder_unavailable`). See below. |
| `import_sessions` | Imports past sessions from the recorder history. A dry run stores nothing; a real import stores the new sessions, skips the ones that overlap stored sessions and sends one summary notification. |
| `add_session` | Stores one past session by hand. The live sensors do not change. |
| `delete_session` | Deletes one imported or manual session (not a live one). Its meter readings become standalone again, and the energy and cost statistics of its vehicle and location are rebuilt from the stored sessions. A dry run (the default) changes nothing. |
| `accept_session` | Accepts one implausible imported session (see below): it counts again, and a later import never marks it again. |
| `set_session_cost` | Overwrites the cost of one stored session (live, imported or manual) with the value you give. Energy, times and location stay as recorded. Totals, month sensors, cost statistics and savings use the new cost. The original cost is not kept and there is no way to clear the correction. The vehicle's **Last session cost** number does the same for the last finished session. |
| `add_meter_reading` | Stores a reading of a location's own meter. |
| `edit_meter_reading` | Changes a stored reading. |
| `delete_meter_reading` | Removes a stored reading. |
| `set_session_meter` | Sets the start and end readings of a session, or accepts a divergence. |
| `export_meter_readings` | Returns the sessions of a meter location in one month, with totals, and optionally a table as text. Each row has a `source`: `live`, `imported` or `manual`. |
| `match_meter_readings` | Links the standalone readings of a meter location in a period to the one session that starts or ends near each reading. A start or an end can be up to the window (default 120 min) before or after the reading; when one session is both, the nearer one counts. A dry run (the default) stores nothing; readings with no candidate or more than one stay standalone and are listed. It can also move an imported session from `unknown` (see below). |

`get_sessions` takes `start` and `end` as dates in the Home Assistant time zone. `start` counts
from 00:00 of that day, and `end` is inclusive (to the end of that day). `end` before `start`
fails (`end_before_start`). Without them, all stored sessions match. `limit` keeps the newest rows.

### Monthly totals statistics

For `get_monthly_totals`, the integration writes one more family of external statistics: for each
vehicle and location pair (also `other` and `unknown`), three series: energy (kWh), cost and
sessions. Example id: `ev_charge_monitor:start_<vehicle id>_<location id>_energy`. Each session
gives one row in each series, at the hour of its start (UTC), with its full energy, its full cost
and 1. In a time zone with a half-hour offset, a session in the first half hour of a month has its
row at the next hour, so it stays in its month. These series are not for the Energy dashboard: use
the location series. They are rebuilt from the stored sessions at each start, so if you delete them
(Developer tools, Statistics), a restart brings them back. A session at a location that you removed
still counts, under its location id.

### Who can use the actions

| Action | Administrator | Other user | No user (automation, script) |
| --- | --- | --- | --- |
| `get_sessions`, `get_monthly_totals`, `export_meter_readings` | Yes | Yes | Yes |
| `import_sessions`, `add_session`, `delete_session`, `accept_session`, `set_session_cost`, `add_meter_reading`, `edit_meter_reading`, `delete_meter_reading`, `set_session_meter`, `match_meter_readings` | Yes | `Unauthorized` | Yes |
| Phone notification actions (**Use**, **Enter value**, **Fix reading**, **Accept**) | Yes, if the phone is registered under an administrator | No change | Not applicable |

Only an administrator can change sessions and readings. The edit actions (`import_sessions`,
`add_session`, `delete_session`, `accept_session`, `set_session_cost`, `add_meter_reading`,
`edit_meter_reading`, `delete_meter_reading`, `set_session_meter`, `match_meter_readings`) refuse a
user that is not an administrator with an `Unauthorized` error, and change nothing. An automation
or a script that runs on its own (no user) can still use them. The read actions (`get_sessions`,
`get_monthly_totals`, `export_meter_readings`) stay open to all users. The same rule applies to the dashboard
entities that write: the **Register start reading** and **Register end reading** buttons, and the
vehicle's **Last session cost** number.

The phone notification actions (**Use**, **Enter value**, **Fix reading**, **Accept**) work
only when the phone is registered in the Companion app by an administrator. A tap from the phone
of another user changes nothing: the log shows one warning, no reply is sent, and the
notification stays, so an administrator can still answer it. Register the reading-request phone
under an administrator.

### Implausible imported sessions

An imported session is **implausible** when its average power (kWh divided by the time from
start to end) is above the import limit, or when it has energy and no duration. The limit is a
field of `import_sessions`: `max_kw` (default 22 kW) at a configured location, and `max_kw_other`
(default 250 kW, for fast DC charging) at other or unknown places.

- The response marks it with the `implausible` flag and its `avg_kw`, and lists it under
  `implausible`. `totals.implausible_new` and `totals.implausible_existing` count the new and the
  stored ones; `totals.counted_energy_kwh` is the kWh of the new sessions that count. The summary
  notification gives the counted kWh and both counts. A duplicate row has the flag only when the
  stored session has it or gets it in this import.
- It is stored, but it does not count in the energy and cost statistics, the location month sensors or the
  `get_sessions` totals. `get_sessions` still lists it, with the flag, so `totals.sessions` can be
  less than the number of rows.
- The meter month sensors (car kWh and cost) and `export_meter_readings` still count it: the meter
  readings are real values, and these sensors use the same path as the export.
- An import also checks the imported sessions that are already stored in its range (shown with
  `"existing": true`). A dry run only lists them; a real import marks them.
- Manual and live sessions are never checked.
- To keep it, run `accept_session`. To correct it, delete it with `delete_session` and add it
  again with `add_session`.

### Imported sessions at an unknown place

Without a location tracker, an imported session is at `unknown`: it has no tariff and no
location series. Two actions can move it to a location:

- **A location per period.** An item of `periods` in `import_sessions` can have `location` (a
  location device, name or id, a zone entity such as `zone.home`, `other` or `unknown`) instead
  of `tracker_entity`, not both. Every
  session of that period is at that location, and it gets that location's tariff and plausible
  power limit. Each item of the `periods` response gives its `location` (`null` with a tracker).
  A re-import also moves the stored imported sessions at `unknown` whose start is in that
  period: a
  dry run lists them under `relocated` (`session_id`, `start`, `from`, `to`) and
  `totals.relocated` counts them; a real import moves them.
- **Meter readings.** When no session at the meter location fits a reading,
  `match_meter_readings` also looks at the imported sessions at `unknown`. A reading linked to
  one of them has `"relocate": {"from": "unknown", "to": <location id>}`, and
  `counts.relocated` counts those sessions. A real run moves them to the meter location.

A moved session gets today's tariff of its new location (the `price_today` flag) and goes into
that location's series and month sensors. Manual sessions and sessions at `other` never move.

All actions are in the `ev_charge_monitor` domain. The fields are described in
**Developer tools > Actions**.
