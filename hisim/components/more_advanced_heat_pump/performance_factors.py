"""The heat over the electricity of a heat pump, apart for the rooms, the hot water and the cooling."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Dict

import numpy as np
import pandas as pd

from hisim.contracts.compressor_running_time import HeatPumpMode
from hisim.contracts.energy_ratio import EnergyRatio, EnergyRatioName

if TYPE_CHECKING:
    from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib


class PerformanceFactors:
    """Divides the heat pump's heat and electricity by what they are for, as its seasonal performance factor does."""

    @staticmethod
    def heat_for_rooms_in_watt[Powers: (np.ndarray, pd.Series)](circuit_heat_in_watt: Powers, drawn_for_cooling_in_watt: Powers) -> Powers:
        """Return the heat of the rooms' circuit without its cooling, step by step: net of what a defrost takes back.

        The circuit's heat is negative while it cools, so the heat drawn for cooling is added back. For example, 4000 W of
        heating stay 4000 W, a step of 3000 W of cooling gives 0 W, and one that also loses 800 W to a defrost -800 W.
        The monthly factors and the seasonal KPIs both take the heat from here.

        Args:
            circuit_heat_in_watt: The published ``ThermalOutputPowerSH``.
            drawn_for_cooling_in_watt: The published ``ThermalPowerDrawnForCooling``, 0 or more.

        Returns:
            The heat for the rooms.
        """
        heat_in_watt: Powers = circuit_heat_in_watt + drawn_for_cooling_in_watt
        return heat_in_watt

    @staticmethod
    def energy_ratios(heat_pump: "MoreAdvancedHeatPumpHPLib", column: Callable[[str], pd.Series]) -> Dict[EnergyRatioName, EnergyRatio]:
        """Return the heat and the electricity of each purpose, step by step.

        The electricity is the compressor's with the loss of its starts, and the backup rod's in the mode it heated in; the
        pump of a ground source is not part of it, so passive cooling, which runs only that pump, has no factor. The heat for
        the rooms is net of what a defrost takes back, also of a defrost during a hot-water charge, since the heat comes from
        their circuit. For example, a step in hot-water mode with 9000 W of heat, 2000 W of compressor and 3000 W of rod
        counts 9000 W over 5000 W for the hot water and nothing for the rooms.

        Args:
            heat_pump: The heat pump, which names its outputs.
            column: Returns the results of one of its outputs by the output's name.

        Returns:
            The ratios for the rooms and the cooling, and for the hot water if the heat pump prepares it. The heat pump
            does not know whether the house asks it to cool, so the one for the cooling is there without any cooling too.
        """
        drawn_for_cooling_in_watt = column(heat_pump.ThermalPowerDrawnForCooling)
        is_hot_water = column(heat_pump.HeatPumpOnOffState) == HeatPumpMode.DHW
        rod_in_watt = column(heat_pump.ElectricalInputPowerHeatingRod)
        ratios = {
            EnergyRatioName.SPACE_HEATING: EnergyRatio(
                delivered_power_in_watt=PerformanceFactors.heat_for_rooms_in_watt(column(heat_pump.ThermalOutputPowerSH), drawn_for_cooling_in_watt),
                used_power_in_watt=column(heat_pump.ElectricalInputPowerSH) + rod_in_watt.where(~is_hot_water, 0.0),
            ),
            EnergyRatioName.COOLING: EnergyRatio(drawn_for_cooling_in_watt, column(heat_pump.ElectricalInputPowerForCooling)),
        }
        if heat_pump.with_domestic_hot_water_preparation:
            ratios[EnergyRatioName.HOT_WATER] = EnergyRatio(
                delivered_power_in_watt=column(heat_pump.ThermalOutputPowerDHW),
                used_power_in_watt=column(heat_pump.ElectricalInputPowerDHW) + rod_in_watt.where(is_hot_water, 0.0),
            )
        return ratios
