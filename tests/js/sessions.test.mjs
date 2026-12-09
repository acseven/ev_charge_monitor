// S5: Sessions tab data and the session dialog (payloads, actions, live price, errors, read-only). No DOM.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  SessionDialog,
  acceptCall,
  canEdit,
  dialogActions,
  errorText,
  findVehicle,
  saveCalls,
  sessionsRequest,
  statusKeys,
  unitText,
} from "../../custom_components/ev_charge_monitor/frontend/shared.js";
import { STRINGS } from "../../custom_components/ev_charge_monitor/frontend/strings.js";
import { ADMIN_REFUSED, ENTRY, fakeHass, sessionRows } from "../../tools/preview/fake_hass.js";

const NOW = new Date(2026, 11, 9, 21, 4);
const ROWS = Object.fromEntries(sessionRows(NOW).map((r) => [r.session_id, r]));
const VERIFIED = ROWS.s_car_3, DIVERGENT = ROWS.s_car_6, TO_COMPLETE = ROWS.s_car_7;
const NO_METER = ROWS.s_car_4, IMPLAUSIBLE = ROWS.s_car_1, ACCEPTED = ROWS.s_car_2;
const base = (row) => ({ config_entry_id: ENTRY, session_id: row.session_id });

test("sessions request: the last sessions of the card's vehicle", () => {
  const v = findVehicle(fakeHass({ now: NOW }), { vehicle: "dev_van" });
  assert.deepEqual(sessionsRequest(v), { config_entry_id: ENTRY, vehicle: "dev_van", limit: 10 });
});

test("status icons: source, flags, then the meter status (N3)", () => {
  assert.deepEqual(statusKeys(IMPLAUSIBLE), ["imported", "implausible"]);
  assert.deepEqual(statusKeys(ACCEPTED), ["manual", "cost_corrected", "accepted"]);
  assert.deepEqual(statusKeys(VERIFIED), ["verified"]);
  assert.deepEqual(statusKeys(TO_COMPLETE), ["to_complete"]);
  assert.deepEqual(statusKeys(NO_METER), []);
});

test("save payload: only the changed values, one call per action", () => {
  assert.deepEqual(saveCalls(ENTRY, NO_METER, { cost: "7.5" }), [["set_session_cost", { ...base(NO_METER), cost: 7.5 }]]);
  assert.deepEqual(saveCalls(ENTRY, NO_METER, { cost: "7,5" }), [["set_session_cost", { ...base(NO_METER), cost: 7.5 }]]);
  assert.deepEqual(saveCalls(ENTRY, NO_METER, { cost: "0" }), [["set_session_cost", { ...base(NO_METER), cost: 0 }]]);
  // Unchanged or empty: no call. A cost cannot be cleared.
  assert.deepEqual(saveCalls(ENTRY, NO_METER, { cost: String(NO_METER.cost) }), []);
  assert.deepEqual(saveCalls(ENTRY, NO_METER, { cost: "" }), []);
  // Missing end reading: one set_session_meter call with the end only (the start is unchanged).
  assert.deepEqual(
    saveCalls(ENTRY, TO_COMPLETE, { cost: "3", start_reading: "12345.6", end_reading: "12366.1" }),
    [["set_session_meter", { ...base(TO_COMPLETE), end_reading: 12366.1 }]],
  );
  // Cost and both readings.
  assert.deepEqual(saveCalls(ENTRY, DIVERGENT, { cost: "3.6", start_reading: "12300", end_reading: "12322" }), [
    ["set_session_cost", { ...base(DIVERGENT), cost: 3.6 }],
    ["set_session_meter", { ...base(DIVERGENT), start_reading: 12300, end_reading: 12322 }],
  ]);
  // No meter: reading fields are ignored.
  assert.deepEqual(saveCalls(ENTRY, NO_METER, { end_reading: "5" }), []);
  for (const bad of ["-1", "abc", "1e999"]) assert.throws(() => saveCalls(ENTRY, NO_METER, { cost: bad }), /invalid_number/);
});

test("accept payload: implausible session or divergent meter check", () => {
  assert.deepEqual(acceptCall(ENTRY, IMPLAUSIBLE, "accept_session"), ["accept_session", base(IMPLAUSIBLE)]);
  assert.deepEqual(acceptCall(ENTRY, DIVERGENT, "accept_divergent"), ["set_session_meter", { ...base(DIVERGENT), accept: true }]);
});

test("dialog actions for each meter status", () => {
  const offered = (row) => dialogActions(row, true);
  assert.deepEqual(offered(NO_METER), { cost: true, readings: false, accept: [] });
  assert.deepEqual(offered(VERIFIED), { cost: true, readings: true, accept: [] });
  assert.deepEqual(offered(ACCEPTED), { cost: true, readings: true, accept: [] });
  assert.deepEqual(offered(TO_COMPLETE), { cost: true, readings: true, accept: [] });
  assert.deepEqual(offered(DIVERGENT), { cost: true, readings: true, accept: ["accept_divergent"] });
  assert.deepEqual(offered(IMPLAUSIBLE), { cost: true, readings: false, accept: ["accept_session"] });
  // A user who is not an administrator: nothing, for every row.
  for (const row of Object.values(ROWS)) assert.deepEqual(dialogActions(row, false), { cost: false, readings: false, accept: [] });
});

test("live unit price follows the typed cost", () => {
  assert.equal(unitText("4.5", TO_COMPLETE.energy_kwh, "EUR", "pt-PT"), "0,242 €/kWh");
  assert.equal(unitText("", TO_COMPLETE.energy_kwh, "EUR", "pt-PT"), "–");
  assert.equal(unitText("0", TO_COMPLETE.energy_kwh, "EUR", "en"), "0.000 €/kWh");
});

test("error text: the admin gate in the HA language, else HA's translation, else the message", () => {
  assert.equal(errorText(fakeHass({ language: "pt" }), ADMIN_REFUSED), STRINGS.pt.admin_required);
  assert.equal(errorText(fakeHass({ language: "en" }), { code: "unauthorized", message: "Unauthorized" }), STRINGS.en.admin_required);
  const hass = fakeHass({ language: "en" });
  hass.localize = (key) => (key === "component.ev_charge_monitor.exceptions.unknown_session.message" ? "No such session." : "");
  assert.equal(errorText(hass, { translation_key: "unknown_session", translation_domain: "ev_charge_monitor", message: "x" }), "No such session.");
  assert.equal(errorText(hass, { translation_key: "other", message: "Plain message" }), "Plain message");
});

const dialog = (hass, row) => {
  let done = 0;
  const d = new SessionDialog({ hass, entry: ENTRY, row, onDone: () => done++ });
  return { d, done: () => done };
};

test("dialog: an administrator saves; the caller fetches again", async () => {
  const hass = fakeHass({ now: NOW });
  const { d, done } = dialog(hass, TO_COMPLETE);
  assert.equal(await d.submit({ cost: "3", start_reading: "12345.6", end_reading: "12366.1" }), true);
  assert.deepEqual(hass.calls.map((c) => [c.service, c.data]), [
    ["set_session_meter", { ...base(TO_COMPLETE), end_reading: 12366.1 }],
  ]);
  assert.equal(done(), 1);
  assert.equal(d.error, null);
  assert.equal(await d.accept("accept_divergent"), true);
  assert.deepEqual(hass.calls.at(-1).data, { ...base(TO_COMPLETE), accept: true });
});

test("dialog: a bad number makes no call", async () => {
  const hass = fakeHass({ now: NOW, language: "en" });
  const { d, done } = dialog(hass, NO_METER);
  assert.equal(await d.submit({ cost: "-2" }), false);
  assert.equal(d.error, STRINGS.en.invalid_number);
  assert.deepEqual([hass.calls, done()], [[], 0]);
});

test("dialog: a call the server refuses shows the translated error and stays open", async () => {
  const hass = fakeHass({ now: NOW, language: "pt" });
  hass.callService = async () => {
    throw ADMIN_REFUSED;
  };
  const { d, done } = dialog(hass, DIVERGENT);
  assert.equal(await d.accept("accept_divergent"), false);
  assert.equal(d.error, STRINGS.pt.admin_required);
  assert.equal(done(), 1); // fetch again: an earlier call of the same Save may have passed
  assert.equal(d.busy, false);
});

test("dialog: a user who is not an administrator cannot call, even with a forced form", async () => {
  const hass = fakeHass({ now: NOW, admin: false });
  assert.equal(canEdit(hass), false);
  assert.equal(canEdit(fakeHass({ now: NOW })), true);
  assert.equal(canEdit({ user: { is_admin: "yes" } }), false);
  const { d, done } = dialog(hass, DIVERGENT);
  assert.equal(d.canEdit, false);
  assert.equal(await d.submit({ cost: "9", start_reading: "1", end_reading: "2" }), false);
  assert.equal(await d.accept("accept_divergent"), false);
  assert.equal(await d.run([["delete_session", { session_id: "x" }]]), false);
  assert.deepEqual([hass.calls, done()], [[], 0]);
});

// ponytail: a tiny stand-in for document, enough for the dialog's element builder (no jsdom dependency).
class FakeEl {
  constructor(tag) {
    Object.assign(this, { tag, attrs: {}, children: [], style: {}, listeners: {} });
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  addEventListener(type, fn) {
    this.listeners[type] = fn;
  }
  append(...c) {
    this.children.push(...c);
  }
  /** Every element below, depth first. */
  all() {
    return this.children.filter((c) => c instanceof FakeEl).flatMap((c) => [c, ...c.all()]);
  }
}

function built(hass, row) {
  globalThis.document = { createElement: (tag) => new FakeEl(tag) };
  try {
    return new SessionDialog({ hass, entry: ENTRY, row })._build();
  } finally {
    delete globalThis.document;
  }
}

test("dialog element: inputs and Save for an administrator; read-only note and no edit control otherwise", () => {
  const admin = built(fakeHass({ now: NOW }), DIVERGENT).all();
  assert.deepEqual(admin.filter((e) => e.tag === "input").map((e) => e.attrs.name), ["cost", "start_reading", "end_reading"]);
  assert.deepEqual(admin.filter((e) => e.attrs["data-act"]).map((e) => e.attrs["data-act"]), ["accept_divergent", "save"]);

  const user = built(fakeHass({ now: NOW, admin: false }), DIVERGENT).all();
  assert.deepEqual(user.filter((e) => e.tag === "input" || e.attrs["data-act"]), []);
  assert.deepEqual(user.filter((e) => e.tag === "button").map((e) => e.children[0]), [STRINGS.pt.close]);
  assert.ok(user.some((e) => e.children[0] === STRINGS.pt.read_only));
});
