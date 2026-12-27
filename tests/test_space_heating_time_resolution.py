"""The space-heating chain delivers the same heat to the building at 900 s as the blessed 60 s golden.

The space-heating buffer is a two-mode buffer (``roadmap/two_mode_buffer_spec.md``, decision 23 of
``roadmap/hydronic_part_load_spec.md``): at and below the part-load threshold (600 s) an iterated mixed node, above
it a start-of-step node. Without a buffer the pipe water is solved exactly at every step length. This module
compares the blessed full-year 60 s and 900 s goldens (fast ``base`` check); the live week-convergence runs live in
per-twin ``tests/test_space_heating_time_resolution_*.py`` modules so Pants runs them in parallel and caches each
twin against only its own YAML and components.
"""

from pathlib import Path
from typing import Any, ClassVar, Mapping, Tuple

import pytest

from scripts.golden_kpis import load_golden
from tests.space_heating_time_resolution_helper import SpaceHeatingWeekRuns
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE

__all__ = ["SpaceHeatingGoldenRuns", "SpaceHeatingWeekRuns"]


class SpaceHeatingGoldenRuns:
    """The delivered heat of a twin's committed full-year 60 s and 900 s goldens."""

    #: The repository's root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The twins whose delivered heat may not depend on the step length: four with a space-heating buffer, two without.
    TWINS: ClassVar[Tuple[str, ...]] = (
        "household_gas_building_sizer",
        "household_pellets_building_sizer",
        "household_heatpump_building_sizer",
        "household_heatpump_solar_thermal_building_sizer",
        "gas_boiler_household",
        "household_district_heating_building_sizer",
    )

    #: The compared resolution's golden parameter set, s: RenoVisor's.
    COMPARED_PARAMETER_SET: ClassVar[str] = "full_year_900s"

    #: The golden parameter set the 900 s year is compared with.
    REFERENCE_PARAMETER_SET: ClassVar[str] = "full_year_60s"

    #: The KPI that is the heat delivered to the building: the distribution system's heating output over the run,
    #: kWh (``HeatDistribution.get_component_kpi_entries``).
    DELIVERED_HEAT_KPI_NAME: ClassVar[str] = "Thermal output energy of heat distribution system"

    @classmethod
    def delivered_heat_leaf(cls, leaves: Mapping[str, Mapping[str, Any]], origin: str) -> Mapping[str, Any]:
        """The one leaf of building ``BUI1`` named :attr:`DELIVERED_HEAT_KPI_NAME`, in kWh.

        Raises:
            AssertionError: When there is not exactly one such leaf, or its unit is not kWh.
        """
        matches = [
            leaf
            for leaf in leaves.values()
            if leaf["name"] == cls.DELIVERED_HEAT_KPI_NAME and leaf["building"] == "BUI1"
        ]
        assert len(matches) == 1, (origin, cls.DELIVERED_HEAT_KPI_NAME, len(matches))
        assert matches[0]["unit"] == "kWh", (origin, matches[0]["unit"])
        return matches[0]

    @classmethod
    def delivered_heat_in_kwh(cls, twin: str, parameter_set: str) -> float:
        """The delivered heat of the twin's committed full-year golden of ``parameter_set``, kWh."""
        path = cls.ROOT / "golden_references" / f"{twin}__{parameter_set}.json"
        return float(cls.delivered_heat_leaf(load_golden(path), str(path))["value"])


@pytest.mark.base
@pytest.mark.parametrize("twin", SpaceHeatingGoldenRuns.TWINS)
def test_the_heat_delivered_to_the_building_at_900_s_is_within_1_percent_of_the_60_s_golden(twin: str) -> None:
    """The blessed year's heat delivered at 900 s lies within 1 % of the twin's blessed full-year 60 s golden."""
    reference = SpaceHeatingGoldenRuns.delivered_heat_in_kwh(twin, SpaceHeatingGoldenRuns.REFERENCE_PARAMETER_SET)
    compared = SpaceHeatingGoldenRuns.delivered_heat_in_kwh(twin, SpaceHeatingGoldenRuns.COMPARED_PARAMETER_SET)
    assert reference > 5000.0
    assert compared == pytest.approx(reference, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE)


@pytest.mark.base
def test_every_space_heating_week_twin_has_a_split_module() -> None:
    """Every twin in :attr:`SpaceHeatingWeekRuns.ITERATED_TWINS` and ``START_OF_STEP_TWINS`` has a split module."""
    assert set(SpaceHeatingWeekRuns.TWIN_MODULES) == set(SpaceHeatingWeekRuns.ITERATED_TWINS)
    assert set(SpaceHeatingWeekRuns.START_OF_STEP_TWINS) <= set(SpaceHeatingWeekRuns.TWIN_MODULES)
