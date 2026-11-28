# Plan 02: Import of past sessions from the recorder history

Status: decided (founder, 2026-11-27, Q7): the answers to section 13 are in. Brief R12, plan only.
Request: the founder wants the past charging sessions in the integration. Then the office meter
readings of the past months (photos with dates, added later with `add_meter_reading`) can be
compared with the car energy.
Rules: `docs/DEV-NOTES.md` (HA 2026.11). Glossary: `CONTEXT.md`. Base: plan 01 (main c655e0a).

## 1. Scope

In scope:
- Action `import_sessions`: replay the recorder history of one vehicle through the same engine
  (detector + integrator) and store the sessions that it finds. `dry_run` returns the list and
  writes nothing.
- Periods: before 27 Nov the car data came from the old car integration (other entity ids, other
  status vocabulary). Since 27 Nov it comes from the new one. One call accepts a list of periods,
  one source mapping for each (decided, Q7.1), so a session that crosses 27 Nov is not cut.
- Location from the tracker history at the session start.
- Dedupe against the sessions in the Store (live and imported).
- Action `add_session`: one manual session (section 9), with the same dedupe rule.
- Meter readings of the past: auto-match them to imported sessions (section 8). The photos are
  taken at each charge (Q7.2).
- Long-term statistics backfill: one external statistic per vehicle and per location
  (section 6.1, Q7.6).
- No effect on the live entities' long-term statistics, and no alerts. One summary notification
  after a real import (section 7, Q7.7).

Out of scope (later, only if the founder asks):
- Price history of a tariff (a tariff has one price now; section 5.4).
- Automatic import at setup. Import is always a manual action.

## 2. Recorder API

### 2.1 States history, not statistics

| Source | What it keeps | Use for the import |
|---|---|---|
| States (`states` table) | Every state change, with attributes, for `purge_keep_days` (founder: about 1 year) | **Yes.** Power, status, plug, SoC and tracker. |
| Short-term statistics (5 min) | Mean / min / max of `measurement` sensors, about 10 days | No: too short. |
| Long-term statistics (1 h) | Mean / min / max, kept for ever | No: a 1 h mean cannot show a 40 min session, and status, plug and tracker have no statistics. |

Calls (all from the executor, `get_instance(hass).async_add_executor_job`):
- `history.state_changes_during_period(hass, start, end, entity_id, include_start_time_state=True)`
  for each source entity, one chunk at a time (section 2.5).
- Tracker: the same call with attributes (latitude, longitude, gps accuracy). The coordinates stay
  in memory only. They are never stored, logged or returned (privacy rule).
- Restarts: the `homeassistant_start` / `homeassistant_stop` events from the `events` table for
  the same window (section 2.4).

The action refuses a period that the recorder does not cover (start older than the oldest state
row): error `history_not_available`, with the oldest date in the message.

### 2.2 Power cadence (about 5 min)

- The car sends power about every 5 min. Use the vehicle's "Start after charging for" and "End
  after no charging for" values. For this car the README says 6 min (Q6 of plan 01). The import
  accepts an override for each period (`start_confirm_min`, `end_after_min`), because the old
  integration can have a different cadence.
- The recorder writes a new row only when the value changes. A long run with the same power has
  no rows. The integrator holds the last value until the next change (left Riemann sum). This is
  correct for a value that did not change.

### 2.3 Gaps

- `unavailable` / `unknown` rows: the integrator bridges up to `max_gap` (10 min) and does not
  integrate a longer gap. The session gets the flag `gaps`. This is the live behaviour.
- A missing period with no rows at all (recorder stopped, database purged in parts): the replay
  cannot see it. Section 2.4 covers the HA restarts. Other holes: the dry run shows `gaps_min`
  and the duration of each session, so the founder can see a wrong value.

### 2.4 HA restarts

- While HA is down, the recorder writes nothing, so the last power value seems to stay. A charge
  that ends while HA is down would get too much energy.
- Fix: at each `homeassistant_stop` event, the replay adds an `unavailable` sample for all the
  roles. At the next `homeassistant_start`, the first real rows come again. Downtime longer than
  `max_gap` is then a gap, not energy.
- After a start, HA restores the states. A row with the same value as before the stop is a
  normal sample.

### 2.5 Old and new status vocabulary

- Each period has its own `charging_values`, `plug_connected` and `plug_disconnected` lists
  (the same fields as the vehicle subentry). The default for the period of the current source is
  the vehicle subentry's values.
- The dry run returns the distinct status and plug values of each period, with the count of
  each. With this list the founder can correct the mapping before the real import.
- Units: the power unit comes from each row (`W` / `kW`), as in the live code.

### 2.6 Memory and time

- 1 year of power at 5 min is about 105 000 rows. The replay reads one chunk of 7 days at a time
  for each entity and keeps the detector state between chunks. Only the sessions stay in memory.
- The recorder work runs in the executor. The detector work (pure Python, about 1 s for a year)
  runs in the event loop, one chunk at a time, with `await asyncio.sleep(0)` between chunks.
- One import at a time for each entry (`import_in_progress` error).

## 3. Action `import_sessions`

| Field | Type | Notes |
|---|---|---|
| `config_entry_id`* | config entry | |
| `vehicle`* | device | Vehicle device, resolved to the subentry id (as in plan 01, Q4). |
| `start`*, `end`* | date (local) | `end` past the first live session of the vehicle (or past now) is cut there, not refused (section 5.2). |
| `periods`* | list | Each item: `from`, `to`, `power_entity`*, `status_entity`, `plug_entity`, `soc_entity`, `tracker_entity`, `charging_values`, `plug_connected`, `plug_disconnected`, `start_confirm_min`, `end_after_min`. |
| `dry_run` | boolean, default true | true: response only, the Store does not change. |

Response (`SupportsResponse.ONLY` for a dry run, `OPTIONAL` else):
`sessions[]` (start, end, energy_kwh, soc_gained, location, gaps_min, flags, `duplicate_of`),
`skipped[]` (duplicates), `vocabulary{period: {status: {value: count}, plug: {...}}}`,
`totals{sessions, energy_kwh}`.

- Entity ids in `periods` are used for the call only. They are not stored and not returned
  (privacy rule). The registration-number sensor is never a role.
- The default of `dry_run` is true: a real import needs `dry_run: false`.
- Errors: `ServiceValidationError` with translation keys (`history_not_available`,
  `period_overlap`, `import_in_progress`, `no_range_before_live`). There is no `end_after_live`:
  `end` is cut at the first live session (section 5.2).

## 4. Replay with the engine

New pure module `engine/history.py` (no HA):

```python
def samples_from_rows(rows: dict[str, list[Row]], roles: dict[str, str],
                      stops: list[datetime]) -> Iterator[Sample]: ...
def import_period(rows, roles, stops, config: DetectorConfig,
                  until: datetime) -> list[Session]: ...
```

- `Row` is a small dataclass (ts, state, unit). The HA layer turns recorder `State` objects into
  rows. The engine does not import HA.
- `samples_from_rows` merges the rows of all roles in time order. Each row gives one partial
  sample (only that role), as `VehicleRuntime._sample` does now. Each restart stop gives one
  `unavailable` sample for all roles.
- `import_period` uses a new `SessionDetector(config)` and the existing `replay(detector,
  samples, tick_every=60 s, until=...)`. It keeps the sessions of the `ENDED` events. `DISCARDED`
  sessions (below `min_session_kwh`) are not imported.
- A session that is open at the end of a period continues in the next period only when the two
  periods touch. Else it ends at the period end with the flag `gaps`.
- A session that is open at `end` is not imported. The live detector owns it.
- The HA layer then adds: `location_id` (section 5.1), cost (5.4), flag `imported` (new
  `SessionFlag.IMPORTED`), and writes `StoredSession(vehicle_id, session, price)`.

Effect on the engine: one new module and one new flag value. Detector, integrator and models do
not change.

## 5. Session data

### 5.1 Location

- The tracker state at the session start (the last row at or before the start).
- With latitude / longitude: `async_active_zone(hass, lat, lon, accuracy)`, then
  `runtime.location_for_zone` (the live code). Zones are the zones of today (decided, Q7.4). A
  zone that was moved or deleted gives other locations; the dry run shows the location of each
  session, so a wrong one is visible.
- No coordinates, but the state is a zone name (`home`, or a zone slug): the zone with that
  slug.
- No tracker row, or `unavailable`: `unknown`. After the start, the next rows of the session are
  tried, as in the live code (B1 of R10).

### 5.2 Dedupe

- A new session is a duplicate when its interval `[start, end]` overlaps a stored session of the
  same vehicle. The stored session wins (live or imported). The dry run shows `duplicate_of`.
- So a second import of the same period adds nothing (idempotent).
- `end` of the call is cut at the start of the first live session of the vehicle, so the import
  never competes with live data. Live data starts at the setup of the integration.

### 5.3 Flags

- `imported`: always; `manual` too for `add_session`. `gaps`, `merged`, `no_power`, `no_soc`: as in the live engine.
- Not `restored`: the replay has no restarts of the integration.

### 5.4 Cost

- Every imported or manual session: the price of today of its location, with the flag
  `price_today` (decided, Q7.8). A tariff has no price history. This applies also to a
  tariff with a price entity: its recorder value at the session end is not read.
- `other`: the "other" price of the options. `unknown`: no cost (as live).

## 6. Effect on sensors and long-term statistics

Rule: imported sessions are history. They must not move a live sensor. Each change of a `total` /
`total_increasing` sensor becomes a statistics delta at the hour of the change. An import of
300 kWh would show 300 kWh in one hour of the Energy dashboard, and the past months would not
change.

| Sensor | Imported sessions |
|---|---|
| `total_energy` (total_increasing), `total_cost` | Not counted. |
| `month_energy`, `month_cost` | Not counted. They only show the current month, so the import changes nothing for the past months. Not counted for this month too: the delta would be a spike now. |
| `session_*`, `last_session_end`, `session` event | Not used. `shown()` and `history()` for the entities skip imported sessions. `last_reset` does not move back. |
| `location_month_*`, `meter_month_*`, `meter_divergent`, `meter_to_complete` | Not counted (same rule). |
| `soc_energy_deviation` | Not used. |

Where imported sessions do count:
- `get_sessions` (with `source` in each item: `live`, `imported`, `manual`; and an `include_imported` filter, default true).
- `export_meter_readings` for any month (rows, summary, TSV, Markdown). Imported rows are normal
  rows; only the `rows` response has a `source` field (`live`, `imported`, `manual`). The TSV
  and Markdown tables do not change (decided, Q7.5).
- Diagnostics: the count of imported sessions only.

Implementation: one helper `VehicleRuntime.history(live_only=True)` for the entities; the
actions call it with `live_only=False`. One test for each sensor family shows that an import
does not change its state.

### 6.1 Long-term statistics backfill (decided, Q7.6)

The past months go into new **external statistics**, never into the statistics of the live
sensors.

Statistic ids (subentry ids, never entity ids or names):
- `ev_charge_monitor:vehicle_<vehicle subentry id>_energy`: all sessions of the vehicle.
- `ev_charge_monitor:location_<location subentry id>_energy`: all sessions at the location
  (configured locations only; `other` and `unknown` have no series).

Metadata: `source = "ev_charge_monitor"`, `has_sum = True`, no mean, unit kWh, unit class
energy, `name` = the subentry title (the UI shows it; diagnostics never contain it, R10 B3).

API: an external statistic (id with `:`) is written with `async_add_external_statistics(hass,
metadata, rows)`. `async_import_statistics` is the same writer for the statistics of an entity
(`source = "recorder"`, an entity id). We use the external form, so a live sensor's series can
never be changed by mistake. Both upsert: a row with the same `start` hour replaces the old row.

Rows: one row per UTC hour that has energy. `start` = the hour, `state` = the kWh in that hour,
`sum` = the running total of the series up to the end of that hour.

Energy per hour:
- Imported session: the integrator segments are in memory during the replay. The import splits
  them at the hour boundaries and stores the result in the session as `hours: {"<UTC hour>":
  "kWh"}` (about 3 values per session, so the Store stays small, section 10).
- Manual session (`add_session`): its energy spread evenly over `[start, end]`.
- Live session: at `ENDED`, `_finish` splits the segments before it clears them, and stores
  `hours` in the same way.
- A stored session without `hours` (live sessions that ended before slice 5): its energy spread
  evenly over `[start, end]`, as for a manual session.

Idempotent (Q7.6): the series is a function of the Store, never a counter.
- After each real import or manual add, the series is rebuilt from all the stored sessions of
  the vehicle (or the location), in time order, from the first hour to the last hour, and all
  these rows are written again. A second import of the same period adds no session (overlap
  dedupe, section 5.2), so the rebuilt rows are the same: nothing counts twice.
- A session removed from the Store later is not in the rebuilt series either.

How a later live session joins the series without a jump:
- At each live `ENDED`, after the Store save succeeds (a failed save writes no rows), the
  runtime writes the rows from the new session's first hour on. The `sum` of each row is the
  running total of all stored hours of the series, computed from the Store, so it is the last
  `sum` + the running energy of the session. The series stays continuous: the step between two
  rows is always the energy of that hour.
- The import is cut at the first live session (section 5.2), so the imported hours are always
  before the live hours. A rebuild after live sessions exist writes all the hours again; the
  sums of the live hours change by the same amount, so the hourly steps (what the Energy
  dashboard shows) do not change. No row is ever set to the live `total_energy` value, which
  does not count imported sessions.
- `get_last_statistics` is not read: after an HA restart the Store still has every stored hour,
  so the next row continues from the right `sum`.
- Setup rebuilds all the series once, as a background task (it does not block setup). Live
  sessions stored before the backfill existed (no `hours`) join the series with the even
  spread. The rebuild is idempotent.

Energy dashboard: the founder adds the vehicle statistic (or a location statistic) under
"Individual devices". The README tells the user to choose the external statistic **or** the
live `total_energy` sensor, not both, else the live period counts twice in the dashboard.

Removal (`async_clear_statistics`):
- Subentry: HA has no subentry removal hook. The update listener fires at each subentry change;
  it clears the series of the vehicle and location ids that were there at setup and are gone.
- Entry: `async_remove_entry` deletes every series the entry ever wrote, as it deletes the Store
  (R10 B4). The Store keeps the written ids (`statistics`), so a series of a subentry removed
  while the entry was not loaded (disabled) is cleared too. The ids carry no entry id, so this
  is safe with more than one entry.

## 7. Alerts and notifications

None fires. The import does not call `VehicleRuntime._process`, so there are no `session_started` /
`session_ended` events, no listeners, no meter start / end requests and no reminders.
In detail:
- Meter location: `MeterLocation.on_started` / `on_ended` are not called. `to_complete()` and
  `target()` skip imported sessions, so the dashboard buttons and the reminder never point to an
  old session. The persistent notification "sessions to complete" does not count them.
- Cross-check of an imported session (section 8): the mark is set (`verified`, `divergent`) but
  no notification is sent and no Repairs issue is made.
- After a real import or a manual add (decided, Q7.7): one summary notification "Sessions
  imported": sessions imported, kWh, sessions skipped (duplicates). It goes to the notify target
  that already exists (the meter notify target of the locations of the imported sessions, each
  target once). Without a notify target: one persistent notification. Nothing for a dry run. The
  summary has counts and kWh only: no locations, no dates.

## 8. Meter readings of the past

Today a `start` / `end` reading needs a session (by id, or the latest session to complete).
`standalone` readings have no session.

### 8.1 Link by id (no new code)

`set_session_meter` and `add_meter_reading` with `session_id` accept an imported session (it is
a normal stored session). The `ts` of the reading is the session time (plan 01, finding 3), so
the chain order stays correct. Monotonic validation and `negative_session_energy` (R10 B2)
apply.

### 8.2 Auto-match by time (decided, Q7.2: photos at each charge)

New action `match_meter_readings(config_entry_id, location, start, end, window_min=120,
dry_run=true)`. For each `standalone` reading of the location in the period:
- `start` candidate: a session at the location whose start is in `[ts − window, ts + 15 min]`.
- `end` candidate: a session whose end is in `[ts − 15 min, ts + window]`.
- Exactly one candidate, and the session has no reading of that kind: link (kind and
  `session_id` set; `ts` stays the photo time). More than one candidate, or none: no link; the
  response lists the reading with its candidates.
- After the links: the cross-check of each complete session (section 7, no notification).

### 8.3 Interval cross-check: not built

The photos are taken at each charge (Q7.2), so the interval check is not needed. The text below
stays for reference only.

When the photos are periodic (for example once a week), one reading is not at a session start
or end. Then compare an interval: for two consecutive readings R1 and R2 of the location, meter
energy = R2 − R1, car energy = sum of the sessions at the location that are fully in
`[R1.ts, R2.ts]`. A session that crosses R1 or R2 makes the interval `uncertain`. The export
shows these intervals in a second table.

## 9. Action `add_session` (manual)

`add_session(config_entry_id, vehicle, start, end, energy_kwh, location, soc_start, soc_end)`:
one session with the flags `imported` and `manual`, the same dedupe (overlap is an error) and the
same rules as in sections 6 and 7. Use: a session that the history does not have (recorder hole,
data before the purge limit). Decided now (Q7.3), in slice 2.
- `location`: a location device, or `other` / `unknown`.
- Overlap with a stored session of the vehicle: error `session_overlap`, nothing stored.
- `energy_kwh` > 0 and `end` > `start`, `end` not in the future; cost as section 5.4.
- `soc_start`, `soc_end` optional; without them the flag `no_soc`.
- No `dry_run`: one session, the response returns it.

## 10. Storage size

- One `StoredSession` without segments is about 0.8 KB of JSON. One year at about 1 session for
  each working day: about 250 sessions, 200 KB. The file is loaded at setup and saved after each
  change.
- Plan 01 ceiling: about 10 000 sessions before a split per year is needed. An import of one
  year uses about 3 % of it.
- The import saves the Store once, at the end (`async_save`, no debounce).

## 11. Test plan

Engine (`tests/test_history.py`, no HA, fixtures with generic ids only):
- Hour split: segments that cross an hour boundary give the right kWh in each hour; the sum of
  the hours = the session energy.
- Rows with a 300 s cadence and 6 min confirm / end: one session; a one-row blip gives no
  session; one zero row in a pause gives no STOPPED and no split.
- Two periods with different vocabularies: the old status values give the same sessions as the
  new ones.
- A restart stop in a charge: the downtime is a gap (flag `gaps`), not energy.
- `kW` and `W` rows give the same energy.
- A session open at the end of a period that touches the next period continues; a session open at
  `end` is not returned.

HA (`tests/ha/test_import.py`, recorder fixture of `pytest-homeassistant`, states written with
`hass.states.async_set` and the frozen clock, then `async_wait_recording_done`):
- Dry run: response with sessions, vocabulary and totals; the Store does not change.
- Real import: sessions with the flag `imported`, location from the tracker history (zone,
  other, unknown), cost with the price of today and `price_today`.
- Second import of the same period: 0 new, all in `skipped`.
- No live sensor changes state; `last_reset` does not move; no `session` event; no notify call;
  no Repairs issue; `meter_to_complete` does not change.
- `get_sessions` and `export_meter_readings` include the imported sessions.
- `set_session_meter` on an imported session; `match_meter_readings` links one candidate and
  lists an ambiguous reading.
- Errors: period older than the recorder, overlapping periods, `end` after the first live
  session.
- `add_session`: stored with `imported` + `manual`; overlap → `session_overlap`; bad energy or
  times → validation error; no live sensor changes.
- Statistics (recorder fixture, `async_wait_recording_done`, then
  `statistics_during_period`): the import writes the vehicle and location series with the right
  hourly steps and sums; a second import of the same period gives the same rows; a live session
  after the import adds rows that continue the `sum` with no jump; the live sensors' statistics
  have no change; entry removal clears the series.
- Notification: a real import calls the notify target once with the counts and kWh; without a
  target, one persistent notification; a dry run sends nothing.
- `match_meter_readings` (auto-match) links each reading with one candidate.
- Privacy: the response, the notification and diagnostics contain no entity ids and no coordinates
  (`tests/test_privacy.py` rules); the statistic ids use subentry ids only.

Real-HA check (on the founder OK, through the orchestrator and session ha-controlo): one dry run
of 1 month for each period, to see the vocabulary and the cadence. No write in that check.

Gate: as in plan 01 (pytest-homeassistant 2026.11.1, then ruff), output to
`/tmp/ev_charge_monitor-temp/gate-<sha>.txt`.

## 12. Slices

| Slice | Content |
|---|---|
| 1 | `engine/history.py` (replay + hour split) + `SessionFlag.IMPORTED` / `MANUAL` / `PRICE_TODAY` + `source` field + engine tests. |
| 2 | `add_session` (manual, Q7.3): dedupe, flags, cost, `live_only` for all sensors (section 6), no alerts. |
| 3 | `import_sessions` dry run: recorder reads, periods, restarts, vocabulary, response. The real-HA dry run happens here (founder OK). |
| 4 | Real import: Store write, dedupe, location, cost; summary notification (Q7.7). |
| 5 | Statistics backfill (section 6.1): rebuild after import / add, append at live `ENDED`, clear at entry removal, README note. |
| 6 | Meter: `match_meter_readings` (auto-match), `source` in export rows. |

No new dependency: `recorder` is already in HA. `manifest.json` got `"after_dependencies":
["recorder"]` in slice 3; slice 5 moves `recorder` to `"dependencies"` (the statistics writer
needs it; founder merge).

## 13. Questions: decided (founder, 2026-11-27, Q7)

1. **Periods.** One call with a `periods` list (section 3).
2. **Photo cadence.** The photos are taken at each charge: auto-match the readings to sessions
   (section 8.2). No interval cross-check.
3. **Manual `add_session`.** Now, in slice 2, with the same dedupe rule (overlap is an error) and
   the flags `imported` + `manual` (section 9).
4. **Zones of the past.** Use the zones of today; the dry run shows the locations (section 5.1).
5. **Imported rows in the export.** A `source` field in the `rows` response only; the tables do
   not change (section 6).
6. **Statistics backfill.** Yes: one external statistic per vehicle and per location, idempotent,
   never the live sensors' statistics; live sessions continue the series without a jump
   (section 6.1).
7. **Notification after the import.** Yes, to the notify target that already exists, with a short
   summary (counts, kWh, skipped). Nothing for a dry run (section 7).
8. **Cost of imported sessions.** The price of today, with the flag `price_today` (section 5.4).
