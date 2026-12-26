"""How far one watt of an air conditioner moves the building's indoor air: the closed form against two solved steps."""

import pytest

from hisim.caching import CacheSettings
from tests.test_building_window_airing import AiredBuilding


@pytest.fixture(autouse=True)
def fixture_redirected_solar_gain_cache(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Send the building's solar-gain cache into a temporary directory, so the test writes nothing into the tree."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))


@pytest.mark.base
@pytest.mark.parametrize("extra_conductance_in_watt_per_kelvin", [0.0, 300.0])
def test_the_response_is_the_derivative_of_the_solved_step(extra_conductance_in_watt_per_kelvin: float) -> None:
    """The closed form equals the difference of two solved steps 1000 W apart, with the building's ventilation and with 300 W/K more."""
    building = AiredBuilding(AiredBuilding.config(), 26.0, 26.0, has_air_conditioner=True).building
    conductance = building.thermal_conductance_by_ventilation_in_watt_per_kelvin + extra_conductance_in_watt_per_kelvin

    def air_in_celsius(heat_in_watt: float) -> float:
        """Return the solved indoor air temperature, in °C, with this heat to the air node, in W."""
        return float(building.calc_crank_nicolson(
            internal_heat_gains_in_watt=300.0,
            solar_heat_gains_in_watt=800.0,
            outside_temperature_in_celsius=30.0,
            thermal_mass_temperature_prev_in_celsius=25.0,
            thermal_power_delivered_in_watt=heat_in_watt,
            ventilation_conductance_in_watt_per_kelvin=conductance,
        )[2])

    assert building.indoor_air_response_in_kelvin_per_watt(conductance) == pytest.approx(
        (air_in_celsius(0.0) - air_in_celsius(-1000.0)) / 1000.0, rel=1e-9
    )
