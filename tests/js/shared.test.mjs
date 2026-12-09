// node --test tests/js (no dependency). Run by tests/test_frontend_js.py.
import assert from "node:assert/strict";
import { test } from "node:test";

import { versionFromUrl } from "../../custom_components/ev_charge_monitor/frontend/shared.js";
import { STRINGS } from "../../custom_components/ev_charge_monitor/frontend/strings.js";

test("version is the folder of the served path", () => {
  assert.equal(versionFromUrl("https://example.org/ev_charge_monitor/0.2.0/shared.js"), "0.2.0");
  assert.equal(versionFromUrl("https://example.org/ev_charge_monitor/0.2.0/shared.js?x=1"), "0.2.0");
});

test("strings have the same keys in en and pt", () => {
  assert.deepEqual(Object.keys(STRINGS.pt).sort(), Object.keys(STRINGS.en).sort());
});
