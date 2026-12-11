"""The heat pump: one machine for space heating and domestic hot water, its two L1 controllers and its model parts.

The compressor's full-load thermal power follows a sourced capacity law relative to the machine's rated capacity
at its rating point, its heating COP a Carnot-efficiency law fitted to the certificate population, and its cooling
EER a Carnot-efficiency law fitted to the cooling population (:mod:`~.carnot_cop`). The component sizes a constant
nominal water flow from the rated power and holds its outlet at the set point its space-heating controller sends;
an electric backup rod inside the machine adds only the lift above the compressor's maximal outlet.

The package's modules:

- ``heat_pump.py`` -- the component, its configuration, its state and its step's bookkeeping.
- ``carnot_cop.py`` -- the three closed-form laws and the compressor that combines them into one operating point.
- ``heat_pump_operation.py`` -- the compressor's typed answer and the frozen values one step passes between the
  component's functions.
- ``seasonal_cop.py`` -- the EN 14825 seasonal rating and the calibration to a datasheet SCOP pair.
- ``backup_rod.py`` -- the rod's rated power and the pure function that shares a heating step between it and the
  compressor.
- ``controller_space_heating.py``, ``controller_dhw.py`` -- the two L1 controllers.

The physics imports each other in one direction only: ``backup_rod`` <- ``heat_pump_operation``, ``carnot_cop`` <-
``seasonal_cop`` <- ``heat_pump``, which also imports both controllers. The one way back, the space-heating
controller's default connection to the heat pump, imports ``heat_pump`` inside the method that needs it.

This ``__init__`` re-exports nothing: every name is imported from the module that defines it, and an energy-system
file names a class by that module, for example
``hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib``.
"""
