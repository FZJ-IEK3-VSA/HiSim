"""The monthly efficiencies of the devices: the energy delivered over the energy used, never a mean of the steps.

Every device that publishes an efficiency of the step (a COP, an EER, the efficiency of a converter) declares it
``RATIO`` and names the powers its monthly value is formed from (:meth:`hisim.component.Component.energy_ratios`).
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List, NamedTuple, Tuple, cast

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.air_conditioner import AirConditioner, AirConditionerRatingPoint
from hisim.components.generic_electrolyzer_and_h2_storage import AdvancedElectrolyzer, ElectrolyzerWithStorageConfig
from hisim.components.generic_electrolyzer_h2 import Electrolyzer
from hisim.components.generic_fuel_cell import FuelCell, FuelCellConfig
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.more_advanced_heat_pump.performance_factors import PerformanceFactors
from hisim.contracts.energy_ratio import EnergyRatio, EnergyRatioName
from hisim.physics_constants import PhysicsConfig
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests.component_sweep import ComponentSweep
from tests.test_air_conditioner import Units as AirConditionerUnits
from tests.test_generic_electrolyzer_h2 import _build_config
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


class Case(NamedTuple):
    """A device, what it publishes in the first steps of January, and the efficiencies of that month."""

    device: cp.Component
    #: The outputs that hold the efficiency of a step.
    step_efficiencies: List[str]
    #: The values of the first steps by output; every other step and output is 0.
    values: Dict[str, List[float]]
    expected: Dict[EnergyRatioName, float]

    def results(self) -> pd.DataFrame:
        """Return the result table of the device for January and February by the hour."""
        index = pd.date_range("2021-01-01", "2021-02-28 23:00", freq="h")
        table = pd.DataFrame(0.0, index=index, columns=[output.get_pretty_name() for output in self.device.outputs])
        for position, output in enumerate(self.device.outputs):
            values = self.values.get(output.field_name, [])
            table.iloc[: len(values), position] = values
        return table


class Cases:
    """One case for each kind of device with an efficiency output."""

    NAMES: ClassVar[Tuple[str, ...]] = ("heat pump", "air conditioner", "fuel cell", "electrolyzer", "electrolyzer with storage")

    #: A hydrogen flow that carries 1000 W by the lower heating value, in kg/s.
    HYDROGEN_OF_1000_WATT = (
        1000.0 / PhysicsConfig.get_properties_for_energy_carrier(lt.LoadTypes.GREEN_HYDROGEN).lower_heating_value_in_joule_per_kg
    )

    @classmethod
    def build(cls, name: str) -> Case:
        """Return the case of a device."""
        parameters = SimulationParameters.one_day_only(2021, 3600)
        flow = cls.HYDROGEN_OF_1000_WATT
        if name == "heat pump":
            return cls.heat_pump()
        if name == "air conditioner":
            unit = AirConditioner(parameters, AirConditionerUnits.with_points(heating_points=[AirConditionerRatingPoint(7.0, 2000.0, 4.0)]))
            return Case(
                unit, [AirConditioner.Efficiency],
                {
                    AirConditioner.HeatDeliveredInWatt: [3000.0, 1000.0, 0.0],
                    AirConditioner.HeatDrawnForCoolingInWatt: [0.0, 0.0, 2000.0],
                    AirConditioner.ElectricalPowerConsumption: [600.0, 400.0, 500.0],
                    AirConditioner.ElectricalPowerConsumptionForCoolingInWatt: [0.0, 0.0, 500.0],
                },
                {EnergyRatioName.SPACE_HEATING: 4.0, EnergyRatioName.COOLING: 4.0},
            )
        if name == "fuel cell":
            return Case(
                FuelCell(parameters, FuelCellConfig.preset_pem("FuelCell")), [FuelCell.CurrentEfficiency],
                {FuelCell.PowerOutput: [500.0, 700.0], FuelCell.CurrentHydrogenFlowRate: [flow, 2.0 * flow]},
                {EnergyRatioName.CONVERSION: 0.4},
            )
        if name == "electrolyzer":
            return Case(
                Electrolyzer(parameters, _build_config()), [Electrolyzer.CurrentEfficiency],
                # the last step stands by: it draws electricity and makes no hydrogen
                {Electrolyzer.CurrentLoad: [1500.0, 500.0], Electrolyzer.CurrentHydrogenFlowRate: [flow, 0.0]},
                {EnergyRatioName.CONVERSION: 0.5},
            )
        return Case(
            AdvancedElectrolyzer(parameters, ElectrolyzerWithStorageConfig.preset_standard("Electrolyzer")), [AdvancedElectrolyzer.ElectrolyzerEfficiency],
            {AdvancedElectrolyzer.ElectricityRealNeeded: [1500.0, 2500.0], AdvancedElectrolyzer.HydrogenOutput: [flow, 2.0 * flow]},
            {EnergyRatioName.CONVERSION: 0.75},
        )

    @staticmethod
    def heat_pump() -> Case:
        """Return a heat pump that heats, defrosts, charges hot water with its rod, cools, and cools and defrosts in a hot-water step."""
        hp = MoreAdvancedHeatPumpHPLib
        return Case(
            SingleStep.heat_pump(), [hp.COP, hp.EER],
            {
                hp.HeatPumpOnOffState: [1.0, 1.0, 2.0, -1.0, 2.0],
                hp.ThermalOutputPowerSH: [6000.0, -1000.0, 0.0, -3000.0, -1800.0],
                hp.ThermalPowerDrawnForCooling: [0.0, 0.0, 0.0, 3000.0, 1000.0],
                hp.ThermalOutputPowerDHW: [0.0, 0.0, 5000.0, 0.0, 3000.0],
                hp.ElectricalInputPowerSH: [1000.0, 500.0, 0.0, 0.0, 200.0],
                hp.ElectricalInputPowerDHW: [0.0, 0.0, 1000.0, 0.0, 1000.0],
                hp.ElectricalInputPowerForCooling: [0.0, 0.0, 0.0, 600.0, 400.0],
                hp.ElectricalInputPowerHeatingRod: [500.0, 0.0, 2000.0, 0.0, 0.0],
                # counts for none of the three
                hp.ElectricalInputPowerBrinePump: [300.0, 300.0, 300.0, 300.0, 300.0],
            },
            {EnergyRatioName.SPACE_HEATING: 4200.0 / 2200.0, EnergyRatioName.HOT_WATER: 2.0, EnergyRatioName.COOLING: 4.0},
        )


@pytest.mark.parametrize("name", Cases.NAMES)
def test_a_month_has_the_delivered_over_the_used_energy_and_no_mean_of_the_steps(name: str) -> None:
    """January has the ratio of the energies, February, in which the device stands still, has no value instead of 0."""
    case = Cases.build(name)
    stub: Any = SimpleNamespace(all_outputs=case.device.outputs, wrapped_components=[SimpleNamespace(my_component=case.device)])

    results = case.results()
    ratio_outputs = [output for output in case.device.outputs if output.aggregation is lt.OutputAggregation.RATIO]
    assert [output.field_name for output in ratio_outputs] == case.step_efficiencies
    efficiencies = [output.get_pretty_name() for output in ratio_outputs]
    results.loc[results.index[:3], efficiencies] = 4.0
    run_totals, monthly = Simulator.get_std_results(stub, results)

    headers = {ratio: f"{case.device.component_name} - {ratio.value} [Any - -]" for ratio in case.expected}
    assert list(monthly.columns[:len(results.columns)]) == list(results.columns)
    assert sorted(monthly.columns[len(results.columns):]) == sorted(headers.values())
    for ratio, header in headers.items():
        assert monthly[header].iloc[0] == pytest.approx(case.expected[ratio])
        assert pd.isna(monthly[header].iloc[1])
    assert monthly[efficiencies].isna().all(axis=None) and run_totals[efficiencies].isna().all(axis=None)


def test_a_ratio_weighs_each_step_by_its_energy() -> None:
    """4000 W for 1000 W and 1000 W for 500 W give 3.33 together, while the mean of 4, 2 and the two idle hours is 1.5."""
    index = pd.date_range("2021-01-31 20:00", periods=4, freq="h")
    ratio = EnergyRatio(pd.Series([4000.0, 1000.0, 0.0, 0.0], index), pd.Series([1000.0, 500.0, 0.0, 0.0], index)).by_month()
    assert list(ratio) == pytest.approx([10.0 / 3.0])


@pytest.mark.parametrize(
    "delivered_in_watt, used_in_watt, expected",
    [(0.0, 50.0, 0.0), (0.0, 0.0, np.nan), (3000.0, 0.0, np.nan), (-500.0, 200.0, np.nan)],
    ids=["stands by", "stands still", "cools without a compressor", "only defrosts"],
)
def test_a_month_without_an_efficiency_is_empty(delivered_in_watt: float, used_in_watt: float, expected: float) -> None:
    """Standby is an efficiency of 0; without electricity, or with more heat drawn back than delivered, there is none."""
    index = pd.date_range("2021-01-01", periods=2, freq="h")
    ratio = EnergyRatio(pd.Series(delivered_in_watt, index), pd.Series(used_in_watt, index)).by_month()
    assert list(ratio) == pytest.approx([expected], nan_ok=True)


def test_the_factors_of_a_heat_pump_are_its_seasonal_kpis() -> None:
    """A run of one month with heating, a defrost, the rod, hot water and cooling has the same figures in its KPIs."""
    case = Cases.heat_pump()
    kpis: Dict[str, Any] = {entry.name: entry.value for entry in case.device.get_component_kpi_entries(case.device.outputs, case.results())}
    assert kpis["Seasonal performance factor of SH heat pump"] == pytest.approx(case.expected[EnergyRatioName.SPACE_HEATING])
    assert kpis["Seasonal energy efficiency ratio of SH heat pump"] == pytest.approx(case.expected[EnergyRatioName.COOLING])
    hot_water = kpis["Heating output energy of DHW heat pump"] / kpis["DHW heat pump total electricity consumption"]
    assert hot_water == pytest.approx(case.expected[EnergyRatioName.HOT_WATER])


def test_the_heat_for_the_rooms_is_the_circuits_heat_without_the_cooling() -> None:
    """Heating stays, cooling is left out, and a defrost counts against the heating also in a step that cools."""
    heat = PerformanceFactors.heat_for_rooms_in_watt(np.array([4000.0, -3000.0, -3800.0]), np.array([0.0, 3000.0, 3000.0]))
    assert list(heat) == [4000.0, 0.0, -800.0]


def test_every_component_with_a_ratio_output_names_its_powers() -> None:
    """Catches a new device whose efficiency is ``RATIO`` but whose month stays empty, and powers named beside a mean."""
    built = ComponentSweep.built_components(SimulationParameters.one_day_only(2021, 3600))
    with_ratio_output = {
        entry.component_class for entry in built if any(output.aggregation is lt.OutputAggregation.RATIO for output in entry.component.outputs)
    }
    naming_powers = {entry.component_class for entry in built if entry.component_class.energy_ratios is not cp.Component.energy_ratios}
    assert with_ratio_output == naming_powers
    assert {type(Cases.build(name).device) for name in Cases.NAMES} == with_ratio_output


def test_a_heat_pump_without_hot_water_has_no_factor_for_it() -> None:
    """A heat pump that heats only the rooms publishes no hot-water outputs, so nothing of them may be read."""
    config = dataclasses.replace(cast(Any, SingleStep.heat_pump().config), with_domestic_hot_water_preparation=False)
    device = MoreAdvancedHeatPumpHPLib(SimulationParameters.one_day_only(2021, 3600), config)
    results = {output.field_name: pd.Series([500.0]) for output in device.outputs}
    assert MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW not in results
    assert set(device.energy_ratios(results.__getitem__)) == {EnergyRatioName.SPACE_HEATING, EnergyRatioName.COOLING}


def test_a_unit_that_only_cools_has_no_factor_for_heating() -> None:
    """A cooling-only air conditioner gets no column that would stay empty and look like a device that never heated."""
    unit = AirConditioner(SimulationParameters.one_day_only(2021, 3600), AirConditionerUnits.with_points(heating_points=[]))
    assert set(unit.energy_ratios(lambda _field_name: pd.Series([500.0]))) == {EnergyRatioName.COOLING}
