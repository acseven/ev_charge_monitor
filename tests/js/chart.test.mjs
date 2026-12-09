// S6: chart model, Contract tab model, card picker suggestion, tab list, editor. No browser.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  CHART,
  GREY,
  PALETTE,
  chartModel,
  chartText,
  contractModel,
  entitySuggestion,
  findVehicle,
  locationMap,
} from "../../custom_components/ev_charge_monitor/frontend/shared.js";
import { STRINGS } from "../../custom_components/ev_charge_monitor/frontend/strings.js";
import { ENTRY, LOC_HOME, LOC_OFFICE, ent, fakeHass, monthlyTotals } from "../../tools/preview/fake_hass.js";

const NOW = new Date(2026, 11, 9, 21, 4);
const month = (key, rows) => ({
  month: key, sessions: rows.length, energy_kwh: rows.reduce((a, r) => a + r.energy_kwh, 0), cost: 0,
  locations: rows.map((r) => ({ location: r.location_id, sessions: 1, cost: 0, ...r })),
});
const totals = (...months) => ({ currency: "EUR", months });

test("chart: segment heights stack per location on one scale; the tallest month fills the plot", () => {
  const hass = fakeHass({ now: NOW });
  const locs = locationMap(hass, ENTRY);
  const data = totals(
    month("2026-11", [{ location_id: LOC_HOME, energy_kwh: 30 }, { location_id: "other", energy_kwh: 10 }]),
    month("2026-12", [{ location_id: LOC_HOME, energy_kwh: 60 }, { location_id: LOC_OFFICE, energy_kwh: 20 }]),
  );
  const m = chartModel(data, locs, STRINGS.en, "en");
  const plot = CHART.height - CHART.top;
  assert.equal(m.max, 80);
  const [nov, dec] = m.bars;
  assert.deepEqual(nov.segments.map((s) => [s.id, s.height]), [[LOC_HOME, (30 / 80) * plot], ["other", (10 / 80) * plot]]);
  // The stack starts at the baseline, in the legend order, and the top bar fills the plot.
  assert.equal(dec.segments[0].y + dec.segments[0].height, CHART.height);
  assert.equal(dec.segments[1].y + dec.segments[1].height, dec.segments[0].y);
  assert.equal(dec.segments.reduce((a, s) => a + s.height, 0), plot);
  assert.ok(Math.abs(dec.segments[1].y - CHART.top) < 1e-9);
  assert.deepEqual(m.legend.map((l) => l.id), [LOC_HOME, LOC_OFFICE, "other"]);
  // Bars sit in distinct slots inside the viewBox.
  assert.ok(dec.x > nov.x + nov.width && dec.x + dec.width <= CHART.width);
});

test("chart: the colours are those of the Month tab (locationOf)", () => {
  const hass = fakeHass({ now: NOW });
  const locs = locationMap(hass, ENTRY);
  const data = totals(month("2026-12", [
    { location_id: LOC_HOME, energy_kwh: 5 }, { location_id: "other", energy_kwh: 5 }, { location_id: "gone", location: "Closed", energy_kwh: 5 },
  ]));
  const m = chartModel(data, locs, STRINGS.pt, "pt-PT");
  assert.deepEqual(m.legend.map((l) => [l.id, l.name, l.color]), [
    [LOC_HOME, "Home", PALETTE[0]], ["gone", "Closed", GREY], ["other", "Outro / público", GREY],
  ]);
  assert.deepEqual(m.bars[0].segments.map((s) => s.color), [PALETTE[0], GREY, GREY]);
});

test("chart: a month with zeros has no segments; all zeros is empty; no data is empty", () => {
  const hass = fakeHass({ now: NOW });
  const locs = locationMap(hass, ENTRY);
  const m = chartModel(monthlyTotals(NOW, false, "dev_car", true), locs, STRINGS.en, "en");
  assert.equal(m.bars.length, 12);
  assert.equal(m.empty, false);
  const zero = m.bars.find((b) => b.month.endsWith("-04"));
  assert.deepEqual([zero.kwh, zero.segments], [0, []]);
  assert.ok(zero.label);
  assert.equal(m.bars.at(-1).segments.length, 3);
  assert.equal(chartModel(monthlyTotals(NOW, true), locs, STRINGS.en, "en").empty, true);
  for (const none of [undefined, null, { months: [] }]) {
    const e = chartModel(none, locs, STRINGS.en, "en");
    assert.deepEqual([e.bars, e.empty, e.max], [[], true, 1]);
  }
});

test("chart: only the last 12 months, and the text alternative lists each month", () => {
  const hass = fakeHass({ now: NOW });
  const many = totals(...Array.from({ length: 14 }, (_, i) => month(`${2025 + Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, "0")}`, [])));
  assert.equal(chartModel(many, locationMap(hass, ENTRY), STRINGS.en, "en").bars.length, 12);
  const m = chartModel(monthlyTotals(NOW, false, "dev_car"), locationMap(hass, ENTRY), STRINGS.en, "en");
  const text = chartText(m, "Energy per month", "en");
  assert.match(text, /^Energy per month\. /);
  assert.match(text, /December 2026: 132\.4 kWh\.$/);
  assert.equal(text.split(";").length, 12);
  assert.match(chartText(m, "Energia por mês", "pt-PT"), /dezembro de 2026: 132,4 kWh\.$/);
});

test("contract: hidden without a contract sensor (the van); shown for the car", () => {
  const hass = fakeHass({ now: NOW });
  const van = findVehicle(hass, { vehicle: "dev_van" });
  const car = findVehicle(hass, { vehicle: "dev_car" });
  assert.equal(van.ents.contract_km_used, undefined);
  assert.equal(contractModel(hass, van.ents, NOW), null);
  assert.ok(car.ents.contract_km_used);
  assert.notEqual(contractModel(hass, car.ents, NOW), null);
});

test("contract: the km limit is the limit attribute (N4), not used + left", () => {
  const hass = fakeHass({ now: NOW });
  const ents = findVehicle(hass, { vehicle: "dev_car" }).ents;
  const c = contractModel(hass, ents, NOW);
  assert.deepEqual([c.used, c.limit, c.left, c.forecast90, c.forecastAvg, c.excess, c.excessCost, c.maxPerDay],
    [14820, 20000, "5180", "21350", "20100", 1350, "108", "63"]);
  assert.equal(c.pct, 74.1);
  // 8 of 12 months are over: the pace marker and the expected km follow the period.
  assert.ok(Math.abs(c.elapsed - 8 / 12) < 0.03);
  assert.ok(Math.abs(c.expected - 20000 * c.elapsed) < 1e-9);
  // used + left differs from the limit here: the card must show the attribute.
  hass.states[ents.contract_km_used].attributes.limit = 30000;
  assert.equal(contractModel(hass, ents, NOW).limit, 30000);
  // No limit attribute: no limit, no marker position, no bar fill. Never a guess.
  delete hass.states[ents.contract_km_used].attributes.limit;
  const none = contractModel(hass, ents, NOW);
  assert.deepEqual([none.limit, none.expected, none.pct], [null, null, 0]);
  // Over the limit: the bar stops at 100 %.
  hass.states[ents.contract_km_used].attributes.limit = 10000;
  assert.equal(contractModel(hass, ents, NOW).pct, 100);
});

test("contract: no tab when the state is missing, unavailable, or restored (orphaned entity)", () => {
  const hass = fakeHass({ now: NOW });
  const ents = findVehicle(hass, { vehicle: "dev_car" }).ents;
  const state = hass.states[ents.contract_km_used];
  assert.notEqual(contractModel(hass, ents, NOW), null);
  hass.states[ents.contract_km_used] = { ...state, attributes: { ...state.attributes, restored: true } };
  assert.equal(contractModel(hass, ents, NOW), null);
  hass.states[ents.contract_km_used] = { ...state, state: "unavailable" };
  assert.equal(contractModel(hass, ents, NOW), null);
  hass.states[ents.contract_km_used] = { ...state, state: "unknown" };
  assert.equal(contractModel(hass, ents, NOW), null);
  delete hass.states[ents.contract_km_used];
  assert.equal(contractModel(hass, ents, NOW), null);
  // A tile state that is missing shows no number (the model keeps it undefined), not 0.
  hass.states[ents.contract_km_used] = state;
  hass.states[ents.contract_km_left].state = "unknown";
  assert.equal(contractModel(hass, ents, NOW).left, undefined);
});

test("getEntitySuggestion: HA asks with one entity id; a config for our entity, null for any other", () => {
  const hass = fakeHass({ now: NOW });
  const want = (vehicle) => ({ config: { type: "custom:ev-charge-monitor-card", vehicle } });
  assert.deepEqual(entitySuggestion(hass, ent("car", "month_energy")), want("dev_car"));
  assert.deepEqual(entitySuggestion(hass, ent("van", "charging")), want("dev_van"));
  // A location entity: the first vehicle of the same entry.
  assert.deepEqual(entitySuggestion(hass, ent("home", "location_month_energy")), want("dev_car"));
  // Other platform on a device of the same entry, unknown ids, no id.
  assert.equal(entitySuggestion(hass, ent("other", "month_energy")), null);
  for (const id of ["light.kitchen", "sensor.car_power", "", undefined, null]) assert.equal(entitySuggestion(hass, id), null, String(id));
  assert.equal(entitySuggestion({}, ent("car", "month_energy")), null);
});

test("getEntitySuggestion is on the window.customCards entry, not only on the class", async () => {
  const hass = fakeHass({ now: NOW });
  globalThis.window = { customCards: [] };
  globalThis.customElements = { get: () => undefined, define() {} };
  globalThis.HTMLElement = class {};
  await import("../../custom_components/ev_charge_monitor/frontend/ev-charge-monitor-card.js");
  const entry = window.customCards.find((c) => c.type === "ev-charge-monitor-card");
  assert.equal(typeof entry.getEntitySuggestion, "function");
  assert.deepEqual(entry.getEntitySuggestion(hass, ent("car", "month_energy")).config.vehicle, "dev_car");
  assert.equal(entry.getEntitySuggestion(hass, "light.kitchen"), null);
});

test("chart: the scale comes from the positive rows that are drawn, not from the month total", () => {
  const hass = fakeHass({ now: NOW });
  const locs = locationMap(hass, ENTRY);
  const plot = CHART.height - CHART.top;
  // Nov: total says 500, rows add up to 40, one row is negative. Dec: rows add up to 80.
  const data = totals(
    { month: "2026-11", sessions: 2, energy_kwh: 500, cost: 0, locations: [
      { location_id: LOC_HOME, energy_kwh: 40 }, { location_id: LOC_OFFICE, energy_kwh: -5 }] },
    month("2026-12", [{ location_id: LOC_HOME, energy_kwh: 80 }]),
  );
  const m = chartModel(data, locs, STRINGS.en, "en");
  assert.equal(m.max, 80);
  assert.deepEqual(m.bars.map((b) => b.kwh), [40, 80]);
  assert.equal(m.bars[1].segments[0].height, plot); // the tallest bar fills the plot
  assert.equal(m.bars[0].segments.length, 1); // no segment for a negative row
  assert.deepEqual(m.legend.map((l) => l.id), [LOC_HOME]);
  // A month total with no usable rows is an empty chart.
  assert.equal(chartModel(totals({ month: "2026-12", energy_kwh: 90, locations: [] }), locs, STRINGS.en, "en").empty, true);
});

test("chart: the legend lists only locations with energy; configured, removed, other, unknown", () => {
  const hass = fakeHass({ now: NOW });
  const locs = locationMap(hass, ENTRY);
  const data = totals(month("2026-12", [
    { location_id: "unknown", energy_kwh: 1 }, { location_id: "other", energy_kwh: 2 }, { location_id: "gone", location: "Closed", energy_kwh: 3 },
    { location_id: LOC_OFFICE, energy_kwh: 4 }, { location_id: LOC_HOME, energy_kwh: 0 },
  ]));
  const m = chartModel(data, locs, STRINGS.en, "en");
  assert.deepEqual(m.legend.map((l) => l.id), [LOC_OFFICE, "gone", "other", "unknown"]);
  assert.deepEqual(m.bars[0].segments.map((s) => s.id), [LOC_OFFICE, "gone", "other", "unknown"]);
});

test("S6 strings: every new key exists in en and pt", () => {
  for (const k of ["chart", "contract", "chart_title", "no_chart_data", "km_used", "km_limit", "km_left", "forecast_90d", "forecast_avg",
    "excess_km", "excess_cost", "max_km_day", "expected_today", "vehicle", "first_tab"]) {
    assert.ok(STRINGS.en[k] && STRINGS.pt[k], k);
  }
});
