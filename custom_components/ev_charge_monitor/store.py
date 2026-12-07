"""Persistent state of one config entry (Store schema v1)."""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, STORE_MINOR_VERSION, STORE_VERSION
from .engine.meter import MeterMark, MeterReading, ReadingKind
from .engine.models import Session, SessionFlag, dec_from_str, dec_to_str, to_utc

SAVE_DELAY = 10  # seconds


@dataclass(slots=True)
class StoredSession:
    """A finished session and the facts needed to show it later."""

    vehicle_id: str
    session: Session
    price_per_kwh: Decimal | None = None
    meter_mark: MeterMark = MeterMark.NONE
    reminded: bool = False  # "final reading missing" reminder sent
    hours: dict[str, str] | None = None  # kWh per UTC hour (plan 02, 6.1); None: not split

    def to_dict(self) -> dict[str, Any]:
        """Serialize. Reading ids are not copied here: readings point to the session."""
        return (
            self.session.to_dict()
            | {
                "vehicle_id": self.vehicle_id,
                "price_per_kwh": dec_to_str(self.price_per_kwh),
                "meter": {"mark": self.meter_mark.value, "reminded": self.reminded},
            }
            | ({} if self.hours is None else {"hours": self.hours})
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StoredSession:
        """Deserialize."""
        return cls(
            vehicle_id=data["vehicle_id"],
            session=Session.from_dict(data),
            price_per_kwh=dec_from_str(data.get("price_per_kwh")),
            meter_mark=MeterMark(data.get("meter", {}).get("mark", MeterMark.NONE)),
            reminded=data.get("meter", {}).get("reminded", False),
            hours=data.get("hours"),
        )


class EvStore:
    """Sessions, detector states and (slice 2) meter readings of one entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, STORE_VERSION, f"{DOMAIN}.{entry_id}", minor_version=STORE_MINOR_VERSION
        )
        self.sessions: list[StoredSession] = []
        self.detectors: dict[str, dict[str, Any]] = {}
        self.meter_readings: list[MeterReading] = []
        self.notifications: dict[str, dict[str, Any]] = {}
        self.meter_since: dict[str, str] = {}  # location id -> when meter mode was turned on
        self.statistics: set[str] = set()  # every statistic id written (cleared at entry removal)
        self.savings: dict[str, dict[str, Any]] = {}  # vehicle id -> savings inputs per hour
        self.contracts: dict[str, dict[str, Any]] = {}  # vehicle id -> km limit anchors

    async def async_load(self) -> None:
        """Load from disk (empty on first run)."""
        data = await self._store.async_load() or {}
        self.sessions = [StoredSession.from_dict(s) for s in data.get("sessions", [])]
        self.detectors = data.get("detectors", {})
        self.meter_readings = [MeterReading.from_dict(r) for r in data.get("meter_readings", [])]
        self.notifications = data.get("notifications", {})
        self.meter_since = data.get("meter_since", {})
        self.statistics = set(data.get("statistics", []))
        self.savings = data.get("savings", {})
        self.contracts = data.get("contracts", {})

    def _data(self) -> dict[str, Any]:
        return {
            "sessions": [s.to_dict() for s in self.sessions],
            "detectors": self.detectors,
            "meter_readings": [r.to_dict() for r in self.meter_readings],
            "notifications": self.notifications,
            "meter_since": self.meter_since,
            "statistics": sorted(self.statistics),
            "savings": self.savings,
            "contracts": self.contracts,
        }

    def schedule_save(self) -> None:
        """Save soon (coalesces bursts of updates)."""
        self._store.async_delay_save(self._data, SAVE_DELAY)

    async def async_save(self) -> None:
        """Save now."""
        await self._store.async_save(self._data())

    async def async_remove(self) -> None:
        """Delete the file (entry removed)."""
        await self._store.async_remove()

    def add_session(self, record: StoredSession, *, save: bool = True) -> None:
        """Insert a finished session in start order; schedule a save unless ``save`` is False."""
        bisect.insort(self.sessions, record, key=lambda r: to_utc(r.session.start))
        if save:
            self.schedule_save()

    async def async_add_session_now(self, record: StoredSession) -> None:
        """Add a session and save now (manual sessions: the action returns after the write)."""
        self.add_session(record, save=False)
        await self.async_save()

    def query(
        self,
        *,
        vehicle_id: str | None = None,
        location_ids: set[str] | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        live_only: bool = False,
    ) -> list[StoredSession]:
        """Sessions that match all given filters (``start <= session.start < end``).

        ``live_only`` skips imported and manual sessions (plan 02, section 6: entities).
        """
        # ponytail: linear scan; fine for a few thousand sessions, index by vehicle if it grows.
        out = []
        for rec in self.sessions:
            s = rec.session
            if vehicle_id is not None and rec.vehicle_id != vehicle_id:
                continue
            if location_ids is not None and s.location_id not in location_ids:
                continue
            if start is not None and to_utc(s.start) < to_utc(start):
                continue
            if end is not None and to_utc(s.start) >= to_utc(end):
                continue
            if live_only and SessionFlag.IMPORTED in s.flags:
                continue
            out.append(rec)
        return out

    def overlapping(self, vehicle_id: str, start: datetime, end: datetime) -> StoredSession | None:
        """A stored session of the vehicle whose ``[start, end)`` overlaps (plan 02, 5.2)."""
        lo, hi = to_utc(start), to_utc(end)
        for rec in self.sessions:
            s = rec.session
            s_start = to_utc(s.start)
            s_end = to_utc(s.end or s.start)
            # Touching is allowed; a zero-length session at ``start`` still overlaps.
            if rec.vehicle_id == vehicle_id and s_start < hi and (lo < s_end or lo == s_start):
                return rec
        return None

    # ------------------------------------------------------------------ meter readings
    def session(self, session_id: str) -> StoredSession | None:
        """Finished session by id."""
        return next((r for r in self.sessions if r.session.session_id == session_id), None)

    def reading(self, reading_id: str) -> MeterReading | None:
        """Meter reading by id."""
        return next((r for r in self.meter_readings if r.reading_id == reading_id), None)

    def readings(self, location_id: str) -> list[MeterReading]:
        """Readings of one location."""
        return [r for r in self.meter_readings if r.location_id == location_id]

    def session_reading(self, session_id: str, kind: ReadingKind) -> MeterReading | None:
        """The start or end reading of a session (latest one if there are several)."""
        items = [
            r for r in self.meter_readings if r.session_id == session_id and r.kind is kind
        ]
        return max(items, key=lambda r: to_utc(r.ts), default=None)
