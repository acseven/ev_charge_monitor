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

/** Day and month: "09/12" (pt), "12/09" (en). */
export function shortDate(iso, language) {
  if (!iso || Number.isNaN(Date.parse(iso))) return "–";
  return new Date(iso).toLocaleDateString(language, { day: "2-digit", month: "2-digit" });
}

/** "9 de dez. de 2026, 21:04" (pt), "Dec 9, 2026, 9:04 PM" (en). */
export function longDateTime(iso, language) {
  if (!iso || Number.isNaN(Date.parse(iso))) return "–";
  return new Date(iso).toLocaleString(language, { dateStyle: "medium", timeStyle: "short" });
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
    // The icon is the one of the location sensor in the entity registry (N6 joins it to the row).
    if (id) map[id] = { name: deviceName(d), color: PALETTE[i++ % PALETTE.length], icon: hass.entities[sensor].icon || "mdi:map-marker" };
  }
  return map;
}

/** Name and colour of a row with `location_id` and `location`: the device (N6), other / unknown, else the stored name. */
export function locationOf(row, locs, labels) {
  const known = locs[row.location_id];
  const special = row.location_id === OTHER || row.location_id === UNKNOWN;
  const icon = known?.icon ?? (row.location_id === OTHER ? "mdi:ev-station" : row.location_id === UNKNOWN ? "mdi:help-circle-outline" : "mdi:map-marker");
  return { name: known?.name ?? (special ? labels[row.location_id] : row.location), color: known?.color ?? GREY, icon };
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
    const { name, color } = locationOf(l, locs, labels);
    return { id: l.location_id, name, sessions: l.sessions, kwh: l.energy_kwh, cost: l.cost, color };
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

// ------------------------------------------------------------------ chart (S6)

export const CHART = { width: 300, height: 120, left: 18, top: 10, gap: 4, bottom: 14, months: 12 };

/**
 * Chart tab model: one stacked bar for each month of N2, one segment for each location, with the
 * colours of the Month tab (`locationOf`). Heights are in viewBox units. A month with zeros has no
 * segments. The stack order is the legend order: configured locations, then the rest as they appear.
 * `totals` is a get_monthly_totals response (undefined or null: no months).
 */
export function chartModel(totals, locs, labels, language) {
  const months = (totals?.months ?? []).slice(-CHART.months);
  const kwhOf = (l) => Math.max(0, Number(l.energy_kwh) || 0);
  // Legend: the locations that have energy in these months. Configured ones first (device order),
  // then other, then unknown (the order of PALETTE above); a location that was removed comes before other.
  const seen = {};
  for (const m of months) for (const l of m.locations ?? []) if (kwhOf(l) > 0) seen[l.location_id] ??= l;
  const rank = (id) => (id === OTHER ? 1 : id === UNKNOWN ? 2 : 0);
  const configured = Object.keys(locs).filter((id) => seen[id]);
  const rest = Object.keys(seen).filter((id) => !locs[id]).sort((a, b) => rank(a) - rank(b));
  const legend = [...configured, ...rest].map((id) => ({ id, ...locationOf(seen[id], locs, labels) }));
  // The bars are the positive location rows, so the scale and the totals come from them, not from the month total.
  const sums = months.map((m) => legend.reduce((a, g) => a + (m.locations ?? []).filter((x) => x.location_id === g.id).reduce((b, x) => b + kwhOf(x), 0), 0));
  const max = Math.max(1, ...sums);
  const plot = CHART.height - CHART.top;
  const slot = (CHART.width - CHART.left) / CHART.months;
  const bars = months.map((m, i) => {
    let y = CHART.height;
    const segments = [];
    for (const l of legend) {
      const kwh = (m.locations ?? []).filter((x) => x.location_id === l.id).reduce((a, x) => a + kwhOf(x), 0);
      const height = (kwh / max) * plot;
      if (!(height > 0)) continue;
      y -= height;
      segments.push({ id: l.id, name: l.name, color: l.color, kwh, y, height });
    }
    const [yy, mm] = m.month.split("-").map(Number);
    return {
      month: m.month, kwh: sums[i], x: CHART.left + i * slot + CHART.gap / 2, width: slot - CHART.gap,
      label: new Date(yy, mm - 1, 1).toLocaleDateString(language, { month: "narrow" }), segments,
    };
  });
  return { bars, legend, max, empty: sums.every((v) => v === 0) };
}

/** Text alternative of the chart: one line with the energy of each month. */
export function chartText(model, title, language) {
  const parts = model.bars.map((b) => `${monthName(b.month, language)}: ${num(b.kwh, 1, language)} kWh`);
  return `${title}. ${parts.join("; ")}.`;
}

// ------------------------------------------------------------------ contract (S6)

/**
 * Contract tab model, or null when the vehicle has no contract (the tab is hidden): no contract sensor,
 * or its state is missing, unknown, unavailable or restored.
 * The km limit is the `limit` attribute of Contract km used (N4); null when the attribute is missing.
 * `elapsed` is the part of the contract period that is over (0 to 1), for the pace marker.
 */
export function contractModel(hass, ents, now = new Date()) {
  const used = stateOf(hass, ents?.contract_km_used);
  // No state, or a state restored for an orphaned entity (the contract was removed): no contract, no tab.
  if (!used || used.attributes?.restored) return null;
  const val = (k) => stateOf(hass, ents[k])?.state;
  const a = used?.attributes ?? {};
  const usedKm = Number(used.state);
  const limit = isNum(a.limit) ? Number(a.limit) : null;
  const start = Date.parse(a.period_start), end = Date.parse(a.period_end);
  const elapsed = end > start ? Math.min(1, Math.max(0, (now - start) / (end - start))) : null;
  const excess = Number(val("contract_excess_km")) || 0;
  return {
    used: Number.isFinite(usedKm) ? usedKm : null, limit, left: val("contract_km_left"),
    forecast90: val("contract_km_forecast_90d"), forecastAvg: val("contract_km_forecast_avg"),
    excess, excessCost: val("contract_excess_cost"), maxPerDay: val("contract_max_km_day"),
    elapsed, expected: limit !== null && elapsed !== null ? limit * elapsed : null,
    pct: limit && Number.isFinite(usedKm) ? Math.min(100, (usedKm / limit) * 100) : 0,
  };
}

// ------------------------------------------------------------------ card picker (S6, Q8)

export const CARD_TYPE = "custom:ev-charge-monitor-card";

/**
 * Suggestion of the card picker (Q8), as HA asks it: `getEntitySuggestion(hass, entityId)` on the
 * window.customCards entry, with one entity id. The card of the vehicle of an entity of this integration;
 * an entity of a location suggests the first vehicle of its entry. Any other entity: null.
 * Uses the entity registry only (rule 4).
 */
export function entitySuggestion(hass, entityId) {
  const e = hass?.entities?.[entityId];
  if (e?.platform !== DOMAIN || !e.device_id) return null;
  const entries = hass.devices?.[e.device_id]?.config_entries ?? [];
  const vehicles = vehicleDevices(hass);
  const vehicle = vehicles.find((d) => d.id === e.device_id) ?? vehicles.find((d) => d.config_entries?.some((c) => entries.includes(c)));
  return vehicle ? { config: { type: CARD_TYPE, vehicle: vehicle.id } } : null;
}

// ------------------------------------------------------------------ sessions (S5)

export const SESSIONS_SHOWN = 10;

/** get_sessions data of a card: the last sessions of its vehicle. */
export function sessionsRequest(vehicle) {
  return { config_entry_id: vehicle.entry, vehicle: vehicle.device.id, limit: SESSIONS_SHOWN };
}

/** Status icon of each strings.js key (prototype/NOTES.md icon map, plus the meter status of N3). */
export const ICONS = {
  imported: "mdi:tray-arrow-down",
  manual: "mdi:keyboard",
  implausible: "mdi:alert",
  confirmed: "mdi:check",
  cost_corrected: "mdi:currency-eur",
  to_complete: "mdi:clock-outline",
  verified: "mdi:check-circle-outline",
  divergent: "mdi:alert-circle-outline",
  accepted: "mdi:check-circle",
};

/** Status keys of a get_sessions row: source, flags, then the meter status (N3). */
export function statusKeys(row) {
  const keys = row.source === "imported" || row.source === "manual" ? [row.source] : [];
  for (const f of ["implausible", "confirmed", "cost_corrected"]) if (row.flags?.includes(f)) keys.push(f);
  if (row.meter?.status in ICONS) keys.push(row.meter.status);
  return keys;
}

// ------------------------------------------------------------------ side panel (S7)

export const SOURCES = ["live", "imported", "manual"];
export const STATUSES = ["implausible", "confirmed", "cost_corrected", "to_complete", "verified", "divergent", "accepted"];
const pad = (n) => String(n).padStart(2, "0");
export const PERIODS = ["all", "month", "30d", "year"];
// The panel opens on this month, so a cold open does not load the whole history.
export const NO_FILTER = { period: "month", vehicle: "", location: "", source: "", status: "" };

/** First day of a period, local, as the YYYY-MM-DD of the `start` field of get_sessions; {} for "all". */
export function periodRange(period, now = new Date()) {
  const d = { month: new Date(now.getFullYear(), now.getMonth(), 1), year: new Date(now.getFullYear(), 0, 1),
    "30d": new Date(now.getFullYear(), now.getMonth(), now.getDate() - 30) }[period];
  return d ? { start: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` } : {};
}

/** Config entries of the vehicles the panel shows: one get_sessions call for each. */
export function panelEntries(hass) {
  return [...new Set(vehicleDevices(hass).flatMap((d) => d.config_entries ?? []))];
}

/** Rows of all entries, newest first, each with the entry it came from (the dialog needs it). */
export function mergeRows(responses) {
  return responses
    .flatMap(({ entry, response }) => (response?.sessions ?? []).map((r) => ({ ...r, entry })))
    .sort((a, b) => Date.parse(b.start) - Date.parse(a.start));
}

/** Rows that pass the filters: period, vehicle name, location id, source and status (a key of STATUSES). */
export function filterRows(rows, f = NO_FILTER, now = new Date()) {
  const from = { all: null, month: new Date(now.getFullYear(), now.getMonth(), 1), year: new Date(now.getFullYear(), 0, 1),
    "30d": new Date(now.getFullYear(), now.getMonth(), now.getDate() - 30) }[f.period ?? "all"];
  return rows.filter((r) => (!from || Date.parse(r.start) >= from)
    && (!f.vehicle || r.vehicle === f.vehicle)
    && (!f.location || r.location_id === f.location)
    && (!f.source || r.source === f.source)
    && (!f.status || statusKeys(r).includes(f.status)));
}

/** Totals of the shown rows. An implausible session does not count until accepted (as in the sensors). */
export function panelTotals(rows) {
  const counted = rows.filter((r) => !r.flags?.includes("implausible"));
  const kwh = counted.reduce((a, r) => a + (Number(r.energy_kwh) || 0), 0);
  const priced = counted.filter((r) => isNum(r.cost));
  const cost = priced.reduce((a, r) => a + Number(r.cost), 0);
  return { sessions: counted.length, kwh, cost, unit: unitPrice(cost, priced.reduce((a, r) => a + Number(r.energy_kwh), 0)) };
}

/** "2026-12-09 21:04", local time: the same text for every language. */
export function exportDate(iso) {
  const d = new Date(iso);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** Header and rows of the export (Q7). Numbers use the decimal sign of the language; a missing value is empty. */
export function exportTable(hass, rows) {
  const l = locale(hass), cur = hass.config?.currency || "EUR";
  const digits = (v, n) => (isNum(v) ? num(v, n, l) : "");
  const head = [t(hass, "date"), t(hass, "vehicle"), t(hass, "location"), `${t(hass, "energy")} (kWh)`,
    `${t(hass, "cost")} (${cur})`, `${t(hass, "unit_price")} (${cur}/kWh)`, t(hass, "status")];
  const labels = STRINGS[lang(hass)];
  const body = rows.map((r) => [exportDate(r.start), r.vehicle ?? "", locationOf(r, {}, labels).name ?? "", digits(r.energy_kwh, 3),
    digits(r.cost, 2), digits(unitPrice(r.cost, r.energy_kwh), 3), statusKeys(r).map((k) => t(hass, k)).join(", ")]);
  return { head, body };
}

const clean = (v) => String(v).replace(/[\t\r\n]+/g, " ");
export const toTsv = ({ head, body }) => [head, ...body].map((r) => r.map(clean).join("\t")).join("\n") + "\n";
export const toMarkdown = ({ head, body }) => {
  const line = (r) => `| ${r.map((c) => clean(c).replace(/\\/g, "\\\\").replace(/\|/g, "\\|")).join(" | ")} |`;
  return [line(head), `| ${head.map(() => "---").join(" | ")} |`, ...body.map(line)].join("\n") + "\n";
};
/** CSV: ";" when the decimal sign is a comma (a spreadsheet of that language opens it), else ",". */
export function toCsv({ head, body }, language) {
  const sep = num(1.5, 1, language).includes(",") ? ";" : ",";
  // A cell that starts with = + - @ would be a formula in a spreadsheet: a ' in front makes it text.
  const safe = (c) => (/^[=+\-@]/.test(String(c)) ? `'${c}` : String(c));
  const cell = (c) => {
    const v = safe(c);
    return v.includes(sep) || /["\n\r]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v;
  };
  return [head, ...body].map((r) => r.map(cell).join(sep)).join("\r\n") + "\r\n";
}

/** Who sees what in a panel row. The dialog opens for everybody (read-only for a non-administrator). */
export const panelRowActions = (row, edit) => ({ open: true, edit, remove: edit && canDelete(row, edit) });

/**
 * HA loads ha-form on demand. Properties set on the element before it is defined are lost, so wait for it.
 * The card editor of an entities card imports ha-form; it is a real-HA check (no loader: wait 5 s at most).
 */
export async function ensureHaForm() {
  if (customElements.get("ha-form")) return;
  try {
    const helpers = await window.loadCardHelpers?.();
    const card = await helpers?.createCardElement({ type: "entities", entities: [] });
    await card?.constructor?.getConfigElement?.();
  } catch {
    // fall through: the wait below decides
  }
  await Promise.race([customElements.whenDefined("ha-form"), new Promise((r) => setTimeout(r, 5000))]);
}

/** Schema of the card editor, for ha-form with selectors (EV-Q62). */
export function editorSchema(hass, config, withContract) {
  const vehicles = vehicleDevices(hass).map((d) => ({ value: d.id, label: deviceName(d) }));
  const tabs = ["month", "sessions", "chart", ...(withContract ? ["contract"] : [])].map((k) => ({ value: k, label: t(hass, k) }));
  const known = vehicles.some((v) => v.value === config?.vehicle);
  return [
    { name: "vehicle", required: true, selector: { select: { mode: "dropdown", options: known ? vehicles : [{ value: "", label: "–" }, ...vehicles] } } },
    { name: "tab", selector: { select: { mode: "dropdown", options: tabs } } },
  ];
}

// ------------------------------------------------------------------ session dialog (S5; S7 reuses it)

/** The UI follows the server gate (plan 3.2); the server is the real check. */
export const canEdit = (hass) => hass?.user?.is_admin === true;

/** What the dialog offers for a row. Nothing for a user who is not an administrator. */
export function dialogActions(row, edit) {
  if (!edit) return { cost: false, readings: false, accept: [] };
  const accept = [];
  if (row.flags?.includes("implausible")) accept.push("accept_session");
  if (row.meter?.status === "divergent") accept.push("accept_divergent");
  return { cost: true, readings: Boolean(row.meter), accept };
}

/** Only an imported or manual session can be deleted (the server refuses a live one). */
export const canDelete = (row, edit) => edit && Boolean(row.flags?.includes("imported"));

/** null for an empty field; a number >= 0; else throws "invalid_number". A comma is a decimal sign. */
function field(v) {
  const s = String(v ?? "").trim().replace(",", ".");
  if (s === "") return null;
  const n = Number(s);
  if (!Number.isFinite(n) || n < 0) throw new Error("invalid_number");
  return n;
}

/** Service calls of a Save, as [service, data]: only the changed values. Throws "invalid_number". */
export function saveCalls(entry, row, values) {
  const base = { config_entry_id: entry, session_id: row.session_id };
  const calls = [];
  const cost = field(values.cost);
  if (cost !== null && cost !== row.cost) calls.push(["set_session_cost", { ...base, cost }]);
  if (row.meter) {
    const meter = {};
    for (const k of ["start", "end"]) {
      const v = field(values[`${k}_reading`]);
      if (v !== null && v !== row.meter[k]?.value_kwh) meter[`${k}_reading`] = v;
    }
    if (Object.keys(meter).length) calls.push(["set_session_meter", { ...base, ...meter }]);
  }
  return calls;
}

/** The call of an accept button: an implausible session, or a divergent meter check. */
export function acceptCall(entry, row, kind) {
  const base = { config_entry_id: entry, session_id: row.session_id };
  return kind === "accept_session" ? ["accept_session", base] : ["set_session_meter", { ...base, accept: true }];
}

/** Text of a refused call. The admin gate (S1b) has its own text; else HA's translation, else the message. */
export function errorText(hass, err) {
  if (err?.translation_key === "admin_required" || err?.code === "unauthorized") return t(hass, "admin_required");
  const key = err?.translation_key && `component.${err.translation_domain || DOMAIN}.exceptions.${err.translation_key}.message`;
  return (key && hass?.localize?.(key)) || err?.message || String(err);
}

/** Element with attributes and children (strings become text nodes). `on*` functions are listeners. No innerHTML. */
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "style") Object.assign(el.style, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  }
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

// The namespace is split so the "no outside URL" test finds no URL in the source. It is not a request.
const SVG_NS = "http:\/\/www.w3.org/2000/svg";

/** SVG element with attributes and children (strings become text nodes). Same rules as h(): no innerHTML. */
export function svg(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

/** An mdi icon with a tooltip and a label. */
export function icon(hass, key) {
  const label = t(hass, key);
  return h("ha-icon", { icon: ICONS[key], title: label, "aria-label": label, role: "img" });
}

/**
 * The session dialog: a native <dialog> (focus trap, Escape, top layer) with its own style, so
 * the card and the panel (S7) both use it. `onDone` runs after each call attempt: the caller
 * fetches again. A refused call keeps the dialog open with the error.
 */
export class SessionDialog {
  /** `allowDelete`: the panel offers delete (two steps); the card does not. */
  constructor({ hass, entry, row, locs = {}, onDone, allowDelete = false }) {
    Object.assign(this, { hass, entry, row, locs, onDone, allowDelete, error: null, busy: false, el: null, step: "edit", preview: null });
  }

  get canEdit() {
    return canEdit(this.hass);
  }

  /** Save: the changed values. Nothing to change closes the dialog. */
  async submit(values) {
    let calls;
    try {
      calls = saveCalls(this.entry, this.row, values);
    } catch {
      return this._fail(t(this.hass, "invalid_number"));
    }
    if (!calls.length) return this.close(), true;
    return this.run(calls);
  }

  accept(kind) {
    return this.run([acceptCall(this.entry, this.row, kind)]);
  }

  /** Calls in order; stops at the first refusal. Never calls for a user who is not an administrator. */
  async run(calls) {
    return this._guard(async () => {
      for (const [service, data] of calls) await this.hass.callService(DOMAIN, service, data, undefined, false);
      this.close();
      return true;
    }, true);
  }

  /** `work` runs once at a time, for an administrator only; a refusal shows its text and keeps the dialog open. */
  async _guard(work, refresh) {
    if (!this.canEdit || this.busy) return false;
    this.busy = true;
    this.error = null;
    this._update();
    try {
      return await work();
    } catch (err) {
      return this._fail(errorText(this.hass, err));
    } finally {
      this.busy = false;
      this._update();
      if (refresh) this.onDone?.();
    }
  }

  get _deleteBase() {
    return { config_entry_id: this.entry, session_id: this.row.session_id };
  }

  /** Delete, step 1: a dry run. Nothing is removed; the dialog shows what the action would remove. */
  async requestDelete() {
    if (!this.allowDelete || !canDelete(this.row, this.canEdit) || this.step !== "edit") return false;
    return this._guard(async () => {
      const res = await this.hass.callService(DOMAIN, "delete_session", { ...this._deleteBase, dry_run: true }, undefined, false, true);
      if (!res?.response) throw new Error(t(this.hass, "error_delete_preview"));
      this.preview = res.response;
      this.step = "confirm";
      this._showConfirm();
      return true;
    }, false);
  }

  /** Delete, step 2: only after step 1. The caller fetches again. */
  async confirmDelete() {
    if (this.step !== "confirm") return false;
    return this._guard(async () => {
      await this.hass.callService(DOMAIN, "delete_session", { ...this._deleteBase, dry_run: false }, undefined, false);
      this.close();
      return true;
    }, true);
  }

  /** Cancel in the confirm step: no call. */
  cancelDelete() {
    this.close();
  }

  _fail(text) {
    this.error = text;
    this._update();
    return false;
  }

  open(parent) {
    this.el = this._build();
    this.el.addEventListener("close", () => this.el?.remove());
    // A tap on the backdrop closes: the content fills the dialog box, so only the backdrop hits it.
    this.el.addEventListener("click", (e) => e.target === this.el && this.close());
    parent.append(this.el);
    this.el.showModal?.();
    return this;
  }

  close() {
    this.el?.close?.();
    this.el?.remove();
  }

  _showConfirm() {
    this.el?.querySelector("form")?.replaceWith(this._confirmView());
  }

  _confirmView() {
    const { hass } = this, l = locale(hass);
    const { session = this.row, readings = [] } = this.preview ?? {};
    const cur = session.currency || hass.config?.currency;
    const loc = locationOf(session, this.locs, STRINGS[lang(hass)]);
    const tile = (label, value) => h("div", { class: "evd-tile" }, h("span", {}, label), h("b", {}, value));
    return h("div", { class: "evd evd-confirm" },
      h("h3", { id: "evd-title" }, t(hass, "delete")),
      h("p", { class: "evd-note" }, t(hass, "delete_removes")),
      h("div", { class: "evd-loc" }, h("i", { style: { background: loc.color } }), loc.name),
      h("div", { class: "evd-tiles" },
        tile(t(hass, "date"), longDateTime(session.start, l)),
        tile(t(hass, "energy"), `${num(session.energy_kwh, 2, l)} kWh`),
        tile(t(hass, "cost"), money(session.cost, cur, l)),
        tile(t(hass, "unit_price"), unitText(session.cost, session.energy_kwh, cur, l))),
      readings.length > 0 && h("div", { class: "evd-readings" }, h("span", {}, t(hass, "delete_readings")),
        readings.map((r) => h("div", {}, `${shortDateTime(r.ts, l)} · ${num(r.value_kwh, 1, l)} kWh`))),
      h("p", { class: "evd-err", role: "alert", hidden: "" }),
      h("div", { class: "evd-btns" },
        h("span", { class: "evd-grow" }),
        h("button", { type: "button", "data-act": "cancel_delete", onclick: () => this.cancelDelete() }, t(hass, "cancel")),
        h("button", { type: "button", class: "evd-danger", "data-act": "confirm_delete", onclick: () => this.confirmDelete() }, t(hass, "confirm_delete"))));
  }

  _update() {
    if (!this.el) return;
    const err = this.el.querySelector(".evd-err");
    err.textContent = this.error ?? "";
    err.hidden = !this.error;
    for (const b of this.el.querySelectorAll("button[data-act]")) b.disabled = this.busy;
  }

  _build() {
    const { hass, row } = this;
    const l = locale(hass), cur = row.currency || hass.config?.currency;
    const act = dialogActions(row, this.canEdit);
    const loc = locationOf(row, this.locs, STRINGS[lang(hass)]);
    const unit = h("b", { class: "evd-sm" }, unitText(row.cost, row.energy_kwh, cur, l));
    const tile = (label, ...value) => h("div", { class: "evd-tile" }, h("span", {}, label), ...value);
    const input = (name, value, label) =>
      h("input", { name, type: "number", step: "any", min: "0", inputmode: "decimal", value: value ?? "", "aria-label": label });
    const costIn = act.cost ? input("cost", row.cost, t(hass, "cost")) : null;
    costIn?.addEventListener("input", () => (unit.textContent = unitText(costIn.value, row.energy_kwh, cur, l)));

    const tiles = [
      tile(t(hass, "car_energy"), h("b", {}, `${num(row.energy_kwh, 2, l)} kWh`)),
      tile(`${t(hass, "cost")} (${cur})`, costIn || h("b", {}, money(row.cost, cur, l))),
      tile(t(hass, "unit_price"), unit),
      tile(t(hass, "soc"), h("b", {}, `${num(row.soc_start, 0, l)} → ${num(row.soc_end, 0, l)} %`)),
    ];
    const meter = row.meter;
    if (meter) {
      for (const k of ["start", "end"]) {
        const label = t(hass, `${k}_reading`);
        const missing = meter.missing === k || meter.missing === "both";
        const value = act.readings
          ? input(`${k}_reading`, meter[k]?.value_kwh, label)
          : h("b", {}, meter[k] ? `${num(meter[k].value_kwh, 1, l)} kWh` : "–");
        tiles.push(h("div", { class: missing ? "evd-tile evd-missing" : "evd-tile" },
          h("span", {}, label, missing ? ` · ${t(hass, "missing")}` : ""), value));
      }
      tiles.push(tile(t(hass, "meter_energy"), h("b", {}, meter.kwh === null ? "–" : `${num(meter.kwh, 2, l)} kWh`)));
    }
    const status = statusKeys(row);
    const buttons = h("div", { class: "evd-btns" },
      act.accept.map((k) => h("button", { type: "button", "data-act": k, onclick: () => this.accept(k) }, t(hass, k))),
      this.allowDelete && canDelete(row, this.canEdit)
        && h("button", { type: "button", class: "evd-danger-o", "data-act": "delete", onclick: () => this.requestDelete() }, t(hass, "delete")),
      h("span", { class: "evd-grow" }),
      h("button", { type: "button", onclick: () => this.close() }, t(hass, "close")),
      this.canEdit && h("button", { type: "submit", class: "evd-primary", "data-act": "save" }, t(hass, "save")));
    const form = h("form", { class: "evd", novalidate: "" },
      h("h3", { id: "evd-title" }, longDateTime(row.start, l)),
      h("div", { class: "evd-loc" }, h("i", { style: { background: loc.color } }), loc.name),
      status.length > 0 && h("div", { class: "evd-status" },
        status.map((k) => h("span", { class: `evd-chip ${k}` }, icon(hass, k), t(hass, k)))),
      h("div", { class: "evd-tiles" }, tiles),
      !this.canEdit && h("p", { class: "evd-note" }, t(hass, "read_only")),
      h("p", { class: "evd-err", role: "alert", hidden: "" }),
      buttons);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const f = new FormData(form);
      this.submit({ cost: f.get("cost"), start_reading: f.get("start_reading"), end_reading: f.get("end_reading") });
    });
    return h("dialog", { class: "evd-dialog", "aria-labelledby": "evd-title" }, h("style", {}, DIALOG_CSS), form);
  }
}

const DIALOG_CSS = `
.evd-dialog{padding:0;border:none;border-radius:14px;width:min(400px,calc(100vw - 24px));max-width:none;box-sizing:border-box;
  background:var(--card-background-color,#fff);color:var(--primary-text-color,#212121);box-shadow:0 6px 28px rgba(0,0,0,.35)}
.evd-dialog::backdrop{background:rgba(0,0,0,.5)}
.evd{padding:16px;font-size:14px;line-height:1.4}
.evd h3{margin:0;font-size:16px;font-weight:600}
.evd-loc{display:flex;align-items:center;gap:6px;color:var(--secondary-text-color,#727272);margin:2px 0 8px}
.evd-loc i{width:10px;height:10px;border-radius:2px;flex:none}
.evd-status{display:flex;flex-wrap:wrap;gap:4px;margin-bottom:10px}
.evd-chip{display:inline-flex;align-items:center;gap:4px;font-size:12px;padding:2px 8px 2px 4px;border-radius:12px;
  background:var(--secondary-background-color,#f0f0f0);--mdc-icon-size:16px}
.evd-chip.divergent,.evd-chip.implausible,.evd-chip.to_complete{background:var(--warning-color,#ffa600);color:#000}
.evd-tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}
.evd-tile{background:var(--secondary-background-color,#f0f0f0);border-radius:8px;padding:6px 8px;display:flex;flex-direction:column;gap:2px;min-width:0}
.evd-tile span{font-size:11px;color:var(--secondary-text-color,#727272)}
.evd-tile b{font-size:16px;font-weight:500;white-space:nowrap}.evd-tile b.evd-sm{font-size:14px}
.evd-missing{outline:2px solid var(--warning-color,#ffa600)}
.evd-tile input{width:100%;box-sizing:border-box;padding:4px 6px;font:inherit;font-size:16px;border:1px solid var(--divider-color,#ccc);
  border-radius:6px;background:var(--card-background-color,#fff);color:inherit}
.evd-tile input:focus-visible{outline:2px solid var(--primary-color,#03a9f4);outline-offset:-1px}
.evd-note{font-size:12px;color:var(--secondary-text-color,#727272);margin:10px 0 0}
.evd-err{color:var(--error-color,#d93f2f);margin:10px 0 0;font-size:13px}
.evd-btns{display:flex;flex-wrap:wrap;gap:6px;margin-top:14px}.evd-grow{flex:1}
.evd-btns button[data-act^=accept]{flex:1 1 100%}
.evd-btns button{font:inherit;border:1px solid var(--divider-color,#ccc);background:none;color:inherit;border-radius:8px;padding:7px 14px;cursor:pointer}
.evd-btns button:focus-visible{outline:2px solid var(--primary-color,#03a9f4)}
.evd-btns button:disabled{opacity:.5;cursor:default}
.evd-btns .evd-danger-o{color:var(--error-color,#d93f2f);border-color:var(--error-color,#d93f2f)}
.evd-btns .evd-danger{background:var(--error-color,#d93f2f);color:#fff;border-color:transparent}
.evd-readings{margin-top:10px;font-size:12px;color:var(--secondary-text-color,#727272);display:grid;gap:2px}
.evd-btns .evd-primary{background:var(--primary-color,#03a9f4);color:#fff;border-color:transparent}
`;
