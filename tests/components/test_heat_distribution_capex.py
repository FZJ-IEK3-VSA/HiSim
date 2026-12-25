"""CAPEX tests for the heat distribution system."""

import csv
import datetime
from pathlib import Path

import pytest

from hisim.components import heat_distribution_system
from hisim.energy_system.executor import EnergySystemExecutor
from hisim.energy_system.loader import load_energy_system
from hisim.loadtypes import HeatDistributionSystemType
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("country", "year", "expected_investment_eur", "expected_maintenance_eur_per_year"),
    [
        ("DE", 2024, 8000.0, 80.0),
        ("AT", 2025, 8880.0, 88.8),
    ],
)
def test_get_cost_capex_prices_low_temperature_radiator_from_legacy_table(
    country: str,
    year: int,
    expected_investment_eur: float,
    expected_maintenance_eur_per_year: float,
) -> None:
    """A low-temperature radiator is priced from the legacy CAPEX table instead of raising KeyError."""
    config = heat_distribution_system.HeatDistributionConfig.preset_building_derived("HeatDistributionSystem")
    config.water_mass_flow_rate_in_kg_per_second = 0.1
    config.absolute_conditioned_floor_area_in_m2 = 100.0
    config.heating_system = HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR
    simulation_parameters = SimulationParameters(
        datetime.datetime(year, 1, 1), datetime.datetime(year, 1, 2), 60, country=country
    )

    capex = heat_distribution_system.HeatDistribution.get_cost_capex(
        config=config, simulation_parameters=simulation_parameters
    )

    assert capex.capex_investment_cost_in_euro == pytest.approx(expected_investment_eur)
    assert capex.device_co2_footprint_in_kg == pytest.approx(590.0)
    assert capex.lifetime_in_years == pytest.approx(30.0)
    assert capex.maintenance_costs_in_euro_per_year == pytest.approx(expected_maintenance_eur_per_year)
    assert capex.subsidy_as_percentage_of_investment_costs == pytest.approx(0.0)


def test_one_day_setup_with_low_temperature_radiators_completes_capex_postprocessing(tmp_path: Path) -> None:
    """A 1-day recorded twin with low-temperature radiators runs through CAPEX post-processing."""
    model = load_energy_system(_REPO_ROOT / "energy_systems" / "household_gas_building_sizer.composed.energy_system.yaml")
    components = dict(model.components)
    hds_entry = components["HeatDistributionSystem"]
    updated_config = dict(hds_entry.config)
    updated_config["heating_system"] = HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR.name
    components["HeatDistributionSystem"] = hds_entry.model_copy(update={"config": updated_config})
    model = model.model_copy(update={"components": components})

    simulation_parameters = SimulationParameters(
        datetime.datetime(2021, 1, 1),
        datetime.datetime(2021, 1, 2),
        900,
        country="DE",
        result_directory=str(tmp_path),
    )
    simulation_parameters.post_processing_options = [
        PostProcessingOptions.COMPUTE_CAPEX,
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.COMPUTE_OPEX,
        PostProcessingOptions.PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION,
        PostProcessingOptions.WRITE_KPIS_TO_JSON,
    ]

    built = EnergySystemExecutor(model, simulation_parameters).build()
    built.simulator.run_all_timesteps()

    capex_csv = tmp_path / "investment_cost_co2_footprint.csv"
    assert capex_csv.is_file()
    with capex_csv.open(encoding="utf-8", newline="") as handle:
        rows = {row["Component"]: row for row in csv.DictReader(handle, delimiter=";")}

    assert "HeatDistributionSystem" in rows
    assert float(rows["HeatDistributionSystem"]["Investment [EUR]"]) == pytest.approx(9696.0)
    assert float(rows["HeatDistributionSystem"]["Lifetime [Years]"]) == pytest.approx(30.0)
