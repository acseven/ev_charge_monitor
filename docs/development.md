# Development

The engine (`custom_components/ev_charge_monitor/engine/`) is pure Python with no Home
Assistant imports. The HA layer is tested with the official test harness.

## Test gate

Run these commands, in this order, before each pull request:

```sh
uv run --python 3.14 --with pytest-homeassistant==2026.11.1 pytest -q
uv run --with ruff ruff check .
node --test tests/js/
```

CI also runs the `validate` workflow (HACS action and hassfest) and the `privacy` workflow.

## Card and panel (JavaScript)

The card and the panel are plain ES modules in `custom_components/ev_charge_monitor/frontend/`,
with no build step and no npm packages. Run the tests with Node:

```sh
node --test tests/js/
```

The tests use a fake DOM (`tests/js/fake_el.mjs`) and a fake `hass` (`tools/preview/fake_hass.js`).
The pytest suite also runs them (`tests/test_frontend_js.py`).

### Offline preview

`tools/preview` builds one self-contained HTML page with the card and the panel on fixture data.
No Home Assistant is needed. Write the page outside the repository:

```sh
node tools/preview/build_preview.mjs /tmp/ev_charge_monitor-temp/preview
open /tmp/ev_charge_monitor-temp/preview/preview.html
```

Query options (all in the header of `tools/preview/build_preview.mjs`): `mode=running|last|empty`,
`theme=light|dark`, `lang=pt|en`, `tab=sessions|chart|contract`, `view=panel`, `open=<session id>`,
`admin=0`. The screenshots in `docs/images` come from this page. Use fixtures only; check by eye
that no real name, place, id or coordinate shows.

## Dependencies

The integration has no runtime requirements. Test-only pins:

| Package | Pin | Upload date | Why | Test-only |
| --- | --- | --- | --- | --- |
| `pytest-homeassistant` | `2026.11.1` | 2026-11-09 | Official HA test harness; pins `homeassistant==2026.11.1` | Yes (`test` group) |

## Privacy

Never commit personal or local data: VIN, licence plate, coordinates, IP addresses, hostnames,
email addresses, personal names, real entity ids or zone names, local paths or tokens. This
applies to code, fixtures, docs, tests, diagnostics and exports.

- Fixtures are anonymised; they name the car series only, never a car.
- Tests and examples use generic ids: `sensor.car_power`, `device_tracker.car`, `zone.office`,
  `notify.mobile_app_<device>`. Never copy a raw Home Assistant export.
- Diagnostics redact the tracker entity and coordinates; sessions store the location id, never
  coordinates. Logs name a location by its id and an error by its class.
- `tests/test_privacy.py` scans every git-tracked text file and fails the gate on a hit. The
  patterns live in `scripts/privacy_scan.py` (stdlib only); the `privacy` CI workflow runs them
  on the tracked files, the commit messages and the PR title and body. Scan your own commit
  messages and PR text before you push (Python 3.14 or newer):

  ```sh
  uv run --python 3.14 python scripts/privacy_scan.py --commits origin/main HEAD
  uv run --python 3.14 python scripts/privacy_scan.py --stdin pr-body < body.md
  ```

- Local exports, diagnostics files, HA `.storage/`, `secrets.yaml`, databases and logs are
  git-ignored.
