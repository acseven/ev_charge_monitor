# Plan 01: HA layer of the MVP

Status: draft, waiting for founder approval.
Scope: proposal 05, sections 3, 4 (MVP), 4c (points 1–4, 6), 9; founder requests of 2026-11-27
(meter readings, cross-check alerts, no email: "Copy" as TSV and Markdown).
Rules: `docs/DEV-NOTES.md` (HA 2026.11). Glossary: `CONTEXT.md` (proposed in this PR).
Slices 1 and 2 are the work of brief R1 (+R2, R3). Slices 3–5 are listed so that the
design stays coherent; they need a new brief.

## 1. Architecture

```
custom_components/ev_charge_monitor/
  __init__.py        async_setup (actions), async_setup_entry / async_unload_entry
  config_flow.py     ConfigFlow (one entry) + 3 ConfigSubentryFlow: vehicle, location, tariff
  runtime.py         EvRuntime, VehicleRuntime (binds engine to HA states)
  store.py           EvStore: Store schema v1, migrations, queries (sessions, meter readings)
  entity.py          EvEntity base (device per subentry, unique_id, has_entity_name)
  sensor.py  binary_sensor.py  event.py          (slice 1)
  number.py  button.py                           (slice 2: location device, meter)
  services.py  services.yaml  icons.json         actions
  diagnostics.py                                 redacted dump
  meter.py                                       (slice 2) notifications + action events
  repairs.py                                     (slice 2 cross-check issues; slice 5 sources)
  translations/en.json  translations/pt.json
  engine/                                        pure Python, no HA (exists)
  engine/meter.py                                (slice 2) readings, checks, TSV/Markdown
```

### 1.1 runtime_data

```python
type EvConfigEntry = ConfigEntry[EvRuntime]

@dataclass
class EvRuntime:
    store: EvStore
    vehicles: dict[str, VehicleRuntime]      # key: vehicle subentry_id
    locations: dict[str, LocationConfig]     # key: location subentry_id (parsed subentry data)
    tariffs: dict[str, TariffConfig]         # key: tariff subentry_id
```

- `async_setup_entry` loads the Store, builds `EvRuntime`, sets `entry.runtime_data`, then calls
  `async_forward_entry_setups`. Each `VehicleRuntime.async_start()` runs after the platforms add
  their entities.
- `async_unload_entry` calls `async_unload_platforms_or_raise`; listeners are removed by
  `entry.async_on_unload`. The Store is flushed on unload.
- Subentry add / reconfigure / remove and options changes do not reload the entry by themselves: one
  update listener schedules the reload (DEV-NOTES rule).
- No `hass.data`.

### 1.2 VehicleRuntime

One per vehicle subentry. It owns one `SessionDetector` (engine) and is the only writer of the
vehicle's sessions.

1. Subscribes with `async_track_state_change_event` to the configured car entities: charging power
   (required), charging status, plug, SoC, optional car energy counter, location tracker.
   `new_state` `None`, `unavailable`, `unknown` are passed to the engine as unknown values.
   Power unit comes from `unit_of_measurement` (W / kW).
2. Calls `detector.tick(now)` every 60 s (`async_track_time_interval`, `max_sub_interval`).
3. On `STARTED`: resolves the session's location (section 1.4), resets live entities, fires the
   event entity `session_started`.
4. On `ENDED`: computes the cost (section 1.5), appends the session to the Store, fires
   `session_ended` (attributes: kWh, cost, duration, ΔSoC, location). On `DISCARDED`: nothing is
   stored.
5. After each sample or tick: saves the detector state with `store.async_delay_save` and
   calls `async_write_ha_state` on its entities through a dispatcher signal
   `f"{DOMAIN}_{subentry_id}_update"`.
6. On restart: `SessionDetector.from_dict` restores an in-progress session (engine marks it
   `restored` and treats the down time as an unavailable stretch).

### 1.3 Subentry flows

One config entry, title "EV Charge and Monitoring". The user step has no fields. A second entry
is refused (`single_instance_allowed`, checked in the flow; no manifest change).

`async_get_supported_subentry_types` returns `vehicle`, `location`, `tariff`. Each has `user` and
`reconfigure` steps (reconfigure: `_get_reconfigure_subentry()` + `async_update_and_abort`,
same form, pre-filled).

| Subentry | Fields (required *) |
|---|---|
| vehicle | name*, charging power sensor* (device_class power), charging status sensor, "charging" status values (chips from the chosen entity's options/state), plug sensor, plug connected / disconnected values, SoC sensor (battery), car energy counter (energy, optional), location tracker (device_tracker / person), gross capacity kWh (82), usable capacity kWh (79); section "advanced detection" (collapsed): min power W (200), start confirm min (1), end after min (3), merge gap min (15), min session kWh (0.2) |
| location | name*, zone* (`zone.*`), tariff* (select from tariff subentries), meter mode: `none` / `manual` (slice 2), meter decimals (1), initial reading kWh (slice 2), notify target (slice 2, see Q2), cross-check thresholds: % (20), absolute kWh (optional), final reading missing after h (12) (slice 2) |
| tariff | name*, kind: simple (MVP); price source: fixed €/kWh or price entity (sensor); bi / tri and ERSE source are v0.2 (the form shows only "simple" in MVP) |

- The implicit location "Other / public" (`location_id = "other"`) is not a subentry. Its price is
  an entry option (plain `OptionsFlow`; the update listener reloads): default €/kWh (0.45).
- A location subentry that points at a deleted tariff: the session cost is `None` and the vehicle
  source-status sensor shows `no_tariff`. Tariff removal is not blocked in MVP (see Q9).

### 1.4 Location of a session

At `STARTED`, read the tracker's `latitude`/`longitude`/`gps_accuracy` attributes and call
`homeassistant.components.zone.async_active_zone`. The zone entity id selects the location
subentry whose zone matches. No match → `other`. Tracker missing or `unavailable` → `unknown`
(shown as "Unknown", can be corrected in v0.2 with `edit_session`).
Coordinates are read in memory only: never stored, logged or put in diagnostics.

### 1.5 Cost (MVP slice 1)

`engine.costs.session_cost(rules=[], energy_kwh, duration_min, tariff_energy_cost=kWh × price)`.
- Fixed price: from the tariff subentry.
- Price entity: the state at session end (session flag `price_at_end`). See Q3.
- `other`: the entry option default price. `unknown`: no cost.
- With a complete meter reading (slice 2), the cost of a meter location uses the meter kWh (Q11).
- Currency: `hass.config.currency`. Money is `Decimal`, rounded only for display (`to_cents`).

## 2. Entities

All entities: `has_entity_name=True`, `translation_key`, `unique_id = f"{subentry_id}_{key}"`,
added with `async_add_entities(..., config_subentry_id=subentry_id)`.
Device per vehicle / location subentry: `DeviceInfo(identifiers={(DOMAIN, subentry_id)},
name=subentry.title, entry_type=DeviceEntryType.SERVICE, manufacturer="EV Charge and Monitoring")`.
Not attached to the car's device.

Totals (lifetime, month) are recomputed from the session history in the Store plus the session in
progress, never kept as running counters.

### 2.1 Vehicle device (slice 1)

| key / translation_key | Platform | Class / unit | State class | Notes |
|---|---|---|---|---|
| `charging` | binary_sensor | battery_charging | — | `detector.is_charging` |
| `session_energy` | sensor | energy, kWh | total, `last_reset` = session start | live; keeps the last session value when idle |
| `session_cost` | sensor | monetary, currency | total, `last_reset` = session start | precision 2 |
| `session_duration` | sensor | duration, min | measurement | |
| `session_soc_gained` | sensor | %, no device class | measurement | |
| `total_energy` | sensor | energy, kWh | total_increasing | Energy dashboard as device |
| `total_cost` | sensor | monetary | total | |
| `month_energy` | sensor | energy, kWh | total, `last_reset` = first day of month 00:00 local | |
| `month_cost` | sensor | monetary | total, `last_reset` monthly | |
| `last_session_end` | sensor | timestamp | — | |
| `session` | event | event types `session_started`, `session_ended` | — | attributes: energy_kwh, cost, currency, duration_min, soc_gained, location |
| `source_status` | sensor | enum: `ok`, `no_power`, `no_status`, `no_tariff` | — | `EntityCategory.DIAGNOSTIC` |
| `soc_energy_deviation` | sensor | %, measurement | measurement | diagnostic: last session power vs ΔSoC (`soc_diff_pct`) |

Restore: entities read their values from the Store at setup, so `RestoreSensor` is needed only
for the event entity's last event (`async_get_last_extra_data`). Big attributes go in
`_unrecorded_attributes`.

### 2.2 Location device (slice 2)

| key | Platform | Class | Notes |
|---|---|---|---|
| `location_month_energy` | sensor | energy, total + monthly `last_reset` | car kWh of sessions at this location |
| `location_month_cost` | sensor | monetary, total | session cost (meter kWh × price when complete, Q11) |
| `location_month_sessions` | sensor | measurement | |
| `meter_month_energy` | sensor | energy, total + monthly `last_reset` | meter kWh (meter locations only) |
| `meter_month_losses` | sensor | %, measurement | (meter − car) / car, complete sessions |
| `meter_divergent` | sensor | measurement | this month |
| `meter_to_complete` | sensor | measurement | sessions with a missing reading; attribute: list of ids (unrecorded) |
| `meter_reading` | number | box mode, kWh, decimals from the location | value to register (not persisted state) |
| `meter_register_start` / `meter_register_end` | button | — | registers `meter_reading` as the start / end reading of the latest session to complete |

No `meter_month_cost`: `location_month_cost` already uses meter kWh (Q5: accepted).

## 3. Store schema v1

`Store(hass, 1, f"{DOMAIN}.{entry_id}", minor_version=1)` (one file per entry, DEV-NOTES rule).

```json
{
  "sessions": [
    { "...": "engine Session.to_dict() (no segments)",
      "vehicle_id": "<vehicle subentry_id>",
      "price_per_kwh": "0.16",
      "meter": { "start_id": "<reading id> | null", "end_id": "<reading id> | null",
                 "mark": "none | verified | divergent | accepted" } }
  ],
  "detectors": { "<vehicle subentry_id>": "engine SessionDetector.to_dict()" },
  "meter_readings": [
    { "reading_id": "hex", "location_id": "<location subentry_id>", "session_id": "hex | null",
      "kind": "start | end | standalone", "value_kwh": "4812.6", "ts": "ISO 8601",
      "note": "", "meter_swap": false, "source": "notification | action | dashboard" }
  ],
  "notifications": { "<tag>": { "session_id": "hex", "kind": "start | end | check" } }
}
```

- Sessions are stored once per entry, with `vehicle_id`, so `get_sessions` and location totals
  read one list. MVP size: a few hundred sessions per year; JSON load is fine (ceiling: ~10 k
  sessions; then split per year).
- Meter readings are part of v1 now, so slice 2 needs no migration.
- `async_migrate_func` is in place for future minor/major versions; v1 has no migration.
- Segments are not stored (only needed for bi/tri split, v0.2: split at session end).

## 4. Actions

Registered in `async_setup` (`services.py`), `CONFIG_SCHEMA = cv.config_entry_only_config_schema`.
Field `config_entry_id` (config_entry selector), resolved with `service.async_get_config_entry`.
Errors: `ServiceValidationError` with translation keys.

| Action | Slice | Fields | Response |
|---|---|---|---|
| `get_sessions` | 1 | config_entry_id*, vehicle (device), location (devices or `other`/`unknown`), start, end (dates, local), limit | ONLY: `sessions[]` (prototype M shape: location id + name, cost rounded, currency), `totals{sessions, energy_kwh, cost}` |
| `add_meter_reading` | 2 | config_entry_id*, location*, kind* (start/end), value*, session_id, datetime, note, meter_swap | OPTIONAL: reading_id, warnings |
| `edit_meter_reading` | 2 | config_entry_id*, reading_id*, value, datetime, note, meter_swap | — |
| `delete_meter_reading` | 2 | config_entry_id*, reading_id* | — |
| `set_session_meter` | 2 | config_entry_id*, session_id*, start_reading, end_reading (at least one) | OPTIONAL: check result |
| `export_meter_readings` | 2 | config_entry_id*, location*, month* ("YYYY-MM"), format (`rows` / `tsv` / `markdown`, default rows) | ONLY: `rows[]`, `summary{}`, and `text` when format is tsv / markdown |

`export_meter_readings` writes no file and calls no notify service (founder decision 2026-11-27).

Vehicle and location are chosen by device (device selector, integration filter) and resolved to
the subentry id through the device registry (Q4).

## 5. Meter readings (slice 2, R2 + R3)

Engine module `engine/meter.py` (pure, tested without HA):
- `suggest_start(prev_end)` = last end reading of the location; `suggest_end(start, car_kwh)` =
  start + car kWh, rounded to the meter's decimals.
- `validate(reading, history)`: a reading lower than the previous one is refused unless
  `meter_swap`; a jump inconsistent with the car kWh is a warning, not an error.
- `cross_check(meter_kwh, car_kwh, thresholds)` → `CheckResult(diff_kwh, diff_pct, status)`, status
  `ok` / `meter_below_car` / `pct_above` / `abs_above`. Defaults: 20 %, no absolute limit.
- `month_summary(rows)`: meter kWh, car kWh, average losses %, cost, sessions, divergent, to complete.
- `to_tsv(rows, decimal_sep)` and `to_markdown(rows, decimal_sep)`: columns Session, Start, End,
  Meter kWh, Car kWh, Difference %, Cost, Status. Location by name only; no coordinates, VIN, plate.

HA side (`meter.py`):
- At `STARTED` in a meter location: notification "Start reading?" pre-filled with the suggestion;
  at `ENDED`: "End reading?" pre-filled with start + car kWh. Actions: "Use <value>" and "Enter
  value" (`behavior: textInput`). Handled through the `mobile_app_notification_action` event;
  tags map to the session in `notifications`.
- Session state: `to_complete` while one reading is missing; after both: cross-check →
  `verified` (ok) or `divergent`. "Accept" on the divergence notification sets `accepted`.
- Divergence: notification with "Fix reading" / "Accept", and a Repairs issue when the option is
  on (`ir.async_create_issue(..., config_entry_id=)`; it has no `config_subentry_id`, and
  non-persistent issues are rebuilt at setup; removed on accept/fix).
- Final reading still missing N h after the end: one reminder notification.
- Without a notify target: no push; `meter_to_complete` sensor and a persistent notification.

## 6. Diagnostics

`async_get_config_entry_diagnostics`: entry + subentry data, detector states, last 20 sessions,
meter reading count. `async_redact_data` for: tracker entity ids, `latitude`, `longitude`,
`gps_accuracy`, any key containing `vin` / `plate`, notify targets. Session `location_id` stays (an id).

## 7. Translations

`translations/en.json` (complete) and `pt.json`. Sections: `config` (user step, abort
`single_instance_allowed`), `config_subentries.{vehicle,location,tariff}` (steps `user`,
`reconfigure`, errors, aborts, `initiate_flow`, `entry_type`), `options`, `entity.<platform>.<key>`
(names, enum states, event types), `services.<action>` (name, description, fields), `exceptions`,
`issues` (slice 2). No `strings.json`, no `[%key:…%]` references.

## 8. Test plan

Harness: `pytest-homeassistant` (official, home-assistant/core) — see Q1. Engine tests stay HA-free.

Slice 1:
- config flow: create entry; second entry aborts.
- subentry flows: add vehicle (required power sensor), reconfigure vehicle (reload, values kept),
  add tariff (fixed price), add location (zone + tariff).
- setup / unload: entities exist with `unique_id = f"{subentry_id}_{key}"`, one device per
  vehicle subentry, entry type service.
- session end-to-end: set power / status / SoC states with `freezer` → event `session_started`;
  stop + 3 min + merge window → `session_ended`, session in Store, totals and month sensors
  updated, cost with fixed price and currency.
- location: tracker in `zone.office` → `location_id` of that location; outside → `other`;
  tracker unavailable → `unknown`.
- restart: unload + reload during a session → session continues (flag `restored`).
- `get_sessions`: filters by vehicle, location, date range; totals; bad entry id → validation error.
- diagnostics: no `latitude` / `longitude` / tracker ids in the output.
- translations: every `translation_key` used in code exists in en.json and pt.json (one test).

Slice 2:
- `engine/meter.py`: suggestions, monotonic validation with / without meter swap, cross-check
  thresholds (below car, above %, above absolute), month summary, TSV and Markdown output.
- actions: add / edit / delete / set_session_meter, validation errors, export rows + text.
- notification action event → reading stored with source `notification`; "Accept" → mark.
- Repairs issue created on divergence, removed on accept.
- location sensors: month meter kWh, losses %, to complete count.

Gate (each slice, sequential): `uv run --python 3.14 --with pytest pytest -q` then
`uv run --with ruff ruff check .`, output to `/tmp/ev_charge_monitor-temp/gate-<sha>.txt`.
With the harness the first command becomes `uv run --python 3.14 --with
pytest-homeassistant==2026.11.1 pytest -q` (Q1).

## 9. Slice order

| Slice | Content | Brief |
|---|---|---|
| 0 | This plan + `CONTEXT.md` | R1 B1 |
| 1 | Setup, config flow + subentries, Store v1, vehicle entities (2.1), `get_sessions`, diagnostics, en + pt, tests | R1 B2 |
| 2 | Meter readings (section 5), cross-check alerts, location device (2.2), meter actions, export + TSV / Markdown helpers | R1 B3 (R2, R3) |
| 3 | ETA sensor + end-of-charge alerts (4c.1) and charge reminder (4c.2), using `engine/eta.py` | new |
| 4 | Public receipt in 3 parcels, CEME / OPC profiles, live estimate (4c.3) | new |
| 5 | Location cost rules (4c.4), repairs "source missing > 30 min" (section 4.7) | new |

## 10. Decisions (founder, 2026-11-27, Q2)

1. **Test harness.** `pytest-homeassistant-custom-component` has no release for HA 2026.11 (last:
   0.13.375 → HA 2026.10.4, 2026-10-25). The official `pytest-homeassistant` (home-assistant/core)
   replaces it. Recommendation: pin `pytest-homeassistant==2026.11.1` (2026-11-09, ≥ 2 weeks old,
   pins `homeassistant==2026.11.1`, Python ≥ 3.14.2; local 3.14.10). Test-only, not in
   `manifest.json`.

   **Decided (Q1):** `pytest-homeassistant==2026.11.1`, test-only.
2. **Notifications sent by the integration.** Prototype L says the integration sends no
   notifications; prototype N and 4c.6 need pre-filled actionable notifications.
   Recommendation: send only when the location has a notify target (a `notify.mobile_app_*`
   service, the only kind that supports actions and text input); without it, use the
   `meter_to_complete` sensor and a persistent notification.

   **Decided:** as recommended.
3. **Price from an entity.** Recommendation for MVP: use the price at session end and flag the
   session `price_at_end`; per-segment price tracking comes with bi / tri tariffs in v0.2.

   **Decided:** as recommended.
4. **How actions name a vehicle / location.** Prototype M uses slugs (`polestar_2`). Recommendation:
   device selector (device id → subentry id); the response gives the location id and name.

   **Decided:** as recommended.
5. **One config entry.** Recommendation: refuse a second entry in the flow now; add
   `"single_config_entry": true` to `manifest.json` in a later PR (founder OK needed for
   manifest changes).

   **Decided:** as recommended.
6. **Store granularity.** Proposal section 3 says one Store per subentry; DEV-NOTES says per entry.
   Recommendation: one Store per entry (sessions carry `vehicle_id`; one file to back up and migrate).

   **Decided:** as recommended.
7. **Decimal separator in copied text.** Recommendation: comma when the HA language is `pt`, dot
   otherwise; a `decimal_separator` field on `export_meter_readings` overrides it.

   **Decided:** as recommended.
8. **Lifetime energy vs session delete (v0.2).** `total_increasing` must not go down. Recommendation:
   keep a `removed_kwh` offset in the Store when `delete_session` arrives, so the lifetime total
   never decreases.

   **Decided:** as recommended.
9. **Tariff removal while a location uses it.** Recommendation: allow it in MVP; sessions get no
   cost and `source_status` shows `no_tariff`; block it later if it confuses.

   **Decided:** as recommended.
10. **Office location: "no meter" (section 9) vs "manual meter" (4c.6, later).** Recommendation:
    follow the later founder request: office location with meter mode `manual`.

    **Decided:** as recommended.
11. **Cost basis at a meter location.** Prototype N computes cost = meter kWh × price.
    Recommendation: use the meter kWh when both readings exist; use the car kWh while the session
    is `to_complete`.

    **Decided:** as recommended.
12. **Location for "Copy" / summary tables in slice 2.** The Copy button is a card / panel concern
    (v0.3). Recommendation: slice 2 ships only the action and the TSV / Markdown helpers; an
    example dashboard YAML with a Markdown card is a follow-up.

    **Decided:** as recommended.
