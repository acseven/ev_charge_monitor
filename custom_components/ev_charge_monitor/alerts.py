"""Charge ETA and charge alerts of one vehicle (plan 01, slice 3), on top of ``engine/eta.py``.

Alerts go to the vehicle's notify target only (decision 2); without one, only the ETA sensor.
They are checked at each sample and at each 60 s tick, so an alert can be up to a minute late.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ALERT_MINUTES,
    CONF_ALERTS,
    CONF_CABLE_AFTER_MIN,
    CONF_NOTIFY_TARGET,
    CONF_TARGET_SOC,
    CONF_TIME_TO_FULL_ENTITY,
    DEFAULT_ALERT_MINUTES,
    DEFAULT_CABLE_AFTER_MIN,
    DOMAIN,
    LOCATION_OTHER,
)
from .engine.detector import DetectorEvent, EventKind, Phase, PlugState, SessionDetector
from .engine.eta import (
    Alert,
    AlertConfig,
    AlertKind,
    AlertScheduler,
    ChargeSnapshot,
    EtaResult,
    EtaSource,
    alert_minutes,
    estimate_eta,
)

_LOGGER = logging.getLogger(__name__)
_TO_MINUTES = {"s": 1 / 60, "min": 1, "h": 60, "d": 1440}

# Texts in code (en + pt), as in meter.py.
_TEXT = {
    "en": {
        AlertKind.MINUTES_BEFORE: ("Charge almost done", "{car}: about {minutes} min left."),
        AlertKind.TARGET_REACHED: ("Target reached", "{car}: battery at {soc} %."),
        AlertKind.STOPPED_EARLY: (
            "Charging stopped",
            "{car}: charging stopped at {soc} %, below the target of {target} %.",
        ),
        AlertKind.CABLE_STILL_CONNECTED: (
            "Cable still connected",
            "{car}: charging ended {minutes} min ago and the cable is still connected.",
        ),
    },
    "pt": {
        AlertKind.MINUTES_BEFORE: ("Carga quase pronta", "{car}: faltam cerca de {minutes} min."),
        AlertKind.TARGET_REACHED: ("Objetivo atingido", "{car}: bateria a {soc} %."),
        AlertKind.STOPPED_EARLY: (
            "Carregamento parou",
            "{car}: o carregamento parou a {soc} %, abaixo do objetivo de {target} %.",
        ),
        AlertKind.CABLE_STILL_CONNECTED: (
            "Cabo ainda ligado",
            "{car}: o carregamento acabou há {minutes} min e o cabo continua ligado.",
        ),
    },
}


class ChargeAlerts:
    """ETA to the target SoC and the alerts of one vehicle; state saved with the detector."""

    def __init__(
        self,
        hass: HomeAssistant,
        vehicle_id: str,
        name: str,
        data: dict[str, Any],
        saved: dict[str, Any] | None,
    ) -> None:
        self.hass = hass
        self.vehicle_id = vehicle_id
        self.name = name
        cfg = data.get(CONF_ALERTS) or {}
        target = cfg.get(CONF_TARGET_SOC)
        self.target_soc: float | None = None if target is None else float(target)
        self.notify_target: str | None = cfg.get(CONF_NOTIFY_TARGET) or None
        self.time_to_full_entity: str | None = cfg.get(CONF_TIME_TO_FULL_ENTITY) or None
        config = AlertConfig(
            minutes_before=alert_minutes([cfg.get(CONF_ALERT_MINUTES, DEFAULT_ALERT_MINUTES)]),
            target_soc=self.target_soc,
            # Without a target the car's own limit ends the charge: that is not "early".
            stopped_early=self.target_soc is not None,
            cable_connected_after_min=int(cfg.get(CONF_CABLE_AFTER_MIN, DEFAULT_CABLE_AFTER_MIN))
            or None,
        )
        saved = saved or {}
        self.scheduler = AlertScheduler.from_dict(saved, config)
        ended = saved.get("ended")
        # End of the last session and whether it was public, until the cable is out.
        self._ended: tuple[datetime, bool] | None = (
            (datetime.fromisoformat(ended), bool(saved.get("public"))) if ended else None
        )
        self._warned_target = False

    def to_dict(self) -> dict[str, Any]:
        """State for the Store (fired alerts, last end while the cable is in)."""
        ended = self._ended
        return self.scheduler.to_dict() | {
            "ended": None if ended is None else ended[0].isoformat(),
            "public": bool(ended and ended[1]),
        }

    # ------------------------------------------------------------------ ETA
    def eta(self, detector: SessionDetector, now: datetime) -> EtaResult | None:
        """ETA to the target SoC (100 % without one) while charging; None if not computable."""
        if not detector.is_charging:
            return None
        car_full_at, car_minutes = self._car_eta()
        power = detector.power_kw
        capacity = detector.config.usable_capacity_kwh
        kwargs = {} if capacity is None else {"usable_capacity_kwh": float(capacity)}
        # shortcut: the car's time is taken as the time to our target (the car's own limit is
        # not read); right when no target is set or it equals the car's limit.
        return estimate_eta(
            now,
            soc=detector.soc,
            target_soc=100.0 if self.target_soc is None else self.target_soc,
            power_kw=None if power is None else float(power),
            car_full_at=car_full_at,
            car_minutes_to_full=car_minutes,
            **kwargs,
        )

    def _car_eta(self) -> tuple[datetime | None, float | None]:
        """The car's own ETA: a timestamp, or a remaining time (s, min, h or d)."""
        entity_id = self.time_to_full_entity
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None, None
        try:
            value = float(state.state)
        except ValueError:
            at = dt_util.parse_datetime(state.state)
            if at is not None and at.tzinfo is None:
                at = at.replace(tzinfo=dt_util.get_default_time_zone())
            return at, None
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or "min"
        return None, value * _TO_MINUTES.get(unit, 1)

    # ------------------------------------------------------------------ alerts
    def update(
        self,
        detector: SessionDetector,
        events: list[DetectorEvent],
        location_id: str | None,
        now: datetime,
    ) -> None:
        """After each sample or tick: follow the session, then send the alerts that are due."""
        for event in events:
            if event.kind is EventKind.STARTED:
                self.scheduler.reset()
                self._ended = None
            elif event.kind is EventKind.ENDED and event.session.end is not None:
                self._ended = (event.session.end, event.session.location_id == LOCATION_OTHER)
        if detector.plug_state is not PlugState.CONNECTED:
            self._ended = None
        active = detector.phase in (Phase.CHARGING, Phase.STOPPING, Phase.PAUSED)
        if not self.notify_target or (not active and self._ended is None):
            return
        eta = self.eta(detector, now)
        if active:
            # PAUSED, not STOPPING: a short dip in power is not a stop.
            stopped = detector.stopped_at if detector.phase is Phase.PAUSED else None
            public = location_id == LOCATION_OTHER
        else:
            assert self._ended is not None
            stopped, public = self._ended
        snap = ChargeSnapshot(
            now=now,
            charging=detector.is_charging,
            soc=detector.soc,
            # At the target already: "target reached", not "0 min left".
            eta=None if eta is None or eta.source is EtaSource.REACHED else eta.eta,
            plug_connected=detector.plug_state is PlugState.CONNECTED,
            stopped_at=stopped,
            is_public=public,
        )
        for alert in self.scheduler.evaluate(snap):
            self._send(alert, detector.soc, eta)

    def _send(self, alert: Alert, soc: float | None, eta: EtaResult | None) -> None:
        title, message = _TEXT[self.language][alert.kind]
        minutes = round(eta.minutes) if alert.kind is AlertKind.MINUTES_BEFORE and eta else None
        text = message.format(
            car=self.name,
            minutes=minutes if minutes is not None else alert.minutes,
            soc="?" if soc is None else f"{soc:.0f}",
            target=f"{self.target_soc or 100:.0f}",
        )
        self.notify(title, text, "charge")

    @property
    def language(self) -> str:
        """``pt`` or ``en`` for the texts in code."""
        return "pt" if (self.hass.config.language or "").startswith("pt") else "en"

    def notify(self, title: str, message: str, tag: str) -> bool:
        """Push to the vehicle's notify target; each push of one ``tag`` replaces the last.

        False: no target, or its notify service is not there (nothing sent).
        """
        if not self.notify_target or not self._target_ok():
            return False
        data = {
            "title": title,
            "message": message,
            "data": {"tag": f"evcm_{self.vehicle_id[:12]}_{tag}"},
        }

        async def call() -> None:
            try:
                await self.hass.services.async_call("notify", str(self.notify_target), data)
            except HomeAssistantError as err:
                # Id and class only: the title and the error text can hold personal data.
                _LOGGER.warning("Vehicle %s: alert failed: %s", self.vehicle_id, type(err).__name__)

        self.hass.async_create_task(call(), f"{DOMAIN} charge alert")
        return True

    def _target_ok(self) -> bool:
        if self.hass.services.has_service("notify", str(self.notify_target)):
            return True
        if not self._warned_target:
            _LOGGER.warning("Vehicle %s: notify target not found", self.vehicle_id)
            self._warned_target = True
        return False
