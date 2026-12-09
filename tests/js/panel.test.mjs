// S7: panel data (filters, totals, export) and the two-step delete of the dialog.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PALETTE,
  SessionDialog,
  canDelete,
  editorSchema,
  ensureHaForm,
  exportTable,
  filterRows,
  locationMap,
  NO_FILTER,
  mergeRows,
  periodRange,
  panelEntries,
  panelRowActions,
  panelTotals,
  toCsv,
  toMarkdown,
  toTsv,
  unitText,
} from "../../custom_components/ev_charge_monitor/frontend/shared.js";
import { STRINGS } from "../../custom_components/ev_charge_monitor/frontend/strings.js";
import { ENTRY, LOC_HOME, LOC_OFFICE, fakeHass, sessionRows } from "../../tools/preview/fake_hass.js";
import { withDocument } from "./fake_el.mjs";

const NOW = new Date(2026, 11, 9, 21, 4);
const all = (hass) => mergeRows([{ entry: ENTRY, response: { sessions: [...sessionRows(NOW, "dev_car"), ...sessionRows(NOW, "dev_van")] } }]);
const ids = (rows) => rows.map((r) => r.session_id);
const ROWS = all(fakeHass({ now: NOW }));
const byId = Object.fromEntries(ROWS.map((r) => [r.session_id, r]));

test("rows of all entries: newest first, each with its entry", () => {
  assert.equal(ROWS[0].session_id, "s_car_7");
  assert.ok(ROWS.every((r, i) => i === 0 || Date.parse(ROWS[i - 1].start) >= Date.parse(r.start)));
  assert.ok(ROWS.every((r) => r.entry === ENTRY));
  assert.deepEqual(panelEntries(fakeHass({ now: NOW })), [ENTRY]);
  assert.deepEqual(mergeRows([{ entry: "e", response: null }]), []);
});

test("filters: period, location, source, status", () => {
  const f = (o) => ids(filterRows(ROWS, { period: "all", location: "", source: "", status: "", ...o }, NOW));
  assert.equal(f({}).length, ROWS.length);
  assert.deepEqual(f({ period: "month" }).sort(), ["s_car_3", "s_car_4", "s_car_5", "s_car_6", "s_car_7", "s_van_1", "s_van_2"]);
  assert.ok(!f({ period: "month" }).includes("s_car_1"));
  assert.ok(f({ period: "30d" }).includes("s_car_3") && !f({ period: "30d" }).includes("s_car_1")); // 12 days ago in, 41 days ago out
  assert.ok(f({ period: "year" }).includes("s_car_1"));
  assert.deepEqual(f({ location: LOC_OFFICE }).sort(), ["s_car_5", "s_van_2"]);
  assert.deepEqual(f({ location: "other" }), ["s_car_4"]);
  assert.deepEqual(f({ source: "imported" }), ["s_car_1"]);
  assert.deepEqual(f({ source: "manual" }), ["s_car_2"]);
  assert.ok(!f({ source: "live" }).includes("s_car_1"));
  assert.deepEqual(f({ status: "divergent" }), ["s_car_6"]);
  assert.deepEqual(f({ status: "to_complete" }), ["s_car_7"]);
  assert.deepEqual(f({ status: "implausible" }), ["s_car_1"]);
  assert.deepEqual(f({ status: "verified", location: LOC_HOME }), ["s_car_3", "s_van_1"].sort((a, b) => ids(ROWS).indexOf(a) - ids(ROWS).indexOf(b)));
  assert.deepEqual(f({ location: LOC_OFFICE, status: "divergent" }), []);
});

test("totals skip an implausible session until it is accepted", () => {
  const t = panelTotals([byId.s_car_1, byId.s_car_3]);
  assert.deepEqual(t, { sessions: 1, kwh: 19.2, cost: 2.9, unit: 0.151 });
  assert.equal(panelTotals([]).unit, null);
});

const sample = [byId.s_car_3, byId.s_car_1];

test("export: TSV and Markdown are byte-exact (pt)", () => {
  const table = exportTable(fakeHass({ now: NOW, language: "pt" }), sample);
  assert.equal(toTsv(table), [
    "Data\tVeículo\tLocal\tEnergia (kWh)\tCusto (EUR)\tPreço (EUR/kWh)\tEstado",
    "2026-12-01 01:00\tCar\tHome\t19,200\t2,90\t0,151\tVerificada",
    "2026-10-29 22:00\tCar\tHome\t64,000\t\t\tImportada, Implausível",
    "",
  ].join("\n"));
  assert.equal(toMarkdown(table), [
    "| Data | Veículo | Local | Energia (kWh) | Custo (EUR) | Preço (EUR/kWh) | Estado |",
    "| --- | --- | --- | --- | --- | --- | --- |",
    "| 2026-12-01 01:00 | Car | Home | 19,200 | 2,90 | 0,151 | Verificada |",
    "| 2026-10-29 22:00 | Car | Home | 64,000 |  |  | Importada, Implausível |",
    "",
  ].join("\n"));
});

test("export: the decimal sign follows the language; CSV separator too", () => {
  const en = exportTable(fakeHass({ now: NOW, language: "en" }), sample);
  assert.equal(toTsv(en).split("\n")[1], "2026-12-01 01:00\tCar\tHome\t19.200\t2.90\t0.151\tVerified");
  assert.equal(toCsv(en, "en"), [
    "Date,Vehicle,Location,Energy (kWh),Cost (EUR),Price (EUR/kWh),Status",
    "2026-12-01 01:00,Car,Home,19.200,2.90,0.151,Verified",
    '2026-10-29 22:00,Car,Home,64.000,,,"Imported, Implausible"',
    "",
  ].join("\r\n"));
  const pt = toCsv(exportTable(fakeHass({ now: NOW, language: "pt" }), sample), "pt-PT");
  assert.equal(pt.split("\r\n")[1], "2026-12-01 01:00;Car;Home;19,200;2,90;0,151;Verificada");
});

test("export: a tab, a bar or a line break in a value cannot break the table", () => {
  const row = { ...byId.s_car_3, location_id: "x", location: "A|B\tC\nD" };
  const table = exportTable(fakeHass({ now: NOW, language: "en" }), [row]);
  assert.equal(toTsv(table).split("\n").length, 3); // header, one row, trailing newline
  assert.ok(toMarkdown(table).includes("A\\|B C D"));
});

test("panel rows: edit and delete only for an administrator, delete only for imported or manual", () => {
  assert.deepEqual(panelRowActions(byId.s_car_1, true), { open: true, edit: true, remove: true });
  assert.deepEqual(panelRowActions(byId.s_car_2, true), { open: true, edit: true, remove: true });
  assert.deepEqual(panelRowActions(byId.s_car_3, true), { open: true, edit: true, remove: false }); // live
  for (const r of ROWS) assert.deepEqual(panelRowActions(r, false), { open: true, edit: false, remove: false });
  assert.equal(canDelete(byId.s_car_1, false), false);
});

const base = (r) => ({ config_entry_id: ENTRY, session_id: r.session_id });
function dialog(hass, row, allowDelete = true) {
  let done = 0;
  return { d: new SessionDialog({ hass, entry: ENTRY, row, allowDelete, onDone: () => done++ }), done: () => done };
}

test("delete: the first tap is a dry run only; the confirm deletes and the table refreshes", async () => {
  const hass = fakeHass({ now: NOW });
  const { d, done } = dialog(hass, byId.s_car_2);
  assert.equal(await d.requestDelete(), true);
  assert.deepEqual(hass.calls.map((c) => c.data), [{ ...base(byId.s_car_2), dry_run: true }]);
  assert.equal(hass.calls[0].returnResponse, true);
  assert.equal(d.step, "confirm");
  assert.deepEqual(d.preview.readings.map((r) => r.kind), ["start", "end"]); // what the action would remove
  assert.equal(done(), 0);
  assert.equal(hass.deleted.size, 0);
  assert.equal(await d.confirmDelete(), true);
  assert.deepEqual(hass.calls.at(-1).data, { ...base(byId.s_car_2), dry_run: false });
  assert.equal(hass.calls.filter((c) => c.data.dry_run === false).length, 1);
  assert.equal(done(), 1); // the caller fetches again
  const after = (await hass.callService("ev_charge_monitor", "get_sessions", { config_entry_id: ENTRY }, undefined, false, true)).response;
  assert.ok(!after.sessions.some((r) => r.session_id === "s_car_2"));
});

test("delete: cancel and a tap outside make no further call", async () => {
  const hass = fakeHass({ now: NOW });
  const { d, done } = dialog(hass, byId.s_car_1);
  await d.requestDelete();
  d.cancelDelete();
  assert.equal(hass.calls.length, 1);
  assert.equal(hass.calls[0].data.dry_run, true);
  assert.equal(done(), 0);
  assert.equal(hass.deleted.size, 0);
});

test("delete: no confirm without the dry run first; none for a live session, a non-administrator or the card", async () => {
  const hass = fakeHass({ now: NOW });
  const direct = dialog(hass, byId.s_car_1);
  assert.equal(await direct.d.confirmDelete(), false);
  assert.equal(await dialog(hass, byId.s_car_3).d.requestDelete(), false); // live
  assert.equal(await dialog(hass, byId.s_car_1, false).d.requestDelete(), false); // the card: no delete
  const user = fakeHass({ now: NOW, admin: false });
  const u = dialog(user, byId.s_car_1);
  assert.equal(await u.d.requestDelete(), false);
  assert.deepEqual([hass.calls, user.calls], [[], []]);
});

test("delete: a refusal of the dry run shows the text and stays on the edit step", async () => {
  const hass = fakeHass({ now: NOW, language: "en" });
  hass.callService = async () => {
    throw { code: "home_assistant_error", message: "Live sessions cannot be deleted" };
  };
  const { d } = dialog(hass, byId.s_car_1);
  assert.equal(await d.requestDelete(), false);
  assert.equal(d.step, "edit");
  assert.equal(d.error, "Live sessions cannot be deleted");
});

test("dialog element: Delete only in the panel, for an administrator, on an imported or manual session", () => {
  const acts = (hass, row, allowDelete) =>
    withDocument(() => new SessionDialog({ hass, entry: ENTRY, row, allowDelete })._build()).all().filter((e) => e.attrs["data-act"]).map((e) => e.attrs["data-act"]);
  const admin = fakeHass({ now: NOW });
  assert.ok(acts(admin, byId.s_car_1, true).includes("delete"));
  assert.ok(!acts(admin, byId.s_car_1, false).includes("delete")); // the card
  assert.ok(!acts(admin, byId.s_car_3, true).includes("delete")); // live
  assert.ok(!acts(fakeHass({ now: NOW, admin: false }), byId.s_car_1, true).includes("delete"));
});

test("delete confirm view: Confirm delete and Cancel, with the session and its readings", () => {
  const hass = fakeHass({ now: NOW, language: "en" });
  const d = new SessionDialog({ hass, entry: ENTRY, row: byId.s_car_2, allowDelete: true });
  d.preview = { session: byId.s_car_2, readings: [{ ts: byId.s_car_2.start, value_kwh: 12183, kind: "start" }] };
  const view = withDocument(() => d._confirmView());
  const text = (e) => [e.children].flat().map((c) => (typeof c === "string" ? c : text(c))).join(" ");
  assert.deepEqual(view.all().filter((e) => e.attrs["data-act"]).map((e) => e.attrs["data-act"]), ["cancel_delete", "confirm_delete"]);
  assert.ok(text(view).includes(STRINGS.en.confirm_delete) && text(view).includes("12,183.0 kWh"));
});

test("card editor schema: HA select selectors for the vehicle and the first tab", () => {
  const hass = fakeHass({ now: NOW, language: "en" });
  const [vehicle, tab] = editorSchema(hass, { vehicle: "dev_car" }, true);
  assert.deepEqual(vehicle, { name: "vehicle", required: true, selector: { select: { mode: "dropdown", options: [{ value: "dev_car", label: "Car" }, { value: "dev_van", label: "Van" }] } } });
  assert.deepEqual(tab.selector.select.options.map((o) => o.value), ["month", "sessions", "chart", "contract"]);
  assert.deepEqual(editorSchema(hass, { vehicle: "dev_van" }, false)[1].selector.select.options.map((o) => o.value), ["month", "sessions", "chart"]);
  assert.equal(editorSchema(hass, { vehicle: "gone" }, false)[0].selector.select.options[0].value, ""); // unknown vehicle: a blank first option
});

test("location icon: the one of the location sensor, else a generic one", () => {
  const hass = fakeHass({ now: NOW });
  const map = locationMap(hass, ENTRY);
  assert.equal(map[LOC_HOME].icon, "mdi:home");
  assert.equal(map[LOC_HOME].color, PALETTE[0]);
  delete hass.entities[Object.keys(hass.entities).find((k) => k.includes("office_location_month"))].icon;
  assert.equal(locationMap(hass, ENTRY)[LOC_OFFICE].icon, "mdi:map-marker");
});

test("summary price: only the sessions with a cost count (10 kWh at 3 plus 20 kWh without cost = 0.300)", () => {
  const rows = [{ energy_kwh: 10, cost: 3, flags: [] }, { energy_kwh: 20, cost: null, flags: ["manual"] }];
  const t = panelTotals(rows);
  assert.equal(t.kwh, 30);
  assert.equal(t.unit, 0.3);
  assert.equal(unitText(t.unit, 1, "EUR", "en"), unitText(3, 10, "EUR", "en"));
});

test("delete: two confirms at once make one call with dry_run false", async () => {
  const hass = fakeHass({ now: NOW });
  const { d, done } = dialog(hass, byId.s_car_2);
  await d.requestDelete();
  const [a, b] = await Promise.all([d.confirmDelete(), d.confirmDelete()]);
  assert.deepEqual([a, b], [true, false]);
  assert.equal(hass.calls.filter((c) => c.data.dry_run === false).length, 1);
  assert.equal(done(), 1);
});

test("delete: a dry run with no response shows the error and no confirm step", async () => {
  const hass = fakeHass({ now: NOW, language: "en" });
  hass.callService = async () => undefined;
  const { d } = dialog(hass, byId.s_car_1);
  assert.equal(await d.requestDelete(), false);
  assert.equal(d.step, "edit");
  assert.equal(d.error, STRINGS.en.error_delete_preview);
});

test("CSV: a cell that starts with = + - @ gets a ' in front; TSV and Markdown stay as they are", () => {
  const table = { head: ["A", "B"], body: [["=SUM(A1)", "+1"], ["-2", "@x"], ["ok", "a;b"]] };
  assert.equal(toCsv(table, "en"), "A,B\r\n'=SUM(A1),'+1\r\n'-2,'@x\r\nok,a;b\r\n");
  assert.equal(toTsv(table).split("\n")[1], "=SUM(A1)\t+1");
  assert.equal(toMarkdown(table).split("\n")[2], "| =SUM(A1) | +1 |");
});

test("ensureHaForm: returns at once when ha-form is defined; waits for it otherwise", async () => {
  globalThis.customElements = { get: () => true };
  await ensureHaForm();
  let defined;
  globalThis.customElements = { get: () => undefined, whenDefined: () => new Promise((r) => (defined = r)) };
  let ready = false;
  const p = ensureHaForm().then(() => (ready = true));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ready, false);
  defined();
  await p;
  assert.equal(ready, true);
  delete globalThis.customElements;
});

test("the panel opens on this month; the period gives the start date sent to get_sessions", () => {
  assert.equal(NO_FILTER.period, "month");
  assert.deepEqual(periodRange("month", NOW), { start: "2026-12-01" });
  assert.deepEqual(periodRange("30d", NOW), { start: "2026-11-09" });
  assert.deepEqual(periodRange("year", NOW), { start: "2026-01-01" });
  assert.deepEqual(periodRange("all", NOW), {});
});

test("get_sessions with that start returns only that period; the client filter agrees", async () => {
  const hass = fakeHass({ now: NOW });
  for (const period of ["month", "30d", "year"]) {
    const { sessions } = (await hass.callService("ev_charge_monitor", "get_sessions", { config_entry_id: ENTRY, ...periodRange(period, NOW) }, undefined, false, true)).response;
    assert.deepEqual(ids(mergeRows([{ entry: ENTRY, response: { sessions } }])), ids(filterRows(ROWS, { ...NO_FILTER, period }, NOW)));
  }
  const all = (await hass.callService("ev_charge_monitor", "get_sessions", { config_entry_id: ENTRY }, undefined, false, true)).response.sessions;
  assert.equal(all.length, ROWS.length);
});

test("vehicle filter: by the vehicle name of the row", () => {
  const f = (vehicle) => ids(filterRows(ROWS, { ...NO_FILTER, period: "all", vehicle }, NOW));
  assert.deepEqual(f("Van").sort(), ["s_van_1", "s_van_2"]);
  assert.equal(f("Car").length, ROWS.length - 2);
  assert.equal(f("").length, ROWS.length);
});

test("export: a backslash is escaped first, so a\\|b stays one cell", () => {
  const row = { ...byId.s_car_3, location_id: "x", location: "a\\|b" };
  const md = toMarkdown(exportTable(fakeHass({ now: NOW, language: "en" }), [row]));
  assert.ok(md.includes("a\\\\\\|b"));
});
