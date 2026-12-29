"""The hydrogen electrolyzer and its L1 controller.

The package's modules:

- ``electrolyzer.py`` -- the component, its configuration and the reader of the manufacturer table
  (:func:`~.electrolyzer.read_electrolyzer_variant`).
- ``controller.py`` -- the L1 controller, its configuration, its state and the phases it moves through.

``controller`` imports ``electrolyzer``, never the other way round.

This ``__init__`` re-exports the component classes, their configurations, the controller's state and the table's reader, which
the power-to-gas energy manager uses too. So ``hisim.components.generic_electrolyzer_h2.Electrolyzer`` and
``hisim.components.generic_electrolyzer_h2.ElectrolyzerController`` are the package paths an energy-system file records;
the controller's other parts are imported from ``controller``.
"""

from hisim.components.generic_electrolyzer_h2.controller import ElectrolyzerController, ElectrolyzerControllerConfig, ElectrolyzerControllerState
from hisim.components.generic_electrolyzer_h2.electrolyzer import Electrolyzer, ElectrolyzerConfig, check_electrolyzer_load_band, read_electrolyzer_variant

__all__ = [
    "Electrolyzer",
    "ElectrolyzerConfig",
    "ElectrolyzerController",
    "ElectrolyzerControllerConfig",
    "ElectrolyzerControllerState",
    "check_electrolyzer_load_band",
    "read_electrolyzer_variant",
]
