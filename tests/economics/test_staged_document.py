"""``economics_result.json``: that it validates, that its stacks add up, and that it says ids.

The document is a contract with a frontend that cannot check it, so the checks that matter are
the ones a reader of a chart would otherwise have to trust: the written file matches the shipped
schema, every breakdown sums to the total it belongs to per uncertainty slot, the eight groups
are in one fixed order in both evaluations, nothing in the document is a display label, and every
subject the mapping report named carries its ``measure_id``.

The plan under test is the synthetic one of ``tests/economics/synthetic_stages.py``: a baseline
gas boiler, an envelope measure in year 0 and a heat pump in year 4, priced against a country
whose only price is one the fixture wrote.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import ClassVar, Any, Dict

import pytest

from hisim.economics.carriers import EnergyCarrier, revenue_subject
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.staged import StagedEvaluator
from hisim.economics.staged_document import CostGroup, MeasureWithoutRowError, StagedDocument
from hisim.economics.staged_parameters import PlanYearBounds, StagedParameters
from hisim.economics.subsidies import PayoutKind
from hisim.economics.timeline import CostCategory
from hisim.economics.uncertainty import PerSlot, UncertainValue
from hisim.economics.views import carrier_year_one_bills
from hisim.loadtypes import ComponentType
from hisim.postprocessing.kpi_computation.kpi_structure import KpiAddressStep

from tests.economics.synthetic_stages import (
    SyntheticPlan,
    always_eligible_catalog,
    baseline_stage,
    brownfield_perspective,
    envelope_stage,
    grant_and_soft_loan_catalog,
    heat_pump_stage,
    state_inputs,
    write_database,
)

pytestmark = pytest.mark.base


@pytest.fixture(name="parameters")
def fixture_parameters() -> EconomicParameters:
    """The assumptions the synthetic plan is priced under."""
    return EconomicParameters(
        observation_period_in_years=SyntheticPlan.HORIZON,
        interest_rate=SyntheticPlan.INTEREST_RATE,
        country=SyntheticPlan.COUNTRY,
        price_basis_year=SyntheticPlan.YEAR,
        co2_price_scenario="none",
        apply_subsidies=False,
    )


@pytest.fixture(name="document")
def fixture_document(tmp_path, parameters, database) -> Dict[str, Any]:
    """The written document of the synthetic three-stage plan, read back from disk.

    Read back rather than taken from :meth:`StagedDocument.to_json` on purpose: every assertion
    below is about the file a backend serves, so anything JSON cannot carry has to fail here.
    """
    perspective = brownfield_perspective()
    result = StagedEvaluator(database).evaluate(
        [baseline_stage(), envelope_stage(0), heat_pump_stage(4)], parameters, perspective
    )
    path = tmp_path / StagedDocument.FILE_NAME
    StagedDocument(
        result,
        parameters,
        perspective,
        measure_ids={
            SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation",
            SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system",
        },
    ).write(path)
    document: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return document


@pytest.fixture(name="database", scope="module")
def fixture_database(tmp_path_factory):
    """The synthetic cost database, written once for the whole module."""
    return write_database(str(tmp_path_factory.mktemp("document_cost_database")))


class TestTheSchema:
    """The written file validates, and the schema is strict enough for that to mean something."""

    def test_the_written_document_validates(self, document):
        """The file a backend serves matches ``economics_result.schema.json``."""
        StagedDocument.validate(document)

    def test_the_schema_is_shipped_beside_the_module(self):
        """A packaged HiSim carries the schema, or nothing downstream can check a document.

        The ``$schema`` dialect string is deliberately not asserted: it is an upstream meta
        version and pinning it fails on a dialect upgrade that has no bearing on the document.
        What matters is that the file is there and describes the document's own top level.
        """
        assert StagedDocument.schema_path().is_file()
        schema = StagedDocument.schema()
        assert set(schema["required"]) <= set(schema["properties"])
        assert "plan" in schema["properties"] and "reference" in schema["properties"]

    def test_a_document_missing_a_stack_is_rejected(self, document):
        """The schema would catch a group quietly disappearing from an evaluation."""
        import jsonschema

        broken = json.loads(json.dumps(document))
        broken["plan"]["by_group"].pop(CostGroup.ENERGY.value)
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate(broken)

    def test_a_band_missing_a_slot_is_rejected(self, document):
        """A collapsed band — the one thing the E-spec forbids everywhere — does not validate."""
        import jsonschema

        broken = json.loads(json.dumps(document))
        broken["plan"]["totals"]["npv_in_euro"] = 1234.0
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate(broken)

    def test_an_awarded_row_without_an_amount_is_rejected(self, document):
        """Null is the amount of a refused or undecided scheme only; an award always states a band."""
        import jsonschema

        broken = json.loads(json.dumps(document))
        broken["plan"]["subsidies"] = [
            {
                "scheme": "SOME_LOAN",
                "measure_id": None,
                "stage": 1,
                "status": "awarded",
                "amount_in_euro": None,
                "amount_by_year_in_euro": None,
                "max_amount_in_euro": None,
                "max_amount_for_measure_in_euro": None,
                "binding_cap": None,
                "open_questions": [],
                "note": None,
            }
        ]
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate(broken)
        zero = {"min": 0.0, "best": 0.0, "max": 0.0}
        broken["plan"]["subsidies"][0].update(amount_in_euro=zero, amount_by_year_in_euro=[])
        StagedDocument.validate(broken)

    #: One by_subject row edit per pairing the schema's descriptions promise, each breaking only it.
    #: ``priced`` edits a row with a lifetime, ``lifeless`` one with all four life fields null.
    BROKEN_LIFE_PAIRINGS: ClassVar = [
        ("priced", {"service_life_origin": None}),
        ("lifeless", {"service_life_origin": "cost_database"}),
        ("priced", {"installation_year": None, "installation_year_origin": None}),
        ("lifeless", {"installation_year": 2024}),
        ("lifeless", {"installation_year_origin": "stage"}),
    ]

    @pytest.mark.parametrize("which, edit", BROKEN_LIFE_PAIRINGS)
    def test_a_row_breaking_a_life_pairing_is_rejected(self, document, which, edit):
        """Life and origin, life and year, year and its origin: null together, as the schema says."""
        import jsonschema

        broken = json.loads(json.dumps(document))
        rows = broken["plan"]["by_subject"]
        row = next(
            row for row in rows if (row["service_life_years"] is None) == (which == "lifeless")
        )
        row.update(edit)
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate(broken)

    def test_a_year_whose_origin_the_register_did_not_say_is_accepted(self, document):
        """The one pairing the schema leaves open: a stated year beside a null origin."""
        edited = json.loads(json.dumps(document))
        row = next(row for row in edited["plan"]["by_subject"] if row["installation_year"] is not None)
        row["installation_year_origin"] = None
        StagedDocument.validate(edited)


class TestTheStacksAddUp:
    """E-spec §0: every breakdown sums to its total per slot, to the cent, on the written file.

    Four stacks are checked, because the four charts that read them (V1, V2, V3, V4) each show a
    total beside its parts: the group stack of the totals, the group stack of every year, the
    per-subject NPVs, and the cumulative series against the annual one.
    """

    SLOTS = ("min", "best", "max")

    @pytest.mark.parametrize("variant", ["reference", "plan"])
    def test_the_group_stack_sums_to_the_npv(self, document, variant):
        """Chart V2 stacks the eight groups under the headline NPV."""
        evaluation = document[variant]
        for slot in self.SLOTS:
            stack = sum(band[slot] for band in evaluation["by_group"].values())
            assert stack == pytest.approx(evaluation["totals"]["npv_in_euro"][slot], abs=0.01)

    @pytest.mark.parametrize("variant", ["reference", "plan"])
    def test_the_category_pivot_sums_to_the_npv(self, document, variant):
        """The engine's own categories are the finer cut of the same total."""
        evaluation = document[variant]
        for slot in self.SLOTS:
            stack = sum(band[slot] for band in evaluation["by_category"].values())
            assert stack == pytest.approx(evaluation["totals"]["npv_in_euro"][slot], abs=0.01)

    @pytest.mark.parametrize("variant", ["reference", "plan"])
    def test_the_subject_rows_sum_to_the_npv(self, document, variant):
        """Chart V4 filters the same rows by stage, so they must be the whole of the NPV."""
        evaluation = document[variant]
        for slot in self.SLOTS:
            stack = sum(row["npv_in_euro"][slot] for row in evaluation["by_subject"])
            assert stack == pytest.approx(evaluation["totals"]["npv_in_euro"][slot], abs=0.01)

    @pytest.mark.parametrize("variant", ["reference", "plan"])
    def test_every_year_stack_sums_to_that_years_total(self, document, variant):
        """Chart V1 draws one column per year with a band on the column total."""
        for row in document[variant]["annual"]:
            for slot in self.SLOTS:
                stack = sum(band[slot] for band in row["by_group"].values())
                assert stack == pytest.approx(row["total_nominal_in_euro"][slot], abs=0.01), row["year"]

    @pytest.mark.parametrize("variant", ["reference", "plan"])
    def test_the_cumulative_series_is_the_running_annual_one(self, document, variant):
        """Chart V3's curve and chart V1's columns are two views of one series."""
        evaluation = document[variant]
        running = 0.0
        for annual, cumulative in zip(evaluation["annual"], evaluation["cumulative"], strict=True):
            running += annual["total_nominal_in_euro"]["best"]
            assert cumulative["nominal_in_euro"]["best"] == pytest.approx(running, abs=0.01)


class TestTheDocumentShape:
    """What the document says, beyond the arithmetic: order, ids, stages and unpriced subjects."""

    def test_the_groups_are_the_eight_in_a_fixed_order(self, document):
        """The order is stated once and both evaluations use it, or the colours would shift."""
        expected = [group.value for group in CostGroup]
        assert document["groups"] == expected
        assert list(document["plan"]["by_group"]) == expected
        assert list(document["reference"]["by_group"]) == expected

    def test_measure_ids_are_stamped_from_the_mapping(self, document):
        """Chart V4 needs the measure that created each subject; the baseline's is null."""
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        assert rows[SyntheticPlan.HEAT_PUMP_SUBJECT]["measure_id"] == "heating_system"
        assert rows[SyntheticPlan.ENVELOPE_SUBJECT]["measure_id"] == "external_insulation"
        assert rows[SyntheticPlan.BOILER_SUBJECT]["measure_id"] is None

    def test_every_subject_carries_the_stage_that_bought_it(self, document):
        """The waterfall of chart V4 is a filter on this field and on nothing else."""
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        assert rows[SyntheticPlan.ENVELOPE_SUBJECT]["stage"] == 1
        assert rows[SyntheticPlan.HEAT_PUMP_SUBJECT]["stage"] == 2

    def test_a_kept_subject_no_stage_paid_for_has_no_stage(self, document):
        """The boiler is the house's own and kept: null, as on the reference, never 0 (renovisorissues #65).

        Every plan row with an empty ``investment_by_stage`` and no measure is such a subject.
        """
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        assert rows[SyntheticPlan.BOILER_SUBJECT]["stage"] is None
        for row in rows.values():
            if not row["investment_by_stage"] and row["measure_id"] is None:
                assert row["stage"] is None, row["subject"]

    def test_every_row_splits_its_investment_by_the_stage_that_bought_it(self, document):
        """A stage filter must not count an earlier stage's purchase (renovisorissues #48).

        The envelope measure is bought by stage 1 in year 0 and the heat pump by stage 2 in year 4,
        at the price of that year (the synthetic plan escalates investments at 2 % a year). The
        boiler is the house's own and kept, so no stage bought it and its row lists nothing.
        """
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        envelope = rows[SyntheticPlan.ENVELOPE_SUBJECT]["investment_by_stage"]
        heat_pump = rows[SyntheticPlan.HEAT_PUMP_SUBJECT]["investment_by_stage"]

        assert [entry["stage"] for entry in envelope] == [1]
        assert envelope[0]["investment_in_euro"] == rows[SyntheticPlan.ENVELOPE_SUBJECT]["investment_in_euro"]
        assert [entry["stage"] for entry in heat_pump] == [2]
        assert heat_pump[0]["investment_in_euro"]["best"] == pytest.approx(
            SyntheticPlan.HEAT_PUMP_INVESTMENT_IN_EURO * 1.02**4
        )
        assert rows[SyntheticPlan.BOILER_SUBJECT]["investment_by_stage"] == []

    def test_the_reference_is_not_staged(self, document):
        """One state over the whole horizon: no stage, no split, no measure."""
        for row in document["reference"]["by_subject"]:
            assert row["stage"] is None
            assert row["investment_by_stage"] == []
            assert row["measure_id"] is None

    def test_a_reference_row_carries_no_measure_the_plan_carries_out(self, tmp_path, parameters, database):
        """A subject both variants have is the house's own in the reference (renovisorissues #48).

        The measure map is merged over every stage's mapping report, so the buffer a plan's
        heating_system replaces used to be stamped ``heating_system`` in the reference too, where
        it is the vessel the house already has.
        """
        perspective = brownfield_perspective()
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), envelope_stage(0)], parameters, perspective
        )
        path = tmp_path / StagedDocument.FILE_NAME
        StagedDocument(
            result,
            parameters,
            perspective,
            measure_ids={
                SyntheticPlan.BOILER_SUBJECT: "heating_system",
                SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation",
            },
        ).write(path)
        written = json.loads(path.read_text(encoding="utf-8"))

        reference = {row["subject"]: row for row in written["reference"]["by_subject"]}
        plan = {row["subject"]: row for row in written["plan"]["by_subject"]}
        assert reference[SyntheticPlan.BOILER_SUBJECT]["measure_id"] is None
        assert plan[SyntheticPlan.BOILER_SUBJECT]["measure_id"] == "heating_system"

    def test_an_unpriced_subject_says_so_rather_than_disappearing(self, tmp_path, parameters, database):
        """A measure with no price behind it is in the document, flagged (step 10 §1)."""
        perspective = brownfield_perspective()
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), envelope_stage(0), heat_pump_stage(4)], parameters, perspective
        )
        document = StagedDocument(
            result,
            parameters,
            perspective,
            measure_ids={
                SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation",
                SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system",
            },
            unpriced_subjects={SyntheticPlan.ENVELOPE_SUBJECT},
        ).write(tmp_path / StagedDocument.FILE_NAME)
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        assert rows[SyntheticPlan.ENVELOPE_SUBJECT]["unpriced"] is True
        assert rows[SyntheticPlan.BOILER_SUBJECT]["unpriced"] is False

    def test_the_document_carries_ids_and_no_display_labels(self, document):
        """Ids only: a subject, an asset class and a carrier are named as the engine names them."""
        for row in document["plan"]["by_subject"]:
            assert row["subject"] in {
                SyntheticPlan.BOILER_SUBJECT,
                SyntheticPlan.ENVELOPE_SUBJECT,
                SyntheticPlan.HEAT_PUMP_SUBJECT,
                "ELECTRICITY",
            }
            assert row["asset_class"] in (None, "GasHeater", "WallExternalInsulation", "HeatPump")

    def test_the_stage_rows_carry_year_job_and_measures(self, document):
        """A stage can be traced back to the job that produced it and the measures it added."""
        stages = document["stages"]
        assert [stage["from_year"] for stage in stages] == [0, 0, 4]
        assert stages[2]["job_id"] == "job-heat-pump"
        assert stages[2]["measures"] == ["heating_system"]

    def test_every_year_knows_its_stage_and_no_calendar_year_without_a_start_year(self, document):
        """A plan that names no start year dates nothing — least of all from its weather year.

        The stages' ``simulation_year`` is the year of the weather they were simulated with; a
        2026 plan dated from it put its payback in 2021 (renovisorissues #57).
        """
        assert document["parameters"]["plan_start_year"] is None
        assert document["parameters"]["weather_year"] == SyntheticPlan.YEAR
        for variant in ("reference", "plan"):
            assert all(row["calendar_year"] is None for row in document[variant]["annual"])
        stages = {row["year"]: row["stage"] for row in document["plan"]["annual"]}
        assert (stages[0], stages[4], stages[5]) == (1, 1, 2)

    def test_a_start_year_dates_every_row_and_leaves_the_weather_year_alone(self, tmp_path, parameters, database):
        """``calendar_year`` is ``plan_start_year + year`` on both evaluations; ``weather_year`` stays."""
        perspective = brownfield_perspective()
        start = SyntheticPlan.YEAR + 7
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), envelope_stage(0), heat_pump_stage(4)], parameters, perspective, plan_start_year=start
        )
        document = StagedDocument(result, parameters, perspective).write(tmp_path / "dated.json")
        assert document["parameters"]["plan_start_year"] == start
        assert document["parameters"]["weather_year"] == SyntheticPlan.YEAR
        for variant in ("reference", "plan"):
            assert [row["calendar_year"] for row in document[variant]["annual"]] == [
                start + row["year"] for row in document[variant]["annual"]
            ]
        assert document["plan"]["annual"][0]["calendar_year"] == start

    def test_the_stage_start_of_a_later_stage_is_an_event(self, document):
        """Chart V9's timeline reads the markers rather than re-deriving them from the stages."""
        events = {
            row["year"]: [event["kind"] for event in row["events"]] for row in document["plan"]["annual"]
        }
        assert "stage_start" in events[4]
        assert "investment" in events[4]

    def test_no_catalogue_means_undetermined_and_never_zero(self, document):
        """Step 10 §1: with no catalogue every subsidy row is a question, not a grant of nothing."""
        rows = document["plan"]["subsidies"]
        assert rows, "a plan that buys something must say what it does not know about support"
        for row in rows:
            assert row["status"] == "undetermined"
            assert row["amount_in_euro"] is None
            assert SyntheticPlan.COUNTRY in row["note"]

    @pytest.mark.parametrize("variant", ["reference", "plan"])
    def test_the_headline_monthly_figure_is_the_annuity_over_twelve(self, document, variant):
        """hisim-economics-engine-cyc.6: ``monthly_equivalent_cost_in_euro`` is EAC / 12 in every slot.

        Twelve is written as a literal on purpose: comparing with the constant the document used
        would pass whatever that constant said.
        """
        totals = document[variant]["totals"]
        for slot in ("min", "best", "max"):
            assert totals["monthly_equivalent_cost_in_euro"][slot] == pytest.approx(
                totals["equivalent_annual_cost_in_euro"][slot] / 12.0
            )

    @pytest.mark.parametrize("variant", ["reference", "plan"])
    def test_the_headline_monthly_figure_is_the_npv_as_a_level_payment(self, document, variant):
        """The monthly figure is the NPV times a hand-derived annuity factor, over twelve.

        The test above compares the figure with the document's own EAC, so a wrong annuity would
        pass it on both sides. Here the factor is worked out by hand at the synthetic plan's
        parameters, 3 % over 12 years, with the VDI 2067-1 capital recovery factor
        ``a = i (1 + i)^T / ((1 + i)^T - 1)``:

        - ``1.03^12 = 1.4257608868``
        - ``a = 0.03 x 1.4257608868 / 0.4257608868 = 0.1004620855``

        and the monthly figure is ``NPV x 0.1004620855 / 12``. The NPV is the document's own: it
        is a sum of discounted flows that involves no annuity, so the product checks the annuity
        and the months, and nothing else.
        """
        assert (SyntheticPlan.INTEREST_RATE, SyntheticPlan.HORIZON) == (0.03, 12)
        annuity_factor = 0.1004620855
        totals = document[variant]["totals"]
        for slot in ("min", "best", "max"):
            assert totals["monthly_equivalent_cost_in_euro"][slot] == pytest.approx(
                totals["npv_in_euro"][slot] * annuity_factor / 12.0, rel=1e-9
            )

    def test_the_headline_monthly_figure_is_not_the_first_years_cash(self, document):
        """The two monthly figures differ on the synthetic plan, which pays its envelope in year 0.

        Year 1 carries no investment there but the annuity spreads year 0's purchase over the
        horizon, so equality would mean the new key was wired to the old figure.
        """
        totals = document["plan"]["totals"]
        assert totals["monthly_equivalent_cost_in_euro"]["best"] != pytest.approx(
            totals["monthly_cost_year1_in_euro"]["best"]
        )

    def test_the_monthly_delta_is_the_annuity_delta_over_twelve(self, document):
        """``comparison.monthly_equivalent_cost_delta_in_euro`` is the EAC delta per month."""
        comparison = document["comparison"]
        for slot in ("min", "best", "max"):
            assert comparison["monthly_equivalent_cost_delta_in_euro"][slot] == pytest.approx(
                comparison["equivalent_annual_cost_delta_in_euro"][slot] / 12.0
            )

    def test_the_schema_requires_the_headline_monthly_figure(self, document):
        """A document without it does not validate, so a consumer can rely on its presence."""
        import jsonschema

        for path in (("plan", "totals"), ("comparison",)):
            broken = json.loads(json.dumps(document))
            block = broken
            for key in path:
                block = block[key]
            block.pop(
                "monthly_equivalent_cost_delta_in_euro"
                if path == ("comparison",)
                else "monthly_equivalent_cost_in_euro"
            )
            with pytest.raises(jsonschema.ValidationError):
                StagedDocument.validate(broken)

    def test_a_cash_plan_carries_no_financing_block(self, document):
        """``financing`` is null for a cash purchase rather than an empty list of loans."""
        assert document["plan"]["financing"] is None

    def test_the_comparison_is_plan_minus_reference(self, document):
        """The sign convention of the delta, checked against the two totals it is taken from."""
        delta = document["comparison"]["npv_delta_in_euro"]["best"]
        plan = document["plan"]["totals"]["npv_in_euro"]["best"]
        reference = document["reference"]["totals"]["npv_in_euro"]["best"]
        assert delta == pytest.approx(plan - reference, abs=0.01)

    def test_the_engine_block_names_the_code_that_produced_it(self, document):
        """A stored document says which commit and which specification revision made it.

        The version is compared to a fixed literal rather than to the constant it was written
        from: comparing it to ``StagedDocument.ECONOMICS_VERSION`` passes whatever that constant
        says, so a wrong one would ship. ``cost-spec-v2`` is the specification revision this
        engine implements, and changing it is a decision that belongs in a diff of this line.
        """
        assert document["engine"]["economics_version"] == "cost-spec-v2"
        commit = document["engine"]["hisim_commit"]
        assert commit is None or (isinstance(commit, str) and commit.strip() == commit)

    def test_the_document_states_schema_version_eight(self, document):
        """Version 8: every ``by_subject`` row's required ``source`` (``kpi_address_spec.md``).

        A literal for the same reason as the economics version above. Version 2 (2026-09-24) is
        the format with hisim-economics-engine-cyc.5's awarded-row rules and hisim-economics-engine-cyc.6's required monthly keys;
        version 3 (2026-09-26, hisim-fig7) adds the required ``investment_by_stage`` of every
        ``by_subject`` row; version 4 (2026-09-26, renovisorissues #52) changes what
        ``parameters.escalation.energy`` means — every carrier priced, not only the stated ones —
        and requires ``parameters.energy_prices`` and ``parameters.origins``; version 5
        (2026-09-26, renovisorissues #57 and #58) renames ``parameters.simulation_year`` to
        ``weather_year``, requires ``parameters.plan_start_year`` and dates ``annual[]`` from it
        alone, and requires ``service_life_origin``, ``installation_year``,
        ``installation_year_origin`` and ``note`` on every ``by_subject`` row; version 6
        (2026-09-26, renovisorissues #53 and #54) requires ``parameters.investment_overrides``,
        ``investment_origin`` and ``investment_source`` on every ``by_subject`` row and
        ``max_amount_in_euro`` on every ``subsidies[]`` row; version 7 (2026-09-27, renovisorissues
        #59, hisim-ryw1) requires ``replaces_subjects`` on every ``by_subject`` row, and its
        reference renews the building fabric, so its reference totals are not a version 6's;
        version 8 (2026-10-03, hisim-declarative-systems-b3b.1) requires ``source`` on every ``by_subject`` row;
        version 14 (2026-12-21, renovisorissues #145) requires ``input_values``, ``input_sources`` and ``value_inputs``. A
        document of that shape stating an older version would tell a consumer it could skip what
        the later versions require.
        """
        import jsonschema

        assert document["schema_version"] == 14
        StagedDocument.validate(document)
        for older in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13):
            with pytest.raises(jsonschema.ValidationError):
                StagedDocument.validate({**document, "schema_version": older})

    def test_a_row_without_its_source_is_refused(self, document):
        """Catches a version-8 document whose rows dropped the field a frontend joins KPIs on."""
        import jsonschema

        row = dict(document["plan"]["by_subject"][0])
        del row["source"]
        broken = {**document, "plan": {**document["plan"], "by_subject": [row]}}
        with pytest.raises(jsonschema.ValidationError, match="'source' is a required property"):
            StagedDocument.validate(broken)


class TestTheSourceOfARow:
    """A row's ``source`` is its component's KPI source, ``null`` for every other subject (version 8)."""

    def test_a_component_row_carries_its_components_kpi_source(self, document):
        """Catches the cost row of a HiSim component not joining its KPIs on the same field set."""
        for evaluation in ("reference", "plan"):
            rows = {row["subject"]: row for row in document[evaluation]["by_subject"]}
            boiler = rows[SyntheticPlan.BOILER_SUBJECT]
            assert boiler["source"] == SyntheticPlan.component_source(SyntheticPlan.BOILER_SUBJECT).to_dict()
            assert boiler["source"]["name"] == boiler["subject"]
            assert boiler["source"]["import"] is None and boiler["source"]["instance"] is None
        heat_pump = {row["subject"]: row for row in document["plan"]["by_subject"]}[SyntheticPlan.HEAT_PUMP_SUBJECT]
        assert heat_pump["source"]["member"] == SyntheticPlan.HEAT_PUMP_SUBJECT

    def test_every_other_row_states_null(self, document):
        """Catches an envelope measure, a carrier or a synthetic subject being taken for a component."""
        components = set(SyntheticPlan.COMPONENT_SUBJECTS)
        others = [row for row in document["plan"]["by_subject"] if row["subject"] not in components]
        assert {row["subject"] for row in others} >= {SyntheticPlan.ENVELOPE_SUBJECT}
        assert any(row["kind"] == "carrier" for row in others)
        assert all(row["source"] is None for row in others)

    def test_a_stage_whose_inputs_predate_the_sources_is_refused(self, parameters, database):
        """Catches a document calling every subject a non-component because its file is too old.

        An ``economic_inputs.json`` written before ``component_sources`` existed reads back as
        ``None``, not as "no components"; the document cannot state any row's source from it.
        """
        perspective = brownfield_perspective()
        old_stage = baseline_stage()
        old_stage = replace(old_stage, inputs=replace(old_stage.inputs, component_sources=None))
        result = StagedEvaluator(database).evaluate([old_stage, heat_pump_stage(4)], parameters, perspective)

        with pytest.raises(ValueError, match="Stage 0 was read from an economic_inputs.json written before"):
            StagedDocument(result, parameters, perspective)

    @staticmethod
    def _with_boiler_source(stage, **changes):
        """The stage with the boiler's recorded source changed in the given fields."""
        boiler = SyntheticPlan.BOILER_SUBJECT
        sources = dict(stage.inputs.component_sources)
        sources[boiler] = replace(sources[boiler], **changes)
        return replace(stage, inputs=replace(stage.inputs, component_sources=sources))

    def test_two_stages_differing_only_in_presentation_are_one_component(self, parameters, database):
        """Catches a kept component whose display name or label changed between stages being refused.

        ``display_name`` and ``label`` are presentation; the identity fields decide whether two
        stages name one component, and the first stage's presentation stands.
        """
        perspective = brownfield_perspective()
        renamed = self._with_boiler_source(envelope_stage(4), display_name="Old gas boiler", label="Kessel")
        result = StagedEvaluator(database).evaluate([baseline_stage(), renamed], parameters, perspective)

        document = StagedDocument(result, parameters, perspective).to_json()

        boiler = {row["subject"]: row for row in document["plan"]["by_subject"]}[SyntheticPlan.BOILER_SUBJECT]
        assert boiler["source"] == SyntheticPlan.component_source(SyntheticPlan.BOILER_SUBJECT).to_dict()

    @pytest.mark.parametrize(
        "changes",
        [
            {"import_key": "heating", "instance": None, "path": (KpiAddressStep(import_key="heating", instance=None),)},
            {"import_key": "heating", "instance": "sys-1", "path": (KpiAddressStep(import_key="heating", instance="sys-1"),)},
            {"member": "Boiler2"},
            {"name": "Boiler2"},
        ],
        ids=["import", "instance", "member", "name"],
    )
    def test_two_stages_differing_in_the_place_are_refused(self, parameters, database, changes):
        """Catches one subject silently standing for two components across the stages.

        ``import`` and ``instance`` are the first step of the path, so they change with it.
        """
        perspective = brownfield_perspective()
        other = self._with_boiler_source(envelope_stage(4), **changes)
        result = StagedEvaluator(database).evaluate([baseline_stage(), other], parameters, perspective)

        with pytest.raises(ValueError, match="The subject 'GenericBoiler' is two components across the stages"):
            StagedDocument(result, parameters, perspective)

    def test_another_assembly_at_the_same_place_is_the_plans_and_not_the_references(self, parameters, database):
        """A plan that exchanges the assembly of an import states the new one in its rows and the old one in the reference's.

        Catches such a plan being refused, as every plan would be that replaces a heat generator, and a reference row that
        names the assembly only the plan installs.
        """
        perspective = brownfield_perspective()
        old = self._with_boiler_source(baseline_stage(), assembly="heating/gas_condensing_boiler")
        new = self._with_boiler_source(envelope_stage(4), assembly="heating/pellet_boiler")
        result = StagedEvaluator(database).evaluate([old, new], parameters, perspective)

        document = StagedDocument(result, parameters, perspective).to_json()

        for side, assembly in (("reference", old), ("plan", new)):
            boiler = {row["subject"]: row for row in document[side]["by_subject"]}[SyntheticPlan.BOILER_SUBJECT]
            assert boiler["source"] == assembly.inputs.component_sources[SyntheticPlan.BOILER_SUBJECT].to_dict()

    def test_two_stages_differing_only_below_the_first_step_of_the_path_are_refused(self, parameters, database):
        """Catches the comparison reading only ``import``/``instance`` and missing a deeper path step."""
        outer = KpiAddressStep(import_key="heating", instance="sys-1")
        imported = {"import_key": "heating", "instance": "sys-1"}
        perspective = brownfield_perspective()
        first = self._with_boiler_source(baseline_stage(), path=(outer,), **imported)
        deeper = self._with_boiler_source(
            envelope_stage(4), path=(outer, KpiAddressStep(import_key="boiler", instance=None)), **imported
        )
        result = StagedEvaluator(database).evaluate([first, deeper], parameters, perspective)

        with pytest.raises(ValueError, match="The subject 'GenericBoiler' is two components across the stages"):
            StagedDocument(result, parameters, perspective)


class TestTheParametersBlock:
    """``parameters`` states the assumptions *and* is a legal ``--parameters`` file (step 13 §1.4).

    Input and output were two vocabularies until step 13: the block echoed ``horizon_years`` and
    ``perspective_id`` while the command read the engine's own field names, so the block a reader
    copied out of a document was rejected key by key when they handed it back. It is one table of
    keys now, which is why ``subsidy_mode`` and ``financing`` — the two inputs the block did not
    echo — are in it.
    """

    def test_it_echoes_the_subsidy_mode_the_plan_ran_under(self, document):
        """The synthetic perspective admits no scheme, and the document says so."""
        assert document["parameters"]["subsidy_mode"] == "none"

    def test_it_echoes_the_financing_the_plan_ran_under(self, document):
        """A cash purchase is a statement, not an absent key."""
        assert document["parameters"]["financing"] == {"kind": "cash"}

    def test_every_key_of_it_is_a_key_the_command_accepts(self, document):
        """Which is what makes a document's assumptions a runnable input file."""
        from hisim.economics.staged_parameters import ParameterKeys

        assert set(document["parameters"]) == set(ParameterKeys.ACCEPTED)

    @pytest.mark.parametrize("required", ["weather_year", "plan_start_year"])
    def test_version_five_requires_the_weather_year_and_the_plan_start_year(self, document, required):
        """A block missing either key is not a version 5 block — whatever else it carries.

        This pins the two required keys and nothing more: the schema leaves the block open to
        further keys, so a stray ``simulation_year`` is refused by ``staged --parameters``
        (``parameters.unknown_key``), not by the schema.
        """
        import jsonschema

        missing = json.loads(json.dumps(document))
        missing["parameters"].pop(required)
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate(missing)

    def test_the_schema_bounds_of_the_plan_start_year_are_the_parsers(self):
        """``economics_result.schema.json`` and :class:`PlanYearBounds` state one range, not two."""
        schema = json.loads(StagedDocument.schema_path().read_text(encoding="utf-8"))
        declared = schema["properties"]["parameters"]["properties"]["plan_start_year"]
        assert declared["minimum"] == PlanYearBounds.MINIMUM
        assert declared["maximum"] == PlanYearBounds.MAXIMUM

    def test_it_publishes_the_basis_year_the_plan_was_priced_at(self, tmp_path, parameters, database, monkeypatch):
        """Priced from the start year, the block states the resolved year and says where it came from.

        The caller's record leaves ``price_basis_year`` unset; publishing that ``null`` would hide
        the year every figure of the document was priced at.
        """
        from hisim import log

        # The evaluator warns that the start year supplied the basis year; kept out of ../logs.
        monkeypatch.setattr(log, "warning", lambda *_args, **_kwargs: None)
        unstated = replace(parameters, price_basis_year=None)
        perspective = brownfield_perspective()
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), heat_pump_stage(4)], unstated, perspective, plan_start_year=SyntheticPlan.YEAR
        )
        document = StagedDocument(result, unstated, perspective).write(tmp_path / "resolved.json")
        assert document["parameters"]["price_basis_year"] == SyntheticPlan.YEAR
        assert document["parameters"]["origins"]["price_basis_year"] == "plan_start_year"
        read_back = StagedParameters.from_mapping(document["parameters"], None, stored_country=SyntheticPlan.COUNTRY)
        assert not read_back.problems
        assert read_back.parameters is not None
        assert read_back.parameters.price_basis_year == SyntheticPlan.YEAR

    def test_a_stated_basis_year_leaves_no_origin(self, document):
        """``origins.price_basis_year`` exists only when the start year supplied the year."""
        assert document["parameters"]["price_basis_year"] == SyntheticPlan.YEAR
        assert "price_basis_year" not in document["parameters"]["origins"]


class TestLifeAndAge:
    """Every row says how long its subject lasts and how old it is (renovisorissues #58).

    A reader cannot follow a replacement in year 2 without the lifetime and the installation
    year the engine scheduled it from, and without knowing whether each was stated or assumed.
    """

    def test_every_device_row_states_the_life_the_engine_used(self, document):
        """The synthetic subjects override their lifetime, so the origin is the request's."""
        for variant in ("reference", "plan"):
            for row in document[variant]["by_subject"]:
                if row["kind"] == "carrier":
                    continue
                assert row["service_life_years"] == SyntheticPlan.LIFETIME_IN_YEARS, row["subject"]
                assert row["service_life_origin"] == "request", row["subject"]

    def test_a_carrier_row_has_no_life_and_no_age(self, document):
        """A carrier is billed, not installed: all four fields are null."""
        carriers = [row for row in document["plan"]["by_subject"] if row["kind"] == "carrier"]
        assert carriers
        for row in carriers:
            assert row["service_life_years"] is None
            assert row["service_life_origin"] is None
            assert row["installation_year"] is None
            assert row["installation_year_origin"] is None

    def test_a_kept_asset_states_its_register_year(self, document):
        """The reference keeps the boiler of the house, installed in the register's year.

        The synthetic register states no origin for the year, which is what a register written
        before the field existed says, and the document repeats it as null rather than guessing.
        """
        rows = {row["subject"]: row for row in document["reference"]["by_subject"]}
        boiler = rows[SyntheticPlan.BOILER_SUBJECT]
        assert boiler["installation_year"] == SyntheticPlan.INVENTORY_INSTALLATION_YEAR
        assert boiler["installation_year_origin"] is None

    def test_a_kept_assets_replacement_follows_from_its_published_life_and_year(self, document):
        """Installation year + life, counted from the price basis year, is its replacement year.

        The engine ages a kept asset at the price basis year (``calculators/context_resolution``),
        so that, and not ``simulation_year``, is the year the relative replacement year counts
        from; the published numbers are enough to reproduce it.
        """
        boiler = {row["subject"]: row for row in document["reference"]["by_subject"]}[SyntheticPlan.BOILER_SUBJECT]
        basis = document["parameters"]["price_basis_year"]
        due = boiler["installation_year"] + boiler["service_life_years"] - basis
        assert boiler["replacement_years"][0] == max(1, round(due))

    def test_a_subject_a_stage_bought_is_installed_in_that_stages_year(self, document):
        """The facade is insulated in year 0 and the heat pump in year 4 of a 2024 plan."""
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        simulation_year = document["parameters"]["weather_year"]
        envelope = rows[SyntheticPlan.ENVELOPE_SUBJECT]
        heat_pump = rows[SyntheticPlan.HEAT_PUMP_SUBJECT]
        assert (envelope["installation_year"], envelope["installation_year_origin"]) == (simulation_year, "stage")
        assert (heat_pump["installation_year"], heat_pump["installation_year_origin"]) == (
            simulation_year + 4,
            "stage",
        )

    def test_a_row_with_a_price_carries_no_note(self, document):
        """``note`` explains a missing price or a free measure; a priced row has nothing to explain."""
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        assert rows[SyntheticPlan.HEAT_PUMP_SUBJECT]["note"] is None


class TestEveryMeasureHasARow:
    """A measure a stage carries out is on ``by_subject`` even when nothing is bought for it (#58)."""

    COSTLESS = "temperature_setpoints"
    UNPRICED = "hot_water_tank_and_pipe_insulation"
    COSTLESS_NOTE = "a setting, not a purchase"
    UNPRICED_NOTE = "HiSim holds no price for it"

    def _write(self, database, parameters, path: Path, declared: bool = True) -> Dict[str, Any]:
        """Price baseline -> envelope stage whose measures include the two subject-less ones."""
        perspective = brownfield_perspective()
        envelope = replace(
            envelope_stage(0), measures=("external_insulation", self.UNPRICED, self.COSTLESS)
        )
        result = StagedEvaluator(database).evaluate([baseline_stage(), envelope], parameters, perspective)
        measure_ids = {SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation"}
        if declared:
            measure_ids.update({self.COSTLESS: self.COSTLESS, self.UNPRICED: self.UNPRICED})
        written: Dict[str, Any] = StagedDocument(
            result,
            parameters,
            perspective,
            measure_ids=measure_ids,
            unpriced_subjects=[self.UNPRICED] if declared else [],
            costless_subjects=[self.COSTLESS] if declared else [],
            subject_notes={self.COSTLESS: self.COSTLESS_NOTE, self.UNPRICED: self.UNPRICED_NOTE} if declared else {},
        ).write(path)
        return written

    def test_a_costless_measure_is_a_real_zero_with_its_note(self, database, parameters, tmp_path):
        """A setting is priced at nothing, which is not the same statement as an unknown price."""
        document = self._write(database, parameters, tmp_path / "measures.json")
        row = {row["subject"]: row for row in document["plan"]["by_subject"]}[self.COSTLESS]
        zero = {"min": 0.0, "best": 0.0, "max": 0.0}
        assert row["measure_id"] == self.COSTLESS
        assert row["stage"] == 1
        assert row["unpriced"] is False
        assert row["note"] == self.COSTLESS_NOTE
        assert row["investment_in_euro"] == zero and row["npv_in_euro"] == zero
        assert row["investment_by_stage"] == [{"stage": 1, "investment_in_euro": zero}]
        assert row["service_life_years"] is None and row["installation_year"] is None
        assert row["replacement_years"] == []

    def test_an_unpriced_measure_is_flagged_with_its_note(self, database, parameters, tmp_path):
        """The hot-water lagging has no price anywhere, and its row says so instead of vanishing."""
        document = self._write(database, parameters, tmp_path / "measures.json")
        row = {row["subject"]: row for row in document["plan"]["by_subject"]}[self.UNPRICED]
        assert row["unpriced"] is True
        assert row["note"] == self.UNPRICED_NOTE
        assert row["service_life_origin"] is None and row["installation_year_origin"] is None

    def test_the_rows_change_no_sum(self, database, parameters, tmp_path):
        """Zero rows keep ``by_subject`` summing to the engine's NPV; the reference gets none of them.

        The plan buys the unpriced lagging, so the document withholds its NPV (``UnpricedInvestment``); the rows are
        held to the engine's total instead.
        """
        document = self._write(database, parameters, tmp_path / "measures.json")
        envelope = replace(envelope_stage(0), measures=("external_insulation", self.UNPRICED, self.COSTLESS))
        result = StagedEvaluator(database).evaluate([baseline_stage(), envelope], parameters, brownfield_perspective())
        for variant, engine in (("reference", result.reference), ("plan", result.plan)):
            total = sum(row["npv_in_euro"]["best"] for row in document[variant]["by_subject"])
            assert total == pytest.approx(engine.total_npv_in_euro.best_estimate, abs=0.01)
        assert document["plan"]["totals"]["npv_in_euro"] is None
        reference = {row["subject"] for row in document["reference"]["by_subject"]}
        assert not reference & {self.COSTLESS, self.UNPRICED}

    def test_a_measure_without_a_row_is_refused_before_the_file_exists(self, database, parameters, tmp_path):
        """A measure nothing stands for would disappear from the cost; the document is not written."""
        path = tmp_path / "undeclared.json"
        with pytest.raises(MeasureWithoutRowError, match=self.COSTLESS):
            self._write(database, parameters, path, declared=False)
        assert not path.exists()


class TestFinancing:
    """A plan with a loan publishes one loan per stage that borrowed, with its debt service."""

    def test_a_financed_plan_publishes_its_loans(self, database, parameters, tmp_path):
        """The loan's principal is positive, its schedule is as long as the horizon."""
        from hisim.economics.financing import FinancingPlan
        from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode

        perspective = Perspective(
            id="owner_monthly",
            installation_context=InstallationContext.BROWNFIELD,
            subsidy_mode=SubsidyMode.none(),
            financing=FinancingPlan(term_in_years=10),
        )
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), heat_pump_stage(3)], parameters, perspective
        )
        path = tmp_path / "financed.json"
        written = StagedDocument(result, parameters, perspective).write(path)
        financing = written["plan"]["financing"]
        assert financing is not None
        assert financing["loans"], "a financed plan borrows at least once"
        for loan in financing["loans"]:
            assert loan["principal_in_euro"]["best"] > 0
            assert len(loan["debt_service_by_year_in_euro"]) == parameters.observation_period_in_years + 1
        assert Path(path).is_file()

    def test_each_loans_debt_service_is_the_loan_that_borrowed_it(self, database, parameters, tmp_path):
        """Two loans repaid at once are told apart by the stage that took them out (step 12 §2.2).

        The envelope stage borrows in year 0 on a ten-year term and the heat-pump stage in year 3
        on another, so years 4..10 carry instalments of both. Attributing a payment to the stage
        *active* in its year — the rule the operating flows are spliced by — moves the first
        loan's years 3..10 onto the second loan, and the block then shows a ten-year loan repaid
        in two years. Each schedule must instead run the loan's own term from its own year: 1..10
        for the first and 4..12 for the second, the latter cut off by the twelve-year horizon.
        """
        from hisim.economics.financing import FinancingPlan
        from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode

        perspective = Perspective(
            id="owner_monthly",
            installation_context=InstallationContext.BROWNFIELD,
            subsidy_mode=SubsidyMode.none(),
            financing=FinancingPlan(term_in_years=10),
        )
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), envelope_stage(0), heat_pump_stage(3)], parameters, perspective
        )
        written = StagedDocument(result, parameters, perspective).write(tmp_path / "two_loans.json")
        loans = written["plan"]["financing"]["loans"]
        paying_years = [
            [
                year
                for year, band in enumerate(loan["debt_service_by_year_in_euro"])
                if abs(band["best"]) > 1e-9
            ]
            for loan in loans
        ]
        assert paying_years == [list(range(1, 11)), list(range(4, 13))]


class TestBandOrder:
    """Every amount the document writes reads ``min <= best <= max`` (step 12 §2.3)."""

    def test_the_cumulative_difference_stays_ordered_when_the_reference_band_is_wider(
        self, database, parameters, tmp_path
    ):
        """A per-slot sign flip must swap the ends, or the chart draws the range backwards.

        ``comparison.cumulative_discounted_savings_in_euro`` holds three independent per-slot
        curves rather than an envelope, so the low-world saving can exceed the high-world one when
        the reference's cost band is wider than the plan's — a volatile gas bill against a mostly
        fixed heat-pump investment. The document reports plan minus reference, which is the
        negation of that, and negating slot by slot would leave ``min = 100`` above ``max = -700``
        for savings of ``low = -100``, ``best = 250``, ``high = 700``. The ends are therefore taken
        by value: ``min = -700``, ``best = -250``, ``max = 100``.
        """
        perspective = brownfield_perspective()
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), heat_pump_stage(3)], parameters, perspective
        )
        horizon = parameters.observation_period_in_years
        result.comparison.cumulative_discounted_savings_in_euro = PerSlot(
            low=[-100.0] * (horizon + 1),
            best_estimate=[250.0] * (horizon + 1),
            high=[700.0] * (horizon + 1),
        )
        written = StagedDocument(result, parameters, perspective).write(tmp_path / "wide.json")
        for row in written["comparison"]["cumulative_delta"]:
            assert row["discounted_in_euro"] == {"min": -700.0, "best": -250.0, "max": 100.0}

    def test_an_unordered_band_is_refused_before_the_file_is_written(self, tmp_path):
        """The check the schema cannot express, stated as a refusal rather than as a chart bug."""
        from hisim.economics.staged_document import BandOrderError

        with pytest.raises(BandOrderError, match="min <= best <= max"):
            StagedDocument.assert_bands_ordered(
                {"plan": {"totals": {"npv_in_euro": {"min": 5.0, "best": 1.0, "max": 2.0}}}}
            )
        assert not list(Path(tmp_path).iterdir())


class TestSupportIsStatedOnce:
    """The ``Subsidies`` stack and the ``subsidies[]`` rows state the same support (hisim-economics-engine-cyc.5).

    A plan priced with subsidies on and no catalogue used to run the engine's §10.1 flat shim,
    which booked a grant into the year stacks and the NPV while the rows said nothing had been
    awarded: V1 drew a credit that V8 said did not exist. The shim is retired, a plan without a
    catalogue is priced with ``subsidy_mode: NONE``, and :meth:`StagedDocument.write` refuses any
    document whose two statements disagree in any year.
    """

    #: Share of the eligible cost the synthetic grant pays.
    GRANT_RATE = 0.3
    #: How an awarded soft loan's note begins: the scheme's display name (`always_eligible_scheme`).
    SOFT_LOAN_NOTE_START = f"Synthetic scheme {SyntheticPlan.SOFT_LOAN_SCHEME}; "

    @staticmethod
    def _stages():
        """The three-stage synthetic plan: baseline, envelope in year 0, heat pump in year 4."""
        return [baseline_stage(), envelope_stage(0), heat_pump_stage(4)]

    def _write(self, database, parameters, catalog, path, stages=None, perspective=None) -> Dict[str, Any]:
        """Price a plan (the synthetic three stages by default) with subsidies on and write it."""
        perspective = perspective or brownfield_perspective(subsidies=True)
        result = StagedEvaluator(database).evaluate(stages or self._stages(), parameters, perspective, catalog)
        written: Dict[str, Any] = StagedDocument(result, parameters, perspective).write(path)
        return written

    @staticmethod
    def _soft_loan_perspective():
        """Brownfield, subsidies on, the investment financed by the synthetic soft loan."""
        from hisim.economics.financing import FinancingPlan
        from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode

        return Perspective(
            id="brownfield_net_soft_loan",
            installation_context=InstallationContext.BROWNFIELD,
            subsidy_mode=SubsidyMode.full(),
            financing=FinancingPlan(term_in_years=20, subsidized_by_scheme_id=SyntheticPlan.SOFT_LOAN_SCHEME),
        )

    @pytest.fixture
    def database_with_heat_pump(self, tmp_path):
        """Synthetic database carrying a priced heat-pump entry so no-catalogue runs price a real device."""
        return write_database(str(tmp_path / "db_with_hp"), with_heat_pump_entry=True)

    def test_without_a_catalogue_no_year_books_support(self, database_with_heat_pump, parameters, tmp_path):
        """No catalogue: every year's Subsidies stack is zero and the NPV carries no grant."""
        document = self._write(database_with_heat_pump, parameters, None, tmp_path / "no_catalogue.json")

        for variant in ("reference", "plan"):
            for year in document[variant]["annual"]:
                assert year["by_group"][CostGroup.SUBSIDIES.value] == {"min": 0.0, "best": 0.0, "max": 0.0}
                assert all(event["kind"] != "subsidy" for event in year["events"])
            assert document[variant]["by_group"][CostGroup.SUBSIDIES.value] == {
                "min": 0.0,
                "best": 0.0,
                "max": 0.0,
            }
            assert all(row["status"] == "undetermined" for row in document[variant]["subsidies"])

    def test_without_a_catalogue_the_plan_equals_one_priced_with_subsidies_off(
        self, database_with_heat_pump, parameters
    ):
        """What "priced with subsidy_mode NONE" means, stated as an equality of NPVs."""
        stages = self._stages()
        with_mode_on = StagedEvaluator(database_with_heat_pump).evaluate(
            stages, parameters, brownfield_perspective(subsidies=True)
        )
        with_mode_off = StagedEvaluator(database_with_heat_pump).evaluate(
            stages, parameters, brownfield_perspective(subsidies=False)
        )
        assert with_mode_on.plan.total_npv_in_euro == with_mode_off.plan.total_npv_in_euro

    def test_without_a_catalogue_the_parameters_block_says_none(self, database_with_heat_pump, parameters, tmp_path):
        """The echo is a statement about the run, even when the caller passed a FULL perspective."""
        document = self._write(database_with_heat_pump, parameters, None, tmp_path / "echo.json")
        assert document["parameters"]["subsidy_mode"] == "none"
        assert document["parameters"]["subsidy_catalog"] is None

    def test_with_a_catalogue_each_grant_is_booked_in_its_stage_year(self, database, parameters, tmp_path):
        """The awarded rows are the stack: the envelope's grant in year 0, the heat pump's in year 4.

        One scheme funds both measures, so each row must carry its own subject's grant rather than
        the scheme's total over the plan.
        """
        document = self._write(
            database, parameters, always_eligible_catalog(self.GRANT_RATE), tmp_path / "catalogue.json"
        )
        plan = document["plan"]
        awarded = {row["stage"]: row for row in plan["subsidies"] if row["status"] == "awarded"}
        assert set(awarded) == {1, 2}
        assert {row["scheme"] for row in awarded.values()} == {SyntheticPlan.GRANT_SCHEME}
        subsidies_by_year = {
            year["year"]: year["by_group"][CostGroup.SUBSIDIES.value]["best"] for year in plan["annual"]
        }
        assert subsidies_by_year[0] == pytest.approx(awarded[1]["amount_in_euro"]["best"], abs=0.01)
        assert subsidies_by_year[4] == pytest.approx(awarded[2]["amount_in_euro"]["best"], abs=0.01)
        assert awarded[1]["amount_in_euro"]["best"] == pytest.approx(
            -self.GRANT_RATE * SyntheticPlan.ENVELOPE_INVESTMENT_IN_EURO, abs=0.01
        )
        # The heat pump is bought in year 4, so its price — and the grant, a share of it — is
        # escalated four years at the investment rate (the synthetic database has no per-class
        # rate, so the parameter's general one applies): -rate * price * (1 + escalation) ** 4.
        escalation = (1.0 + parameters.investment_price_escalation_rate) ** 4
        assert awarded[2]["amount_in_euro"]["best"] == pytest.approx(
            -self.GRANT_RATE * SyntheticPlan.HEAT_PUMP_INVESTMENT_IN_EURO * escalation, abs=0.01
        )
        assert [booking["year"] for booking in awarded[1]["amount_by_year_in_euro"]] == [0]
        assert [booking["year"] for booking in awarded[2]["amount_by_year_in_euro"]] == [4]
        assert all(
            amount == 0.0 for year, amount in subsidies_by_year.items() if year not in (0, 4)
        ), "support booked outside the two stage years"

    def test_the_catalogue_named_is_the_one_the_result_was_priced_with(self, database, parameters, tmp_path):
        """The document reads the catalogue id off the result; a caller cannot supply another."""
        catalog = always_eligible_catalog(self.GRANT_RATE)
        document = self._write(database, parameters, catalog, tmp_path / "named.json")
        assert document["parameters"]["subsidy_catalog"] == StagedEvaluator.catalog_id(
            catalog, SyntheticPlan.COUNTRY
        )
        assert document["parameters"]["subsidy_mode"] == "full"

    def test_a_grant_moved_to_another_year_is_refused(self, database, parameters, tmp_path):
        """The per-year statement: the heat pump's year-4 grant moved into year 0, total conserved.

        The horizon total and every event still agree, so only the year-by-year comparison with the
        rows' ``amount_by_year_in_euro`` can see it.
        """
        from hisim.economics.staged_document import SubsidyReconciliationError

        document = self._write(
            database, parameters, always_eligible_catalog(self.GRANT_RATE), tmp_path / "moved.json"
        )
        broken = json.loads(json.dumps(document))
        annual = broken["plan"]["annual"]
        moved = annual[4]["by_group"][CostGroup.SUBSIDIES.value]
        for key in ("min", "best", "max"):
            annual[0]["by_group"][CostGroup.SUBSIDIES.value][key] += moved[key]
        annual[4]["by_group"][CostGroup.SUBSIDIES.value] = {"min": 0.0, "best": 0.0, "max": 0.0}
        with pytest.raises(SubsidyReconciliationError, match="plan: in year 0 the Subsidies group"):
            StagedDocument.assert_subsidies_reconciled(broken)

    def test_write_refuses_a_disagreeing_document_and_writes_no_file(self, database, parameters, tmp_path):
        """The check runs inside :meth:`StagedDocument.write`, before the first byte is written."""
        from hisim.economics.staged_document import SubsidyReconciliationError

        class TamperedDocument(StagedDocument):
            """A document whose year-4 stack books a grant no row awards."""

            def to_json(self) -> Dict[str, Any]:
                document = super().to_json()
                document["plan"]["annual"][4]["by_group"][CostGroup.SUBSIDIES.value] = {
                    "min": -6015.0,
                    "best": -6015.0,
                    "max": -6015.0,
                }
                return document

        perspective = brownfield_perspective(subsidies=True)
        result = StagedEvaluator(database).evaluate(self._stages(), parameters, perspective)
        path = tmp_path / "tampered" / StagedDocument.FILE_NAME
        with pytest.raises(SubsidyReconciliationError, match="in year 4"):
            TamperedDocument(result, parameters, perspective).write(path)
        assert not path.exists()
        assert not path.parent.exists()

    def test_a_soft_loans_repayment_grant_is_stated_on_its_loan_row(self, database, parameters, tmp_path):
        """The loan's repayment grant is booked under ``financing``; its LOAN_TERMS row states it.

        Each stage takes out its own loan, so the envelope stage's loan row states the grant of
        the loan taken in year 0 and the heat-pump stage's the one taken in year 4.
        """
        catalog = grant_and_soft_loan_catalog(self.GRANT_RATE, repayment_grant_rate=0.2)
        document = self._write(
            database, parameters, catalog, tmp_path / "soft_loan.json", perspective=self._soft_loan_perspective()
        )
        StagedDocument.assert_subsidies_reconciled(document)
        plan = document["plan"]
        loans = {
            row["stage"]: row
            for row in plan["subsidies"]
            if row["status"] == "awarded" and row["scheme"] == SyntheticPlan.SOFT_LOAN_SCHEME
        }
        assert set(loans) == {1, 2}
        for stage, year in ((1, 0), (2, 4)):
            assert loans[stage]["amount_in_euro"]["best"] < 0.0, "the repayment grant is support"
            assert [booking["year"] for booking in loans[stage]["amount_by_year_in_euro"]] == [year]
            assert loans[stage]["note"] == self.SOFT_LOAN_NOTE_START + StagedDocument.REPAYMENT_GRANT_NOTE
        grants = {
            row["stage"]: row["amount_in_euro"]["best"]
            for row in plan["subsidies"]
            if row["status"] == "awarded" and row["scheme"] == SyntheticPlan.GRANT_SCHEME
        }
        stacks = {year["year"]: year["by_group"][CostGroup.SUBSIDIES.value]["best"] for year in plan["annual"]}
        assert stacks[0] == pytest.approx(grants[1] + loans[1]["amount_in_euro"]["best"], abs=0.01)
        assert stacks[4] == pytest.approx(grants[2] + loans[2]["amount_in_euro"]["best"], abs=0.01)

    def test_a_partly_financed_loan_row_states_the_grant_its_loan_books(self, database, parameters, tmp_path):
        """A 60 %-financed loan: its awarded subsidy row is its principal x the grant share (PR 799).

        Each stage's loan is stated in ``financing.loans[]`` and its repayment grant in ``subsidies[]``; the solver
        now values that grant on the same principal, so the two statements cannot disagree about a loan that was
        only partly financed. A regression here means a staged document books support its own rows do not award.
        """
        from hisim.economics.financing import FinancingPlan
        from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode

        perspective = Perspective(
            id="brownfield_net_partly_financed_soft_loan",
            installation_context=InstallationContext.BROWNFIELD,
            subsidy_mode=SubsidyMode.full(),
            financing=FinancingPlan(
                financed_share=0.6,
                term_in_years=20,
                subsidized_by_scheme_id=SyntheticPlan.SOFT_LOAN_SCHEME,
            ),
        )
        catalog = grant_and_soft_loan_catalog(self.GRANT_RATE, repayment_grant_rate=0.2)
        document = self._write(
            database, parameters, catalog, tmp_path / "partly_financed_loan.json", perspective=perspective
        )
        StagedDocument.assert_subsidies_reconciled(document)
        plan = document["plan"]
        principals = {loan["stage"]: loan["principal_in_euro"]["best"] for loan in plan["financing"]["loans"]}
        stage_gross = {
            item["stage"]: item["investment_in_euro"]["best"]
            for subject_row in plan["by_subject"]
            for item in subject_row["investment_by_stage"]
        }
        loan_rows = [
            row
            for row in plan["subsidies"]
            if row["status"] == "awarded"
            and row["scheme"] == SyntheticPlan.SOFT_LOAN_SCHEME
            and row["amount_in_euro"]["best"] < 0.0
        ]
        assert len(loan_rows) == 2
        for row in loan_rows:
            stage = row["stage"]
            assert stage in principals
            assert row["amount_in_euro"]["best"] == pytest.approx(-0.2 * principals[stage], abs=0.01)
            # Standalone maximum comes from solver.scheme_maximum at financed_share=0.6 (fails if solver uses gross).
            assert row["max_amount_in_euro"]["best"] == pytest.approx(-0.2 * 0.6 * stage_gross[stage], abs=0.01)

    def test_a_soft_loan_awarded_for_two_measures_is_stated_on_the_first_row(
        self, database, parameters, tmp_path
    ):
        """One stage, two measures, one loan: the first loan row states the grant, the second zero."""
        from hisim.economics.staged import Stage

        package = Stage(
            inputs=state_inputs(
                [
                    (
                        SyntheticPlan.ENVELOPE_SUBJECT,
                        ComponentType.WALL_EXTERNAL_INSULATION,
                        120.0,
                        SyntheticPlan.ENVELOPE_INVESTMENT_IN_EURO,
                    ),
                    (
                        SyntheticPlan.HEAT_PUMP_SUBJECT,
                        ComponentType.HEAT_PUMP,
                        9.0,
                        SyntheticPlan.HEAT_PUMP_INVESTMENT_IN_EURO,
                    ),
                ],
                SyntheticPlan.RENOVATED_ELECTRICITY_IN_KWH,
            ),
            from_year=0,
            label="package",
            measures=("external_insulation", "heating_system"),
        )
        catalog = grant_and_soft_loan_catalog(self.GRANT_RATE, repayment_grant_rate=0.2)
        document = self._write(
            database,
            parameters,
            catalog,
            tmp_path / "one_loan.json",
            stages=[baseline_stage(), package],
            perspective=self._soft_loan_perspective(),
        )
        loans = [
            row
            for row in document["plan"]["subsidies"]
            if row["status"] == "awarded" and row["scheme"] == SyntheticPlan.SOFT_LOAN_SCHEME
        ]
        assert len(loans) == 2
        first, second = loans
        assert first["amount_in_euro"]["best"] < 0.0
        assert first["note"] == self.SOFT_LOAN_NOTE_START + StagedDocument.REPAYMENT_GRANT_NOTE
        assert second["amount_in_euro"] == {"min": 0.0, "best": 0.0, "max": 0.0}
        assert second["amount_by_year_in_euro"] == []
        assert second["note"] == self.SOFT_LOAN_NOTE_START + StagedDocument.LOAN_STATED_ONCE_NOTE

    def test_loan_terms_that_book_no_grant_state_a_zero_and_say_why(self, database, parameters, tmp_path):
        """An awarded non-cash benefit is a zero band with a note, never the null of a question.

        Under a cash perspective the soft loan is still awarded — the solver values its repayment
        grant — but no loan is taken out, so nothing is booked for it.
        """
        catalog = grant_and_soft_loan_catalog(self.GRANT_RATE, repayment_grant_rate=0.2)
        document = self._write(database, parameters, catalog, tmp_path / "terms.json")
        loans = [row for row in document["plan"]["subsidies"] if row["status"] == "awarded" and row["scheme"] == SyntheticPlan.SOFT_LOAN_SCHEME]
        assert loans
        for row in loans:
            assert row["amount_in_euro"] == {"min": 0.0, "best": 0.0, "max": 0.0}
            assert row["amount_by_year_in_euro"] == []
            assert row["note"] == self.SOFT_LOAN_NOTE_START + StagedDocument.NON_CASH_NOTES[PayoutKind.LOAN_TERMS]

    def test_a_reduced_vat_award_states_a_zero_and_says_why(self):
        """The same rule for the other benefit that books no cash of its own."""
        from hisim.economics.subsidies import SchemeMaximum, SchemeMaximumNotes, SubsidyAward, SubsidyDecision

        decision = SubsidyDecision(
            measure_subject=SyntheticPlan.HEAT_PUMP_SUBJECT,
            applied=[SubsidyAward(scheme_id="VAT", payout_kind=PayoutKind.VAT_REDUCTION, reduced_vat_rate=0.0)],
            maximum_by_scheme={"VAT": SchemeMaximum(amount_in_euro=None, note=SchemeMaximumNotes.REDUCED_VAT)},
        )
        rows = StagedDocument._decision_rows(  # pylint: disable=protected-access
            decision, 1, "heating_system", {}, set()
        )
        assert len(rows) == 1
        row = rows[0]
        assert row["status"] == "awarded"
        assert row["amount_in_euro"] == {"min": 0.0, "best": 0.0, "max": 0.0}
        assert row["max_amount_in_euro"] is None
        assert row["note"] == (
            f"{StagedDocument.NON_CASH_NOTES[PayoutKind.VAT_REDUCTION]}; {SchemeMaximumNotes.REDUCED_VAT}"
        )

    def test_a_stack_without_an_awarded_row_is_refused(self, document):
        """The no-catalogue contradiction itself, put back into a document, is refused."""
        from hisim.economics.staged_document import SubsidyReconciliationError

        broken = json.loads(json.dumps(document))
        broken["plan"]["annual"][4]["by_group"][CostGroup.SUBSIDIES.value] = {
            "min": -6015.0,
            "best": -6015.0,
            "max": -6015.0,
        }
        with pytest.raises(SubsidyReconciliationError, match="plan: in year 4 the Subsidies group"):
            StagedDocument.assert_subsidies_reconciled(broken)

    def test_an_event_from_a_scheme_nobody_awarded_is_refused(self, document):
        """A year marked with a grant the table does not know is refused, whatever its amount."""
        from hisim.economics.staged_document import SubsidyReconciliationError

        broken = json.loads(json.dumps(document))
        broken["reference"]["annual"][0]["events"].append({"kind": "subsidy", "scheme": "LEGACY_FLAT"})
        with pytest.raises(SubsidyReconciliationError, match="LEGACY_FLAT"):
            StagedDocument.assert_subsidies_reconciled(broken)


class TestTheEmissionsAreOnePhysicalFact:
    """Operational CO2 is the same series under every perspective of one plan.

    ``hisim/renovisor/kpis.py`` reads the lifecycle CO2 of whichever perspective it finds first
    when its preferred one is absent, which is only safe if the figure does not depend on the
    perspective. It does not, and this pins the reason: operational emissions are accumulated from
    the energy flows (``calculators/co2.py`` through ``accumulate_operational_emissions``) before
    any payer scoping or investment-context filtering happens, so a perspective can change who
    pays for a kilowatt-hour but not how much carbon burning it released.
    """

    def test_the_by_year_series_is_identical_across_perspectives(self, database, parameters):
        """Three perspectives that account for capital differently, one emissions series."""
        from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode

        stages = [baseline_stage(), envelope_stage(0), heat_pump_stage(4)]
        perspectives = [
            Perspective(
                id=name,
                installation_context=context,
                subsidy_mode=SubsidyMode.none(),
            )
            for name, context in (
                ("greenfield_gross", InstallationContext.GREENFIELD),
                ("brownfield_gross", InstallationContext.BROWNFIELD),
                ("operating", InstallationContext.OPERATING_ONLY),
            )
        ]
        series = [
            StagedEvaluator(database)
            .evaluate(stages, parameters, perspective)
            .plan.lifecycle_co2_result.operational_co2_by_year_in_kg
            for perspective in perspectives
        ]

        assert series[0] == series[1] == series[2]
        assert any(mass > 0 for mass in series[0]), "a house that burns nothing would prove nothing"


class TestTheFeedInRevenueReachesTheElectricityRow:
    """``plan.energy_year1``'s electricity row states the revenue for the kWh it says were sold.

    The engine books feed-in revenue under the ``ELECTRICITY_FEED_IN`` subject, not under
    ``ELECTRICITY``; the row used to gather only the carrier's own subject and so reported sold
    kilowatt hours earning nothing (renovisorissues #47). The plan here has the heat pump from
    year 0 feed :attr:`SyntheticPlan.SOLD_ELECTRICITY_IN_KWH` into the grid, so year 1 sells.
    """

    @pytest.fixture(name="selling", scope="class")
    @classmethod
    def fixture_selling(cls, tmp_path_factory):
        """The selling plan's staged result and its written document, read back from disk."""
        directory = tmp_path_factory.mktemp("selling_plan")
        database = write_database(str(directory / "database"))
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
        )
        perspective = brownfield_perspective()
        stages = [baseline_stage(), heat_pump_stage(0, electricity_sold_in_kwh=SyntheticPlan.SOLD_ELECTRICITY_IN_KWH)]
        result = StagedEvaluator(database).evaluate(stages, parameters, perspective)
        path = directory / StagedDocument.FILE_NAME
        StagedDocument(result, parameters, perspective).write(path)
        return result, json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _electricity_row(document: Dict[str, Any]) -> Dict[str, Any]:
        """The plan's year-1 electricity row."""
        rows = [row for row in document["plan"]["energy_year1"] if row["carrier"] == "ELECTRICITY"]
        assert len(rows) == 1
        row: Dict[str, Any] = rows[0]
        return row

    def test_the_row_sells_what_the_stage_fed_in(self, selling):
        """The precondition: the row reports the sold kilowatt hours at all."""
        _, document = selling
        assert self._electricity_row(document)["sold_in_kwh"] == pytest.approx(
            SyntheticPlan.SOLD_ELECTRICITY_IN_KWH
        )

    def test_the_revenue_is_the_sold_kwh_at_the_feed_in_rate_and_negative(self, selling):
        """Best is minus sold times the best rate; min and max come from the rate band, mirrored."""
        _, document = selling
        revenue = self._electricity_row(document)["revenue_in_euro"]
        sold = SyntheticPlan.SOLD_ELECTRICITY_IN_KWH
        low_rate, best_rate, high_rate = SyntheticPlan.FEED_IN_RATE_IN_EURO_PER_KWH

        assert revenue["best"] == pytest.approx(-sold * best_rate)
        assert revenue["min"] == pytest.approx(-sold * high_rate)
        assert revenue["max"] == pytest.approx(-sold * low_rate)
        assert revenue["min"] <= revenue["best"] <= revenue["max"] < 0

    def test_the_revenue_equals_the_year_one_timeline_entries(self, selling):
        """The row states exactly what the timeline booked as year-1 feed-in revenue."""
        result, document = selling
        booked = [
            entry.amount_in_euro
            for entry in result.plan.scoped_timeline().entries
            if entry.year == 1 and entry.category == CostCategory.FEED_IN_REVENUE
        ]
        assert booked, "the plan must book feed-in revenue, or the row has nothing to agree with"
        assert {
            entry.subject
            for entry in result.plan.scoped_timeline().entries
            if entry.year == 1 and entry.category == CostCategory.FEED_IN_REVENUE
        } == {revenue_subject("ELECTRICITY")}
        revenue = self._electricity_row(document)["revenue_in_euro"]

        assert revenue["best"] == pytest.approx(sum(amount.best_estimate for amount in booked))
        assert revenue["min"] == pytest.approx(sum(amount.minimum for amount in booked))
        assert revenue["max"] == pytest.approx(sum(amount.maximum for amount in booked))

    def test_the_revenue_agrees_with_the_year_one_bill_view(self, selling):
        """The document and `views.carrier_year_one_bills` read the same subjects of one bill."""
        result, document = selling
        bill = carrier_year_one_bills(result.plan)["ELECTRICITY"]
        row = self._electricity_row(document)

        assert row["revenue_in_euro"]["best"] == pytest.approx(
            bill.by_category_in_euro[CostCategory.FEED_IN_REVENUE]
        )
        assert row["cost_in_euro"]["best"] == pytest.approx(bill.total_excluding_feed_in_in_euro)

    def test_the_revenue_does_not_leak_into_the_cost_or_the_price(self, selling):
        """The cost and the effective price are the purchase alone: a credit is not a kWh's price."""
        _, document = selling
        row = self._electricity_row(document)
        bought_cost = SyntheticPlan.RENOVATED_ELECTRICITY_IN_KWH * SyntheticPlan.ELECTRICITY_PRICE_IN_EURO_PER_KWH

        assert row["cost_in_euro"]["best"] == pytest.approx(bought_cost)
        assert row["effective_price_in_euro_per_kwh"]["best"] == pytest.approx(
            SyntheticPlan.ELECTRICITY_PRICE_IN_EURO_PER_KWH
        )

    def test_the_selling_document_validates(self, selling):
        """A row with revenue still matches the shipped schema."""
        _, document = selling
        StagedDocument.validate(document)


class TestTheEnergyEcho:
    """``parameters`` states the energy rates and prices the plan used, and where each came from (#52).

    Schema version 4: ``escalation.energy`` and ``energy_prices`` are the values actually used for
    every carrier a stage bills and every carrier the plan named, the working price all-in, and
    ``origins`` says which were stated and which came from the database or a default.
    """

    @staticmethod
    def _document(database, parameters, tmp_path, name: str) -> Dict[str, Any]:
        """The written document of the synthetic three-stage plan under ``parameters``."""
        perspective = brownfield_perspective()
        result = StagedEvaluator(database).evaluate(
            [baseline_stage(), envelope_stage(0), heat_pump_stage(4)], parameters, perspective
        )
        path = tmp_path / f"{name}.json"
        StagedDocument(result, parameters, perspective).write(path)
        document: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return document

    def test_unstated_values_are_echoed_with_their_database_and_general_origins(self, document):
        """Nothing stated: the database's prices, the general rate, and the origins that say so."""
        block = document["parameters"]
        price = SyntheticPlan.ELECTRICITY_PRICE_IN_EURO_PER_KWH
        low, best, high = SyntheticPlan.FEED_IN_RATE_IN_EURO_PER_KWH
        assert block["escalation"]["energy"] == {"ELECTRICITY": 0.02}
        assert block["energy_prices"] == {
            "ELECTRICITY": {
                "working_price_in_euro_per_kwh": {"min": price, "best": price, "max": price},
                "standing_charge_in_euro_per_year": {"min": 0.0, "best": 0.0, "max": 0.0},
            },
            "ELECTRICITY_FEED_IN": {"working_price_in_euro_per_kwh": {"min": low, "best": best, "max": high}},
        }
        assert block["origins"] == {
            "escalation": {"energy": {"ELECTRICITY": "general"}},
            "energy_prices": {
                "ELECTRICITY": {
                    "working_price_in_euro_per_kwh": "database",
                    "standing_charge_in_euro_per_year": "database",
                },
                "ELECTRICITY_FEED_IN": {"working_price_in_euro_per_kwh": "database"},
            },
        }

    def test_stated_values_and_named_carriers_are_echoed_as_stated(self, database, parameters, tmp_path):
        """A stated price says ``stated``; a rate named for a carrier nobody bills is echoed too."""
        stated = replace(
            parameters,
            energy_price_escalation_rates={EnergyCarrier.PELLETS: 0.01},
            energy_prices={
                EnergyCarrier.ELECTRICITY: StatedEnergyPrice(
                    working_price_in_euro_per_kwh=UncertainValue(best_estimate=0.27, minimum=0.25, maximum=0.3)
                ),
                EnergyCarrier.ELECTRICITY_FEED_IN: StatedEnergyPrice(UncertainValue.exact(0.11)),
            },
        )
        block = self._document(database, stated, tmp_path, "stated")["parameters"]
        assert block["escalation"]["energy"] == {"ELECTRICITY": 0.02, "PELLETS": 0.01}
        assert block["energy_prices"]["ELECTRICITY"]["working_price_in_euro_per_kwh"] == {
            "min": 0.25,
            "best": 0.27,
            "max": 0.3,
        }
        assert block["energy_prices"]["ELECTRICITY_FEED_IN"] == {
            "working_price_in_euro_per_kwh": {"min": 0.11, "best": 0.11, "max": 0.11}
        }
        assert block["origins"]["escalation"]["energy"] == {"ELECTRICITY": "general", "PELLETS": "stated"}
        assert block["origins"]["energy_prices"]["ELECTRICITY"] == {
            "working_price_in_euro_per_kwh": "stated",
            "standing_charge_in_euro_per_year": "database",
        }

    def test_the_echoed_block_fed_back_reproduces_the_run(self, database, parameters, tmp_path, document):
        """Parsed back over the same stages, the block prices the same figures, now all stated."""
        parsed = StagedParameters.from_mapping(document["parameters"], parameters)
        assert not parsed.problems
        assert parsed.parameters is not None
        second = self._document(database, parsed.parameters, tmp_path, "second")
        for variant in ("reference", "plan"):
            assert second[variant]["totals"] == document[variant]["totals"]
        assert second["comparison"] == document["comparison"]
        without_origins = {key: value for key, value in second["parameters"].items() if key != "origins"}
        assert without_origins == {key: value for key, value in document["parameters"].items() if key != "origins"}
        assert second["parameters"]["origins"]["escalation"]["energy"] == {"ELECTRICITY": "stated"}

    def test_the_schema_requires_the_echo(self, document):
        """A version-4 document without ``energy_prices`` or ``origins`` does not validate."""
        import jsonschema

        for key in ("energy_prices", "origins"):
            broken = json.loads(json.dumps(document))
            broken["parameters"].pop(key)
            with pytest.raises(jsonschema.ValidationError):
                StagedDocument.validate(broken)
        broken = json.loads(json.dumps(document))
        broken["parameters"]["origins"]["escalation"]["energy"]["ELECTRICITY"] = "configuration"
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate(broken)


class TestACostlessPartKeepsItsRow:
    """A costless subject with cost facts and no flow still has its row (renovisorissues #77).

    The battery's energy-management controller is part of the battery system: the translator's
    context zeroes its facts, and a kept controller whose renewal falls after the horizon books no
    flow at all -- zero maintenance is not booked -- so the engine's pivot has no row for it. The
    document gives it one, all zero, ``unpriced: false``, with the note saying why.
    """

    CONTROLLER = "L2EMSElectricityController"
    NOTE = "part of the battery system"

    def _with_controller(self, stage):
        """The stage with a kept, costless controller whose renewal falls after the horizon."""
        from hisim.economics.evaluator import SubjectCostFacts  # pylint: disable=import-outside-toplevel
        from hisim.economics.facts import (  # pylint: disable=import-outside-toplevel
            ComponentCostFacts,
            ExistingAsset,
            ExistingAssetRegister,
        )
        from hisim.loadtypes import Units  # pylint: disable=import-outside-toplevel

        zero = UncertainValue.exact(0.0)
        facts = ComponentCostFacts(
            asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM,
            size=1.0,
            size_unit=Units.ANY,
            investment_cost_override_in_euro=zero,
            installation_cost_override_in_euro=zero,
            maintenance_rate_override=zero,
            fixed_operation_cost_override_in_euro_per_year=zero,
            embodied_co2_override_in_kg=0.0,
            lifetime_override_in_years=40.0,
            override_source=self.NOTE,
        )
        register = stage.inputs.existing_assets
        kept = ExistingAsset(
            asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM,
            size=1.0,
            size_unit=Units.ANY,
            installation_year=SyntheticPlan.YEAR - 1,
            is_functional=True,
        )
        inputs = replace(
            stage.inputs,
            cost_facts=[*stage.inputs.cost_facts, SubjectCostFacts(self.CONTROLLER, facts)],
            existing_assets=ExistingAssetRegister(assets=[*register.assets, kept]),
        )
        return replace(stage, inputs=inputs)

    def test_the_kept_controller_has_a_zero_row_with_its_note(self, tmp_path, parameters, database) -> None:
        """On the reference and on the plan: no flow, a zero row, not unpriced, the note."""
        perspective = brownfield_perspective()
        stages = [self._with_controller(stage) for stage in (baseline_stage(), envelope_stage(0), heat_pump_stage(4))]
        result = StagedEvaluator(database).evaluate(stages, parameters, perspective)
        assert self.CONTROLLER not in result.plan.component_breakdowns
        document = StagedDocument(
            result,
            parameters,
            perspective,
            measure_ids={
                SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation",
                SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system",
            },
            costless_subjects={self.CONTROLLER},
            subject_notes={self.CONTROLLER: self.NOTE},
        ).write(tmp_path / StagedDocument.FILE_NAME)
        zero = {"min": 0.0, "best": 0.0, "max": 0.0}
        for variant in ("reference", "plan"):
            rows = [row for row in document[variant]["by_subject"] if row["subject"] == self.CONTROLLER]
            assert len(rows) == 1, variant
            row = rows[0]
            assert row["unpriced"] is False
            assert row["note"] == self.NOTE
            assert row["npv_in_euro"] == zero and row["investment_in_euro"] == zero
            assert row["replacement_years"] == []
            assert row["service_life_years"] == 40.0

    def test_the_companion_class_travels_with_the_facts(self) -> None:
        """``lifetime_of_asset_class`` survives ``economic_inputs.json``; an older file reads as none."""
        from hisim.economics.facts import ComponentCostFacts  # pylint: disable=import-outside-toplevel
        from hisim.economics.serialization import (  # pylint: disable=import-outside-toplevel
            facts_from_json,
            facts_to_json,
        )
        from hisim.loadtypes import Units  # pylint: disable=import-outside-toplevel

        facts = ComponentCostFacts(
            asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM,
            size=1.0,
            size_unit=Units.ANY,
            lifetime_of_asset_class=ComponentType.BATTERY,
        )
        raw = facts_to_json(facts)
        assert facts_from_json(raw).lifetime_of_asset_class is ComponentType.BATTERY
        raw.pop("lifetime_of_asset_class")
        assert facts_from_json(raw).lifetime_of_asset_class is None
