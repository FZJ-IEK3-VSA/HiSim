"""Tests for the occupancy's two preparation steps: what each requests of the preparation phase.

The occupancy declares ``LPG_HOUSEHOLD_RESULT``, its households' minute profiles, and ``HOUSEHOLD_RUN_SERIES``, the
series it publishes, cut from them (``roadmap/preparation_phase_spec.md`` §4.2). These tests pin the requests of each
step and the guids that make duplicated households distinct; what the producers do with the requests is tested in
``tests/lpg/test_store.py`` and ``tests/lpg/test_run_series.py``.
"""

import dataclasses
from typing import ClassVar

import pytest
from pylpg.lpgdata import Households

from hisim.components.loadprofilegenerator_utsp_connector import LpgDataAcquisitionMode, UtspLpgConnectorConfig
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.sources import ShippedProfileRequest, ShippedProfileSource
from hisim.preparation.step import PreparedKind, PreparedResult
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Runs:
    """The run the requests are made for."""

    #: One day of 2021 at 900 s.
    PARAMETERS: ClassVar[SimulationParameters] = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)


def test_a_shipped_profile_is_requested_by_its_name_and_files() -> None:
    """Catches a predefined occupancy requesting a calcspec, or a shipped profile that does not exist passing the phase."""
    config = UtspLpgConnectorConfig.preset_couple_both_at_work("Occupancy")
    name = config.name_of_predefined_loadprofile
    assert name is not None
    [request] = UtspLpgConnectorConfig.lpg_requests_of(config, Runs.PARAMETERS, {})

    assert request == ShippedProfileRequest(name, ShippedProfileSource.result_files(name, config.predefined_loadprofile_filepaths))
    with pytest.raises(KeyError, match="NoSuchHousehold"):
        UtspLpgConnectorConfig.lpg_requests_of(dataclasses.replace(config, name_of_predefined_loadprofile="NoSuchHousehold"), Runs.PARAMETERS, {})


def test_a_computed_occupancy_requests_one_calcspec_per_household_and_refuses_a_calculation_index() -> None:
    """Catches a household list requested as one calcspec, or the retired calculation index silently ignored."""
    config = UtspLpgConnectorConfig.for_household(
        "Occupancy",
        household=[Households.CHR01_Couple_both_at_Work, Households.CHR01_Couple_both_at_Work],
        data_acquisition_mode=LpgDataAcquisitionMode.USE_LOCAL_LPG,
    )

    requests = UtspLpgConnectorConfig.lpg_requests_of(config, Runs.PARAMETERS, {})

    assert requests == list(UtspLpgConnectorConfig.calcspecs_of_the_households(config, Runs.PARAMETERS))
    assert [request.random_seed for request in requests if isinstance(request, LpgCalcSpec)][0] == LpgCalcSpec.UNSEEDED_RANDOM_SEED
    with pytest.raises(ValueError, match="calculation_index_for_local_lpg=3, which is no longer read"):
        UtspLpgConnectorConfig.lpg_requests_of(dataclasses.replace(config, calculation_index_for_local_lpg=3), Runs.PARAMETERS, {})


def test_the_run_series_request_names_the_households_results_the_window_the_timestep_and_the_appliance_flag() -> None:
    """Catches a run series keyed without the window, the timestep or a household, or carrying another occupancy's profiles."""
    config = UtspLpgConnectorConfig.preset_couple_both_at_work("Occupancy")
    first, second = object(), object()
    upstream = {PreparedKind.LPG_HOUSEHOLD_RESULT: (PreparedResult(key="a", result=first), PreparedResult(key="b", result=second))}

    [request] = UtspLpgConnectorConfig.run_series_requests_of(config, Runs.PARAMETERS, upstream)

    assert request.lpg_result_keys == ("a", "b")
    assert request.minute_profiles == (first, second)
    assert (request.year, request.window_start, request.window_end) == (2021, "2021-01-01T00:00:00", "2021-01-02T00:00:00")
    assert request.seconds_per_timestep == 900
    assert request.with_flexible_appliances is config.profile_with_washing_machine_and_dishwasher


def test_duplicated_households_get_guids_counting_down_and_single_ones_guid_1() -> None:
    """Catches two duplicates given one guid, which would seed them alike and compute one household twice."""
    chr01, chr02 = Households.CHR01_Couple_both_at_Work, Households.CHR02_Couple_30_64_age_with_work

    assert UtspLpgConnectorConfig.varied_guids_of([chr01, chr02, chr01]) == ["2", "1", "1"]
    assert UtspLpgConnectorConfig.varied_guids_of([chr01, chr01, chr01]) == ["3", "2", "1"]
    assert UtspLpgConnectorConfig.varied_guids_of([chr02]) == ["1"]
