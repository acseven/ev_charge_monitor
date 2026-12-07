"""Constants for EV Charge and Monitoring."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Final

DOMAIN: Final = "ev_charge_monitor"

# Session detection defaults (see engine/detector.py).
DEFAULT_CHARGING_STATUS_VALUES: Final = ("Charging",)
DEFAULT_PLUG_CONNECTED_VALUES: Final = ("Connected",)
DEFAULT_PLUG_DISCONNECTED_VALUES: Final = ("Disconnected",)
DEFAULT_MIN_POWER_W: Final = Decimal(200)
DEFAULT_START_CONFIRM: Final = timedelta(seconds=60)
DEFAULT_END_AFTER: Final = timedelta(minutes=3)
DEFAULT_MERGE_GAP: Final = timedelta(minutes=15)
DEFAULT_MIN_SESSION_KWH: Final = Decimal("0.2")

# Energy integration defaults (see engine/integrator.py).
DEFAULT_MAX_GAP: Final = timedelta(minutes=10)
DEFAULT_MAX_SUB_INTERVAL: Final = timedelta(seconds=60)

# Battery defaults: 82 kWh gross, ~79 kWh usable (configurable per vehicle).
DEFAULT_GROSS_CAPACITY_KWH: Final = Decimal(82)
DEFAULT_USABLE_CAPACITY_KWH: Final = Decimal(79)

# Portugal: VAT by region and electricity excise duty (IEC).
VAT_PT_MAINLAND: Final = Decimal(23)
VAT_PT_MADEIRA: Final = Decimal(22)
VAT_PT_AZORES: Final = Decimal(18)
# IEC: 0.001 EUR/kWh is stated by supplier sites only; not verified from an official source
# (AT / Diário da República / ERSE).
DEFAULT_IEC_PER_KWH: Final = Decimal("0.001")

DEFAULT_TIMEZONE: Final = "Europe/Lisbon"

# Subentry types and implicit locations.
SUBENTRY_VEHICLE: Final = "vehicle"
SUBENTRY_LOCATION: Final = "location"
SUBENTRY_TARIFF: Final = "tariff"
LOCATION_OTHER: Final = "other"
LOCATION_UNKNOWN: Final = "unknown"

# Vehicle subentry data.
CONF_POWER_ENTITY: Final = "power_entity"
CONF_STATUS_ENTITY: Final = "status_entity"
CONF_CHARGING_VALUES: Final = "charging_values"
CONF_PLUG_ENTITY: Final = "plug_entity"
CONF_PLUG_CONNECTED: Final = "plug_connected_values"
CONF_PLUG_DISCONNECTED: Final = "plug_disconnected_values"
CONF_SOC_ENTITY: Final = "soc_entity"
CONF_TRACKER_ENTITY: Final = "tracker_entity"
CONF_USABLE_CAPACITY: Final = "usable_capacity_kwh"
CONF_ADVANCED: Final = "advanced"
CONF_MIN_POWER_W: Final = "min_power_w"
CONF_START_CONFIRM_MIN: Final = "start_confirm_min"
CONF_END_AFTER_MIN: Final = "end_after_min"
CONF_MERGE_GAP_MIN: Final = "merge_gap_min"
CONF_MIN_SESSION_KWH: Final = "min_session_kwh"
CONF_SAVINGS: Final = "savings"  # section: savings vs a diesel car (all optional)
CONF_DIESEL_L_100KM: Final = "diesel_l_100km"
CONF_FUEL_PRICE: Final = "fuel_price"
CONF_FUEL_PRICE_ENTITY: Final = "fuel_price_entity"
CONF_ODOMETER_ENTITY: Final = "odometer_entity"
DEFAULT_DIESEL_L_100KM: Final = 5.5
CONF_ALERTS: Final = "alerts"  # section: charge ETA and alerts (plan 01, slice 3)
CONF_TARGET_SOC: Final = "target_soc"
CONF_TIME_TO_FULL_ENTITY: Final = "time_to_full_entity"
CONF_ALERT_MINUTES: Final = "alert_minutes"  # minutes before the ETA; 0: off
CONF_CABLE_AFTER_MIN: Final = "cable_after_min"  # 0: off
DEFAULT_ALERT_MINUTES: Final = 15
DEFAULT_CABLE_AFTER_MIN: Final = 15
CONF_CONTRACT: Final = "contract"  # section: km limit of a leasing / renting contract (R4)
CONF_CONTRACT_START: Final = "contract_start"
CONF_CONTRACT_END: Final = "contract_end"
CONF_KM_LIMIT_KIND: Final = "km_limit_kind"  # annual / total (engine.contract.LimitKind)
CONF_KM_LIMIT: Final = "km_limit"
CONF_CONTRACT_START_KM: Final = "contract_start_km"
CONF_EXCESS_PRICE: Final = "excess_price"
CONF_UNDER_CREDIT: Final = "under_credit"
CONF_ALERT_STEP_PCT: Final = "alert_step_pct"
DEFAULT_ALERT_STEP_PCT: Final = 10

# Location subentry data.
CONF_ZONE: Final = "zone"
CONF_TARIFF: Final = "tariff"
CONF_METER_MODE: Final = "meter_mode"
CONF_METER: Final = "meter"  # form section of the meter options
METER_NONE: Final = "none"
METER_MANUAL: Final = "manual"
CONF_METER_DECIMALS: Final = "meter_decimals"
DEFAULT_METER_DECIMALS: Final = 1
CONF_METER_INITIAL: Final = "meter_initial_kwh"
CONF_NOTIFY_TARGET: Final = "notify_target"  # a notify.mobile_app_* service name (decision 2)
CONF_CHECK_PCT: Final = "check_pct"
DEFAULT_CHECK_PCT: Final = 20
CONF_CHECK_ABS_KWH: Final = "check_abs_kwh"
CONF_CHECK_BELOW_PCT: Final = "check_below_pct"  # allowed meter below car (%)
DEFAULT_CHECK_BELOW_PCT: Final = 3
CONF_REMIND_AFTER_H: Final = "remind_after_h"
DEFAULT_REMIND_AFTER_H: Final = 12
CONF_REPAIRS: Final = "repairs_issue"

# Tariff subentry data. No ``tariff_kind`` (saved before R35): simple.
CONF_TARIFF_KIND: Final = "tariff_kind"  # simple / bi / tri (engine TariffKind)
CONF_PRICE: Final = "price_per_kwh"  # simple only
CONF_PRICE_ENTITY: Final = "price_entity"  # simple only
CONF_PERIODS: Final = "periods"  # section: bi / tri only
CONF_CYCLE: Final = "cycle"  # daily / weekly (engine Cycle)
PERIOD_PRICE: Final = "price_{}"  # price_vazio, price_fora_vazio, price_cheias, price_ponta
CONF_NEW_PERIODS_FROM: Final = "new_periods_from"  # ISO date; empty: old ERSE periods
NEW_PERIODS_REMIND_FROM: Final = date(2027, 7, 1)  # first day a BTN meter can switch
ISSUE_NEW_PERIODS: Final = "new_periods_date_missing"

# Entry options.
CONF_OTHER_PRICE: Final = "other_price_per_kwh"
DEFAULT_OTHER_PRICE: Final = 0.45

STORE_VERSION: Final = 1
STORE_MINOR_VERSION: Final = 1
