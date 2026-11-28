# EV Charge and Monitoring

Charging sessions, energy and cost for your EV in Home Assistant, from the car's own sensors.
No wallbox or energy meter required.

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Release](https://img.shields.io/github/v/release/acseven/ev_charge_monitor)](https://github.com/acseven/ev_charge_monitor/releases)
[![License](https://img.shields.io/github/license/acseven/ev_charge_monitor)](LICENSE)
[![Validate](https://github.com/acseven/ev_charge_monitor/actions/workflows/validate.yml/badge.svg)](https://github.com/acseven/ev_charge_monitor/actions/workflows/validate.yml)

> [!WARNING]
> **Pre-alpha.** Entities, actions and stored data can change without notice. Do not use it in
> a production Home Assistant yet.

## Features

- **Session detection** from charging power, with optional status, plug and SoC sensors:
  debounce, merge of split sessions, and state that survives a restart.
- **Energy** by integration of the charging power, with gap handling and an energy-vs-SoC check.
- **Locations** from Home Assistant zones, each with its own tariff (fixed price or a price
  entity); sessions elsewhere use a default price.
- **Sensors** per vehicle: session energy, cost, duration and SoC gained; totals and this
  month's energy and cost; last session end; a `Charging` binary sensor and a `Session` event.
- **Own meter per location** (optional): start and end readings from a phone notification or a
  dashboard box, a divergence check against the car energy, reminders and monthly export.
- **History**: import past sessions from the recorder, add sessions by hand, and query them with
  totals.
- **Energy dashboard**: one long-term statistic per vehicle and per location.

## Screenshots

<p>
  <img src="docs/images/03-integration.png" alt="Integration page with a vehicle, two locations and a tariff" width="49%">
  <img src="docs/images/01-device.png" alt="Vehicle device with the sensors during a live session" width="49%">
</p>
<img src="docs/images/02-dashboard.png" alt="Dashboard chart of daily charging energy per location">

## Installation

Requires Home Assistant **2026.11** or newer.

### HACS (custom repository)

1. In Home Assistant, open **HACS**.
2. Open the menu (**⋮**) at the top right, then **Custom repositories**.
3. Add the URL `https://github.com/acseven/ev_charge_monitor` with the category **Integration**.
4. Find **EV Charge and Monitoring** in HACS, select **Download**, then restart Home Assistant.

### Manual

1. Download the latest release.
2. Copy `custom_components/ev_charge_monitor` into the `custom_components` folder of your Home
   Assistant configuration.
3. Restart Home Assistant.

## Configuration

1. **Settings > Devices & services > Add integration**, then search for
   **EV Charge and Monitoring**.
2. On the integration page, add one or more **tariffs**, then **locations** (a zone and a
   tariff), then **vehicles** (the car's charging power entity is the only required one).

Each vehicle and each location is a device with its own entities. All options, the advanced
detection settings and the own-meter setup are in [docs/configuration.md](docs/configuration.md).

## Energy dashboard

Imported, manual and live sessions go into one external statistic per vehicle
(`ev_charge_monitor:vehicle_<id>_energy`) and per location
(`ev_charge_monitor:location_<id>_energy`). In the Energy dashboard, use the external statistic
**or** the vehicle's **Total energy** sensor, not both: live sessions are in both, so they would
count twice.

## Actions

| Action | What it does |
| --- | --- |
| `ev_charge_monitor.import_sessions` | Imports past sessions from the recorder history, with a dry run first. |
| `ev_charge_monitor.add_session` | Stores one past session by hand. |
| `ev_charge_monitor.delete_session` | Deletes one imported or manual session, with a dry run first. |
| `ev_charge_monitor.accept_session` | Accepts one imported session that the import marked implausible. |
| `ev_charge_monitor.get_sessions` | Returns the sessions that match the filters, with totals. |

Meter locations have more actions (add, edit, delete, match and export readings). See
[docs/configuration.md](docs/configuration.md#actions).

## Privacy

The integration never reads the VIN or the licence plate. The car's location tracker is used
only to find the zone when a session starts; coordinates are never stored. Sessions store a
location id, logs name locations by id, and diagnostics redact the tracker and coordinates.
Nothing leaves your Home Assistant.

## Contributing

Bug reports and pull requests are welcome. See [docs/development.md](docs/development.md) for
the test gate, the repository rules and the privacy checks.

## Licence

[MIT](LICENSE)
