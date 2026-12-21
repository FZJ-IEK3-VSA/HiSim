"""Test that the LoadProfileGenerator connector scales its profiles with the number of households.

The profiles come from the **local pylpg install**. This test used
to run against a remote service, which meant a gateway timeout at the far end failed the build
for reasons that had nothing to do with HiSim -- and, before the fallback chain was deleted
(roadmap/pylpg_flakiness.md F1), meant something worse: an unreachable service quietly
substituted a shipped profile for a *different* household, so the ratios below were computed
from two unrelated profiles and then asserted to be exactly 2x. Generating locally makes the
test depend on nothing but this machine.

Duplicated households in USE_LOCAL_LPG mode now get distinct profiles: the first occurrence of a
household type keeps the generator's default seed and every later duplicate gets a stable seed
derived from its request guid. Sums therefore scale with the household count within a stochastic
band, and the summed peak lies strictly below N times the single-household peak (a coincidence
factor below N) instead of lining up exactly.

The local_lpg marker selects it, because it needs the local LoadProfileGenerator.
"""

import datetime
import hashlib
import json
import os
import pathlib
import subprocess
import sys
from typing import List, Tuple

import pytest
from pylpg.lpgdata import (
    ChargingStationSets,
    EnergyIntensityType,
    Households,
    TransportationDeviceSets,
    TravelRouteSets,
)
from pylpg.lpgpythonbindings import JsonReference

from hisim import log
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components.loadprofilegenerator_utsp_connector import (
    LpgDataAcquisitionMode,
    UtspLpgConnector,
    UtspLpgConnectorConfig,
)
from hisim.caching import CacheEntry
from hisim.config import ComponentID
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

#: The five series an occupancy publishes, used for bit-for-bit comparisons and hashes.
OCCUPANCY_SERIES = (
    "electricity_consumption",
    "heating_by_devices",
    "water_consumption",
    "heating_by_residents",
    "number_of_residents",
)

#: The hash of a single CHR01 household's full-year 2021 series on main before duplicate seeding,
#: measured with the local LPG and the default configuration below. A seed applied to a single
#: household or a changed single-household loading path would move it.
SINGLE_CHR01_SERIES_SHA256 = "493236263fdfec3f9f89f5da2ea488aa0a6e32c7ad7651a713937e0364b83496"

#: Measured 2021 deviations of two seeded CHR02 duplicates from 2 x one household with the local LPG:
#: electricity 0.27 %, device heat 1.03 %, water 1.38 %, resident heat 0.19 %, residents 0.12 %.
#: The 5 % band leaves roughly 3.5x headroom over the largest measured stochastic series deviation.
DUPLICATE_YEARLY_SPREAD_BAND_RELATIVE = 0.05
#: The LPG seed also chooses bodily-activity profiles, so even the resident count is not exactly additive;
#: its measured 2021 deviation is 0.12 %, pinned here to 0.3 % to catch a dropped or mis-scaled household.
RESIDENT_COUNT_SPREAD_BAND_RELATIVE = 0.003


def series_of(occupancy: UtspLpgConnector) -> List[list]:
    """Return the five published series of an occupancy, in the order of :data:`OCCUPANCY_SERIES`.

    Args:
        occupancy: the occupancy whose series are read.

    Returns:
        List[list]: the five series, one value per timestep.
    """
    return [getattr(occupancy, name).tolist() for name in OCCUPANCY_SERIES]


def cache_entries_of(occupancy: UtspLpgConnector) -> List[CacheEntry]:
    """Return the cache entry of every household of an occupancy, in list order.

    Args:
        occupancy: the occupancy, its profile read.

    Returns:
        List[CacheEntry]: one entry per calcspec.
    """
    store = LpgProfileStore(occupancy.my_simulation_parameters.cache_locations(), LocalPylpgSource(base_calculation_index=1))
    calcspecs = UtspLpgConnectorConfig.calcspecs_of_the_households(occupancy.utsp_config, occupancy.my_simulation_parameters)
    return [store.entry_of(calcspec) for calcspec in calcspecs]


def series_hash(occupancy: UtspLpgConnector) -> str:
    """Return the SHA-256 hash of an occupancy's five published series.

    Args:
        occupancy: the occupancy whose series are hashed.

    Returns:
        str: the hexadecimal digest of the JSON-serialized series.
    """
    encoded = json.dumps(series_of(occupancy), separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@pytest.mark.local_lpg
def test_occupancy_scaling_with_local_lpg(tmp_path: pathlib.Path) -> None:
    """Catches duplicate profiles lining up identically so the summed peak equals N times one household's.

    The one-household baseline's sums are all non-zero. The two identical CHR02 households are seeded
    differently, so their stochastic yearly sums stay within the measured duplicate-spread band of twice
    one household (largest measured 2021 deviation 1.38 %, asserted at 5 %), and the resident count, which
    also varies with the LPG seed's activity choices, stays within its tight measured 0.3 % band. Their
    summed electricity peak is strictly below twice the single peak (coincidence factor < 1 relative to two
    independent copies). The old assertion of exact 2x instantaneous equality pinned the bug of identical
    duplicate profiles.
    """
    household = Households.CHR02_Couple_30_64_age_with_work
    one, single_mode = build_lpg_utsp_connector(household, tmp_path)
    assert single_mode == LpgDataAcquisitionMode.USE_LOCAL_LPG
    single_sums = {name: sum(getattr(one, name).tolist()) for name in OCCUPANCY_SERIES}
    assert all(value > 0 for value in single_sums.values()), f"baseline series must be non-zero: {single_sums}"
    single_peak = max(one.electricity_consumption)
    assert single_peak > 0, "baseline electricity peak must be non-zero"

    household_list = [household, household]
    two, pair_mode = build_lpg_utsp_connector(household_list, tmp_path)
    assert pair_mode == LpgDataAcquisitionMode.USE_LOCAL_LPG
    pair_sums = {name: sum(getattr(two, name).tolist()) for name in OCCUPANCY_SERIES}
    assert all(value > 0 for value in pair_sums.values()), f"pair series must be non-zero: {pair_sums}"

    log.information(f"number of residents in 1 household {single_sums['number_of_residents']}")
    log.information(f"number of residents in {len(household_list)} households {pair_sums['number_of_residents']}")

    for name, single_sum in single_sums.items():
        expected_pair_sum = len(household_list) * single_sum
        relative_deviation = abs(pair_sums[name] - expected_pair_sum) / expected_pair_sum
        log.information(f"{name} relative deviation from 2 x single: {relative_deviation:.4f}")
        band = RESIDENT_COUNT_SPREAD_BAND_RELATIVE if name == "number_of_residents" else DUPLICATE_YEARLY_SPREAD_BAND_RELATIVE
        # The first occurrence keeps the single household's seed and only the duplicate is reseeded, so
        # two copies differ from 2 x one household by the duplicate's yearly spread within the measured band.
        assert pair_sums[name] == pytest.approx(expected_pair_sum, rel=band), name

    summed_peak = max(two.electricity_consumption)
    raw_coincidence_factor = summed_peak / (len(household_list) * single_peak)
    log.information(
        f"coincidence factor relative to 2 x single peak: {raw_coincidence_factor:.4f} "
        f"(before the fix: 1.0000)"
    )
    assert raw_coincidence_factor < 1.0, (
        f"two independent duplicates must not line up their peaks: summed peak {summed_peak} W "
        f"is not below {len(household_list)} x single peak {single_peak} W"
    )


@pytest.mark.local_lpg
def test_a_single_household_profile_is_bit_identical_to_main(tmp_path: pathlib.Path) -> None:
    """Catches the local seed or a changed request leaking into a single-household run.

    A single CHR01 household's full-year series hash is pinned to the value measured on main before
    duplicate seeding; the first occurrence must keep the generator's default seed, which its calcspec
    states as 0, and a warm rebuild must reproduce the same series bit for bit. The hash was measured
    again under the calcspec key (preparation phase PR 4): the profile computed afresh is the same.
    """
    occupancy, mode = build_lpg_utsp_connector(Households.CHR01_Couple_both_at_Work, tmp_path)
    assert mode == LpgDataAcquisitionMode.USE_LOCAL_LPG

    assert series_hash(occupancy) == SINGLE_CHR01_SERIES_SHA256
    warm, _ = build_lpg_utsp_connector(Households.CHR01_Couple_both_at_Work, tmp_path)
    assert series_of(warm) == series_of(occupancy)


@pytest.mark.local_lpg
def test_duplicate_household_profiles_differ_and_reproduce_across_processes(tmp_path: pathlib.Path) -> None:
    """Catches two CHR01 duplicates sharing one profile, or a rerun differing across cache state or processes.

    The explicit-guid pair is two calcspecs, each with a cache entry of its own. Their electricity
    arrays differ and their yearly sums lie within the measured duplicate-spread band (1.62 % measured for
    CHR01 in 2021, asserted at 5 %); a warm rebuild and a cold subprocess rerun under another PYTHONHASHSEED
    reproduce the full-year series bit for bit.
    """
    household = Households.CHR01_Couple_both_at_Work
    cold, mode = build_lpg_utsp_connector([household, household], tmp_path)
    assert mode == LpgDataAcquisitionMode.USE_LOCAL_LPG
    entries = cache_entries_of(cold)
    assert len({entry.path for entry in entries}) == 2, "an explicit-guid list is one calcspec and one cache entry per household"

    minute_profiles = [LpgProfileStore.read_entry(entry.path) for entry in entries]
    first_electricity = minute_profiles[0].electricity_per_minute_in_kwh
    second_electricity = minute_profiles[1].electricity_per_minute_in_kwh
    assert first_electricity != second_electricity, "duplicated households must not share an identical profile"
    first_sum = sum(first_electricity)
    second_sum = sum(second_electricity)
    assert first_sum > 0 and second_sum > 0
    relative_spread = abs(first_sum - second_sum) / max(first_sum, second_sum)
    log.information(f"duplicate CHR01 yearly electricity relative spread: {relative_spread:.4f}")
    assert relative_spread < DUPLICATE_YEARLY_SPREAD_BAND_RELATIVE, (
        f"duplicate yearly sums differ by {relative_spread:.1%}, outside the {DUPLICATE_YEARLY_SPREAD_BAND_RELATIVE:.0%} band"
    )

    warm, _ = build_lpg_utsp_connector([household, household], tmp_path)
    assert series_of(warm) == series_of(cold)
    expected_hash = series_hash(cold)

    child_directory = tmp_path / "child"
    child_directory.mkdir()
    assert not (child_directory / "cache").exists(), "the child run must start from a cold cache"

    repository_root = pathlib.Path(__file__).resolve().parents[1]
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from pylpg.lpgdata import Households\n"
        "from tests.test_lpg_connector_scaling_with_local_lpg import build_lpg_utsp_connector, cache_entries_of, series_hash\n"
        "occupancy, _ = build_lpg_utsp_connector("
        "[Households.CHR01_Couple_both_at_Work, Households.CHR01_Couple_both_at_Work], Path(sys.argv[1]))\n"
        "print('CACHE_ENTRIES=' + str(len(cache_entries_of(occupancy))))\n"
        "print('SERIES_HASH=' + series_hash(occupancy))\n"
    )
    environment = dict(os.environ)
    environment["PYTHONHASHSEED"] = "12345"
    environment["PYTHONPATH"] = str(repository_root) + os.pathsep + environment.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", code, str(child_directory)],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
        cwd=str(repository_root),
    )
    hash_lines = [line for line in completed.stdout.splitlines() if line.startswith("SERIES_HASH=")]
    assert len(hash_lines) == 1
    assert hash_lines[0].split("=", 1)[1] == expected_hash
    assert "CACHE_ENTRIES=2" in completed.stdout.splitlines()
    assert list((child_directory / "cache").iterdir()), "the cold child run must have written its cache entry"


def build_lpg_utsp_connector(
    households: JsonReference | List[JsonReference],
    directory: pathlib.Path,
) -> Tuple[
    loadprofilegenerator_utsp_connector.UtspLpgConnector,
    loadprofilegenerator_utsp_connector.LpgDataAcquisitionMode,
]:
    """Build an ``UtspLpgConnector`` for the given household reference(s) in a full-year run.

    The cache and simulated results live under ``directory`` so a test never writes into the repository.

    Args:
        households: A single household reference or a list of household references to simulate.
        directory: A scratch directory for the run's cache and result directories.

    Returns:
        A tuple of:
        - The constructed ``UtspLpgConnector`` instance with its profile built.
        - data_acquisition_mode_after_initialization: The ``LpgDataAcquisitionMode`` the connector
          holds after initialization; it is always the configured mode.
    """
    year = 2021
    seconds_per_timestep = 60
    result_path = str(directory / "results")
    travel_route_set = TravelRouteSets.Travel_Route_Set_for_10km_Commuting_Distance
    transportation_device_set = TransportationDeviceSets.Bus_and_one_30_km_h_Car
    charging_station_set = ChargingStationSets.Charging_At_Home_with_11_kW
    energy_intensity = EnergyIntensityType.EnergySaving
    guid = "guid should not be varied automatically"
    data_acquisition_mode = LpgDataAcquisitionMode.USE_LOCAL_LPG

    my_simulation_parameters = SimulationParameters(
        start_date=datetime.datetime(year, 1, 1),
        end_date=datetime.datetime(year + 1, 1, 1),
        seconds_per_timestep=seconds_per_timestep,
        result_directory=result_path,
        post_processing_options=[],
        cache_dir_path=str(directory / "cache"),
    )

    my_occupancy_config = UtspLpgConnectorConfig(
        component_id=ComponentID(name="UTSPConnector"),
        data_acquisition_mode=data_acquisition_mode,
        household=households,
        result_dir_path=result_path,
        travel_route_set=travel_route_set,
        transportation_device_set=transportation_device_set,
        charging_station_set=charging_station_set,
        profile_with_washing_machine_and_dishwasher=True,
        predictive_control=False,
        energy_intensity=energy_intensity,
        guid=guid,
    )

    my_occupancy = UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )
    my_occupancy.set_sim_repo(SimRepository())
    fft.prepare_components(my_occupancy)
    my_occupancy.i_prepare_simulation()
    my_occupancy_data_acquisition_mode_after_initialization = my_occupancy.utsp_config.data_acquisition_mode

    return my_occupancy, my_occupancy_data_acquisition_mode_after_initialization
