"""Every translation key used in code exists in en.json and pt.json, with the same keys."""

from __future__ import annotations

import json
from pathlib import Path

from custom_components.ev_charge_monitor.sensor import SENSORS, SOURCE_STATES

ROOT = Path(__file__).parents[2] / "custom_components" / "ev_charge_monitor" / "translations"


def _keys(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _keys(v, f"{prefix}{k}.")
    else:
        yield prefix.rstrip(".")


def test_translations() -> None:
    """Sensor names and enum states are translated; pt has the same keys as en."""
    en = json.loads((ROOT / "en.json").read_text())
    pt = json.loads((ROOT / "pt.json").read_text())
    assert set(_keys(en)) == set(_keys(pt))
    sensors = en["entity"]["sensor"]
    for d in SENSORS:
        assert "name" in sensors[d.translation_key]
    assert set(sensors["source_status"]["state"]) == set(SOURCE_STATES)
