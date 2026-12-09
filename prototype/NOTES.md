# R37 prototype: Lovelace cards

Files: `dashboard-native.yaml` (P1, built-in cards only), `card/ev-charge-monitor-card.js`
(P2, one vanilla JS file), `preview.html` (P3/P4, self-contained, fixtures only; rebuild with
`python3 prototype/build_preview.py` after a change to the card, the YAML or this file).

## Decisions (founder, EV-Q50)

| ID | Decision |
|---|---|
| 1B | Detailed card, organised in tabs: Month, Sessions, Chart, Contract (the Contract tab shows only when the vehicle has a contract). A fixed header above the tabs shows the current session, or the last session when none runs. |
| 2B | Session actions (set cost, accept, start/end readings) open in a dialog. The inline variant is dropped. |
| 3B | Monthly chart: energy bars stacked per location, same colours as the Month tab. |
| 4B | The card lives in this repo and the integration serves it (tree below). |
| 5 | The side panel "Carregamentos" ships in v0.3 with the card. |
| 6 | N2 to N6 are added in v0.3. |

Unit price: every session shows cost ÷ energy as €/kWh (`0,161 €/kWh`, 3 decimals): in the
header, in each Sessions row, in the dialog (live while the cost is typed), per location in the
Month tab, as the month average, and in the panel. When the cost is empty, it shows `–`.

## Open choice items

The preview copies one line with the open picks, for example `R37 7A`.

| ID | Item | A | B | Recommendation |
|---|---|---|---|---|
| 7 | First tab shown (config `tab:`) | Month | Sessions | **A**: the header already shows the last session; Month answers "how much this month". |

## Proposed tree (served by the integration)

```
custom_components/ev_charge_monitor/
  frontend/
    __init__.py                    # registers the static path and the frontend module
    ev-charge-monitor-card.js      # the card and its editor (from prototype/card/)
    ev-charge-monitor-panel.js     # the "Carregamentos" panel (v0.3)
    shared.js                      # entity lookup, formatting, session dialog: used by both
```

- `frontend/__init__.py`: at setup, `hass.http.async_register_static_paths` with
  `StaticPathConfig("/ev_charge_monitor/frontend", <dir>, cache_headers=True)`, then
  `frontend.add_extra_js_url(hass, "/ev_charge_monitor/frontend/ev-charge-monitor-card.js?v=<version>")`.
  The `?v=` comes from `manifest.json` so a new release busts the browser cache.
- Panel: `panel_custom.async_register_panel(hass, frontend_url_path="carregamentos",
  webcomponent_name="ev-charge-monitor-panel", module_url=..., sidebar_title=..., sidebar_icon="mdi:ev-station", require_admin=False)`.
- `manifest.json` then needs `"dependencies": ["frontend", "http", "panel_custom"]` (or `after_dependencies`).
- Plain ES modules, no build step, no npm. `shared.js` is imported with a relative path.
- Tests: a pytest that the static path and the extra JS URL are registered; the JS stays
  covered by the preview until a JS test runner is worth its cost.

## Panel sketch (P4)

Columns: date `09/12 21:04`, location icon, kWh, €, €/kWh, status icons, edit icon. The edit
button (on a phone: the whole row) opens the same session dialog as the card. Icons (mdi in the real panel):

| Meaning | mdi icon |
|---|---|
| Location: home / office / other | `mdi:home`, `mdi:office-building`, `mdi:ev-station` (later: the location's own icon, needs N6) |
| Imported / manual | `mdi:tray-arrow-down`, `mdi:keyboard` |
| Implausible / confirmed | `mdi:alert`, `mdi:check` |
| Cost corrected | `mdi:currency-eur` |
| To complete (meter) | `mdi:clock-outline` |

Every icon has a tooltip and an aria-label; a legend sits under the table.

## What the card needs from the integration (v0.3)

| ID | Need | Today | Proposal |
|---|---|---|---|
| N1 | Config entry id for the actions | Found from the vehicle device (`config_entries`) | None |
| N2 | Monthly totals for 12 months | `get_sessions` for 12 months, grouped in the browser | Check: recorder `statistics_during_period` on the vehicle external statistic (id from the device identifier); else a websocket command with month totals |
| N3 | Meter mark and readings of a session (verified / divergent / accepted) | Not in `get_sessions` rows | Add `meter: {start, end, mark}` to each row; then the dialog can offer "Accept" for a divergent session (`set_session_meter accept`) |
| N4 | Km limit of the period | Card computes used + left | Attribute `limit` on Contract km used |
| N5 | Which reading is missing for a session to complete | Only `session_ids` | Attribute `missing: {session_id: start or end}` |
| N6 | Location id of a location device | Card matches location by name | Attribute `location_id` on the location sensors |

Refresh: the card fetches again when the Session event entity changes state. No polling.
The header's last session reads the Session event attributes (`location`, `energy_kwh`, `cost`).

## Open design questions

None blocking. Item 7 is the only open pick.
