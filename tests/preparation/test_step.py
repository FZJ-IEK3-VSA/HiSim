"""Tests for the declaration of a preparation step (hisim/preparation/step.py): keys, the class constant, the unsized view."""

import pytest

from hisim.components.advanced_battery_bslib import BatteryConfig
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnectorConfig
from hisim.lpg import result_files
from hisim.lpg.sources import ShippedProfileRequest, ShippedProfileSource
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.step import PreparationReadsSizedFieldError, PreparationStep, PreparedKind, UnsizedConfigView
from tests.lpg.test_calcspec import chr01_calcspec
from tests.preparation.doubles import Producer, numbers_of

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@pytest.mark.base
def test_the_lpg_step_files_a_calcspec_under_the_key_of_the_lpg_store() -> None:
    """Catches the phase and the LPG store naming one household's cache entry differently, which would miss every entry."""
    step = PreparationStep(kind=PreparedKind.LPG_HOUSEHOLD_RESULT, requests_of=numbers_of, produce_missing=Producer(), key_module=result_files)
    calcspec = chr01_calcspec()
    assert step.key_of(calcspec) == LpgProfileStore.key_of(calcspec).digest
    assert step.key_of(calcspec) != step.key_of(chr01_calcspec(random_seed=1))
    assert step.cache_key_of(calcspec) == LpgProfileStore.key_of(calcspec)


@pytest.mark.base
def test_the_household_step_files_a_calcspec_and_not_a_shipped_profile_and_the_run_series_files_nothing() -> None:
    """Catches the manifest listing an in-memory result, or leaving out a computed household's cache entry."""
    lpg_step, series_step = PreparationStep.steps_of(UtspLpgConnectorConfig)
    shipped = ShippedProfileRequest(ShippedProfileSource.DEFAULT_PROFILE_NAME, ShippedProfileSource.result_files(ShippedProfileSource.DEFAULT_PROFILE_NAME, None))
    assert lpg_step.files(chr01_calcspec())
    assert not lpg_step.files(shipped)
    assert not series_step.files(chr01_calcspec())


@pytest.mark.base
def test_steps_of_reads_the_class_constant_and_is_empty_without_it() -> None:
    """Catches a class without preparation work given steps, or the household's steps not found."""
    assert [step.kind for step in PreparationStep.steps_of(UtspLpgConnectorConfig)] == [
        PreparedKind.LPG_HOUSEHOLD_RESULT,
        PreparedKind.HOUSEHOLD_RUN_SERIES,
    ]
    assert PreparationStep.steps_of(BatteryConfig) == ()


@pytest.mark.base
def test_the_unsized_view_passes_stated_fields_and_refuses_sized_fields_and_writes() -> None:
    """Catches a step reading a sized field unnoticed, a default swallowing the refusal, or a step changing its configuration."""
    config = BatteryConfig.preset_sized_to_pv("Battery")
    view = UnsizedConfigView(config, PreparedKind.LPG_HOUSEHOLD_RESULT)
    assert view.component_id is config.component_id
    refusal = "LPG_HOUSEHOLD_RESULT of BatteryConfig reads the sized field 'custom_battery_capacity_generic_in_kilowatt_hour'"
    with pytest.raises(PreparationReadsSizedFieldError, match=refusal):
        getattr(view, "custom_battery_capacity_generic_in_kilowatt_hour", None)
    with pytest.raises(TypeError, match="read-only"):
        view.source_weight = 2
