"""Frontend serving and registration (plan v0.3, S3). The frontend is faked (no hass_frontend)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL, DATA_PANELS, UrlManager
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.frontend import CARD, PANEL, PANEL_PATH, panel_title

from .conftest import make_entry, set_car

JS_FILES = {CARD, PANEL, "shared.js", "strings.js"}


@pytest.fixture
def web(hass: HomeAssistant) -> Mock:
    """The parts of http and frontend that registration uses."""
    hass.config.components.add("frontend")
    hass.data[DATA_EXTRA_MODULE_URL] = UrlManager(lambda *_: None, [])
    hass.http = Mock(async_register_static_paths=AsyncMock())
    return hass.http


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_register_once_and_remove_after_last_unload(hass: HomeAssistant, zone, web) -> None:
    set_car(hass, power=0, status="Idle", soc=50)
    version = (await async_get_integration(hass, DOMAIN)).version
    base = f"/{DOMAIN}/{version}"
    first = make_entry()
    second = MockConfigEntry(domain=DOMAIN, title="Second", data={}, options={})
    await _setup(hass, first)
    await _setup(hass, second)

    web.async_register_static_paths.assert_awaited_once()
    configs = web.async_register_static_paths.await_args.args[0]
    served = {c.url_path: Path(c.path) for c in configs}
    assert set(served) == {f"{base}/{name}" for name in JS_FILES}
    assert all(path.is_file() and path.suffix == ".js" for path in served.values())
    assert f"{base}/__init__.py" not in served  # static paths have no auth: no Python served
    assert not any(url == base or "__pycache__" in url for url in served)
    assert hass.data[DATA_EXTRA_MODULE_URL].urls == {f"{base}/{CARD}"}
    panel = hass.data[DATA_PANELS][PANEL_PATH]
    assert panel.require_admin is False
    assert panel.config["_panel_custom"]["module_url"] == f"{base}/{PANEL}"
    assert panel.sidebar_title == "Charging"  # the test instance speaks en

    await hass.config_entries.async_unload(first.entry_id)
    assert PANEL_PATH in hass.data[DATA_PANELS]  # the second entry still uses it

    await hass.config_entries.async_unload(second.entry_id)
    assert PANEL_PATH not in hass.data[DATA_PANELS]
    assert not hass.data[DATA_EXTRA_MODULE_URL].urls

    await hass.config_entries.async_setup(first.entry_id)  # reload: no second static route
    await hass.async_block_till_done()
    web.async_register_static_paths.assert_awaited_once()
    assert PANEL_PATH in hass.data[DATA_PANELS]


async def test_nothing_without_frontend(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert "frontend" not in hass.config.components
    assert PANEL_PATH not in hass.data.get(DATA_PANELS, {})
    assert DATA_EXTRA_MODULE_URL not in hass.data


async def test_failure_keeps_the_integration(hass: HomeAssistant, zone, web) -> None:
    web.async_register_static_paths.side_effect = RuntimeError("route")
    set_car(hass, power=0, status="Idle", soc=50)
    entry = make_entry()
    await _setup(hass, entry)
    assert PANEL_PATH not in hass.data.get(DATA_PANELS, {})


@pytest.mark.parametrize(
    ("language", "title"),
    [("pt", "Carregamentos"), ("pt-BR", "Carregamentos"), ("en", "Charging"), ("de", "Charging")],
)
def test_panel_title_follows_the_ha_language(language: str, title: str) -> None:
    """Q3: Portuguese gives Carregamentos, any other language Charging."""
    assert panel_title(language) == title


async def test_panel_registered_with_the_ha_language(hass: HomeAssistant, zone, web) -> None:
    hass.config.language = "pt"
    set_car(hass, power=0, status="Idle", soc=50)
    await _setup(hass, make_entry())
    assert hass.data[DATA_PANELS][PANEL_PATH].sidebar_title == "Carregamentos"
