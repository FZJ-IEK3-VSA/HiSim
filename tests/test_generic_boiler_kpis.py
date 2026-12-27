"""The energy and fuel KPIs of :class:`~hisim.components.generic_boiler.GenericBoiler`: what is rounded, and from what."""

from typing import Dict

import pandas as pd
import pytest

from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig
from hisim.config import SizingContext
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


class BoilerRun:
    """A boiler for a building of 8 kW heating load, and the KPIs of a run with given results."""

    CONTEXT = SizingContext(heating_load_in_watt=8000.0, number_of_apartments=1.0)

    @staticmethod
    def kpis(config: GenericBoilerConfig, energy_in_watt_hour: Dict[str, float]) -> Dict[str, object]:
        """Return the KPIs by name for a run of one step.

        Args:
            config: The boiler's configuration.
            energy_in_watt_hour: The value of an output in the step, by the output's name; every other output is 0.
        """
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        boiler = GenericBoiler(my_simulation_parameters=parameters, config=config.resolve(BoilerRun.CONTEXT))
        assert set(energy_in_watt_hour) <= {output.field_name for output in boiler.outputs}
        results = pd.DataFrame({index: [energy_in_watt_hour.get(output.field_name, 0.0)] for index, output in enumerate(boiler.outputs)})
        return {entry.name: entry.value for entry in boiler.get_component_kpi_entries(boiler.outputs, results)}


def test_a_total_is_rounded_once_and_not_the_sum_of_rounded_parts() -> None:
    """Catches a boiler whose total drifts from its meter because it adds two separately rounded parts.

    76.531 kWh for space heating and 10.635 kWh for hot water are 87.166 kWh, rounded 87.2; the rounded parts add up to 87.1.
    """
    kpis = BoilerRun.kpis(
        GenericBoilerConfig.preset_condensing_gas("Boiler"),
        {
            GenericBoiler.EnergyDemandSh: 76531.0,
            GenericBoiler.EnergyDemandDhw: 10635.0,
            GenericBoiler.ThermalOutputEnergySh: 76531.0,
            GenericBoiler.ThermalOutputEnergyDhw: 10635.0,
        },
    )
    assert kpis["Energy Gas consumption for space heating"] == pytest.approx(76.5)
    assert kpis["Energy Gas consumption for doemstic hot water"] == pytest.approx(10.6)
    assert kpis["Total Gas consumption (energy)"] == pytest.approx(87.2)
    assert kpis["Thermal energy delivered for space heating"] == pytest.approx(76.5)
    assert kpis["Thermal energy delivered for domestic hot water"] == pytest.approx(10.6)
    assert kpis["Total thermal energy delivered"] == pytest.approx(87.2)


def test_the_volume_of_the_fuel_comes_from_the_unrounded_total() -> None:
    """Catches a fuel volume worked out from the rounded energy, which then differs from the fuel meter's.

    583.75 + 75.78 kWh of oil are 659.53 kWh, reported as 659.5; the volume is 67.2 l, and the mass of these 67.2 l is 55.8 kg.
    """
    kpis = BoilerRun.kpis(
        GenericBoilerConfig.preset_oil("Boiler"), {GenericBoiler.EnergyDemandSh: 583750.0, GenericBoiler.EnergyDemandDhw: 75780.0}
    )
    assert kpis["Total Oil consumption (energy)"] == pytest.approx(659.5)
    assert kpis["Total Oil consumption (volume)"] == pytest.approx(67.2)
    assert kpis["Total Oil consumption (mass)"] == pytest.approx(55.8)
