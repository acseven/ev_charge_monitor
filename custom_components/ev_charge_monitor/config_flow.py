"""Config flow: one entry, subentries for vehicle, location and tariff."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector as sel

from .const import (
    CONF_ADVANCED,
    CONF_ALERT_MINUTES,
    CONF_ALERT_STEP_PCT,
    CONF_ALERTS,
    CONF_CABLE_AFTER_MIN,
    CONF_CHARGING_VALUES,
    CONF_CHECK_ABS_KWH,
    CONF_CHECK_BELOW_PCT,
    CONF_CHECK_PCT,
    CONF_CONTRACT,
    CONF_CONTRACT_END,
    CONF_CONTRACT_START,
    CONF_CONTRACT_START_KM,
    CONF_CYCLE,
    CONF_DIESEL_L_100KM,
    CONF_END_AFTER_MIN,
    CONF_EXCESS_PRICE,
    CONF_FUEL_PRICE,
    CONF_FUEL_PRICE_ENTITY,
    CONF_KM_LIMIT,
    CONF_KM_LIMIT_KIND,
    CONF_MERGE_GAP_MIN,
    CONF_METER,
    CONF_METER_DECIMALS,
    CONF_METER_INITIAL,
    CONF_METER_MODE,
    CONF_MIN_POWER_W,
    CONF_MIN_SESSION_KWH,
    CONF_NEW_PERIODS_FROM,
    CONF_NOTIFY_TARGET,
    CONF_ODOMETER_ENTITY,
    CONF_OTHER_PRICE,
    CONF_PERIODS,
    CONF_PLUG_CONNECTED,
    CONF_PLUG_DISCONNECTED,
    CONF_PLUG_ENTITY,
    CONF_POWER_ENTITY,
    CONF_PRICE,
    CONF_PRICE_ENTITY,
    CONF_REMIND_AFTER_H,
    CONF_REPAIRS,
    CONF_SAVINGS,
    CONF_SOC_ENTITY,
    CONF_START_CONFIRM_MIN,
    CONF_STATUS_ENTITY,
    CONF_TARGET_SOC,
    CONF_TARIFF,
    CONF_TARIFF_KIND,
    CONF_TIME_TO_FULL_ENTITY,
    CONF_TRACKER_ENTITY,
    CONF_UNDER_CREDIT,
    CONF_USABLE_CAPACITY,
    CONF_ZONE,
    DEFAULT_ALERT_MINUTES,
    DEFAULT_ALERT_STEP_PCT,
    DEFAULT_CABLE_AFTER_MIN,
    DEFAULT_CHARGING_STATUS_VALUES,
    DEFAULT_CHECK_BELOW_PCT,
    DEFAULT_CHECK_PCT,
    DEFAULT_DIESEL_L_100KM,
    DEFAULT_END_AFTER,
    DEFAULT_MERGE_GAP,
    DEFAULT_METER_DECIMALS,
    DEFAULT_MIN_POWER_W,
    DEFAULT_MIN_SESSION_KWH,
    DEFAULT_OTHER_PRICE,
    DEFAULT_PLUG_CONNECTED_VALUES,
    DEFAULT_PLUG_DISCONNECTED_VALUES,
    DEFAULT_REMIND_AFTER_H,
    DEFAULT_START_CONFIRM,
    DEFAULT_USABLE_CAPACITY_KWH,
    DOMAIN,
    METER_MANUAL,
    METER_NONE,
    PERIOD_PRICE,
    SUBENTRY_LOCATION,
    SUBENTRY_TARIFF,
    SUBENTRY_VEHICLE,
)
from .engine.contract import LimitKind
from .engine.tariffs import PERIODS_BY_KIND, Cycle, Period, TariffKind

TITLE = "EV Charge and Monitoring"


def _entity(domain: str | list[str], device_class: str | None = None) -> sel.EntitySelector:
    config: dict[str, Any] = {"domain": domain}
    if device_class is not None:
        config["device_class"] = device_class
    return sel.EntitySelector(sel.EntitySelectorConfig(**config))


def _number(step: float | str, unit: str, minimum: float = 0) -> sel.NumberSelector:
    return sel.NumberSelector(
        sel.NumberSelectorConfig(
            min=minimum, step=step, mode=sel.NumberSelectorMode.BOX, unit_of_measurement=unit
        )
    )


_CONTRACT_KEYS = (CONF_CONTRACT_START, CONF_CONTRACT_END, CONF_KM_LIMIT, CONF_CONTRACT_START_KM)


def _check_contract(user_input: dict[str, Any]) -> dict[str, str]:
    """A contract needs its four keys, an end after the start and the savings odometer."""
    contract = user_input.get(CONF_CONTRACT) or {}
    given = [contract.get(k) not in (None, "") for k in _CONTRACT_KEYS]
    if not any(given):
        return {}  # no contract
    if not all(given):
        return {"base": "contract_incomplete"}
    if contract[CONF_CONTRACT_END] <= contract[CONF_CONTRACT_START]:  # ISO dates
        return {"base": "contract_dates"}
    if not (user_input.get(CONF_SAVINGS) or {}).get(CONF_ODOMETER_ENTITY):
        return {"base": "contract_needs_odometer"}
    return {}


_VALUES = sel.TextSelector(sel.TextSelectorConfig(multiple=True))
_LISTS = {  # entity -> its value lists, asked in the "values" step
    CONF_STATUS_ENTITY: (CONF_CHARGING_VALUES,),
    CONF_PLUG_ENTITY: (CONF_PLUG_CONNECTED, CONF_PLUG_DISCONNECTED),
}
_BINARY = {  # pre-selected for a binary_sensor with no saved list
    CONF_CHARGING_VALUES: ["on"],
    CONF_PLUG_CONNECTED: ["on"],
    CONF_PLUG_DISCONNECTED: ["off"],
}


def _values(options: list[str] | None, current: list[str], saved: bool) -> sel.Selector:
    """The entity's own states to pick from, custom values allowed; free text without a list.

    A saved value always shows; a default shows unless the entity has it in another case.
    """
    if options is None:
        return _VALUES
    known = {o.casefold() for o in options}
    extra = current if saved else [v for v in current if v.casefold() not in known]
    return sel.SelectSelector(
        sel.SelectSelectorConfig(
            options=list(dict.fromkeys([*options, *extra])),
            multiple=True,
            custom_value=True,
            mode=sel.SelectSelectorMode.DROPDOWN,
        )
    )


class EvConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the single entry; vehicles, locations and tariffs are subentries."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm and create."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title=TITLE, data={})
        return self.async_show_form(step_id="user")

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Vehicle, location and tariff subentries."""
        return {
            SUBENTRY_VEHICLE: VehicleFlow,
            SUBENTRY_LOCATION: LocationFlow,
            SUBENTRY_TARIFF: TariffFlow,
        }

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EvOptionsFlow:
        """Entry options."""
        return EvOptionsFlow()


class _SubentryFlow(ConfigSubentryFlow):
    """Same form for add and reconfigure; the entry update listener reloads."""

    def _schema(self) -> vol.Schema:
        raise NotImplementedError

    def _defaults(self) -> dict[str, Any]:
        return {}

    def _validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        return {}

    def _stored(self, data: dict[str, Any]) -> dict[str, Any]:
        """Reconfigure pre-fill from the stored data (a hook for keys added later)."""
        return data

    def _notify_targets(self) -> list[str]:
        """Mobile app notify services (decision 2: push goes to one phone)."""
        services = self.hass.services.async_services_for_domain("notify")
        return sorted(s for s in services if s.startswith("mobile_app_"))

    def _check_target(self, section_data: dict[str, Any]) -> dict[str, str]:
        target = section_data.get(CONF_NOTIFY_TARGET)
        if target and target not in self._notify_targets():
            return {"base": "notify_target_unknown"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add."""
        errors: dict[str, str] = {}
        if user_input is not None and not (errors := self._validate(user_input)):
            return await self._done(user_input)
        schema = self.add_suggested_values_to_schema(
            self._schema(), user_input or self._defaults()
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit (same form, pre-filled)."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None and not (errors := self._validate(user_input)):
            return await self._done(user_input)
        values = user_input or {CONF_NAME: subentry.title, **self._stored(dict(subentry.data))}
        schema = self.add_suggested_values_to_schema(self._schema(), values)
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)

    async def _done(self, data: dict[str, Any]) -> SubentryFlowResult:
        """Create the subentry, or update it and abort (reconfigure)."""
        title = data.pop(CONF_NAME)
        if self.source != SOURCE_RECONFIGURE:
            return self.async_create_entry(title=title, data=data)
        return self.async_update_and_abort(
            self._get_entry(),
            self._get_reconfigure_subentry(),
            title=title,
            data=data,
            reason="reconfigure_successful",  # our strings, not HA's common one
        )


class VehicleFlow(_SubentryFlow):
    """Car entities and detection settings; then the status and plug values (R23).

    A form's selectors are fixed when it is shown, so the value lists come in a second step
    that knows the chosen entities and can offer their own states.
    """

    _data: dict[str, Any]

    def _saved(self) -> dict[str, list[str]]:
        """The value lists saved in the subentry (reconfigure only)."""
        data = self._get_reconfigure_subentry().data if self.source == SOURCE_RECONFIGURE else {}
        return {k: list(data[k]) for k in _BINARY if k in data}

    def _lists(self) -> dict[str, list[str]]:
        """The value lists now: saved ones on reconfigure, else the defaults."""
        defaults = self._defaults()
        return {k: defaults[k] for k in _BINARY} | self._saved()

    def _options(self, entity_id: str) -> list[str] | None:
        if entity_id.startswith("binary_sensor."):
            return ["on", "off"]
        state = self.hass.states.get(entity_id)
        options = state.attributes.get("options") if state else None  # an enum sensor
        return [str(o) for o in options] if isinstance(options, list) and options else None

    async def _done(self, data: dict[str, Any]) -> SubentryFlowResult:
        self._data = data | self._lists()  # an unset entity keeps its lists as they are
        if any(data.get(entity) for entity in _LISTS):
            return await self.async_step_values()
        return await super()._done(self._data)

    async def async_step_values(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """The values of the chosen status and plug entities."""
        shown = {  # list -> its entity
            key: self._data[entity]
            for entity, keys in _LISTS.items()
            if self._data.get(entity)
            for key in keys
        }
        if user_input is not None:
            data = {k: v for k, v in self._data.items() if k not in shown}  # cleared: default
            return await super()._done(data | user_input)
        saved = self._saved()
        suggested = dict(self._data)
        for key, entity_id in shown.items():
            if key not in saved and entity_id.startswith("binary_sensor."):
                suggested[key] = _BINARY[key]  # the text defaults never match on/off
        schema = vol.Schema(
            {
                vol.Optional(k): _values(self._options(e), self._data[k], k in saved)
                for k, e in shown.items()
            }
        )
        return self.async_show_form(
            step_id="values",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
        )

    def _defaults(self) -> dict[str, Any]:
        return {
            CONF_CHARGING_VALUES: list(DEFAULT_CHARGING_STATUS_VALUES),
            CONF_PLUG_CONNECTED: list(DEFAULT_PLUG_CONNECTED_VALUES),
            CONF_PLUG_DISCONNECTED: list(DEFAULT_PLUG_DISCONNECTED_VALUES),
            CONF_USABLE_CAPACITY: float(DEFAULT_USABLE_CAPACITY_KWH),
            CONF_ADVANCED: {
                CONF_MIN_POWER_W: float(DEFAULT_MIN_POWER_W),
                CONF_START_CONFIRM_MIN: DEFAULT_START_CONFIRM.total_seconds() / 60,
                CONF_END_AFTER_MIN: DEFAULT_END_AFTER.total_seconds() / 60,
                CONF_MERGE_GAP_MIN: DEFAULT_MERGE_GAP.total_seconds() / 60,
                CONF_MIN_SESSION_KWH: float(DEFAULT_MIN_SESSION_KWH),
            },
            CONF_SAVINGS: {CONF_DIESEL_L_100KM: DEFAULT_DIESEL_L_100KM},
            CONF_ALERTS: {
                CONF_ALERT_MINUTES: DEFAULT_ALERT_MINUTES,
                CONF_CABLE_AFTER_MIN: DEFAULT_CABLE_AFTER_MIN,
            },
            CONF_CONTRACT: {
                CONF_KM_LIMIT_KIND: LimitKind.ANNUAL.value,
                CONF_ALERT_STEP_PCT: DEFAULT_ALERT_STEP_PCT,
            },
        }

    def _stored(self, data: dict[str, Any]) -> dict[str, Any]:
        """A vehicle saved before an optional section: the section defaults."""
        defaults = self._defaults()
        return {k: defaults[k] for k in (CONF_SAVINGS, CONF_ALERTS, CONF_CONTRACT)} | data

    def _validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        return self._check_target(user_input.get(CONF_ALERTS, {})) or _check_contract(user_input)

    def _schema(self) -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(CONF_NAME): sel.TextSelector(),
                vol.Required(CONF_POWER_ENTITY): _entity("sensor", "power"),
                vol.Optional(CONF_STATUS_ENTITY): _entity(["sensor", "binary_sensor"]),
                vol.Optional(CONF_PLUG_ENTITY): _entity(["sensor", "binary_sensor"]),
                vol.Optional(CONF_SOC_ENTITY): _entity("sensor", "battery"),
                vol.Optional(CONF_TRACKER_ENTITY): _entity(["device_tracker", "person"]),
                vol.Optional(CONF_USABLE_CAPACITY): _number(0.1, "kWh", 1),
                vol.Required(CONF_ADVANCED): section(
                    vol.Schema(
                        {
                            vol.Optional(CONF_MIN_POWER_W): _number(1, "W"),
                            vol.Optional(CONF_START_CONFIRM_MIN): _number(1, "min"),
                            vol.Optional(CONF_END_AFTER_MIN): _number(1, "min"),
                            vol.Optional(CONF_MERGE_GAP_MIN): _number(1, "min"),
                            vol.Optional(CONF_MIN_SESSION_KWH): _number(0.1, "kWh"),
                        }
                    ),
                    {"collapsed": True},
                ),
                vol.Optional(CONF_SAVINGS): section(  # absent: no savings settings
                    vol.Schema(
                        {
                            vol.Optional(CONF_DIESEL_L_100KM): _number(0.1, "L/100 km"),
                            vol.Optional(CONF_FUEL_PRICE): _number(0.001, "EUR/L"),
                            vol.Optional(CONF_FUEL_PRICE_ENTITY): _entity(
                                ["sensor", "input_number", "number"]
                            ),
                            vol.Optional(CONF_ODOMETER_ENTITY): _entity("sensor"),
                        }
                    ),
                    {"collapsed": True},
                ),
                vol.Optional(CONF_CONTRACT): section(  # km limit (R4); empty: no contract
                    vol.Schema(
                        {
                            vol.Optional(CONF_CONTRACT_START): sel.DateSelector(),
                            vol.Optional(CONF_CONTRACT_END): sel.DateSelector(),
                            vol.Optional(CONF_KM_LIMIT_KIND): sel.SelectSelector(
                                sel.SelectSelectorConfig(
                                    options=[k.value for k in LimitKind],
                                    translation_key=CONF_KM_LIMIT_KIND,
                                )
                            ),
                            vol.Optional(CONF_KM_LIMIT): _number(1, "km", 1),
                            vol.Optional(CONF_CONTRACT_START_KM): _number(1, "km"),
                            vol.Optional(CONF_EXCESS_PRICE): _number(0.001, "EUR/km"),
                            vol.Optional(CONF_UNDER_CREDIT): _number(0.001, "EUR/km"),
                            vol.Optional(CONF_ALERT_STEP_PCT): _number(1, "%"),
                        }
                    ),
                    {"collapsed": True},
                ),
                vol.Optional(CONF_ALERTS): section(  # absent: ETA to 100 %, no alerts
                    vol.Schema(
                        {
                            vol.Optional(CONF_TARGET_SOC): sel.NumberSelector(
                                sel.NumberSelectorConfig(
                                    min=1,
                                    max=100,
                                    step=1,
                                    mode=sel.NumberSelectorMode.BOX,
                                    unit_of_measurement="%",
                                )
                            ),
                            vol.Optional(CONF_TIME_TO_FULL_ENTITY): _entity("sensor"),
                            vol.Optional(CONF_NOTIFY_TARGET): sel.SelectSelector(
                                sel.SelectSelectorConfig(options=self._notify_targets())
                            ),
                            vol.Optional(CONF_ALERT_MINUTES): _number(1, "min"),
                            vol.Optional(CONF_CABLE_AFTER_MIN): _number(1, "min"),
                        }
                    ),
                    {"collapsed": True},
                ),
            }
        )


class LocationFlow(_SubentryFlow):
    """A zone, its tariff and, optionally, its own meter read by hand."""

    def _defaults(self) -> dict[str, Any]:
        return {
            CONF_METER_MODE: METER_NONE,
            CONF_METER: {
                CONF_METER_DECIMALS: DEFAULT_METER_DECIMALS,
                CONF_CHECK_PCT: DEFAULT_CHECK_PCT,
                CONF_CHECK_BELOW_PCT: DEFAULT_CHECK_BELOW_PCT,
                CONF_REMIND_AFTER_H: DEFAULT_REMIND_AFTER_H,
                CONF_REPAIRS: False,
            },
        }

    def _stored(self, data: dict[str, Any]) -> dict[str, Any]:
        # Locations saved before the "below" option: pre-fill its default (3 %).
        meter = {CONF_CHECK_BELOW_PCT: DEFAULT_CHECK_BELOW_PCT, **data.get(CONF_METER, {})}
        return data | {CONF_METER: meter}

    def _schema(self) -> vol.Schema:
        tariffs = [
            sel.SelectOptionDict(value=sid, label=sub.title)
            for sid, sub in self._get_entry().subentries.items()
            if sub.subentry_type == SUBENTRY_TARIFF
        ]
        return vol.Schema(
            {
                vol.Required(CONF_NAME): sel.TextSelector(),
                vol.Required(CONF_ZONE): _entity("zone"),
                vol.Required(CONF_TARIFF): sel.SelectSelector(
                    sel.SelectSelectorConfig(options=tariffs)
                ),
                vol.Required(CONF_METER_MODE): sel.SelectSelector(
                    sel.SelectSelectorConfig(
                        options=[METER_NONE, METER_MANUAL], translation_key=CONF_METER_MODE
                    )
                ),
                vol.Required(CONF_METER): section(
                    vol.Schema(
                        {
                            vol.Optional(CONF_METER_DECIMALS): sel.NumberSelector(
                                sel.NumberSelectorConfig(min=0, max=3, step=1)
                            ),
                            vol.Optional(CONF_METER_INITIAL): _number("any", "kWh"),
                            vol.Optional(CONF_NOTIFY_TARGET): sel.SelectSelector(
                                sel.SelectSelectorConfig(options=self._notify_targets())
                            ),
                            vol.Optional(CONF_CHECK_PCT): _number(1, "%"),
                            vol.Optional(CONF_CHECK_ABS_KWH): _number("any", "kWh"),
                            vol.Optional(CONF_CHECK_BELOW_PCT): sel.NumberSelector(
                                sel.NumberSelectorConfig(
                                    min=0,
                                    max=50,  # above 50 % the check means nothing
                                    step=0.1,
                                    mode=sel.NumberSelectorMode.BOX,
                                    unit_of_measurement="%",
                                )
                            ),
                            vol.Optional(CONF_REMIND_AFTER_H): _number(1, "h", 1),
                            vol.Optional(CONF_REPAIRS): sel.BooleanSelector(),
                        }
                    ),
                    {"collapsed": True},
                ),
            }
        )

    def _validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        return self._check_target(user_input.get(CONF_METER, {}))

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add; needs a tariff first."""
        if not any(
            s.subentry_type == SUBENTRY_TARIFF for s in self._get_entry().subentries.values()
        ):
            return self.async_abort(reason="no_tariff")
        return await super().async_step_user(user_input)


class TariffFlow(_SubentryFlow):
    """Simple (fixed price or a price entity), bi- or tri-hourly (a fixed price per ERSE period)."""

    def _stored(self, data: dict[str, Any]) -> dict[str, Any]:
        """A tariff saved before R35 is simple."""
        return {CONF_TARIFF_KIND: TariffKind.SIMPLE.value} | data

    def _schema(self) -> vol.Schema:
        def select(key: str, options: list[str]) -> sel.SelectSelector:
            return sel.SelectSelector(
                sel.SelectSelectorConfig(options=options, translation_key=key)
            )

        prices = [PERIOD_PRICE.format(p.value) for p in Period if p is not Period.NORMAL]
        return vol.Schema(
            {
                vol.Required(CONF_NAME): sel.TextSelector(),
                vol.Required(CONF_TARIFF_KIND, default=TariffKind.SIMPLE.value): select(
                    CONF_TARIFF_KIND, [k.value for k in TariffKind]
                ),
                vol.Optional(CONF_PRICE): _number("any", "€/kWh"),
                vol.Optional(CONF_PRICE_ENTITY): _entity(["sensor", "input_number"]),
                vol.Optional(CONF_PERIODS): section(
                    vol.Schema(
                        {
                            vol.Required(CONF_CYCLE, default=Cycle.DAILY.value): select(
                                CONF_CYCLE, [c.value for c in Cycle]
                            ),
                            **{vol.Optional(k): _number("any", "€/kWh") for k in prices},
                            vol.Optional(CONF_NEW_PERIODS_FROM): sel.DateSelector(),
                        }
                    ),
                    {"collapsed": True},
                ),
            }
        )

    def _validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        kind = TariffKind(user_input.get(CONF_TARIFF_KIND, TariffKind.SIMPLE))
        simple = (CONF_PRICE in user_input, CONF_PRICE_ENTITY in user_input)
        if kind is TariffKind.SIMPLE:
            return {} if sum(simple) == 1 else {"base": "price_one_of"}
        periods = user_input.get(CONF_PERIODS) or {}
        given = {p for p in Period if periods.get(PERIOD_PRICE.format(p.value)) is not None}
        if any(simple) or given != set(PERIODS_BY_KIND[kind]):
            return {"base": "period_prices"}
        return {}

    async def _done(self, data: dict[str, Any]) -> SubentryFlowResult:
        if data.get(CONF_TARIFF_KIND, TariffKind.SIMPLE) == TariffKind.SIMPLE:
            data.pop(CONF_PERIODS, None)  # the section is for bi / tri only
        return await super()._done(data)


class EvOptionsFlow(OptionsFlow):
    """Price of the implicit 'other / public' location."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Single step."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema({vol.Required(CONF_OTHER_PRICE): _number("any", "€/kWh")})
        values = {CONF_OTHER_PRICE: DEFAULT_OTHER_PRICE, **self.config_entry.options}
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(schema, values)
        )
