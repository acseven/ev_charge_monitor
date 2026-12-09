# R37 prototype: Lovelace cards

Files: `dashboard-native.yaml` (P1, built-in cards only), `card/ev-charge-monitor-card.js`
(P2, one vanilla JS file), `preview.html` (P3/P4, self-contained, fixtures only; rebuild with
`python3 prototype/build_preview.py` after a change to the card, the YAML or this file).

## Choice items

The preview shows the pick of each item and copies one line, for example `R37 1B 2A 3B 4B`.

| ID | Item | A | B | C | Recommendation |
|---|---|---|---|---|---|
| 1 | Card layout | Compact: status strip, month strip, 3 sessions | Detailed: current session, this month per location, contract, chart, sessions | Sessions first: long session list, then the chart | **B** as the default; A and C stay as `layout:` options |
| 2 | Session actions (set cost, accept, readings) | Inline: the row opens a form under it | Dialog: a form over the card | | **A**: no lost context, works on a phone |
| 3 | Monthly chart | Energy bars | Energy bars stacked per location | Energy bars + cost line | **B**: same colours as "this month" per location |
| 4 | Where the card lives | Separate HACS "Dashboard" repo | This repo: the integration serves the JS and adds it as a frontend module | | **B**: one install, the card and the actions change together |

## What the card needs from the integration

| ID | Need | Today | Proposal |
|---|---|---|---|
| N1 | Config entry id for the actions | Found from the vehicle device (`config_entries`) | None |
| N2 | Monthly totals for 12 months | `get_sessions` for 12 months, grouped in the browser | Check: recorder `statistics_during_period` on the vehicle external statistic (id from the device identifier); else a websocket command with month totals |
| N3 | Meter mark and readings of a session (verified / divergent / accepted) | Not in `get_sessions` rows | Add `meter: {start, end, mark}` to each row; then the card can offer "Accept" for a divergent session (`set_session_meter accept`) |
| N4 | Km limit of the period | Card computes used + left | Attribute `limit` on Contract km used |
| N5 | Which reading is missing for a session to complete | Only `session_ids` | Attribute `missing: {session_id: start or end}` |
| N6 | Location id of a location device | Card matches location by name | Attribute `location_id` on the location sensors |

Refresh: the card fetches again when the Session event entity changes state. No polling.

## Open questions for the founder

1. Item 4: separate repo or this repo? (Recommendation B.)
2. Side panel "Carregamentos" (sketch in the preview): build it in v0.3, or later on top of the
   card's session list?
3. N2 to N6: add them in v0.3 with the card, or leave the card on today's data?
