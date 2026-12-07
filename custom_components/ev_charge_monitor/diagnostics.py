"""Diagnostics: entry, subentries, detector states, recent sessions (redacted)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CONTRACT,
    CONF_NOTIFY_TARGET,
    CONF_PLUG_ENTITY,
    CONF_POWER_ENTITY,
    CONF_PRICE_ENTITY,
    CONF_SOC_ENTITY,
    CONF_STATUS_ENTITY,
    CONF_TRACKER_ENTITY,
    CONF_ZONE,
)
from .runtime import EvConfigEntry

# Privacy rule R7: no real entity ids, zone, location, tariff or vehicle names,
# coordinates, VIN or plate.
TO_REDACT = {
    CONF_TRACKER_ENTITY,
    CONF_POWER_ENTITY,
    CONF_STATUS_ENTITY,
    CONF_PLUG_ENTITY,
    CONF_SOC_ENTITY,
    CONF_ZONE,
    CONF_PRICE_ENTITY,
    CONF_NOTIFY_TARGET,
    CONF_CONTRACT,  # financial data stays in HA
    "name",
    "title",
    "latitude",
    "longitude",
    "gps_accuracy",
}
REDACTED = "**REDACTED**"


def _redact_ids(data: Any) -> Any:
    """Redact every key that contains ``vin`` or ``plate``, at any depth."""
    if isinstance(data, dict):
        return {
            k: REDACTED
            if isinstance(k, str) and ("vin" in k.lower() or "plate" in k.lower())
            else _redact_ids(v)
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [_redact_ids(v) for v in data]
    return data


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EvConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics."""
    store = entry.runtime_data.store
    data = async_redact_data(
        {
            "options": dict(entry.options),
            "subentries": [
                {
                    "type": s.subentry_type,
                    "id": s.subentry_id,
                    "title": REDACTED,  # B3: tariff and vehicle names can name places too
                    "data": dict(s.data),
                }
                for s in entry.subentries.values()
            ],
            "detectors": store.detectors,
            "sessions_count": len(store.sessions),
            # Plan 02, section 6: imported / manual sessions only as a count.
            "imported_sessions_count": len(store.sessions)
            - len(live := store.query(live_only=True)),
            "last_sessions": [s.to_dict() for s in live[-20:]],
            "meter_readings_count": len(store.meter_readings),
        },
        TO_REDACT,
    )
    return _redact_ids(data)
