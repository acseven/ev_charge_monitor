// Side panel (stub, S3). Loaded only when the user opens the panel (module_url).
import { VERSION } from "./shared.js";

class EvChargeMonitorPanel extends HTMLElement {
  set hass(_hass) {
    this.textContent = `EV Charge Monitor ${VERSION}`;
  }
}

if (!customElements.get("ev-charge-monitor-panel")) {
  customElements.define("ev-charge-monitor-panel", EvChargeMonitorPanel);
}
