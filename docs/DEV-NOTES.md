# Dev notes: EV Charge and Monitoring (`ev_charge_monitor`)

Target: Home Assistant **2026.11**, distributed as a custom integration through the built-in **Marketplace**
(HACS was folded into HA in 2026.11; same `hacs.json`). Scope and phases: see
`../ha-controlo/proposals/05-integracao-ev-carregamentos.md` (sections 3, 4, 4b, 4c, 9). UI prototypes: artifact
"Protótipos EV Charge Monitor".

Developer docs moved to **contributors.home-assistant.io** (`/core/...`, `/marketplace/...`, `/blog/...`).

## Rules we follow (things older integrations get wrong)
- `manifest.json`: `domain`, `name: "EV Charge and Monitoring"`, `codeowners`, `documentation`, `issue_tracker`,
  `version` (SemVer, = release tag), `config_flow: true`, `iot_class: "calculated"`, `integration_type: "service"`,
  `categories: ["energy.ev_charging"]` (2026.10 key), `dependencies: ["recorder", "zone"]`.
- Custom integrations ship **`translations/en.json` (complete) + `pt.json`**; no `strings.json`; `[%key:common::…%]` is NOT resolved.
- **Subentries** for `vehicle`, `location`, `tariff` (`async_get_supported_subentry_types`). Each vehicle/location subentry has its
  **own device** (`DeviceEntryType.SERVICE`; one device = one entry and ≤ 1 subentry since 2026.7). Add entities with
  `async_add_entities(..., config_subentry_id=…)`. Subentry add/edit/remove does not reload the entry, so this
  integration uses **one update listener** that reloads, with reconfigure via `_get_reconfigure_subentry()` +
  `async_update_and_abort` and a plain `OptionsFlow`. **Never** combine the listener with `async_update_reload_and_abort`
  or `OptionsFlowWithReload` (subentry and options: `ValueError` already in 2026.11; config-flow reload helpers
  and `_abort_if_unique_id_configured(updates=…)`: error from 2026.12, pass `reload_on_update=False`).
- `entry.runtime_data` typed (`type EvConfigEntry = ConfigEntry[EvRuntime]`), set before `async_forward_entry_setups`; no `hass.data`.
  `async_unload_platforms_or_raise`; cleanup via `entry.async_on_unload`. Setup/unload return `None`, raise `ConfigEntryError`/`ConfigEntryNotReady`.
- `DeviceInfo` is a **dataclass** (2026.11): kwargs only, no dict access, no `via_device` (use `via_device_id`).
  Never attach our entry to the car's device; optional display on it via `async_entity_id_to_device`.
- Entities: `has_entity_name=True`, `translation_key`, unique_id `f"{subentry_id}_{key}"`.
  Energy: `device_class=ENERGY` with `total_increasing` (lifetime) or `total`+`last_reset` (session/month).
  Money: `device_class=MONETARY` **only `total`**. Currency from `hass.config.currency`. `suggested_display_precision`.
  `RestoreSensor` / `async_get_last_extra_data` (no `RestoreStateData.last_states`, removed 2026.11).
  `EventEntity` with `_attr_event_types=["session_started","session_ended"]`, `_trigger_event` + `async_write_ha_state`.
  Big attributes in `_unrecorded_attributes`. Diagnostic entities `EntityCategory.DIAGNOSTIC`.
- Tracking: `async_track_state_change_event` in `async_added_to_hass` + `async_on_remove`; `new_state` may be `None`;
  ignore `unavailable`/`unknown`. Riemann **left** method; `max_sub_interval` via `async_call_later` (car at constant power may not
  emit updates); do not integrate across gaps > 10 min (mark session); W→kW from `unit_of_measurement`; `Decimal`.
- Persistence: `helpers.storage.Store(hass, VERSION, f"{DOMAIN}.{entry_id}", minor_version=…)`, `async_delay_save`, migrations.
  Statistics import (`backfill.py`): pass `mean_type` and `unit_class` (no `has_mean`).
- Actions registered in **`async_setup`** (`services.py`, `CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)`), field
  `config_entry_id` resolved with `service.async_get_config_entry`. `get_sessions` → `SupportsResponse.ONLY`.
  Errors: `ServiceValidationError` / `HomeAssistantError` with translation keys. `services.yaml` + `icons.json`.
- Repairs: `ir.async_create_issue(..., config_entry_id=)` (auto-removed with the entry). No `config_subentry_id`
  parameter. Only `is_persistent=True` issues are restored after a restart: rebuild the others at setup.
- Diagnostics with `async_redact_data` (redact location, VIN, plate). `system_health.py` optional.
- Brand: `custom_components/ev_charge_monitor/brand/icon.png` (local images, no brands-repo PR).
- `hacs.json`: `{"name": "EV Charge and Monitoring", "homeassistant": "2026.11.0"}`.
- Tests: `pytest-homeassistant-custom-component` (check the module name for the 2026.11 pin), `enable_custom_integrations`,
  `asyncio_mode=auto`, `freezer`. Pure engine tests need no HA.

## Architecture
- `engine/` — pure Python, no HA imports: session detector, energy integrator, tariff periods, cost rules, receipt model, ETA.
- HA layer binds the engine to entities; one `VehicleRuntime` per vehicle subentry.

## Lessons from weskona/ev_assistant (MIT) — reference only, no code copied
Avoid: monolithic coordinator, SoC-only detection, missing device/state classes, hard-coded EUR, state lost on options reload,
German identifiers, aggregates kept as running counters (recompute from session history instead).

## Privacy
Location is used only to resolve the session's location id inside HA; never stored as coordinates. VIN/plate never read.

## Plan variances
- Plan 02, section 4 (history replay, slice 1, PR #7). `engine/history.py` differs from the plan text:
  - Rows are keyed by role (`power`, `status`, `plug`, `soc`), not by entity. The HA layer maps entity → role, so the
    engine never sees entity ids. There is no `roles` parameter: `samples_from_rows(rows, stops)`.
  - One `import_periods(periods, until)` call, not `import_period` per period. It keeps one detector across periods that
    touch (it switches the vocabulary at the boundary), so a session that crosses the source switch is not cut.
  - Periods that do not touch: a session that is open at the period end ends there with the flag `gaps`.
  - A session that is open at `until` is dropped (the live detector owns it). Only `ENDED` sessions are returned.
  - At a cut with no touching period, the flag `gaps` is set only when the detector was charging or stopping there; a
    paused session had stopped normally. The cut uses a synthetic unplug value, so an empty plug vocabulary works.
  - Power rows with an unsupported unit (for example `VA`) are skipped, not fatal. `unsupported_rows(rows)` returns
    them, so the dry run can show the count. Overlapping periods raise `ValueError`.
- Plan 02, notes for slice 3 (HA layer of the import):
  - A session that ends less than `merge_gap` before `until` is dropped (its `ENDED` comes after `until`) and comes in
    at the next import. The cut of `end` at the first live session must not hide it.
  - Quantize the kWh of each hour in the HA layer, and put the remainder in the last hour, so the hours add up to the
    session energy.
- Plan 02, slice 2 (`add_session`, PR #8). A naive `start` / `end` is local time and goes
  through `dt_util.as_utc`. At a DST change, an ambiguous local time (fall back) or a missing
  one (spring forward) resolves to one instant, as `dt_util` picks it. No warning is given.
  Give an offset in the time to choose the instant.
- Plan 02, slice 3 (`import_sessions` dry run, `importer.py`):
  - `end` past the first live session is cut there (section 5.2 and the orchestrator), not refused with
    `end_after_live` (section 3). `end` is also cut at now.
  - merge_gap at the cut: rows are read only before `end`, but the replay runs on to
    `end + end_after + merge_gap + 2 ticks` with no new rows. A session that stopped before `end` reaches `ENDED`
    and is returned; one still charging at `end` stays open and is dropped. Only sessions that start before `end`
    are kept.
  - `dry_run` accepts only `true` in this slice; the write path is slice 4. The response has no cost and no hours
    (slice 4, with the quantized kWh per hour).
  - Reads are in 7-day chunks and are converted at once (engine rows, tracker fixes with only state, lat, lon,
    accuracy). Status, plug and SoC: state changes only, `no_attributes`. Power keeps attributes for the unit.
    Tracker: attribute-only changes too (it moves inside one state). Each chunk starts 1 µs early, because the
    recorder takes changes `> start` and the start state `< start`; a row at exactly a boundary is otherwise lost.
    Rows are deduplicated by time.
  - The read, the replay, the summary and the tracker match run in the executor. Only the zone lookup (one per
    session) and the Store overlap check stay on the loop. The tracker match is one merge pass (rows + sessions).
  - Limits: at most 400 days per call (`span_too_long`); vocabulary: 20 values per role, 32 characters each
    (`vocabulary_truncated`). No time left before the first live session or now gives `no_range_before_live`.
  - Tracker fixes are kept per period. A session takes a fix only from the period that holds its start; a period
    with no tracker (or no usable row) gives `unknown`.
  - `history_not_available` uses `min(last_updated_ts)` of the `states` table (the purge limit), not the private
    `states_manager.oldest_ts`.
- Plan 02, slice 4 (real import):
  - Cost is today's price of the location for every imported session (flag `price_today`), also for a tariff with
    a price entity (orchestrator). Section 5.4 (the recorder value of the price entity at the session end) is not
    built. The dry run shows the same cost.
  - The new sessions are added inside the import lock and saved once (`async_save`). The overlap check runs inside
    the lock too, so two imports cannot store the same session.
  - `hours` (section 6.1) is on `StoredSession` (the Store wrapper), not on the engine `Session`: `{"<UTC hour
    ISO>": "kWh"}`, 3 decimals, from rounded running sums (hour i = q(cum i) − q(cum i−1)), so each hour is ≥ 0 and
    the hours add up to `energy_kwh` rounded to 3 decimals. Split in the
    executor (`replay`), from the replay segments; a session with no segments gets the even spread. The key is
    absent for sessions that are not split (live, manual), so older Store files load as they are.
  - Notification: to the meter notify target of each location of the new sessions (each target once); when nothing
    is new, of the duplicates' locations. With no such target: one persistent notification
    `ev_charge_monitor_import_<entry id>`. A failed save removes the records just added, and nothing is sent.
    Texts in code (en, pt), as in `meter.py`.
- Plan 02, slice 5 (statistics backfill, `backfill.py`):
  - `recorder` is in `dependencies` (was `after_dependencies`): the writer needs it. Every HA test
    loads `recorder_mock` (autouse fixture in `tests/ha/conftest.py`).
  - One writer for all cases: the series is built in memory from the whole Store at each write
    (sum = running total of all stored hours). Import and `add_session` write all rows (upsert,
    idempotent). Live `ENDED` writes only the rows from the new session's first hour on. So the
    live append never reads `get_last_statistics`: the Store already has the last sum, also after
    a restart. At `ENDED` the rows are written only after the Store save succeeds; a failed save
    (`OSError`) is logged and writes no rows.
  - The Store keeps every statistic id written (`statistics`). Entry removal clears those and the
    current subentries' ids, so a subentry removed while the entry was disabled leaves no orphan.
  - `session_hours` moved from `importer.py` to `backfill.py` (the runtime needs it; importer
    imports the runtime). `_finish` stores `hours` from the segments before it clears them;
    `add_session` stores the even spread. Stored sessions without `hours` get the even spread.
  - Statistic ids lower the subentry id (ULIDs are upper case; the recorder takes `[a-z0-9_]`).
  - Rows are upserted, never deleted. No path removes a stored session after its write (the
    save rollback of the import runs before the write).
  - Setup rebuilds all series once, as a background task (does not block setup; idempotent), so
    live sessions stored before slice 5 join the series.
  - Subentry removal: HA has no hook for it. The update listener (it fires on each subentry
    change) clears the series of the ids seen at setup that are now gone, then reloads.
