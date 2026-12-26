"""The apartment count a TABULA building derives: at least one, else the truncated count.

Without a stated count, a building whose floor area is scaled away from its TABULA row's reference area gets its floor
area divided by the average apartment area of 92.1 m², truncated. Below 92.1 m² that is 0, and a house of 80 m² would
size its solar-thermal collector, its boiler and its hot-water storage for zero apartments. The derivation therefore
gives at least one apartment; above one average apartment the truncated count is unchanged.
"""

from typing import Optional

import pytest

from hisim.components.building import BuildingConfig, BuildingModelParameters

#: The default German single-family home; its row states one apartment on 121.2 m².
GERMAN_SINGLE_FAMILY_HOME = "DE.N.SFH.05.Gen.ReEx.001.002"


def _apartments(absolute_conditioned_floor_area_in_m2: float, number_of_apartments: Optional[float] = None) -> int:
    """Return the apartment count of the default home scaled to a floor area, in apartments."""
    config = BuildingConfig.for_tabula_code(
        "Building",
        building_code=GERMAN_SINGLE_FAMILY_HOME,
        number_of_apartments=number_of_apartments,
        absolute_conditioned_floor_area_in_m2=absolute_conditioned_floor_area_in_m2,
    )
    config.heating_reference_temperature_in_celsius = -7.0
    return BuildingModelParameters(config).number_of_apartments


@pytest.mark.base
@pytest.mark.parametrize("floor_area_in_m2", [60.0, 80.0, 92.0])
def test_a_house_smaller_than_one_average_apartment_has_one_apartment(floor_area_in_m2: float) -> None:
    """Fails if the truncated count 0 reaches the building, as it did before the lower bound."""
    assert _apartments(floor_area_in_m2) == 1


@pytest.mark.base
def test_a_stated_zero_falls_back_to_the_floor_area_and_still_gives_one() -> None:
    """Fails if a stated 0, which means "derive it", gives 0 apartments for a small house."""
    assert _apartments(60.0, number_of_apartments=0.0) == 1


@pytest.mark.base
@pytest.mark.parametrize(("floor_area_in_m2", "expected_apartments"), [(92.2, 1), (200.0, 2), (300.0, 3)])
def test_above_one_average_apartment_the_count_is_the_truncated_quotient(
    floor_area_in_m2: float, expected_apartments: int
) -> None:
    """Fails if the lower bound changed the count of a house larger than one average apartment."""
    assert _apartments(floor_area_in_m2) == expected_apartments


@pytest.mark.base
def test_a_stated_count_is_kept() -> None:
    """Fails if the lower bound overrode a count the configuration states."""
    assert _apartments(60.0, number_of_apartments=3.0) == 3
