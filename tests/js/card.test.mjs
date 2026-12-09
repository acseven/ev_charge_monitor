// S4: unit price, formats, entity lookup, header choice, Month model, refresh rule. No DOM.
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import {
  GREY,
  PALETTE,
  findVehicle,
  headerSession,
  lang,
  locale,
  locationMap,
  money,
  monthModel,
  num,
  refresher,
  shortDateTime,
  totalsRequest,
  unitPrice,
  unitText,
  vehicleDevices,
} from "../../custom_components/ev_charge_monitor/frontend/shared.js";
import { STRINGS } from "../../custom_components/ev_charge_monitor/frontend/strings.js";
import { ENTRY, LOC_HOME, LOC_OFFICE, ent, fakeHass, monthlyTotals } from "../../tools/preview/fake_hass.js";

const NOW = new Date(2026, 11, 9, 21, 4);

test("unit price: cost / energy, 3 decimals, null without a cost or energy", () => {
  assert.equal(unitPrice(21.3, 132.4), 0.161);
  assert.equal(unitPrice("3", "18.6"), 0.161);
  assert.equal(unitPrice(1, 3), 0.333);
  assert.equal(unitPrice(2, 3), 0.667);
  assert.equal(unitPrice(0, 12), 0);
  for (const [c, k] of [[null, 10], ["", 10], [undefined, 10], ["unknown", 10], [1, 0], [1, null]]) {
    assert.equal(unitPrice(c, k), null, `${c} / ${k}`);
    assert.equal(unitText(c, k, "EUR", "pt"), "–");
  }
});

test("unit price text in pt and en", () => {
  assert.equal(unitText(21.3, 132.4, "EUR", "pt-PT"), "0,161 €/kWh");
  assert.equal(unitText(21.3, 132.4, "EUR", "en"), "0.161 €/kWh");
});

test("number, money and date formats follow the language", () => {
  assert.equal(num(1234.5, 1, "pt-PT"), "1234,5");
  assert.equal(num(1234.5, 1, "en"), "1,234.5");
  assert.equal(num("unknown", 1, "en"), "–");
  assert.equal(money(21.3, "EUR", "pt-PT").replace(/\s/g, " "), "21,30 €");
  assert.equal(money(21.3, "EUR", "en"), "€21.30");
  const at = new Date(2026, 11, 9, 21, 4).toISOString();
  assert.equal(shortDateTime(at, "pt-PT"), "09/12, 21:04");
  assert.match(shortDateTime(at, "en"), /^12\/09, 09:04\sPM$/);
  assert.equal(shortDateTime("unknown", "pt"), "–");
});

test("language: pt for any pt variant, en for others; HA pt formats as pt-PT", () => {
  assert.equal(locale({ locale: { language: "pt" } }), "pt-PT");
  assert.equal(locale({ locale: { language: "pt-BR" } }), "pt-BR");
  assert.equal(lang({ locale: { language: "pt-BR" } }), "pt");
  assert.equal(lang({ locale: { language: "de" } }), "en");
  assert.equal(lang({ language: "pt" }), "pt");
});

test("entity lookup by device, platform and translation_key (two vehicles, two locations)", () => {
  const hass = fakeHass({ now: NOW });
  assert.deepEqual(vehicleDevices(hass).map((d) => d.id), ["dev_car", "dev_van"]);
  const car = findVehicle(hass, { vehicle: "dev_car" });
  assert.equal(car.entry, ENTRY);
  assert.equal(car.ents.month_energy, ent("car", "month_energy"));
  assert.equal(car.ents.session, ent("car", "session"));
  assert.equal(findVehicle(hass, { vehicle: "dev_van" }).ents.month_energy, ent("van", "month_energy"));
  // Not a vehicle, another platform, unknown device, wrong entry.
  assert.equal(findVehicle(hass, { vehicle: "dev_home" }), null);
  assert.equal(findVehicle(hass, { vehicle: "dev_other" }), null);
  assert.equal(findVehicle(hass, { vehicle: "nope" }), null);
  assert.equal(findVehicle(hass, { vehicle: "dev_car", entry: "other_entry" }), null);
  // A renamed entity id still works: the lookup never reads the id.
  const renamed = fakeHass({ now: NOW });
  const old = ent("car", "month_energy");
  const id = ent("car", "renamed");
  renamed.entities[id] = { ...renamed.entities[old], entity_id: id };
  delete renamed.entities[old];
  assert.equal(findVehicle(renamed, { vehicle: "dev_car" }).ents.month_energy, id);
});

test("locations by location_id (N6), with a stable colour and the device name", () => {
  const hass = fakeHass({ now: NOW });
  hass.devices.dev_home.name_by_user = "My place";
  assert.deepEqual(locationMap(hass, ENTRY), {
    [LOC_HOME]: { name: "My place", color: PALETTE[0], icon: "mdi:home" },
    [LOC_OFFICE]: { name: "Office", color: PALETTE[1], icon: "mdi:office-building" },
  });
});

test("header: a running session wins over the last one", () => {
  const running = fakeHass({ mode: "running", now: NOW });
  const ents = findVehicle(running, { vehicle: "dev_car" }).ents;
  const s = headerSession(running, ents);
  assert.equal(s.running, true);
  assert.equal(s.kwh, "7.42");
  assert.equal(s.cost, "1.19");

  const last = fakeHass({ mode: "last", now: NOW });
  const l = headerSession(last, ents);
  assert.equal(l.running, false);
  assert.equal(l.kwh, "18.6");
  assert.equal(l.location, "Home");
  assert.ok(l.end);

  assert.equal(headerSession(fakeHass({ mode: "empty", now: NOW }), ents), null);
});

test("month model: totals from the sensors, rows from N2, average, running row", () => {
  const labels = STRINGS.pt;
  const last = fakeHass({ mode: "last", now: NOW });
  const ents = findVehicle(last, { vehicle: "dev_car" }).ents;
  const m = monthModel(last, ents, monthlyTotals(NOW, false, "dev_car"), locationMap(last, ENTRY), labels, NOW);
  assert.equal(m.month, "2026-12");
  assert.equal(m.kwh, 132.4);
  assert.equal(m.avg, 0.161);
  assert.deepEqual(m.rows.map((r) => [r.name, r.kwh, r.color]), [
    ["Home", 98.1, PALETTE[0]],
    ["Office", 12.0, PALETTE[1]],
    ["Outro / público", 22.3, GREY],
  ]);
  // Rows add up to the month sensor.
  assert.equal(Math.round(m.rows.reduce((a, r) => a + r.kwh, 0) * 1000) / 1000, m.kwh);

  // Running: the session is a row until it ends, so the rows still add up to the sensor.
  const run = fakeHass({ mode: "running", now: NOW });
  const r = monthModel(run, ents, monthlyTotals(NOW, false, "dev_car"), locationMap(run, ENTRY), labels, NOW);
  assert.equal(r.rows.at(-1).name, labels.running);
  assert.equal(Math.round(r.rows.reduce((a, x) => a + x.kwh, 0) * 1000) / 1000, r.kwh);
  assert.equal(r.avg, unitPrice(22.49, 139.82));

  // A running session that started last month does not count in this month (as the sensors).
  run.states[ents.session_energy].attributes.last_reset = new Date(2026, 10, 30, 23).toISOString();
  assert.equal(monthModel(run, ents, monthlyTotals(NOW, false, "dev_car"), {}, labels, NOW).rows.at(-1).name, labels.other);

  // Empty: no rows, zero totals, no average.
  const empty = fakeHass({ mode: "empty", now: NOW });
  const e = monthModel(empty, ents, monthlyTotals(NOW, true), locationMap(empty, ENTRY), labels, NOW);
  assert.deepEqual([e.rows, e.kwh, e.avg], [[], 0, null]);
  // Not loaded yet: no rows, no month.
  assert.equal(monthModel(empty, ents, undefined, {}, labels, NOW).month, undefined);
});

test("per vehicle (Q10): each card asks for its vehicle and shows only its own rows", async () => {
  const hass = fakeHass({ mode: "last", now: NOW });
  const out = {};
  for (const id of ["dev_car", "dev_van"]) {
    const v = findVehicle(hass, { vehicle: id });
    assert.deepEqual(totalsRequest(v), { config_entry_id: ENTRY, vehicle: id, months: 12 });
    const { response } = await hass.callService("ev_charge_monitor", "get_monthly_totals", totalsRequest(v), undefined, false, true);
    out[id] = monthModel(hass, v.ents, response, locationMap(hass, ENTRY), STRINGS.en, NOW);
  }
  assert.deepEqual(hass.calls.map((c) => c.data.vehicle), ["dev_car", "dev_van"]);
  assert.deepEqual(out.dev_car.rows.map((r) => [r.id, r.kwh]), [[LOC_HOME, 98.1], [LOC_OFFICE, 12.0], ["other", 22.3]]);
  assert.deepEqual(out.dev_van.rows.map((r) => [r.id, r.kwh]), [[LOC_HOME, 25.0], [LOC_OFFICE, 31.4]]);
  // Each vehicle's rows add up to its own month sensor.
  for (const m of Object.values(out)) assert.equal(Math.round(m.rows.reduce((a, r) => a + r.kwh, 0) * 1000) / 1000, m.kwh);
  assert.notEqual(out.dev_car.kwh, out.dev_van.kwh);
});

test("refresh: fetch on a Session event, and once more after 5 s", () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    let calls = 0;
    const r = refresher(() => calls++);
    r.update("t0"); // first render: one fetch, no second one
    assert.equal(calls, 1);
    mock.timers.tick(10000);
    assert.equal(calls, 1);
    r.update("t0"); // same state: nothing
    assert.equal(calls, 1);
    r.update("t1"); // Session event
    assert.equal(calls, 2);
    mock.timers.tick(4999);
    assert.equal(calls, 2);
    mock.timers.tick(1);
    assert.equal(calls, 3);
    r.update("t2");
    r.update("t3"); // two events in a row: one delayed fetch
    assert.equal(calls, 5);
    mock.timers.tick(5000);
    assert.equal(calls, 6);
    r.update("t4");
    r.stop(); // card removed: no delayed fetch
    mock.timers.tick(5000);
    assert.equal(calls, 7);
  } finally {
    mock.timers.reset();
  }
});
