# Development

The engine (`custom_components/ev_charge_monitor/engine/`) is pure Python with no Home
Assistant imports. The HA layer is tested with the official test harness. Design notes and
plan variances are in [DEV-NOTES.md](DEV-NOTES.md); plans are in [plans/](plans/).

## Test gate

Run both commands, in this order, before each pull request:

```sh
uv run --python 3.14 --with pytest-homeassistant==2026.11.1 pytest -q
uv run --with ruff ruff check .
```

CI also runs the `validate` workflow (HACS action and hassfest) and the `privacy` workflow.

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
