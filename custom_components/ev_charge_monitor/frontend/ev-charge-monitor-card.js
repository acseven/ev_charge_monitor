// Lovelace card (stub, S3). Loaded on every page: define the element only, no work at import.
import { VERSION } from "./shared.js";

class EvChargeMonitorCard extends HTMLElement {
  setConfig(config) {
    this._config = config;
  }

  set hass(_hass) {
    this.textContent = `EV Charge Monitor ${VERSION}`;
  }

  getCardSize() {
    return 1;
  }
}

// Two versions can load in one page after an update: the first definition wins.
if (!customElements.get("ev-charge-monitor-card")) {
  customElements.define("ev-charge-monitor-card", EvChargeMonitorCard);
}
