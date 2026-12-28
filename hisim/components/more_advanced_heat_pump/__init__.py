"""The heat pump: one machine for space heating and domestic hot water, its two L1 controllers and its model parts.

The compressor's full-load thermal power follows a sourced capacity law relative to the machine's rated capacity
at its rating point, its heating COP a Carnot-efficiency law fitted to the certificate population, and its cooling
EER a Carnot-efficiency law fitted to the cooling population (:mod:`~.carnot_cop`). The component sizes a constant
nominal water flow from the rated power and holds its outlet at the set point its space-heating controller sends;
an electric backup rod inside the machine adds the lift above the compressor's maximal outlet and, while that controller
releases it, the heat the compressor's capacity falls short of.

The package's modules:

- ``heat_pump.py`` -- the component, its configuration, its state and its step's bookkeeping.
- ``carnot_cop.py`` -- the three closed-form laws, the typed compressor answer (:class:`~.carnot_cop.CompressorResult`)
  and the compressor that combines them into one operating point (:class:`~.carnot_cop.CarnotCopHeatPump`).
- ``heat_pump_operation.py`` -- the frozen values one step passes between the component's functions.
- ``seasonal_cop.py`` -- the EN 14825 seasonal rating (:class:`~.seasonal_cop.StandardizedSeasonalCop`) and the
  calibration to a datasheet SCOP pair (:class:`~.seasonal_cop.ScopCalibration`).
- ``cycling.py`` -- the compressor control (:class:`~.cycling.CompressorControl`), EN 14825's cycling term of a rating
  (:class:`~.cycling.PartLoadRating`, :class:`~.cycling.En14825Cycling`) and what a compressor delivers and draws while
  it starts (:class:`~.cycling.StartUpProfile`).
- ``backup_rod.py`` -- the backup heating rod (:class:`~.backup_rod.BackupHeatingRod`), one heating circuit's request
  with raised and unraised outlets (:class:`~.backup_rod.RodHeatingCircuit`), and the resulting shared step
  (:class:`~.backup_rod.RodAssistedHeating`), and the space-heating controller's rule that releases the rod
  (:func:`~.backup_rod.next_backup_rod_release`).
- ``refrigerant.py`` -- the refrigerants (:class:`~.refrigerant.HeatPumpRefrigerant`), the typical one of an installation
  year, and the highest space-heating supply a compressor reaches with each (:class:`~.refrigerant.SpaceHeatingSupplyLimit`).
- ``defrost.py`` -- the frost on an air/water machine's evaporator and the reverse cycle that melts it
  (:class:`~.defrost.AirSourceDefrost`), the ice state the heat pump saves between steps
  (:class:`~.defrost.DefrostState`) and what one step of defrosting adds to its ports
  (:class:`~.defrost.DefrostContribution`, :func:`~.defrost.operation_with_defrost`).
- ``defrost_sizing.py`` -- the rated power of a machine that is not given one, the heating load and a margin for
  defrosting (:class:`~.defrost_sizing.DefrostSizing`).
- ``controller_space_heating.py``, ``controller_dhw.py`` -- the two L1 controllers.

The modules import each other in one direction only: ``backup_rod`` <- ``heat_pump_operation`` <- ``defrost``,
``carnot_cop`` <- ``defrost``, ``carnot_cop`` and ``cycling`` <- ``seasonal_cop``, ``backup_rod`` <-
``controller_space_heating`` <- ``controller_dhw``, ``refrigerant`` imports none of them, and ``heat_pump`` imports all of them; the two ways back, the two
controllers' default connections to the heat pump, import ``heat_pump`` inside the method that needs it.

This ``__init__`` re-exports the component classes, their configurations and their public nouns, so
``hisim.components.more_advanced_heat_pump.MoreAdvancedHeatPumpHPLib`` and the two controllers are the package
paths an energy-system file records; the defining modules keep importing under their own names.
"""

from hisim.components.more_advanced_heat_pump.controller_dhw import (
    HeatPumpDhwControllerState,
    HeatPumpDhwState,
    MoreAdvancedHeatPumpHPLibControllerDHW,
    MoreAdvancedHeatPumpHPLibControllerDHWConfig,
)
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    AccumulatedStarts,
    HeatPumpSpaceHeatingControllerState,
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibState,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpMode, OperatingTrack
from hisim.components.more_advanced_heat_pump.refrigerant import HeatPumpRefrigerant

__all__ = [
    "AccumulatedStarts",
    "HeatPumpDhwControllerState",
    "HeatPumpDhwState",
    "HeatPumpMode",
    "HeatPumpRefrigerant",
    "HeatPumpSpaceHeatingControllerState",
    "HeatPumpSpaceHeatingMode",
    "MoreAdvancedHeatPumpHPLib",
    "MoreAdvancedHeatPumpHPLibConfig",
    "MoreAdvancedHeatPumpHPLibControllerDHW",
    "MoreAdvancedHeatPumpHPLibControllerDHWConfig",
    "MoreAdvancedHeatPumpHPLibControllerSpaceHeating",
    "MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig",
    "MoreAdvancedHeatPumpHPLibState",
    "OperatingTrack",
    "PositionHotWaterStorageInSystemSetup",
]
