"""Tests for ``ConfigBase.cache_key_view``: what a configuration hashes into its cache key and what it leaves out.

Two caches used to hash machine-specific paths -- the LoadProfileGenerator connector its result
directory, the weather its absolute ``source_path`` -- so their entries could never be shared
between machines. These tests pin what is left of that: the base rule and the connector's override --
fields that decide the result move the key, fields that only place the run do not, and a key built from
the repository's own data files contains no absolute path.

The weather and the PV system have left this path entirely. Their series are produced by
``hisim.components.weather.calculation`` and ``hisim.components.generic_pv_system.calculation`` and keyed
under the producer scheme of ``roadmap/cache_service_spec.md`` §3, where a data file is identified by the
hash of its contents and no path is key material at all; ``tests/test_weather_producer.py`` and
``tests/test_pv_series_producer.py`` pin that. ``PVSystemConfig`` still serves below as a sample of a
configuration with no override of its own, because the base rule it demonstrates governs every
configuration that is still keyed this way.
"""

import dataclasses
import re
from typing import Any

import pytest
from pylpg.lpgdata import EnergyIntensityType, Households

from hisim.components.generic_pv_system import PVSystemConfig
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnectorConfig
from hisim.config import ComponentID

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


class Keys:
    """Derives a configuration's key view, and looks inside it."""

    #: A JSON string value that starts at a filesystem root, POSIX (``/``) or Windows (``C:\\``): the shape
    #: of a machine-specific path.
    ABSOLUTE_PATH_VALUE = re.compile(r'"[a-z_]+": "(?:/|[A-Za-z]:\\\\)[^"]*"')

    @classmethod
    def of(cls, config: Any) -> str:
        """The configuration's key view, as hashed by configurations keyed through ``ConfigBase.cache_key_view``.

        Args:
            config: The configuration.

        Returns:
            str: the JSON of ``ConfigBase.cache_key_view``.
        """
        return str(config.cache_key_view().to_json())

    @classmethod
    def absolute_paths_in(cls, material: str) -> list:
        """Every absolute path spelled into key material.

        Args:
            material: The key material.

        Returns:
            list: the offending ``"field": "/..."`` fragments, empty for a portable key.
        """
        return cls.ABSOLUTE_PATH_VALUE.findall(material)


@pytest.mark.base
def test_the_base_view_clears_the_building_and_nothing_else() -> None:
    """The rule every config had before this change is the rule every config keeps.

    Catches: the hook regressing the one normalisation the key always had, which would file the same
    artifact under a different name per house again.
    """
    in_house_a = PVSystemConfig.preset_rooftop("PVSystem")
    in_house_a.component_id = dataclasses.replace(in_house_a.component_id, building="BUI1")
    in_house_b = PVSystemConfig.preset_rooftop("PVSystem")
    in_house_b.component_id = dataclasses.replace(in_house_b.component_id, building="BUI2")

    assert Keys.of(in_house_a) == Keys.of(in_house_b)
    assert in_house_a.component_id.building == "BUI1", "the view must be a copy; the live config keeps its building"
    assert Keys.of(in_house_a) != Keys.of(dataclasses.replace(in_house_a, power_in_watt=1.0))


@pytest.mark.base
def test_where_the_generator_works_does_not_change_the_occupancys_key() -> None:
    """The run-placement field is not key material.

    Catches: a machine's own setting in the key, an absolute path or the generator's working directory, so that
    no entry computed on one machine is ever found on another.
    """
    baseline = UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    elsewhere = dataclasses.replace(baseline, calculation_index_for_local_lpg=4242)

    assert Keys.of(baseline) == Keys.of(elsewhere)
    assert not Keys.absolute_paths_in(Keys.of(baseline)), Keys.absolute_paths_in(Keys.of(baseline))


@pytest.mark.base
def test_what_decides_the_occupancy_profile_still_moves_its_key() -> None:
    """Removing fields from the key must not remove the ones that matter.

    Catches: an over-eager view that clears a field the profile depends on, which would hand one
    household's profile to another.
    """
    baseline = UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")

    other_household = Households.CHR02_Couple_30_64_age_with_work
    assert Keys.of(baseline) != Keys.of(dataclasses.replace(baseline, household=other_household))
    assert baseline.energy_intensity is not EnergyIntensityType.EnergyIntensive, "pick another member below"
    other_intensity = EnergyIntensityType.EnergyIntensive
    assert Keys.of(baseline) != Keys.of(dataclasses.replace(baseline, energy_intensity=other_intensity))


@pytest.mark.base
def test_the_base_rule_survives_an_override() -> None:
    """The building is cleared for a config with its own hook, not only for one without.

    Catches: a hook design that lets a subclass bypass the base rule, so the occupancy key becomes
    house-specific again.
    """
    in_house_a = UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    in_house_b = dataclasses.replace(
        in_house_a, component_id=dataclasses.replace(in_house_a.component_id, building="BUI2")
    )
    in_house_a.component_id = dataclasses.replace(in_house_a.component_id, building="BUI1")

    assert Keys.of(in_house_a) == Keys.of(in_house_b), type(in_house_a).__name__
    assert '"building": null' in Keys.of(in_house_a), type(in_house_a).__name__


@pytest.mark.base
def test_the_view_never_touches_the_live_configuration() -> None:
    """The component reads its configuration after the key is built; the view must be a copy.

    Catches: an override that assigns into ``self``, so that asking for a key changes the run.
    """
    occupancy = UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    occupancy.calculation_index_for_local_lpg = 4242

    Keys.of(occupancy)

    assert occupancy.calculation_index_for_local_lpg == 4242
    assert isinstance(occupancy.component_id, ComponentID)
