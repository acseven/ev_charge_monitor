"""Pure Python engine for EV Charge and Monitoring (no Home Assistant imports).

Modules:
- ``detector``   session detection state machine (start/stop/merge, restart-safe)
- ``integrator`` left Riemann power -> kWh with gap handling and per-sample timeline
- ``tariffs``    ERSE tariff periods (simple / bi / tri, daily / weekly) and energy split
- ``costs``      location cost rules and CEME/OPC/taxes receipts
- ``eta``        charge ETA and alert scheduling
- ``models``     Session and shared data classes
"""

from .detector import DetectorConfig, DetectorEvent, EventKind, Phase, Sample, SessionDetector
from .integrator import EnergyIntegrator
from .models import CostBreakdown, CostLine, EnergySegment, EnergySource, Session, SessionFlag

__all__ = [
    "CostBreakdown",
    "CostLine",
    "DetectorConfig",
    "DetectorEvent",
    "EnergyIntegrator",
    "EnergySegment",
    "EnergySource",
    "EventKind",
    "Phase",
    "Sample",
    "Session",
    "SessionDetector",
    "SessionFlag",
]
