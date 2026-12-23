"""Tests for the economics-only handler (``hisim/renovisor/economics_only.py``).

A measure priced in the lifecycle economics only writes no HiSim target, reports the economics as its target, and
states whether its energy effect is missing from the figures; the report and the economics stage record list the
measures whose effect on energy use is missing. While ``not_implemented_yet.yaml`` lists such a measure
at measure level, the list wins and the report stays as it was; the tests below take the entry out to see the handler.
"""

import copy
from typing import Any, Dict, List, Mapping, Tuple

import pytest

from hisim.renovisor.apply import AppliedPackage, MeasureContext, MeasureRegistry, apply
from hisim.renovisor.apply_types import MeasureLine
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import EconomicsStageRecords
from hisim.renovisor.economics_only import EconomicsOnly, EconomicsOnlySpec, UnsimulatedOccurrence
from hisim.renovisor.report import MappingReport
from hisim.renovisor.request import CatalogueTable, Measure, Request
from hisim.renovisor.vocabulary import EnergyEffect, ReportStatus
from hisim.renovisor.whitelist import ItemKind, Whitelist, WhitelistEntry


def anchor() -> Request:
    """Return the vendored mockup as a validated request."""
    return Request.parse(copy.deepcopy(ContractFiles.request_mockup()))


def without_measure_entries(*measure_ids: str, extra: Tuple[WhitelistEntry, ...] = ()) -> Whitelist:
    """Return the committed list without the measure-level entries of *measure_ids*, plus *extra* entries."""
    kept = [
        entry
        for entry in Whitelist.load().entries()
        if not (entry.kind is ItemKind.MEASURE and entry.item in measure_ids)
    ]
    return Whitelist([*kept, *extra])


def applied_alone(entry: Mapping[str, Any], whitelist: Whitelist) -> AppliedPackage:
    """Apply one measure to the mockup's house with *whitelist*."""
    return apply(anchor(), (Measure.from_dict(entry),), whitelist)


def option_lines(applied: AppliedPackage) -> Dict[str, Tuple[ReportStatus, Any]]:
    """Return the first measure's option lines as ``name -> (status, note)``."""
    return {line.name: (line.status, line.note) for line in applied.measures[0].options}


@pytest.mark.base
class TestTheSpecs:
    """The table names catalogue measures and options, and says of each measure whether it changes energy use."""

    #: The measures that change no energy use, but for an occurrence their condition picks out.
    ZERO_ENERGY = {
        "facade_surface",
        "roof_covering",
        "consumer_unit",
        "hygrothermal_assessment",
        "ventilation_concept",
        "wooden_beam_end_survey",
        "airtightness_test",
        "overheating_risk_assessment",
        "electrical_grid_capacity_check",
        "vehicles",
    }
    #: The measures with a condition, and the option it reads.
    CONDITIONAL = {"roof_covering": "reflective_paint", "vehicles": "cars"}

    def test_every_spec_names_a_catalogue_measure(self) -> None:
        """A spec for a measure the catalogue lacks would bind a function nobody calls."""
        assert set(EconomicsOnly.SPECS) <= set(CatalogueTable.ids())

    @pytest.mark.parametrize("measure_id", sorted(EconomicsOnly.SPECS))
    def test_every_option_a_spec_reads_is_an_option_of_its_measure(self, measure_id: str) -> None:
        """``priced_by`` names options the catalogue gives the measure."""
        names = EconomicsOnly.SPECS[measure_id].priced_by

        assert [name for name in names if CatalogueTable.option(measure_id, name) is None] == []

    def test_a_condition_reads_an_option_of_its_measure(self) -> None:
        """Only the roof covering and the vehicles have a condition, and each reads an option the catalogue has."""
        conditional = {measure_id for measure_id, spec in EconomicsOnly.SPECS.items() if spec.not_simulated_when is not None}

        assert conditional == set(self.CONDITIONAL)
        assert all(CatalogueTable.option(measure_id, name) is not None for measure_id, name in self.CONDITIONAL.items())

    def test_every_measure_but_the_zero_energy_ones_changes_energy_use(self) -> None:
        """Every other spec measure changes energy use that HiSim does not simulate."""
        zero = {measure_id for measure_id, spec in EconomicsOnly.SPECS.items() if spec.energy_effect is EnergyEffect.NONE}

        assert zero == self.ZERO_ENERGY
        assert len(EconomicsOnly.SPECS) == 26

    def test_the_electricity_only_measures_change_energy_use(self) -> None:
        """Each is an economics-only measure whose effect can be missing; a zero-energy one would be named to no purpose."""
        always = {measure_id for measure_id, spec in EconomicsOnly.SPECS.items() if spec.energy_effect is EnergyEffect.NOT_SIMULATED}

        assert EconomicsOnly.ELECTRICITY_ONLY <= always | set(self.CONDITIONAL)

    def test_no_economics_only_measure_is_also_modelled_as_insulation(self) -> None:
        """An insulation layer acts on the simulation; an economics-only measure must not."""
        assert set(EconomicsOnly.SPECS).isdisjoint(MeasureRegistry.INSULATION)


@pytest.mark.base
class TestTheEffectOfAnOccurrence:
    """`EconomicsOnlySpec.effect_of`: an option value can make a measure's energy effect missing."""

    SPEC = EconomicsOnly.SPECS["roof_covering"]

    @pytest.mark.parametrize(
        "options, expected",
        [
            ({}, EnergyEffect.NONE),
            ({"type_of_system": "clay_tiles"}, EnergyEffect.NONE),
            ({"reflective_paint": False}, EnergyEffect.NONE),
            ({"reflective_paint": True}, EnergyEffect.NOT_SIMULATED),
        ],
    )
    def test_an_occurrence_the_condition_picks_out_is_not_simulated(self, options: Dict[str, Any], expected: EnergyEffect) -> None:
        """Only a reflective paint switches the roof covering's effect; anything else keeps the spec's own."""
        assert self.SPEC.effect_of(options) is expected

    def test_a_spec_of_not_simulated_stays_not_simulated(self) -> None:
        """Without a condition, the spec's own effect is returned whatever the options say."""
        spec = EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None)

        assert spec.effect_of({"reflective_paint": False}) is EnergyEffect.NOT_SIMULATED


@pytest.mark.base
class TestTheConditions:
    """`UnsimulatedOccurrence`: which occurrences of a measure change energy use."""

    #: The records of one car each.
    HOME = {"drivetrain": "electric", "charging_location": "home"}
    MIXED = {"drivetrain": "electric", "charging_location": "mixed"}
    WORK = {"drivetrain": "electric", "charging_location": "work"}
    DIESEL = {"drivetrain": "diesel"}

    @pytest.mark.parametrize("options, expected", [({"reflective_paint": True}, True), ({"reflective_paint": False}, False), ({}, False)])
    def test_paints_the_roof_reflectively(self, options: Dict[str, Any], expected: bool) -> None:
        """Only a stated reflective paint does."""
        assert UnsimulatedOccurrence.paints_the_roof_reflectively(options) is expected

    @pytest.mark.parametrize(
        "cars, expected",
        [
            ([HOME], True),
            ([MIXED], True),
            ([WORK], False),
            ([DIESEL], False),
            ([{"drivetrain": "gasoline"}], False),
            ([DIESEL, WORK], False),
            ([DIESEL, WORK, MIXED], True),
            ([{"drivetrain": "electric"}], True),
            ([{"charging_location": "work"}], False),
            ([], False),
        ],
    )
    def test_charges_a_car_at_home(self, cars: List[Dict[str, Any]], expected: bool) -> None:
        """One car charged at home, fully or partly or without saying where, is enough; fuel cars and cars charged at work are not."""
        assert UnsimulatedOccurrence.charges_a_car_at_home({"cars": cars}) is expected

    def test_no_stated_cars_charge_nothing(self) -> None:
        """An occurrence without the option ``cars`` names no car."""
        assert UnsimulatedOccurrence.charges_a_car_at_home({}) is False


@pytest.mark.base
class TestTheHandler:
    """One measure of each kind through `EconomicsOnly.apply`, with its list entry taken out."""

    def test_a_zero_energy_measure_is_used_for_the_economics(self) -> None:
        """``consumer_unit``: ``used``, the economics as its target, the NONE note, no option lines."""
        applied = applied_alone({"id": "consumer_unit", "options": {}}, without_measure_entries("consumer_unit"))

        line = applied.measures[0]
        assert line.status is ReportStatus.USED
        assert line.targets == [EconomicsOnly.TARGET]
        assert line.note == EconomicsOnly.NOTES[EnergyEffect.NONE]
        assert line.options == []
        assert [measure.id for measure in applied.occurrences] == ["consumer_unit"]

    def test_an_unsimulated_measure_is_approximated_and_its_priced_option_used(self) -> None:
        """``chimney_removal``: ``approximated`` with the NOT_SIMULATED note; ``extent`` selects the price."""
        applied = applied_alone({"id": "chimney_removal", "options": {"extent": "complete"}}, without_measure_entries("chimney_removal"))

        line = applied.measures[0]
        assert line.status is ReportStatus.APPROXIMATED
        assert line.note == EconomicsOnly.NOTES[EnergyEffect.NOT_SIMULATED]
        assert line.targets == [EconomicsOnly.TARGET]
        assert option_lines(applied) == {"extent": (ReportStatus.USED, EconomicsOnly.PRICED_BY_NOTE)}

    @pytest.mark.parametrize("location, status, effect", [
        ("home", ReportStatus.APPROXIMATED, EnergyEffect.NOT_SIMULATED),
        ("work", ReportStatus.USED, EnergyEffect.NONE),
    ])
    def test_where_a_car_is_charged_decides_its_effect(self, location: str, status: ReportStatus, effect: EnergyEffect) -> None:
        """``vehicles``: an electric car charged at home draws on the home's meter, one charged at work does not."""
        cars = [{"drivetrain": "electric", "charging_location": location}]

        applied = applied_alone({"id": "vehicles", "options": {"cars": cars}}, without_measure_entries("vehicles"))

        assert applied.measures[0].status is status
        assert applied.measures[0].note == EconomicsOnly.NOTES[effect]

    def test_an_option_value_switches_the_effect_and_an_unread_option_goes_to_the_list(self) -> None:
        """``roof_covering`` with reflective paint is NOT_SIMULATED; ``condition`` is no price input and is listed."""
        condition = WhitelistEntry(kind=ItemKind.MEASURE, item="roof_covering.condition", note="no price input", tracked=("hisim-test",))
        whitelist = without_measure_entries("roof_covering", extra=(condition,))

        applied = applied_alone(
            {"id": "roof_covering", "options": {"type_of_system": "clay_tiles", "reflective_paint": True, "condition": "good"}}, whitelist
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.APPROXIMATED
        assert line.note == EconomicsOnly.NOTES[EnergyEffect.NOT_SIMULATED]
        assert option_lines(applied) == {
            "type_of_system": (ReportStatus.USED, EconomicsOnly.PRICED_BY_NOTE),
            "reflective_paint": (ReportStatus.USED, EconomicsOnly.PRICED_BY_NOTE),
            "condition": (ReportStatus.NOT_IMPLEMENTED_YET, "no price input"),
        }

    def test_the_house_state_is_written_before_the_handler_runs(self) -> None:
        """``window_thermal_covers`` keeps writing ``building.window.thermocover``, and has no simulation target."""
        applied = applied_alone({"id": "window_thermal_covers", "options": {}}, without_measure_entries("window_thermal_covers"))

        assert applied.house["building"]["window"]["thermocover"] is True
        assert applied.measures[0].targets == [EconomicsOnly.TARGET]
        assert applied.measures[0].status is ReportStatus.APPROXIMATED

    def test_a_measure_the_list_carries_stays_listed(self) -> None:
        """With the committed list, the measure-level entry wins: ``not_implemented_yet``, no target, not acted on."""
        applied = applied_alone({"id": "chimney_removal", "options": {"extent": "complete"}}, Whitelist.load())

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.targets == []
        assert applied.occurrences == ()


@pytest.mark.base
class TestTheBinding:
    """`EconomicsOnly.bind` puts the handler behind the registry's functions."""

    def test_bind_wraps_every_spec_measure_and_keeps_the_rest(self) -> None:
        """A function of another measure is kept as it is; the input mapping is not changed."""

        def windows(context: MeasureContext) -> None:
            """Stand in for a measure function that is not economics-only."""
            del context

        functions = {"windows": windows}

        bound = EconomicsOnly.bind(functions)

        assert bound["windows"] is windows
        assert set(bound) == {"windows", *EconomicsOnly.SPECS}
        assert functions == {"windows": windows}

    def test_the_handler_runs_the_house_state_first(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The house-state function sees the line before the handler fills it in."""
        calls: List[str] = []

        def house_state(context: MeasureContext) -> None:
            """Record the call and the line's status at that moment."""
            calls.append(context.line.status.value)

        handle = EconomicsOnly.bind({"window_thermal_covers": house_state})["window_thermal_covers"]
        monkeypatch.setitem(MeasureRegistry.BY_ID, "window_thermal_covers", handle)

        applied = applied_alone({"id": "window_thermal_covers", "options": {}}, without_measure_entries("window_thermal_covers"))

        assert calls == ["used"]
        assert applied.measures[0].status is ReportStatus.APPROXIMATED

    def test_the_registry_binds_the_handler_behind_every_spec_measure(self) -> None:
        """No spec measure keeps a bare function: each registry entry is the handler with the measure's spec."""
        unbound = [
            measure_id for measure_id, spec in EconomicsOnly.SPECS.items()
            if getattr(MeasureRegistry.BY_ID[measure_id], "keywords", {}).get("spec") is not spec
        ]

        assert unbound == []


@pytest.mark.base
class TestTheMissingEnergyEffectList:
    """A measure whose energy effect is not simulated flags its line; the report and the stage record list it."""

    @staticmethod
    def report_of(applied: AppliedPackage) -> MappingReport:
        """Return an empty report holding *applied*'s measure lines."""
        report = MappingReport()
        report.set_measures(applied.measures)
        return report

    def test_an_unsimulated_measure_is_listed_in_the_report_and_the_record(self) -> None:
        """``chimney_removal``: its line states the flag, the report lists it, and so does the stage record."""
        applied = applied_alone({"id": "chimney_removal", "options": {"extent": "complete"}}, without_measure_entries("chimney_removal"))

        report = self.report_of(applied)

        assert applied.measures[0].energy_effect_not_simulated is True
        assert report.energy_effect_not_simulated() == ("chimney_removal",)
        assert report.to_json()[MappingReport.ENERGY_EFFECT_NOT_SIMULATED_FIELD] == ["chimney_removal"]
        assert "energy_effect_not_simulated" not in report.to_json()[MappingReport.MEASURES_FIELD][0]
        record = EconomicsStageRecords.of_report(report.to_json())
        assert (record.measures, record.energy_effect_not_simulated) == (("chimney_removal",), ("chimney_removal",))

    def test_a_zero_energy_measure_is_not_listed(self) -> None:
        """``consumer_unit`` changes no energy use: the line states no flag and the list is empty."""
        applied = applied_alone({"id": "consumer_unit", "options": {}}, without_measure_entries("consumer_unit"))

        assert applied.measures[0].energy_effect_not_simulated is False
        assert not self.report_of(applied).energy_effect_not_simulated()

    def test_a_measure_the_list_carries_is_not_listed(self) -> None:
        """With the committed list the measure is acted on by nothing, so no figure leaves its effect out."""
        applied = applied_alone({"id": "chimney_removal", "options": {"extent": "complete"}}, Whitelist.load())

        assert not self.report_of(applied).energy_effect_not_simulated()

    def test_a_flagged_line_the_translation_does_not_act_on_is_not_listed(self) -> None:
        """The report reads the status, not the flag alone: a ``not_implemented_yet`` line is left out."""
        flagged = MeasureLine(id="hydraulic_balancing", status=ReportStatus.APPROXIMATED, energy_effect_not_simulated=True)
        listed = MeasureLine(id="dehumidifier", status=ReportStatus.NOT_IMPLEMENTED_YET, energy_effect_not_simulated=True)
        report = MappingReport()

        report.set_measures([flagged, listed])

        assert report.energy_effect_not_simulated() == ("hydraulic_balancing",)
