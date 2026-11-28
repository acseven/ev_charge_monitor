"""Real-data test: anonymised AC session (car sensors only), on a synthetic date and time."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from engine.detector import (
    EventKind,
    Sample,
    SessionDetector,
    replay,
)
from engine.models import SessionFlag
from engine.tariffs import (
    Cycle,
    Period,
    Tariff,
    TariffKind,
    split_energy,
)

END = datetime(2025, 1, 16, 17, 30, tzinfo=UTC)


def run(samples: list[Sample], tick: timedelta | None = timedelta(seconds=60)) -> list:
    return replay(SessionDetector(), samples, tick_every=tick, until=END)


def test_detects_exactly_one_session(fixture_samples: list[Sample]) -> None:
    events = run(fixture_samples)
    assert [e.kind for e in events] == [EventKind.STARTED, EventKind.ENDED]
    s = events[-1].session
    assert abs(s.energy_kwh - Decimal(18)) <= Decimal("1.5")
    # The SoC sensor read 49 % at plug-in (since 08:38) and wobbled 49/50 until 09:05;
    # the raw value at session start is kept.
    assert s.soc_start == 49
    assert s.soc_end == 71  # the 69 % reading at 17:27 comes after the session
    assert s.start == datetime(2025, 1, 16, 8, 52, 12, tzinfo=UTC)
    assert s.end == datetime(2025, 1, 16, 16, 58, 20, tzinfo=UTC)
    assert s.gaps_min == 0
    assert SessionFlag.GAPS not in s.flags
    # ΔSoC × 79 kWh usable is within ~6 % of the integrated energy (AC charging losses).
    assert s.soc_energy_kwh == Decimal("17.38")
    assert s.soc_diff_pct is not None
    assert Decimal(0) < s.soc_diff_pct < Decimal(10)


def test_ticks_do_not_change_energy(fixture_samples: list[Sample]) -> None:
    with_ticks = run(fixture_samples)[-1].session.energy_kwh
    without = run(fixture_samples, tick=None)[-1].session.energy_kwh
    assert abs(with_ticks - without) < Decimal("1e-15")


def test_restart_mid_session_gives_same_result(fixture_samples: list[Sample]) -> None:
    cut = datetime(2025, 1, 16, 12, 0, tzinfo=UTC)
    det = SessionDetector()
    replay(det, [s for s in fixture_samples if s.ts < cut], until=cut)
    restored = SessionDetector.from_dict(json.loads(json.dumps(det.to_dict())))
    events = replay(restored, [s for s in fixture_samples if s.ts >= cut], until=END)
    assert [e.kind for e in events] == [EventKind.ENDED]
    reference = run(fixture_samples)[-1].session.energy_kwh
    assert abs(events[0].session.energy_kwh - reference) < Decimal("1e-15")
    assert SessionFlag.RESTORED in events[0].session.flags


def test_fixture_tariff_split(fixture_samples: list[Sample]) -> None:
    s = run(fixture_samples)[-1].session
    bi = split_energy(s.segments, Tariff(TariffKind.BI, Cycle.DAILY))
    assert set(bi) == {Period.FORA_VAZIO}
    tri = split_energy(s.segments, Tariff(TariffKind.TRI, Cycle.DAILY))
    assert set(tri) == {Period.CHEIAS, Period.PONTA}  # winter ponta 09:00-10:30
    assert abs(sum(tri.values()) - s.energy_kwh) < Decimal("1e-15")
    assert Decimal(3) < tri[Period.PONTA] < Decimal("3.8")  # 90 min at ~2.25 kW
