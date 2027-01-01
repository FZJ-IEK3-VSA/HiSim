"""Tests for the calcspec, the job description of one LoadProfileGenerator household (hisim/lpg/calcspec.py)."""

import contextlib
import io
import json
import types
from typing import Any, cast

import pytest
from pylpg import lpg_execution
from pylpg.lpgdata import EnergyIntensityType, Households, TravelRouteSets
from pylpg.lpgpythonbindings import JsonReference, StrGuid

from hisim.lpg.calcspec import LpgCalcSpec, LpgCatalogueReference
from hisim.lpg.sources import ShippedProfileRequest, ShippedProfileSource

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def chr01_calcspec(random_seed: int = 0) -> LpgCalcSpec:
    """Return the calcspec of CHR01 for 2021 with the given seed and no mobility.

    Args:
        random_seed: the calculation's seed.

    Returns:
        LpgCalcSpec: the calcspec.
    """
    return LpgCalcSpec(
        household=LpgCatalogueReference.of(Households.CHR01_Couple_both_at_Work),
        energy_intensity=EnergyIntensityType.Random,
        travel_route_set=None,
        transportation_device_set=None,
        charging_station_set=None,
        first_day="2021-01-01",
        last_day="2022-01-01",
        random_seed=random_seed,
        lpg_release="LPG11.0.0",
    )


@pytest.mark.base
def test_a_reference_keeps_the_catalogue_entrys_name_and_guid_and_gives_back_an_equal_pylpg_reference() -> None:
    """Catches a reference that loses the guid, or a request that names the household differently than pylpg's catalogue."""
    reference = LpgCatalogueReference.of(Households.CHR01_Couple_both_at_Work)

    assert reference == LpgCatalogueReference(name="CHR01 Couple both at Work", guid="516a33ab-79e1-4221-853b-967fc11cc85a")
    assert reference.json_reference() == Households.CHR01_Couple_both_at_Work
    assert LpgCatalogueReference.of(TravelRouteSets.Travel_Route_Set_for_10km_Commuting_Distance).json_reference() == (
        TravelRouteSets.Travel_Route_Set_for_10km_Commuting_Distance
    )


@pytest.mark.base
@pytest.mark.parametrize(
    "reference",
    [JsonReference(Name="CHR01", Guid=None), JsonReference(Name="CHR01", Guid=StrGuid(StrVal="")), JsonReference(Name="", Guid=StrGuid(StrVal="g"))],
)
def test_a_reference_without_a_name_or_a_guid_is_refused(reference: JsonReference) -> None:
    """Catches a calcspec that names no one catalogue entry, which would share a cache entry with another one."""
    with pytest.raises(ValueError, match="no name or no guid"):
        LpgCatalogueReference.of(reference)


@pytest.mark.base
def test_the_canonical_json_states_every_field_with_its_enum_by_value_in_sorted_order() -> None:
    """Catches a field missing from the key, an enum rendered by name, or keys in another order."""
    rendered = json.loads(chr01_calcspec(random_seed=7).canonical_json())

    assert rendered == {
        "charging_station_set": None,
        "energy_intensity": "Random",
        "first_day": "2021-01-01",
        "household": {"guid": "516a33ab-79e1-4221-853b-967fc11cc85a", "name": "CHR01 Couple both at Work"},
        "last_day": "2022-01-01",
        "lpg_release": "LPG11.0.0",
        "random_seed": 7,
        "transportation_device_set": None,
        "travel_route_set": None,
    }
    assert list(rendered) == sorted(rendered)
    assert chr01_calcspec(random_seed=7).canonical_json() != chr01_calcspec(random_seed=8).canonical_json()


@pytest.mark.base
def test_calcspecs_are_equal_by_value_and_usable_as_keys() -> None:
    """Catches a calcspec compared by identity, so the store would compute one household twice."""
    assert chr01_calcspec() == chr01_calcspec()
    assert len({chr01_calcspec(), chr01_calcspec(), chr01_calcspec(random_seed=1)}) == 2


@pytest.mark.base
def test_an_unseeded_request_writes_the_seed_a_calcspec_states_for_it() -> None:
    """Catches a calcspec of an unseeded household stating another seed than the request pylpg writes without one.

    Before the calcspec, an unseeded request left ``RandomSeed`` alone; pylpg's default settings then write the
    field's default into the request's JSON. The calcspec states that value, so its request is the same file.
    """
    executor = types.SimpleNamespace(calculation_src_directory="/calculation")
    with contextlib.redirect_stdout(io.StringIO()):
        request = lpg_execution.LPGExecutor.make_default_lpg_settings(executor, 2021)  # type: ignore[arg-type]  # only the directory is read

    assert json.loads(cast(Any, request).to_json())["CalcSpec"]["RandomSeed"] == LpgCalcSpec.UNSEEDED_RANDOM_SEED == 0


@pytest.mark.base
def test_numbered_seeds_every_calcspec_upwards_and_skips_a_shipped_profile() -> None:
    """Every calcspec gets the next seed in the order given, equal households too.

    Catches a calcspec left unseeded, two equal households given one seed, a shipped profile counted, or a numbering
    that depends on anything but the order.
    """
    chr01 = chr01_calcspec()
    shipped = ShippedProfileRequest(ShippedProfileSource.DEFAULT_PROFILE_NAME, ShippedProfileSource.result_files(ShippedProfileSource.DEFAULT_PROFILE_NAME, None))

    assert [calcspec.random_seed for calcspec in LpgCalcSpec.numbered([chr01])] == [1]
    assert LpgCalcSpec.numbered([chr01, chr01]) == [chr01_calcspec(random_seed=1), chr01_calcspec(random_seed=2)]
    assert LpgCalcSpec.numbered([chr01, shipped, chr01]) == [chr01_calcspec(random_seed=1), shipped, chr01_calcspec(random_seed=2)]
    assert LpgCalcSpec.numbered([chr01_calcspec(random_seed=7), chr01]) == LpgCalcSpec.numbered([chr01, chr01])
