"""Tests for the occupancy's identity fact (``roadmap/pylpg_flakiness.md`` F7).

A car's driving profile is computed from the occupancy, so the car declares a field sized from the occupancy's readable
identity string, and its cache key, a hash of the whole configuration, includes which occupancy it was computed with.
These tests pin the string, the key's sensitivity, the engine's binding and the refusal to build a car whose identity
was never set. The weather had such a fact too, until the preparation phase put its prepared key into the requests
that read it (``roadmap/preparation_phase_spec.md`` §4.5); the car's goes with its own step (PR 17).
"""

import dataclasses
import json
from typing import Any

import pytest
from pylpg.lpgdata import EnergyIntensityType

from hisim.components.generic_car import Car, CarConfig
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnectorConfig
from hisim.config import AUTO, ConfigSizingError, SizingContext
from hisim.config.engine import resolve_all
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Given:
    """The occupancy and the car the tests share."""

    @staticmethod
    def occupancy() -> UtspLpgConnectorConfig:
        """Return the reference household."""
        return UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")

    @staticmethod
    def car() -> Any:
        """Return a car whose identity field is not sized yet."""
        return CarConfig.for_household(name="Car", household_name="CHR01", car_name="Small_Car")

    @classmethod
    def key_of_the_car_beside(cls, occupancy: UtspLpgConnectorConfig) -> str:
        """Return the key view of the car sized from an occupancy."""
        car = cls.car().resolve(SizingContext().with_facts(occupancy_identity=occupancy.identity()))
        return str(car.cache_key_view().to_json())


def test_the_occupancy_identity_says_more_than_the_household_name() -> None:
    """The occupancy identity changes with the energy intensity and the predefined profile file, not only the name.

    The profile filepath routes to different files in predefined-profile mode, and the energy intensity changes the
    computed profile, so both must move the identity.
    """
    baseline = Given.occupancy()
    with_other_intensity = dataclasses.replace(baseline, energy_intensity=EnergyIntensityType.EnergyIntensive)
    with_other_file = dataclasses.replace(baseline, predefined_loadprofile_filepaths="/data/special_profile.csv")

    households = baseline.household if isinstance(baseline.household, list) else [baseline.household]
    assert str(households[0].Name) in baseline.identity()
    assert str(baseline.energy_intensity.value) in baseline.identity()
    assert baseline.identity() != with_other_intensity.identity()
    assert baseline.identity() != with_other_file.identity()
    assert "special_profile.csv" in with_other_file.identity()
    assert "/data/" not in with_other_file.identity(), "the machine-specific directory must not enter the identity"


def test_a_car_key_moves_when_the_occupancy_does() -> None:
    """Changing the occupancy changes the car key."""
    other = dataclasses.replace(Given.occupancy(), energy_intensity=EnergyIntensityType.EnergyIntensive)

    assert Given.key_of_the_car_beside(Given.occupancy()) != Given.key_of_the_car_beside(other)


def test_the_engine_binds_the_occupancy_identity_from_the_contribution() -> None:
    """The occupancy's declared contribution reaches a car through the engine.

    Without this test the occupancy's ``SIZING_CONTRIBUTIONS`` registration and the ``identity_facts`` compute would be
    executed by no test, so a typo in the fact name would pass the suite and fail only in a real car scenario.
    """
    occupancy, car = Given.occupancy(), Given.car()
    assert car.occupancy_identity is AUTO

    resolved_car = resolve_all([occupancy, car], seed=SizingContext())[1]

    assert resolved_car.occupancy_identity == occupancy.identity()


def test_a_vacuous_identity_is_refused_like_auto() -> None:
    """``None`` (a JSON ``null``) and the empty string count as unresolved, not as a resolved identity.

    Both used to slip past the AUTO guard and put a meaningless value into the cache key -- the
    incomplete-key hole F7 closes, reopened through the wire path.
    """
    with pytest.warns(RuntimeWarning, match="occupancy_identity"):
        nulled = CarConfig.from_dict({**json.loads(Given.car().to_json()), "occupancy_identity": None})
    assert "occupancy_identity" in nulled.auto_fields()

    emptied = Given.car()
    emptied.occupancy_identity = ""
    with pytest.raises(ConfigSizingError, match="occupancy_identity"):
        Car(config=emptied, my_simulation_parameters=SimulationParameters.one_day_only(year=2021))


def test_a_car_cannot_be_built_without_knowing_its_occupancy() -> None:
    """A car whose ``occupancy_identity`` is still ``AUTO`` is refused at construction, and the message says how to state it.

    This is what makes the fix hold: no run can write a cache entry under an incomplete key.
    """
    with pytest.raises(ConfigSizingError, match=r"config\.occupancy_identity = my_occupancy_config\.identity\(\)"):
        Car(config=Given.car(), my_simulation_parameters=SimulationParameters.one_day_only(year=2021))
