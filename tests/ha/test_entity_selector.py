"""Entity selectors in the config flow."""

from __future__ import annotations

from custom_components.ev_charge_monitor.config_flow import _entity


def test_entity_selector_without_device_class() -> None:
    """No device class: the config has no device_class filter."""
    config = _entity("sensor").serialize()["selector"]["entity"]
    assert "device_class" not in config
    assert config["domain"] == ["sensor"]


def test_entity_selector_with_device_class() -> None:
    """A device class stays a filter."""
    config = _entity("sensor", "power").serialize()["selector"]["entity"]
    assert config["device_class"] == ["power"]
