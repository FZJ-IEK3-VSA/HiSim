"""T-APPLY-LISTED: measures listed at measure level act on nothing, write nothing, and keep specific option notes."""

import copy
from typing import Any, Dict, Set

import pytest

from hisim.renovisor.apply import apply
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.request import CatalogueTable
from hisim.renovisor.vocabulary import ReportStatus
from hisim.renovisor.whitelist import Unmapped
from tests.renovisor.test_apply import (
    TOUCHED,
    anchor_house,
    collapse,
    difference,
    leaves,
    measures_of,
    request_of,
    whitelist,
)

pytestmark = pytest.mark.base

#: The measures not_implemented_yet.yaml lists at measure level on the anchor house, which the list
#: is checked against below: a package carrying only one of them acts on nothing. An independent
#: literal, never read from apply's status, so wrongly listing another measure fails this test.
MEASURE_LEVEL_LISTED_ON_THE_ANCHOR: Set[str] = {
    "window_shading",
    "ventilation_system",
    "shallow_air_tightness_measures",
    "white_appliances",
    "vehicles",
    "diy_sealing_of_air_leaks",
    "window_thermal_covers",
    "air_conditioners",
    "temperature_control_system",
    "optimize_behaviour_for_self_consumption_of_pv",
    "external_foundation_insulation",
    "facade_surface",
    "roof_covering",
    "chimney_removal",
    "dehumidifier",
    "hydraulic_balancing",
    "radiator_reflector_panels",
    "low_energy_lighting",
    "consumer_unit",
    "other_electricity_generation",
    "hygrothermal_assessment",
    "ventilation_concept",
    "wooden_beam_end_survey",
    "airtightness_test",
    "overheating_risk_assessment",
    "electrical_grid_capacity_check",
}

#: measure id -> the options it needs beyond its smallest package to write anything: a shading type
#: is no required option, and only one outside the glass has a house field (contract 12da9bb); a plan
#: that leaves the heating setpoint unset keeps it.
WRITES_ONLY_WITH: Dict[str, Dict[str, Any]] = {
    "window_shading": {"type_of_system": "outside_manual_exterior"},
    "temperature_setpoints": {"heating_setpoint_in_celsius": 19.5},
}


class TestListedMeasureWritesAndResolution:
    """Measure-level listed entries act on nothing, discard intermediate writes, and preserve specific option notes."""

    def test_the_measure_level_list_is_what_the_whitelist_carries_on_the_anchor(self) -> None:
        """The literal set the no-write allowance below uses is the list's own measure-level entries."""
        house = anchor_house()
        listed = {
            measure_id
            for measure_id in CatalogueTable.ids()
            if whitelist().match(Unmapped.measure(measure_id), house) is not None
        }

        assert listed == MEASURE_LEVEL_LISTED_ON_THE_ANCHOR

    @pytest.mark.parametrize("measure_id", sorted(CatalogueTable.ids()))
    def test_a_measure_writes_something_unless_it_writes_what_was_already_there(
        self, measure_id: str
    ) -> None:
        """Every measure leaves a mark on the house, or the value it wrote was already set.

        A measure the table gives no field -- air conditioning since contract 12da9bb, and every
        measure HiSim has no model for -- writes nothing at all, and neither does a measure the
        whitelist matches at measure level: it acts on nothing. Only the literal set derived from
        the list may take that no-change branch, so wrongly listing an implemented measure fails.
        """
        before = anchor_house()
        entry = ProbeSet.package(measure_id)
        entry["options"].update(WRITES_ONLY_WITH.get(measure_id, {}))

        applied = apply(request_of(before), measures_of(entry), whitelist())

        changed = collapse(difference(before, applied.house))
        if measure_id in MEASURE_LEVEL_LISTED_ON_THE_ANCHOR:
            assert applied.measures[0].status is ReportStatus.NOT_IMPLEMENTED_YET, measure_id
            assert not changed, f"{measure_id} is not implemented yet and wrote {sorted(changed)}"
            return
        assert applied.measures[0].status is not ReportStatus.NOT_IMPLEMENTED_YET, (
            f"{measure_id} is classified not_implemented_yet but is not in the anchor's literal list"
        )
        if not TOUCHED[measure_id]:
            assert not changed, f"{measure_id} has no house field and wrote {sorted(changed)}"
            return
        already = {path for path in TOUCHED[measure_id] if path in leaves(before)}
        assert changed or already, f"{measure_id} wrote nothing anywhere"
        assert changed <= TOUCHED[measure_id], f"{measure_id} wrote {sorted(changed - TOUCHED[measure_id])}"

    def test_a_listed_solar_thermal_system_records_no_targets(self) -> None:
        """An oil boiler has no recorded collector wiring, so the measure is listed and acts on nothing."""
        house = anchor_house()
        house["heating"]["type_of_system"] = "conventional_oil_heating"
        before = copy.deepcopy(house)
        applied = apply(
            request_of(house),
            measures_of({"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}),
            whitelist(),
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.note == "No recorded solar-thermal wiring for this generator; the collector is left out."
        assert line.targets == []
        assert line.options
        assert all(option.status is ReportStatus.NOT_IMPLEMENTED_YET for option in line.options)
        assert all(option.note == line.note for option in line.options)
        assert applied.house == before
        assert not applied.layers
        assert not applied.written_paths
        assert not applied.removed_paths
        assert not applied.occurrences

    def test_a_listed_measure_resets_every_option_line_it_defaulted(self) -> None:
        """An unset option defaulted before the measure-level entry must not stay defaulted beside it."""
        house = anchor_house()
        house["heating"]["type_of_system"] = "conventional_oil_heating"
        applied = apply(
            request_of(house),
            measures_of({"id": "solar_thermal_system", "options": {}}),
            whitelist(),
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert [option.name for option in line.options] == ["supplies"]
        assert line.options[0].status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.options[0].note == line.note

    def test_a_listed_measure_preserves_option_specific_unmapped_notes(self) -> None:
        """An option already matched in context.unmapped keeps its specific note instead of the measure note."""
        house = anchor_house()
        house["heating"]["type_of_system"] = "conventional_oil_heating"
        applied = apply(
            request_of(house),
            measures_of(
                {
                    "id": "solar_thermal_system",
                    "options": {
                        "supplies": "dhw_only",
                        "faces": [
                            {
                                "azimuth_in_degree": 180,
                                "tilt_in_degree": 30,
                                "used_area_in_percent": 10,
                                "power_in_watt": 5000,
                                "installation_year": 2025,
                            }
                        ],
                    },
                }
            ),
            whitelist(),
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.targets == []
        by_name = {option.name: option for option in line.options}
        assert by_name["supplies"].status is ReportStatus.NOT_IMPLEMENTED_YET
        assert by_name["supplies"].note == line.note
        assert by_name["faces"].status is ReportStatus.NOT_IMPLEMENTED_YET
        assert by_name["faces"].note == line.note
        assert by_name["faces.power_in_watt"].status is ReportStatus.NOT_IMPLEMENTED_YET
        assert (
            by_name["faces.power_in_watt"].note
            == "Not read; the twin's flat-plate collector is sized by its area, the record's share of its face."
        )
        assert by_name["faces.installation_year"].status is ReportStatus.NOT_IMPLEMENTED_YET
        assert by_name["faces.installation_year"].note == "No HiSim parameter for the age of a new collector."
        assert by_name["faces.installation_year"].note != line.note

    def test_a_listed_measure_discards_its_house_writes_beside_an_acted_on_measure(self) -> None:
        """The loop keeps a listed measure's writes out of a mixed package while keeping the acted-on change."""
        house = anchor_house()
        house["solar_thermal_system"] = {"supplies": "dhw_only", "area_m2": 4.0, "azimuth": 180, "tilt": 30}
        before = copy.deepcopy(house)
        expected = copy.deepcopy(house)
        expected["heating"] = {"type_of_system": "condensing_oil_heating"}
        applied = apply(
            request_of(house),
            measures_of(
                {"id": "heating_system", "options": {"type_of_system": "condensing_oil_heating"}},
                {"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}},
            ),
            whitelist(),
        )

        assert applied.house == expected
        assert difference(before, applied.house) == {"heating.type_of_system", "heating.installation_year"}
        assert not any(path.startswith("solar_thermal_system") for path in applied.written_paths)
        assert not any(layer.measure_id == "solar_thermal_system" for layer in applied.layers)
        assert [measure.id for measure in applied.occurrences] == ["heating_system"]
        listed = applied.measures[1]
        assert listed.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert listed.targets == []
        assert all(option.status is ReportStatus.NOT_IMPLEMENTED_YET for option in listed.options)

    def test_a_listed_measure_discards_its_house_writes_and_occurrence(self) -> None:
        """No measure the whitelist matches at measure level leaves a block or counts as planned."""
        house = anchor_house()
        house.pop("temperature_control", None)
        before = copy.deepcopy(house)
        applied = apply(
            request_of(house),
            measures_of({"id": "temperature_control_system", "options": {"type_of_system": "smart_heating_control_system"}}),
            whitelist(),
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.targets == []
        assert applied.house == before
        assert not applied.occurrences
