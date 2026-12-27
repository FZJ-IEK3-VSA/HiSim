"""Re-exports of the dual-circuit system subcomponents from :mod:`hisim.subcomponents`.

:class:`DiverterValve`, :class:`HotWaterPriorityLimit`, :class:`HotWaterPriorityTimer` and
:class:`DualCircuitHotWater` live under :mod:`hisim.subcomponents`; this module re-exports them so existing import
paths continue to work.
"""

from hisim.subcomponents.dual_circuit_hot_water import DualCircuitHotWater
from hisim.subcomponents.priority import HotWaterPriorityLimit, HotWaterPriorityTimer
from hisim.subcomponents.valves import DiverterValve

__all__ = [
    "DiverterValve",
    "DualCircuitHotWater",
    "HotWaterPriorityLimit",
    "HotWaterPriorityTimer",
]
