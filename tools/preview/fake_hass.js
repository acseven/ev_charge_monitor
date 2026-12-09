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

export function fakeHass({ mode = "running", language = "pt", now = new Date(), fail = false } = {}) {
  const hass = {
    locale: { language },
    language,
    config: { currency: "EUR", time_zone: "Europe/Lisbon" },
    user: { is_admin: true },
    entities: {},
    devices: {},
    states: {},
    calls: [],
  };
  device(hass, "dev_car", "Car", VEHICLE_KEYS, "car");
  device(hass, "dev_van", "Van", VEHICLE_KEYS, "van");
  device(hass, "dev_home", "Home", ["location_month_energy", "location_month_cost"], "home");
  device(hass, "dev_office", "Office", ["location_month_energy", "location_month_cost"], "office");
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
  const running = mode === "running";
  for (const slug of ["car", "van"]) {
    set(ent(slug, "charging"), running && slug === "car" ? "on" : "off");
    set(ent(slug, "session"), empty ? "unknown" : ago(running ? 47 : 600), empty ? {} : {
      event_type: running ? "session_started" : "session_ended", location: "Home",
    });
    set(ent(slug, "session_energy"), empty ? "unknown" : running ? 7.42 : 18.6,
      { last_reset: running ? ago(47) : ago(780), unit_of_measurement: "kWh" });
    set(ent(slug, "session_cost"), empty ? "unknown" : running ? 1.19 : 3.0);
    set(ent(slug, "session_duration"), running ? 47 : 180);
    set(ent(slug, "session_soc_gained"), running ? 11 : 29);
    set(ent(slug, "charge_eta"), running ? ago(-95) : "unknown");
    set(ent(slug, "last_session_end"), empty ? "unknown" : ago(600));
    set(ent(slug, "month_energy"), empty ? 0 : running ? 139.82 : 132.4, { last_reset: iso(monthStart) });
    set(ent(slug, "month_cost"), empty ? 0 : running ? 22.49 : 21.3, { last_reset: iso(monthStart) });
  }
  set(ent("home", "location_month_energy"), empty ? 0 : 98.1, { location_id: LOC_HOME });
  set(ent("home", "location_month_cost"), empty ? 0 : 15.2, { location_id: LOC_HOME });
  set(ent("office", "location_month_energy"), 0, { location_id: LOC_OFFICE });
  set(ent("office", "location_month_cost"), 0, { location_id: LOC_OFFICE });

  hass.callService = async (domain, service, data, target, notify, returnResponse) => {
    hass.calls.push({ domain, service, data, returnResponse });
    if (fail) throw { code: "service_validation_error", message: "Recorder not available" };
    return { context: {}, response: monthlyTotals(now, empty) };
  };
  return hass;
}

/** get_monthly_totals response (N2) for 12 months, the last one the current month. */
export function monthlyTotals(now, empty = false) {
  const months = [];
  for (let i = 11; i >= 0; i--) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    const month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    months.push({ month, sessions: 0, energy_kwh: 0, cost: 0, locations: [] });
  }
  if (!empty) {
    months[11] = {
      ...months[11], sessions: 9, energy_kwh: 132.4, cost: 21.3,
      locations: [
        { location_id: LOC_HOME, location: "Home", sessions: 7, energy_kwh: 98.1, cost: 15.2 },
        { location_id: LOC_OFFICE, location: "Office", sessions: 1, energy_kwh: 12.0, cost: 0 },
        { location_id: "other", location: "Other", sessions: 1, energy_kwh: 22.3, cost: 6.1 },
      ],
    };
  }
  return { currency: "EUR", months };
}
