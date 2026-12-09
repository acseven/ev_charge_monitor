// Fake `hass` for the preview and the JS tests. Generic fixtures only (CONTEXT.md, Privacy):
// two vehicles (car, van), two locations (home, office). The shape follows the HA frontend:
// hass.entities (registry display entries), hass.devices, hass.states, callService.
//
// mode: "running" (a session runs), "last" (last session only), "empty" (no session yet).

export const ENTRY = "entry_1";
export const LOC_HOME = "loc_home";
export const LOC_OFFICE = "loc_office";

const VEHICLE_KEYS = [
  "charging", "session", "session_energy", "session_cost", "session_duration", "session_soc_gained",
  "month_energy", "month_cost", "charge_eta", "last_session_end",
];
// Only the car has a contract: the van shows the card without the Contract tab.
export const CONTRACT_KEYS = [
  "contract_km_used", "contract_km_left", "contract_km_forecast_90d", "contract_km_forecast_avg",
  "contract_excess_km", "contract_excess_cost", "contract_max_km_day",
];
const DOMAINS = { charging: "binary_sensor", session: "event" };

/** Generic entity id of a fixture: `<domain>.<slug>_<key>`. */
export const ent = (slug, key) => `${DOMAINS[key] ?? "sensor"}.${slug}_${key}`;

function device(hass, id, name, keys, slug) {
  hass.devices[id] = { id, name, name_by_user: null, config_entries: [ENTRY] };
  for (const key of keys) {
    const entityId = ent(slug, key);
    hass.entities[entityId] = { entity_id: entityId, device_id: id, platform: "ev_charge_monitor", translation_key: key };
  }
}

const iso = (d) => d.toISOString();

// Month rows (N2) and last session of each vehicle: different numbers, so each card shows its own.
const VEHICLES = {
  car: {
    device: "dev_car",
    endedMin: 600,
    last: { kwh: 18.6, cost: 3.0, location: "Home" },
    rows: [
      { location_id: LOC_HOME, location: "Home", sessions: 7, energy_kwh: 98.1, cost: 15.2 },
      { location_id: LOC_OFFICE, location: "Office", sessions: 1, energy_kwh: 12.0, cost: 0 },
      { location_id: "other", location: "Other", sessions: 1, energy_kwh: 22.3, cost: 6.1 },
    ],
  },
  van: {
    device: "dev_van",
    endedMin: 1500,
    last: { kwh: 9.8, cost: 0, location: "Office" },
    rows: [
      { location_id: LOC_HOME, location: "Home", sessions: 2, energy_kwh: 25.0, cost: 3.9 },
      { location_id: LOC_OFFICE, location: "Office", sessions: 3, energy_kwh: 31.4, cost: 0 },
    ],
  },
};
const RUNNING = { kwh: 7.42, cost: 1.19 }; // the car's running session

// history: the 11 months before the current one hold fixture data too (the chart; a month with zeros among them).
export function fakeHass({ mode = "running", language = "pt", now = new Date(), fail = false, admin = true, history = false } = {}) {
  const hass = {
    locale: { language },
    language,
    config: { currency: "EUR", time_zone: "Europe/Lisbon" },
    user: { is_admin: admin },
    entities: {},
    devices: {},
    states: {},
    calls: [],
    deleted: new Set(), // session ids removed by delete_session (dry_run false)
  };
  device(hass, "dev_car", "Car", [...VEHICLE_KEYS, ...CONTRACT_KEYS], "car");
  device(hass, "dev_van", "Van", VEHICLE_KEYS, "van");
  device(hass, "dev_home", "Home", ["location_month_energy", "location_month_cost"], "home");
  device(hass, "dev_office", "Office", ["location_month_energy", "location_month_cost"], "office");
  // The icon of a location sensor in the entity registry: the panel shows it for the location.
  hass.entities[ent("home", "location_month_energy")].icon = "mdi:home";
  hass.entities[ent("office", "location_month_energy")].icon = "mdi:office-building";
  // A device of another integration on the same entry id must not match.
  hass.devices.dev_other = { id: "dev_other", name: "Car", config_entries: [ENTRY] };
  const otherId = ent("other", "month_energy");
  hass.entities[otherId] = { entity_id: otherId, device_id: "dev_other", platform: "other", translation_key: "month_energy" };

  const monthStart = new Date(now.getFullYear(), now.getMonth(), 1);
  const ago = (min) => iso(new Date(now.getTime() - min * 60000));
  const set = (id, state, attributes = {}) => {
    hass.states[id] = { entity_id: id, state: String(state), attributes, last_updated: iso(now) };
  };
  const empty = mode === "empty";
  // Only the car runs a session ("running"); the van shows its last session.
  for (const [slug, v] of Object.entries(VEHICLES)) {
    const running = mode === "running" && slug === "car";
    const live = running ? RUNNING : { kwh: 0, cost: 0 };
    set(ent(slug, "charging"), running ? "on" : "off");
    set(ent(slug, "session"), empty ? "unknown" : ago(running ? 47 : v.endedMin), empty ? {} : {
      event_type: running ? "session_started" : "session_ended", location: v.last.location,
    });
    set(ent(slug, "session_energy"), empty ? "unknown" : running ? live.kwh : v.last.kwh,
      { last_reset: running ? ago(47) : ago(v.endedMin + 180), unit_of_measurement: "kWh" });
    set(ent(slug, "session_cost"), empty ? "unknown" : running ? live.cost : v.last.cost);
    set(ent(slug, "session_duration"), running ? 47 : 180);
    set(ent(slug, "session_soc_gained"), running ? 11 : 29);
    set(ent(slug, "charge_eta"), running ? ago(-95) : "unknown");
    set(ent(slug, "last_session_end"), empty ? "unknown" : ago(v.endedMin));
    const month = sum(v.rows);
    set(ent(slug, "month_energy"), empty ? 0 : round(month.energy_kwh + live.kwh), { last_reset: iso(monthStart) });
    set(ent(slug, "month_cost"), empty ? 0 : round(month.cost + live.cost), { last_reset: iso(monthStart) });
  }
  // Car contract: a period of one year, two thirds over; 14820 of 20000 km used.
  const periodStart = new Date(now.getFullYear(), now.getMonth() - 8, 1), periodEnd = new Date(now.getFullYear(), now.getMonth() + 4, 1);
  set(ent("car", "contract_km_used"), 14820, {
    period_start: iso(periodStart), period_end: iso(periodEnd), limit: 20000, year_start_estimated: false,
  });
  for (const [key, value] of [["km_left", 5180], ["km_forecast_90d", 21350], ["km_forecast_avg", 20100],
    ["excess_km", 1350], ["excess_cost", 108], ["max_km_day", 63]]) set(ent("car", `contract_${key}`), value);
  // Location sensors hold all vehicles of the entry.
  for (const [slug, id] of [["home", LOC_HOME], ["office", LOC_OFFICE]]) {
    const all = sum(Object.values(VEHICLES).flatMap((v) => v.rows.filter((r) => r.location_id === id)));
    set(ent(slug, "location_month_energy"), empty ? 0 : all.energy_kwh, { location_id: id });
    set(ent(slug, "location_month_cost"), empty ? 0 : all.cost, { location_id: id });
  }

  hass.callService = async (domain, service, data, target, notify, returnResponse) => {
    hass.calls.push({ domain, service, data, returnResponse });
    if (fail) throw { code: "service_validation_error", message: "Recorder not available" };
    if (service === "get_sessions") {
      // Without a vehicle: all vehicles of the entry (the panel), oldest first.
      const rows = data?.vehicle === undefined ? [...sessionRows(now, "dev_car"), ...sessionRows(now, "dev_van")] : sessionRows(now, data.vehicle);
      rows.sort((a, b) => Date.parse(a.start) - Date.parse(b.start));
      // start and end are dates, end inclusive (local midnight), as the action reads them.
      const from = data?.start ? new Date(`${data.start}T00:00`).getTime() : -Infinity;
      const to = data?.end ? new Date(`${data.end}T00:00`).getTime() + 864e5 : Infinity;
      rows.splice(0, rows.length, ...rows.filter((r) => Date.parse(r.start) >= from && Date.parse(r.start) < to));
      return { context: {}, response: { sessions: empty ? [] : rows.filter((r) => !hass.deleted.has(r.session_id)) } };
    }
    if (service !== "get_monthly_totals") {
      // The server gate of S1b, as the websocket API sends it.
      if (!hass.user.is_admin) throw ADMIN_REFUSED;
      if (service === "delete_session") {
        const rows = [...sessionRows(now, "dev_car"), ...sessionRows(now, "dev_van")];
        const row = rows.find((r) => r.session_id === data.session_id);
        if (!row?.flags.includes("imported")) throw { code: "home_assistant_error", message: "Live sessions cannot be deleted", translation_key: "session_is_live" };
        if (data.dry_run !== false) return { context: {}, response: { dry_run: true, session: row, readings: deleteReadings(row), statistics: [] } };
        hass.deleted.add(data.session_id);
      }
      return { context: {} };
    }
    return { context: {}, response: monthlyTotals(now, empty, data?.vehicle, history) };
  };
  return hass;
}

/** get_monthly_totals response (N2) for 12 months, the last one the current month.
 * With a vehicle device id: that vehicle only (Q10); without: all vehicles of the entry. */
export function monthlyTotals(now, empty = false, vehicle = undefined, history = false) {
  const months = [];
  for (let i = 11; i >= 0; i--) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    const month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    months.push({ month, sessions: 0, energy_kwh: 0, cost: 0, locations: [] });
  }
  if (!empty) {
    const picked = Object.values(VEHICLES).filter((v) => vehicle === undefined || v.device === vehicle);
    const byLoc = {};
    for (const r of picked.flatMap((v) => v.rows)) {
      const acc = (byLoc[r.location_id] ??= { ...r, sessions: 0, energy_kwh: 0, cost: 0 });
      acc.sessions += r.sessions;
      acc.energy_kwh = round(acc.energy_kwh + r.energy_kwh);
      acc.cost = round(acc.cost + r.cost);
    }
    const locations = Object.values(byLoc);
    months[11] = { ...months[11], ...sum(locations), locations };
    if (history) {
      // Earlier months: the current rows scaled by a fixed factor (0: a month with zeros).
      HISTORY.forEach((f, i) => {
        if (!f) return;
        const rows = locations.map((r) => ({
          ...r, sessions: Math.max(1, Math.round(r.sessions * f)), energy_kwh: round(r.energy_kwh * f), cost: round(r.cost * f),
        })).filter((r, k) => (i + k) % 4 !== 3 || r.location_id !== "other"); // "other" does not charge every month
        months[i] = { ...months[i], ...sum(rows), locations: rows };
      });
    }
  }
  return { currency: "EUR", months };
}

const HISTORY = [0.5, 0.8, 1.1, 0, 0.7, 1.4, 0.9, 0.6, 1.2, 0.8, 1.0]; // months -11 … -1
const round = (x) => Math.round(x * 1000) / 1000;
const sum = (rows) => ({
  sessions: rows.reduce((a, r) => a + r.sessions, 0),
  energy_kwh: round(rows.reduce((a, r) => a + r.energy_kwh, 0)),
  cost: round(rows.reduce((a, r) => a + r.cost, 0)),
});

export const ADMIN_REFUSED = {
  code: "home_assistant_error",
  message: "Only an administrator can change charging sessions and meter readings.",
  translation_domain: "ev_charge_monitor",
  translation_key: "admin_required",
};

/** The meter readings linked to a session, as delete_session shows them (kind, value, time). */
function deleteReadings(row) {
  if (!row.meter) return [];
  return ["start", "end"].filter((k) => row.meter[k]).map((k) => ({
    reading_id: row.meter[k].reading_id, ts: row[k], value_kwh: row.meter[k].value_kwh, kind: k,
  }));
}

const reading = (id, value, at) => ({ reading_id: id, value_kwh: value, at });

/** get_sessions rows (N3 meter object), oldest first as the action returns them. */
export function sessionRows(now, vehicle = "dev_car") {
  const at = (days, hour, min = 0) => {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - days, hour, min);
    return d.toISOString();
  };
  const row = (id, days, hour, hours, kwh, cost, loc, extra = {}) => ({
    session_id: id, vehicle: vehicle === "dev_van" ? "Van" : "Car", start: at(days, hour), end: at(days, hour + hours, 10),
    energy_kwh: kwh, soc_start: 35, soc_end: 80, location_id: loc, location: LOCATION_NAMES[loc], tariff_split: {},
    cost, currency: "EUR", energy_source: "power", gaps_min: 0, flags: [], source: "live", meter: null, ...extra,
  });
  const meter = (start, end, status, missing = null) => ({
    start: start && reading(`r_${start}`, start, null), end: end && reading(`r_${end}`, end, null),
    kwh: start && end ? Math.round((end - start) * 1000) / 1000 : null, status, missing,
  });
  if (vehicle === "dev_van") {
    return [
      row("s_van_1", 4, 19, 3, 12.5, 1.95, LOC_HOME, { meter: meter(12260.4, 12274.1, "verified") }),
      row("s_van_2", 1, 9, 3, 9.8, 0, LOC_OFFICE),
    ];
  }
  return [
    row("s_car_1", 41, 22, 2, 64.0, null, LOC_HOME, { flags: ["implausible", "imported"], source: "imported" }),
    row("s_car_2", 12, 23, 4, 15.0, 2.25, LOC_HOME, {
      flags: ["cost_corrected", "imported", "manual"], source: "manual", meter: meter(12183.0, 12200.9, "accepted"),
    }),
    row("s_car_3", 8, 1, 4, 19.2, 2.9, LOC_HOME, { meter: meter(12201.2, 12222.5, "verified") }),
    row("s_car_4", 6, 14, 1, 22.3, 6.1, "other"),
    row("s_car_5", 5, 9, 4, 12.0, 0, LOC_OFFICE),
    row("s_car_6", 3, 0, 4, 21.0, 3.4, LOC_HOME, { meter: meter(12300.1, 12327.9, "divergent") }),
    row("s_car_7", 0, 1, 3, 18.6, 3.0, LOC_HOME, { meter: meter(12345.6, null, "to_complete", "end") }),
  ];
}

const LOCATION_NAMES = { [LOC_HOME]: "Home", [LOC_OFFICE]: "Office", other: "Other" };
