"""CAPEX tests for the heat distribution system."""

import datetime

import pytest

from hisim.components import heat_distribution_system
from hisim.loadtypes import HeatDistributionSystemType
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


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
