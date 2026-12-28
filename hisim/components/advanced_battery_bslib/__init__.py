"""The stationary battery of a house, built on the ``bslib`` library.

The package's modules:

- ``battery.py`` -- the component, its configuration and its state.
- ``parameters.py`` -- the figures taken from ``bslib`` and from measurements: the charging and discharging powers and
  efficiencies (:class:`~.parameters.BslibChargingParameters`, :class:`~.parameters.BslibDischargingParameters`) and the
  idle losses (:class:`~.parameters.BslibMeasuredIdleLosses`).
- ``RECORD_Battery.md`` -- the component record.

``battery`` imports ``parameters``, never the other way round. The battery of a car,
:mod:`hisim.components.advanced_ev_battery_bslib`, is a component of its own that uses the same figures; the L1 controller is
:mod:`hisim.components.controller_l1_battery`.

This ``__init__`` re-exports the component class, its configuration and its state, so
``hisim.components.advanced_battery_bslib.Battery`` is the package path an energy-system file records; the figures are
imported from ``parameters``.
"""

from hisim.components.advanced_battery_bslib.battery import Battery, BatteryConfig, BatteryState

__all__ = ["Battery", "BatteryConfig", "BatteryState"]
