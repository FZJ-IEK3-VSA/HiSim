"""The hplib heat pump: one machine for space heating and domestic hot water, its two L1 controllers and its model parts.

The heat pump's thermal power comes from hplib (https://github.com/FZJ-IEK3-VSA/HPLib), evaluated at the step's source
and outlet temperatures, its COP from a Carnot-efficiency law, and an electric backup heating rod inside it adds the heat
the compressor cannot. What lives where:

- ``heat_pump.py`` -- the heat pump itself: :class:`~.heat_pump.MoreAdvancedHeatPumpHPLib`, its configuration
  :class:`~.heat_pump.MoreAdvancedHeatPumpHPLibConfig`, the state it keeps between steps and the position of the
  hot-water storage in the system (:class:`~.heat_pump.PositionHotWaterStorageInSystemSetup`).
- ``controller_space_heating.py`` -- the space-heating L1 controller, its configuration, its modes and its state.
- ``controller_dhw.py`` -- the domestic-hot-water L1 controller, its configuration, its states and its state tuple.
- ``carnot_cop.py`` -- the Carnot-efficiency COP law (:class:`~.carnot_cop.CarnotEfficiencyCop`) and the compressor
  that combines it with hplib's thermal power (:class:`~.carnot_cop.CarnotCopHeatPump`).
- ``backup_rod.py`` -- the backup heating rod (:class:`~.backup_rod.BackupHeatingRod`), one heating circuit's request
  to it with the outlet raised by the energy manager and the one without the raise
  (:class:`~.backup_rod.RodHeatingCircuit`), and the resulting step shared between the compressor and the rod
  (:class:`~.backup_rod.RodAssistedHeating`).
- ``seasonal_cop.py`` -- the EN 14825 seasonal COP (:class:`~.seasonal_cop.StandardizedSeasonalCop`) and the
  calibration of the COP to a datasheet SCOP (:class:`~.seasonal_cop.ScopCalibration`).
- ``cycling.py`` -- the compressor control (:class:`~.cycling.CompressorControl`), EN 14825's cycling term of a
  rating (:class:`~.cycling.PartLoadRating`) and the start-up loss one Cdh test cycle implies
  (:class:`~.cycling.En14825Cycling`).
- ``hplib_operation.py`` -- hplib's result as a typed value (:class:`~.hplib_operation.HplibResult`), its cache key and
  the frozen values one step passes between the component's functions (:class:`~.hplib_operation.HeatPumpOperation`
  and its companions).

The modules import each other in one direction only: ``backup_rod`` <- ``hplib_operation``, ``carnot_cop`` <-
``seasonal_cop``, ``cycling`` <- ``seasonal_cop`` and ``heat_pump``, ``controller_space_heating`` <- ``controller_dhw``,
and ``heat_pump`` imports all of them; the two ways back, the two controllers' default connections to the heat pump,
import ``heat_pump`` inside the method that needs it.

This ``__init__`` re-exports nothing: every name is imported from the module that defines it, and an energy-system file
names a class by that module, for example ``hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib``.
"""
