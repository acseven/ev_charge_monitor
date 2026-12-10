"""Serve the card and panel JS and register them with the HA frontend (plan v0.3, S3).

All calls to HA frontend internals stay in this file (plan section 5).
The served path holds the version: a relative JS import follows an update (section 2, rule 3).
"""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD = "ev-charge-monitor-card.js"
PANEL = "ev-charge-monitor-panel.js"
PANEL_ELEMENT = "ev-charge-monitor-panel"
PANEL_PATH = "ev-charge-monitor"  # sidebar URL: /ev-charge-monitor
PANEL_TITLES = {"pt": "Carregamentos"}  # Q3: Portuguese; any other language: "Charging"
PANEL_TITLE_DEFAULT = "Charging"
PANEL_ICON = "mdi:ev-station"

# "static": base URLs whose JS files are served (aiohttp cannot remove a route).
# "active": base URL in use, or None.
DATA: HassKey[dict] = HassKey(f"{DOMAIN}_frontend")


def panel_title(language: str) -> str:
    """Sidebar title in the HA language (Q3): `pt` and `pt-BR` give "Carregamentos"."""
    return PANEL_TITLES.get(language.split("-")[0].lower(), PANEL_TITLE_DEFAULT)


def base_url(version: str) -> str:
    """Served folder of this version: /ev_charge_monitor/<version>."""
    return f"/{DOMAIN}/{version}"


def _js_files() -> list[Path]:
    """The served JS files of this folder (blocking I/O: call it in an executor)."""
    return sorted(Path(__file__).parent.glob("*.js"))


async def async_register(hass: HomeAssistant, version: str) -> None:
    """Serve the folder, load the card on every page, add the panel. Once for all entries."""
    if "frontend" not in hass.config.components:  # after_dependency: absent in a minimal setup
        _LOGGER.debug("frontend not loaded: no card and no panel")
        return
    data = hass.data.setdefault(DATA, {"static": set(), "active": None})
    if data["active"]:
        return
    base = base_url(version)
    try:
        if base not in data["static"]:
            # glob does a scandir: keep it out of the event loop (HA blocking-call check, R40).
            files = await hass.async_add_executor_job(_js_files)
            # One route per JS file: static paths have no auth, so the Python files stay unserved.
            await hass.http.async_register_static_paths(
                [StaticPathConfig(f"{base}/{js.name}", str(js), cache_headers=True) for js in files]
            )
            data["static"].add(base)
        frontend.add_extra_js_url(hass, f"{base}/{CARD}")
        data["active"] = base
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_PATH,
            webcomponent_name=PANEL_ELEMENT,
            sidebar_title=panel_title(hass.config.language),
            sidebar_icon=PANEL_ICON,
            module_url=f"{base}/{PANEL}",
            require_admin=False,  # Q4: visible to all users; the services gate the edits (S1b)
        )
    except Exception:  # HA internals can change: the integration still loads (plan section 5)
        _LOGGER.warning("Card and panel registration failed", exc_info=True)


@callback
def async_unregister(hass: HomeAssistant) -> None:
    """Remove the card URL and the panel when no entry of the domain stays loaded."""
    data = hass.data.get(DATA)
    if not data or not data["active"] or hass.config_entries.async_loaded_entries(DOMAIN):
        return  # the entry that unloads is no longer LOADED here
    frontend.remove_extra_js_url(hass, f"{data['active']}/{CARD}")
    frontend.async_remove_panel(hass, PANEL_PATH, warn_if_unknown=False)
    data["active"] = None
