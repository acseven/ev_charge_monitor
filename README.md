# EV Charge and Monitoring

Charging sessions, energy and cost for your EV in Home Assistant, from the car's own sensors.
No wallbox or energy meter required.

[![Marketplace](https://img.shields.io/badge/Marketplace-add_from_link-41BDF5.svg)](#marketplace)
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
- **Charge ETA and alerts**: the time the car reaches its target charge, and optional phone
  alerts (almost done, target reached, stopped early, cable still connected at a public charger).
- **Own meter per location** (optional): start and end readings from a phone notification or a
  dashboard box, a divergence check against the car energy, reminders and monthly export.
- **History**: import past sessions from the recorder, add sessions by hand, and query them with
  totals.
- **Long-term statistics**: energy and cost per vehicle and per location, for the Energy
  dashboard and statistic cards.

## Screenshots

<p>
  <img src="docs/images/03-integration.png" alt="Integration page with a vehicle, two locations and a tariff" width="49%">
  <img src="docs/images/01-device.png" alt="Vehicle device with the sensors during a live session" width="49%">
</p>
<img src="docs/images/02-dashboard.png" alt="Dashboard chart of daily charging energy per location">

The card and the side panel (fixture data):

<p>
  <img src="docs/images/card-month.png" alt="Card, Month tab: energy, cost and average price, with a bar for each location" width="32%">
  <img src="docs/images/card-sessions.png" alt="Card, Sessions tab: the list of sessions with status icons" width="32%">
  <img src="docs/images/card-chart.png" alt="Card, Chart tab: energy for each month, stacked by location" width="32%">
</p>
<img src="docs/images/panel-desktop.png" alt="Side panel Charging on a wide screen: filters, table, legend and export">
<p>
  <img src="docs/images/panel-phone.png" alt="Side panel on a phone: one row for each session" width="40%">
  <img src="docs/images/session-dialog.png" alt="Session dialog: cost, meter readings and meter energy" width="40%">
</p>

## Installation

Requires Home Assistant **2026.11** or newer.

### Marketplace

The integration is not in the default Marketplace catalog yet, so you add it from a link.

1. Go to **Settings** > **Marketplace**.
2. In the upper-right corner, select **Add from link**.
3. Under **GitHub link**, enter `acseven/ev_charge_monitor`, then select **Add**. If the
   Marketplace asks for the type, select **Integration** and select **Add** again.
4. If the Marketplace asks you to connect to GitHub, select **Continue**, open the link, enter
   the code on GitHub and approve the connection. Adding a repository from a link needs this
   connection.
5. Select **EV Charge and Monitoring** in the list, then select **Install**. The dialog reminds
   you that this community project is not reviewed or supported by the Home Assistant project.
6. If Home Assistant shows a repair to restart, restart it.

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

## Card and side panel

### Card

The card shows the last or current session, then four tabs: **Month** (energy, cost and average
price, by location), **Sessions** (the list; tap a row to open the session dialog), **Chart**
(energy by month and location) and **Contract** (km used, left and forecast; only for a vehicle
with a km limit).

1. Edit a dashboard, select **Add card** and pick **EV Charge and Monitoring**. The picker also
   offers it from a vehicle entity.
2. In the visual editor, choose the vehicle and the tab to show first.

```yaml
type: custom:ev-charge-monitor-card
vehicle: <vehicle device id>   # required
entry: <config entry id>       # optional; default: the entry of the vehicle
tab: month                     # optional: month | sessions | chart | contract
```

### Side panel

The sidebar has an entry **Carregamentos** (**Charging** when Home Assistant is not in
Portuguese). It lists the sessions of all vehicles, with filters (period, vehicle, location,
source, status) and an export: copy as TSV or Markdown, or download CSV. All users see the panel.
Only an administrator can edit a session or delete it; for other users the dialog is read-only.
Delete has two steps: the first shows what is removed, the second confirms.

Details: [docs/configuration.md](docs/configuration.md#card-and-side-panel).

## Energy dashboard

Imported, manual and live sessions go into one external statistic per vehicle
(`ev_charge_monitor:vehicle_<id>_energy`) and per location
(`ev_charge_monitor:location_<id>_energy`). In the Energy dashboard, use only the external
statistic, not the vehicle's **Total energy** sensor: the vehicle sensors count an imported
session in the hour of the import, and a deleted session lowers them.

The same sessions also go into one cost statistic per vehicle
(`ev_charge_monitor:vehicle_<id>_cost`) and per location (`ev_charge_monitor:location_<id>_cost`),
in the Home Assistant currency. Each hour gets the session cost per kWh times the kWh of that
hour, so energy and cost always agree; a session with no cost adds 0. Monthly fees are not in it.
A statistic card with a period (for example 7 days, 30 days or 12 months) and the **change** stat
type shows the energy or the cost of that period.

With a diesel consumption, a fuel price and an odometer in the vehicle settings, the vehicle also
gets a savings statistic (`ev_charge_monitor:vehicle_<id>_savings`): per hour, the diesel cost of
the km driven minus the EV cost. See [docs/configuration.md](docs/configuration.md#savings-vs-diesel).

## Actions

| Action | What it does |
| --- | --- |
| `ev_charge_monitor.import_sessions` | Imports past sessions from the recorder history, with a dry run first. |
| `ev_charge_monitor.add_session` | Stores one past session by hand. |
| `ev_charge_monitor.delete_session` | Deletes one imported or manual session, with a dry run first. |
| `ev_charge_monitor.accept_session` | Accepts one imported session that the import marked implausible. |
| `ev_charge_monitor.set_session_cost` | Overwrites the cost of one stored session. Energy, times and location stay. |
| `ev_charge_monitor.get_sessions` | Returns the sessions that match the filters, with totals. |

Meter locations have more actions (add, edit, delete, match and export readings). See
[docs/configuration.md](docs/configuration.md#actions).

## Release notes

### v0.2.1

- Fixed: the Home Assistant warning "Detected blocking call to scandir inside the event loop" at
  start. The card and panel files are now listed outside the event loop.

### v0.2.0

- New: the Lovelace card, the side panel, the `get_monthly_totals` action and new sensor
  attributes. See [docs/configuration.md](docs/configuration.md).
- **Changed: the edit actions and the phone notification actions now need an administrator.**
  A user that is not an administrator gets an `Unauthorized` error. Automations and scripts that
  run without a user id keep working. Register the phone for reading requests under an
  administrator, or its notification buttons do nothing.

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
