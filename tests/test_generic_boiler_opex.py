"""Unit tests for :class:`~hisim.components.generic_boiler.GenericBoiler` OPEX and thermal-KPI rounding."""

from typing import Sequence

import pandas as pd
import pytest

from hisim.component import ComponentOutput
from hisim.components import generic_boiler
from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig
from hisim.config import SizingContext
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base

HEATING_LOAD_IN_WATT = 8000.0
NUMBER_OF_APARTMENTS = 1.0


def _output_index(all_outputs: Sequence[ComponentOutput], component_name: str, field_name: str) -> int:
    """Return the column index for ``component_name.field_name`` in ``all_outputs``."""
    for index, output in enumerate(all_outputs):
        if output.component_name == component_name and output.field_name == field_name:
            return index
    raise AssertionError(f"Expected output {field_name} not found in all_outputs")


def test_get_cost_opex_rounds_the_total_fuel_once_not_each_part() -> None:
    """Catches a boiler whose total fuel KPI sums two separately rounded parts and drifts from its meter.

    76.531 kWh of space-heating fuel and 10.635 kWh of hot-water fuel burn 87.166 kWh in total. Rounding each part
    first gave 76.5 + 10.6 = 87.1 kWh; rounding the unrounded total once gives 87.2 kWh.
    """
    config = generic_boiler.GenericBoilerConfig.preset_condensing_gas("Boiler").resolve(
        SizingContext(
            heating_load_in_watt=HEATING_LOAD_IN_WATT,
            number_of_apartments=NUMBER_OF_APARTMENTS,
        )
    )
    boiler = generic_boiler.GenericBoiler(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=config,
    )
    all_outputs = list(boiler.outputs)
    data = {index: [0.0] for index in range(len(all_outputs))}
    data[_output_index(all_outputs, boiler.component_name, boiler.EnergyDemandSh)] = [76531.0]
    data[_output_index(all_outputs, boiler.component_name, boiler.EnergyDemandDhw)] = [10635.0]

    opex = boiler.get_cost_opex(all_outputs=all_outputs, postprocessing_results=pd.DataFrame(data))

    assert opex.consumption_for_space_heating_in_kwh == pytest.approx(76.5)
    assert opex.consumption_for_domestic_hot_water_in_kwh == pytest.approx(10.6)
    assert opex.total_consumption_in_kwh == pytest.approx(87.2)
    assert boiler.config.consumption_in_kilowatt_hour == pytest.approx(87.2)
    factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(2021, "DE")
    assert opex.co2_footprint_in_kg == pytest.approx(87.166 * factors.gas_footprint_in_kg_per_kwh)
    assert opex.opex_energy_cost_in_euro == pytest.approx(87.166 * factors.gas_costs_in_euro_per_kwh)


def test_get_cost_opex_derives_fuel_kpis_from_the_unrounded_total() -> None:
    """Catches a boiler deriving fuel volume, mass, cost and CO2 from the rounded total KPI.

    The oil golden burns 583.75 + 75.78 = 659.53 kWh: the reported total rounds to 659.5 kWh, but the
    fuel volume must still be rounded from 659.53 kWh to 67.2 l, matching the FuelMeter and the golden.
    """
    config = generic_boiler.GenericBoilerConfig.preset_oil("Boiler").resolve(
        SizingContext(
            heating_load_in_watt=HEATING_LOAD_IN_WATT,
            number_of_apartments=NUMBER_OF_APARTMENTS,
        )
    )
    boiler = generic_boiler.GenericBoiler(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=config,
    )
    all_outputs = list(boiler.outputs)
    data = {index: [0.0] for index in range(len(all_outputs))}
    data[_output_index(all_outputs, boiler.component_name, boiler.EnergyDemandSh)] = [583750.0]
    data[_output_index(all_outputs, boiler.component_name, boiler.EnergyDemandDhw)] = [75780.0]

    opex = boiler.get_cost_opex(all_outputs=all_outputs, postprocessing_results=pd.DataFrame(data))

    assert opex.consumption_for_space_heating_in_kwh == pytest.approx(583.8)
    assert opex.consumption_for_domestic_hot_water_in_kwh == pytest.approx(75.8)
    assert opex.total_consumption_in_kwh == pytest.approx(659.5)
    assert boiler.fuel_consumption_in_liter == pytest.approx(67.2)
    assert boiler.fuel_consumption_in_kg == pytest.approx(55.8)
    factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(2021, "DE")
    assert opex.co2_footprint_in_kg == pytest.approx(67.2 * factors.oil_footprint_in_kg_per_l)
    assert opex.opex_energy_cost_in_euro == pytest.approx(67.2 * factors.oil_costs_in_euro_per_l)


def test_get_component_kpi_entries_rounds_total_thermal_energy_once_not_each_part() -> None:
    """Catches ``Total thermal energy delivered`` summing two separately rounded parts.

    76.531 kWh space heat + 10.635 kWh hot water = 87.166 kWh -> total rounds to 87.2 kWh while the
    parts round to 76.5 kWh and 10.6 kWh.
    """
    config = generic_boiler.GenericBoilerConfig.preset_condensing_gas("Boiler").resolve(
        SizingContext(
            heating_load_in_watt=HEATING_LOAD_IN_WATT,
            number_of_apartments=NUMBER_OF_APARTMENTS,
        )
    )
    boiler = generic_boiler.GenericBoiler(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=config,
    )
    all_outputs = list(boiler.outputs)
    data = {index: [0.0] for index in range(len(all_outputs))}
    data[_output_index(all_outputs, boiler.component_name, boiler.ThermalOutputEnergySh)] = [76531.0]
    data[_output_index(all_outputs, boiler.component_name, boiler.ThermalOutputEnergyDhw)] = [10635.0]
    data[_output_index(all_outputs, boiler.component_name, boiler.EnergyDemandSh)] = [80000.0]
    data[_output_index(all_outputs, boiler.component_name, boiler.EnergyDemandDhw)] = [11000.0]

    entries = {entry.name: entry.value for entry in boiler.get_component_kpi_entries(all_outputs, pd.DataFrame(data))}

    assert entries["Thermal energy delivered for space heating"] == pytest.approx(76.5)
    assert entries["Thermal energy delivered for domestic hot water"] == pytest.approx(10.6)
    assert entries["Total thermal energy delivered"] == pytest.approx(87.2)
