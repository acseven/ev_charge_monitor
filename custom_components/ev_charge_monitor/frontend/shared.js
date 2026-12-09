// Shared code of the card and the panel. Defines no custom element (plan v0.3, section 2).
// No DOM at import time: node:test imports this file.
import { STRINGS } from "./strings.js";

export const DOMAIN = "ev_charge_monitor";
export const OTHER = "other";
export const UNKNOWN = "unknown";
// Per location, stable order: configured locations, then other, then unknown.
export const PALETTE = ["#2f80ed", "#2e9e5b", "#f2994a", "#9b51e0", "#e15759", "#56ccf2"];
export const GREY = "#828282"; // other and unknown
export const REFRESH_AGAIN_MS = 5000; // N2 is written in a background task after a session ends

// The served path is /ev_charge_monitor/<version>/shared.js: the folder name is the version.
export function versionFromUrl(url) {
  const parts = new URL(url).pathname.split("/");
  return parts.at(-2) ?? "";
}

export const VERSION = versionFromUrl(import.meta.url);

// ------------------------------------------------------------------ language and formats

/** "en" or "pt" from the HA language (Q3); any other language is "en". */
export function lang(hass) {
  const l = (hass?.locale?.language || hass?.language || "en").slice(0, 2);
  return l in STRINGS ? l : "en";
}

/** Locale of the numbers and dates. HA "pt" is European Portuguese; Intl "pt" is Brazilian. */
export function locale(hass) {
  const l = hass?.locale?.language || hass?.language || "en";
  return l === "pt" ? "pt-PT" : l;
}

export function t(hass, key) {
  return STRINGS[lang(hass)][key] ?? STRINGS.en[key] ?? key;
}

const isNum = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));

export function num(v, digits, language) {
  if (!isNum(v)) return "–";
  return Number(v).toLocaleString(language, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function money(v, currency, language) {
  if (!isNum(v)) return "–";
  return Number(v).toLocaleString(language, { style: "currency", currency: currency || "EUR" });
}

/** Cost ÷ energy, rounded to 3 decimals; null without a cost or without energy. */
export function unitPrice(cost, kwh) {
  if (!isNum(cost) || !(Number(kwh) > 0)) return null;
  return Math.round((Number(cost) / Number(kwh)) * 1000) / 1000;
}

/** "0,161 €/kWh"; "–" without a price. */
export function unitText(cost, kwh, currency, language) {
  const p = unitPrice(cost, kwh);
  if (p === null) return "–";
  const sym =
    new Intl.NumberFormat(language, { style: "currency", currency: currency || "EUR" })
      .formatToParts(0)
      .find((x) => x.type === "currency")?.value ?? currency;
  return `${num(p, 3, language)} ${sym}/kWh`;
}

/** Short date and time: "09/12, 21:04" (pt), "12/09, 09:04 PM" (en). */
export function shortDateTime(iso, language) {
  if (!iso || Number.isNaN(Date.parse(iso))) return "–";
  return new Date(iso).toLocaleString(language, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export function time(iso, language) {
  if (!iso || Number.isNaN(Date.parse(iso))) return "–";
  return new Date(iso).toLocaleTimeString(language, { hour: "2-digit", minute: "2-digit" });
}

/** "dezembro de 2026" from "2026-12". */
export function monthName(key, language) {
  const [y, m] = key.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString(language, { month: "long", year: "numeric" });
}

// ------------------------------------------------------------------ entity lookup (rule 4)

/** Entities of this integration on one device, keyed by translation_key. Never by id or name. */
export function deviceEntities(hass, deviceId) {
  const out = {};
  for (const e of Object.values(hass?.entities || {})) {
    if (e.device_id === deviceId && e.platform === DOMAIN && e.translation_key) out[e.translation_key] = e.entity_id;
  }
  return out;
}

/** Vehicle devices: those with a month_energy sensor of this integration. */
export function vehicleDevices(hass) {
  return Object.values(hass?.devices || {}).filter((d) => deviceEntities(hass, d.id).month_energy);
}

export const deviceName = (d) => d?.name_by_user || d?.name || "";

/**
 * The vehicle of a card config, or null. `vehicle` is the vehicle device id;
 * `entry` (optional) is checked against the device's config entries.
 */
export function findVehicle(hass, config) {
  const device = hass?.devices?.[config?.vehicle];
  const ents = device ? deviceEntities(hass, device.id) : {};
  if (!ents.month_energy) return null;
  const entry = config.entry ?? device.config_entries?.[0];
  if (!device.config_entries?.includes(entry)) return null;
  return { device, entry, ents };
}

/**
 * Location id (N6) -> { name, color } for the configured locations of one entry.
 * Order: the device order of hass.devices, as in the location_id of the sensors.
 */
export function locationMap(hass, entry) {
  const map = {};
  let i = 0;
  for (const d of Object.values(hass?.devices || {})) {
    if (!d.config_entries?.includes(entry)) continue;
    const sensor = deviceEntities(hass, d.id).location_month_energy;
    const id = sensor && hass.states?.[sensor]?.attributes?.location_id;
    if (id) map[id] = { name: deviceName(d), color: PALETTE[i++ % PALETTE.length] };
  }
  return map;
}

// ------------------------------------------------------------------ data

/** get_monthly_totals data of a card: always filtered to its vehicle (Q10). */
export function totalsRequest(vehicle) {
  return { config_entry_id: vehicle.entry, vehicle: vehicle.device.id, months: 12 };
}

/** A usable state object, or null when missing, unknown or unavailable. */
export function stateOf(hass, id) {
  const s = id && hass?.states?.[id];
  return s && s.state !== "unknown" && s.state !== "unavailable" ? s : null;
}

/** First instant of the current month, local to the browser. */
const monthStart = (now) => new Date(now.getFullYear(), now.getMonth(), 1);

/**
 * What the header shows: the running session when the vehicle charges, else the last one,
 * else null. Values come from the sensors, so a cost edit shows at once.
 */
export function headerSession(hass, ents) {
  const val = (k) => stateOf(hass, ents[k])?.state;
  const event = stateOf(hass, ents.session)?.attributes ?? {};
  const kwh = val("session_energy");
  if (val("charging") === "on") {
    return {
      running: true,
      kwh,
      cost: val("session_cost"),
      location: event.location,
      minutes: val("session_duration"),
      soc: val("session_soc_gained"),
      eta: val("charge_eta"),
    };
  }
  if (kwh === undefined) return null;
  return { running: false, kwh, cost: val("session_cost"), location: event.location, end: val("last_session_end") };
}

/**
 * Month tab model. Totals: the vehicle month sensors (Q11: the card matches the sensors).
 * Rows: the last month of get_monthly_totals (N2, the current month of the HA time zone),
 * plus the running session, which N2 holds only once it ends.
 */
export function monthModel(hass, ents, totals, locs, labels, now = new Date()) {
  const val = (k) => stateOf(hass, ents[k])?.state;
  const kwh = Number(val("month_energy")) || 0;
  const cost = val("month_cost");
  const month = totals?.months?.at(-1);
  const rows = (month?.locations ?? []).map((l) => {
    const known = locs[l.location_id];
    const special = l.location_id === OTHER || l.location_id === UNKNOWN;
    const name = known?.name ?? (special ? labels[l.location_id] : l.location);
    return { id: l.location_id, name, sessions: l.sessions, kwh: l.energy_kwh, cost: l.cost, color: known?.color ?? GREY };
  });
  const live = headerSession(hass, ents);
  const liveStart = Date.parse(stateOf(hass, ents.session_energy)?.attributes?.last_reset);
  if (live?.running && Number(live.kwh) > 0 && !(liveStart < monthStart(now))) {
    rows.push({ id: null, name: labels.running, sessions: 1, kwh: Number(live.kwh), cost: live.cost, color: null });
  }
  return { month: month?.month, kwh, cost, avg: unitPrice(cost, kwh), rows };
}

/**
 * Refresh rule: fetch when the Session event entity changes state, and once more after
 * REFRESH_AGAIN_MS (N2 is written in a background task). The first key fetches once.
 * Returns `update(key)` and `stop()`.
 */
export function refresher(fetch, delay = REFRESH_AGAIN_MS) {
  let last;
  let seen = false;
  let timer = null;
  return {
    update(key) {
      if (seen && key === last) return;
      const first = !seen;
      seen = true;
      last = key;
      fetch();
      if (first) return;
      clearTimeout(timer);
      timer = setTimeout(fetch, delay);
    },
    stop() {
      clearTimeout(timer);
      seen = false;
    },
  };
}
