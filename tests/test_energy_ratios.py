"""The monthly efficiencies of the devices: the energy delivered over the energy used, never a mean of the steps.

Every device that publishes an efficiency of the step (a COP, an EER, the efficiency of a converter) declares it without
an aggregate and names the powers its monthly value is formed from (:meth:`hisim.component.Component.energy_ratios`).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, NamedTuple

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
        """Return a heat pump that heats, defrosts, charges hot water with its rod, cools, and cools in a hot-water step."""
        hp = MoreAdvancedHeatPumpHPLib
        return Case(
            SingleStep.heat_pump(), [hp.COP, hp.EER],
            {
                hp.HeatPumpOnOffState: [1.0, 1.0, 2.0, -1.0, 2.0],
                hp.ThermalOutputPowerSH: [6000.0, -1000.0, 0.0, -3000.0, -1000.0],
                hp.ThermalPowerDrawnForCooling: [0.0, 0.0, 0.0, 3000.0, 1000.0],
                hp.ThermalOutputPowerDHW: [0.0, 0.0, 5000.0, 0.0, 3000.0],
                hp.ElectricalInputPowerSH: [1000.0, 500.0, 0.0, 0.0, 0.0],
                hp.ElectricalInputPowerDHW: [0.0, 0.0, 1000.0, 0.0, 1000.0],
                hp.ElectricalInputPowerForCooling: [0.0, 0.0, 0.0, 600.0, 400.0],
                hp.ElectricalInputPowerHeatingRod: [500.0, 0.0, 2000.0, 0.0, 0.0],
            },
            {EnergyRatioName.SPACE_HEATING: 2.5, EnergyRatioName.HOT_WATER: 2.0, EnergyRatioName.COOLING: 4.0},
        )


@pytest.mark.parametrize("name", ["heat pump", "air conditioner", "fuel cell", "electrolyzer", "electrolyzer with storage"])
def test_a_month_has_the_delivered_over_the_used_energy_and_no_mean_of_the_steps(name: str) -> None:
    """January has the ratio of the energies, February, in which the device stands still, has no value instead of 0."""
    case = Cases.build(name)
    stub: Any = SimpleNamespace(all_outputs=case.device.outputs, wrapped_components=[SimpleNamespace(my_component=case.device)])

    results = case.results()
    efficiencies = [output.get_pretty_name() for output in case.device.outputs if output.field_name in case.step_efficiencies]
    results.loc[results.index[:3], efficiencies] = 4.0
    run_totals, monthly = Simulator.get_std_results(stub, results)

    headers = {ratio: f"{case.device.component_name} - {ratio.value} [Any - -]" for ratio in case.expected}
    assert list(monthly.columns) == [*results.columns, *monthly.columns[len(results.columns):]]
    assert set(monthly.columns[len(results.columns):]) == set(headers.values())
    for ratio, header in headers.items():
        assert monthly[header].iloc[0] == pytest.approx(case.expected[ratio])
        assert pd.isna(monthly[header].iloc[1])
    assert len(efficiencies) == len(case.step_efficiencies)
    assert monthly[efficiencies].isna().all(axis=None) and run_totals[efficiencies].isna().all(axis=None)


def test_a_ratio_weighs_each_step_by_its_energy() -> None:
    """4000 W for 1000 W and 1000 W for 500 W give 3.33 together, while the mean of 4, 2 and the idle hours is near 0."""
    index = pd.date_range("2021-01-31 22:00", periods=4, freq="h")
    ratio = EnergyRatio(pd.Series([4000.0, 1000.0, 0.0, 0.0], index), pd.Series([1000.0, 500.0, 0.0, 0.0], index)).by_month()
    assert ratio.iloc[0] == pytest.approx(10.0 / 3.0)
    assert len(ratio) == 2 and pd.isna(ratio.iloc[1])


def test_a_component_without_an_efficiency_adds_no_column() -> None:
    """A component that declares nothing leaves the monthly table as it is."""
    device = Cases.build("fuel cell").device
    silent: Any = SimpleNamespace(component_name="Silent", energy_ratios=lambda column: cp.Component.energy_ratios(device, column))
    assert not Simulator.get_monthly_energy_ratios(pd.DataFrame(), [], [silent])


def test_a_heat_pump_without_hot_water_has_no_factor_for_it() -> None:
    """A heat pump that heats only the rooms publishes no hot-water outputs, so nothing of them may be read."""
    case = Cases.heat_pump()
    results = {output.field_name: case.results().iloc[:, position] for position, output in enumerate(case.device.outputs)}
    rooms_only: Any = SimpleNamespace(**{**vars(MoreAdvancedHeatPumpHPLib), "with_domestic_hot_water_preparation": False})
    ratios = PerformanceFactors.energy_ratios(rooms_only, results.__getitem__)
    assert set(ratios) == {EnergyRatioName.SPACE_HEATING, EnergyRatioName.COOLING}


def test_a_unit_that_only_cools_has_no_factor_for_heating() -> None:
    """A cooling-only air conditioner gets no column that would stay empty and look like a device that never heated."""
    unit = AirConditioner(SimulationParameters.one_day_only(2021, 3600), AirConditionerUnits.with_points(heating_points=[]))
    assert set(unit.energy_ratios(lambda _field_name: pd.Series([500.0]))) == {EnergyRatioName.COOLING}
