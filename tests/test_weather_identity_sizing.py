"""Tests for the identity facts (``roadmap/pylpg_flakiness.md`` F7).

PV, building and car results are computed from an upstream component -- the weather or the occupancy --
but their cache keys used to hash only their own configuration, so two runs with different weathers
could share one entry. Now the upstream config contributes a readable identity string as a sizing fact,
the downstream config declares a field sized from it, and the key (a hash of the whole config) includes
it. These tests pin the identity strings, the key sensitivity, the engine binding on the file path, and
the refusal to build a component whose identity was never set.
"""

import dataclasses
import pathlib
from typing import Any

import pytest
from pylpg.lpgdata import EnergyIntensityType

from hisim import utils
from hisim.components.building.config import BuildingConfig
from hisim.components.generic_car import CarConfig
from hisim.components.generic_pv_system import PVSystemConfig
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnectorConfig
from hisim.components.weather import LocationEnum, WeatherConfig
from hisim.config import AUTO, ConfigSizingError, SizingContext
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.loader import load_energy_system
from hisim.loadtypes import InstallationLocation
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


class Keys:
    """Derives a configuration's key view and inspects its weather identity fields."""

    PARAMETERS = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)

    @classmethod
    def of(cls, config: Any) -> str:
        """Return the configuration key view of a config.

        Args:
            config: a configuration with all sized fields resolved.

        Returns:
            str: the JSON of ``ConfigBase.cache_key_view``.
        """
        return str(config.cache_key_view().to_json())

    @staticmethod
    def sized_from(config: Any, **facts: Any) -> Any:
        """Resolve a config against the given facts only.

        Args:
            config: the configuration.
            **facts: the sizing facts to provide.

        Returns:
            The resolved copy.
        """
        return config.resolve(SizingContext().with_facts(**facts))


@pytest.mark.base
def test_the_weather_identity_names_the_dataset_and_the_file_and_not_the_machine() -> None:
    """The weather identity contains station, data set and the inputs-relative path, and no machine prefix.

    The path below the inputs directory stays because that is where the dataset families live: two
    families could hold a file of the same name, and a bare file stem would let them share cache
    entries. The prefix above the inputs directory is a property of the machine and must not appear,
    otherwise a cache could never be shared between machines.
    """
    aachen = WeatherConfig.preset_aachen("Weather")

    identity = aachen.identity()

    assert identity.startswith("Aachen/")
    assert aachen.data_source.value in identity
    assert pathlib.Path(aachen.source_path).name in identity
    assert utils.get_input_directory() not in identity
    # The dataset directory is the discriminator the file stem alone lacks.
    dataset_directory = pathlib.Path(aachen.source_path).relative_to(utils.get_input_directory()).parts[1]
    assert dataset_directory in identity


@pytest.mark.base
def test_two_datasets_sharing_a_file_name_get_different_identities(tmp_path: pathlib.Path) -> None:
    """Same station file name in two dataset directories under the inputs root must not share an identity.

    Catches: the identity falling back to the bare basename for files under the inputs directory,
    which would key two different climates identically.
    """
    del tmp_path
    inputs = pathlib.Path(utils.get_input_directory())
    aachen = WeatherConfig.preset_aachen("Weather")
    family_a = dataclasses.replace(aachen, source_path=str(inputs / "weather" / "family-a" / "station"))
    family_b = dataclasses.replace(aachen, source_path=str(inputs / "weather" / "family-b" / "station"))

    assert family_a.identity() != family_b.identity()

    # A file outside the inputs directory contributes only its basename, so the machine prefix
    # can never leak into the identity.
    outside = dataclasses.replace(aachen, source_path="/somewhere/machine/specific/station")
    assert "/somewhere" not in outside.identity()
    assert outside.identity().endswith("/station")


@pytest.mark.base
def test_the_occupancy_identity_says_more_than_the_household_name() -> None:
    """The occupancy identity changes with the energy intensity and the predefined profile file, not only the name.

    The profile filepath routes to different files in predefined-profile mode, and the energy intensity changes the
    computed profile, so both must move the identity.
    """
    baseline = UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    with_other_intensity = dataclasses.replace(baseline, energy_intensity=EnergyIntensityType.EnergyIntensive)
    with_other_file = dataclasses.replace(baseline, predefined_loadprofile_filepaths="/data/special_profile.csv")

    households = baseline.household if isinstance(baseline.household, list) else [baseline.household]
    assert str(households[0].Name) in baseline.identity()
    assert str(baseline.energy_intensity.value) in baseline.identity()
    assert baseline.identity() != with_other_intensity.identity()
    assert baseline.identity() != with_other_file.identity()
    assert "special_profile.csv" in with_other_file.identity()
    assert "/data/" not in with_other_file.identity(), "the machine-specific directory must not enter the identity"


@pytest.mark.base
def test_a_pv_key_moves_when_the_weather_does_and_a_building_key_too() -> None:
    """Changing the weather changes the PV key and the building key.

    Before F7 the PV key was identical for Aachen and Seville.
    """
    aachen = WeatherConfig.preset_aachen("Weather").identity()
    seville = WeatherConfig.for_location("Weather", LocationEnum.SEVILLE, 5.7).identity()

    pv = PVSystemConfig.preset_rooftop("PVSystem")
    pv.power_in_watt = 10000.0
    pv.installation_location = InstallationLocation.UNHEATED_SPACE
    building = BuildingConfig.preset_german_single_family_home("Building")

    assert Keys.of(Keys.sized_from(pv, weather_identity=aachen)) != Keys.of(Keys.sized_from(pv, weather_identity=seville))
    # The building also reads the weather's design temperature (D-21), which has to be in the
    # context for it to resolve; it is the same number on both sides, so the identity is what moves.
    assert Keys.of(
        Keys.sized_from(building, weather_identity=aachen, heating_reference_temperature_in_celsius=-7.0)
    ) != Keys.of(
        Keys.sized_from(building, weather_identity=seville, heating_reference_temperature_in_celsius=-7.0)
    )


@pytest.mark.base
def test_a_car_key_moves_when_the_occupancy_does() -> None:
    """Changing the occupancy changes the car key."""
    baseline = UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    other = dataclasses.replace(baseline, energy_intensity=EnergyIntensityType.EnergyIntensive)
    car = CarConfig.for_household(name="Car", household_name="CHR01", car_name="Small_Car")

    assert Keys.of(Keys.sized_from(car, occupancy_identity=baseline.identity())) != Keys.of(
        Keys.sized_from(car, occupancy_identity=other.identity())
    )


@pytest.mark.base
def test_the_engine_binds_the_weather_identity_with_nothing_declared_in_the_file() -> None:
    """On the file path the fact binds without a ``sizing_sources`` line: one weather, one provider.

    Uses the repository's own example file, so this exercises the real loader and engine.
    """
    repository_root = pathlib.Path(__file__).resolve().parents[1]
    model = load_energy_system(repository_root / "energy_systems" / "gas_boiler_household.energy_system.yaml")

    configured = configure_energy_system(model)

    weather_names = [name for name in model.components if isinstance(configured.config_of(name), WeatherConfig)]
    assert len(weather_names) == 1
    expected = configured.config_of(weather_names[0]).identity()
    building_names = [name for name in model.components if isinstance(configured.config_of(name), BuildingConfig)]
    assert building_names, "the example has a building"
    for name in building_names:
        assert configured.config_of(name).weather_identity == expected
        assert configured.config_of(name).weather_identity is not AUTO


@pytest.mark.base
def test_the_engine_binds_the_occupancy_identity_from_the_contribution() -> None:
    """The occupancy's declared contribution reaches a car through the engine, like the weather's does.

    The weather side has an engine-level test; without this one, the occupancy's
    ``SIZING_CONTRIBUTIONS`` registration and the ``identity_facts`` compute were executed by no test,
    so a typo in the fact name would pass the suite and fail only in a real car scenario.
    """
    from hisim.config.engine import resolve_all  # pylint: disable=import-outside-toplevel

    occupancy = UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    car = CarConfig.for_household(name="Car", household_name="CHR01", car_name="Small_Car")
    assert car.occupancy_identity is AUTO

    resolved = resolve_all([occupancy, car], seed=SizingContext(weather_identity="pilot weather"))

    resolved_car = resolved[1]
    assert resolved_car.occupancy_identity == occupancy.identity()


@pytest.mark.base
def test_a_vacuous_identity_is_refused_like_auto() -> None:
    """``None`` (a JSON ``null``) and the empty string count as unresolved, not as a resolved identity.

    Both used to slip past the AUTO guard and put a meaningless value into the cache key -- the
    incomplete-key hole F7 closes, reopened through the wire path.
    """
    import json  # pylint: disable=import-outside-toplevel

    from hisim.components.building.building import Building  # pylint: disable=import-outside-toplevel

    with pytest.warns(RuntimeWarning, match="weather_identity"):
        nulled = BuildingConfig.from_dict(
            {**json.loads(BuildingConfig.preset_german_single_family_home("B").to_json()), "weather_identity": None}
        )
    assert "weather_identity" in nulled.auto_fields()

    emptied = BuildingConfig.preset_german_single_family_home("B2")
    emptied.weather_identity = ""
    with pytest.raises(ConfigSizingError, match="weather_identity"):
        Building(config=emptied, my_simulation_parameters=Keys.PARAMETERS)


@pytest.mark.base
def test_a_building_cannot_be_built_without_knowing_its_weather() -> None:
    """A building whose ``weather_identity`` is still ``AUTO`` is refused at construction.

    This is what makes the fix hold: no run can write a cache entry under an incomplete key.
    """
    from hisim.components.building.building import Building  # pylint: disable=import-outside-toplevel

    config = BuildingConfig.preset_german_single_family_home("Building")
    assert config.weather_identity is AUTO

    with pytest.raises(ConfigSizingError, match="weather_identity"):
        Building(config=config, my_simulation_parameters=Keys.PARAMETERS)
