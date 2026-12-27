"""The inputs of every published figure of `economics_result.json`: `input_values`, `input_sources`, `value_inputs`.

For every figure the document publishes they list the values that went into it, so a reader can open a figure
and see its prices, service lives, quantities and assumptions with their origin and their sources. The shape is the
one agreed with the frontend on renovisorissues #145 (`cost-inputs.md` of the interface bundle):

- `input_values`: one entry per ledger record some figure cites, with its English label (`input_labels.py`), value,
  unit, origin and evidence; its `id` is the record's id in `cost_provenance.json`.
- `input_sources`: one entry per source an input cites, from the source registries.
- `value_inputs`: JSON Pointer of a figure, or of a row of a series -> the ascending ids of its inputs. A figure
  without a pointer of its own takes the list of its longest pointer prefix, so ``/plan/annual/3`` covers every
  figure of that row. An empty list says the figure books nothing.

The lists are read off the evaluated plan (`StagedResult`): a cash flow cites the records it was computed from
(`CashFlowEntry.provenance_ids`), a discounted figure adds the interest rate and the horizon, and the CO2 masses,
the written-off sunk cost and the levelized cost of heat name their own records.
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from hisim.contracts.provenance import ParameterProvenance
from hisim.economics.actors import TenancyFact
from hisim.economics.carriers import bill_subjects
from hisim.economics.engine_defaults import EngineDefaults
from hisim.economics.input_labels import InputLabels, InputNames, SubjectNaming
from hisim.economics.provenance import ProvenanceLedger, ResolvedSource
from hisim.economics.results import LifecycleCostResult
from hisim.economics.staged import StagedResult
from hisim.economics.subsidies import SubsidyDecision
from hisim.economics.timeline import Actor, CashFlowEntry, CategorySpecs, CostCategory
from hisim.loadtypes import ComponentType


class PlanAttribution:
    """Which stage made a cash flow or a subsidy decision of a staged plan; shared by the document and its input lists."""

    @staticmethod
    def borrowing_year(result: StagedResult, position: int, year: int, disbursement_years: Sequence[int], staged: bool) -> int:
        """Return the disbursement year of the loan a debt-service entry belongs to.

        On the plan the splice (the assembly of the plan's timeline from its stages' timelines) records each entry's
        stage, and a stage's loan disburses in that stage's year, so the answer is exact. On the reference, or without
        that record, it is the last disbursement at or before the payment year.

        Args:
            result: The staged plan.
            position: The entry's index in the evaluation's timeline.
            year: The payment year.
            disbursement_years: The years a loan was disbursed in, ascending.
            staged: Whether the timeline is the staged plan's.

        Returns:
            The year the repaid loan was disbursed in.
        """
        if staged:
            stage_index = result.stage_of_timeline_entry(position)
            if stage_index is not None:
                return result.stages[stage_index].from_year
        earlier = [candidate for candidate in disbursement_years if candidate <= year]
        return earlier[-1] if earlier else 0

    @staticmethod
    def decisions(result: StagedResult, evaluation: LifecycleCostResult, staged: bool) -> List[Tuple[Optional[int], SubsidyDecision]]:
        """Return every subsidy decision of an evaluation, with the stage that made it.

        The plan's decisions are those of the stages starting within the observation period, in stage order. The
        reference's decisions carry no stage.
        """
        if not staged:
            return [(None, decision) for decision in evaluation.subsidy_decisions]
        return [
            (index, decision)
            for index, stage_result in enumerate(result.per_stage)
            if result.stage_starts_within_horizon(index)
            for decision in stage_result.subsidy_decisions
        ]


class InputListError(ValueError):
    """The input sections cannot be written: a figure without a list, a record without its stage, a source without its entry.

    It is an engine error, not a mistyped invocation, so `staged_cli` reports it with exit code 3.
    """


class StagedInputs:
    """Builds the three input sections of one `economics_result.json` from its staged plan and its finished figures.

    Example::

        document = StagedDocument(result, parameters, perspective).to_json()
        document["value_inputs"]["/plan/by_subject/3/investment_in_euro"]  # -> [12, 13, 40]
        document["input_values"][0]  # -> {"id": 12, "parameter": "devices_IE.HEAT_PUMP@2026.specific_investment", ...}

    Args:
        result: The evaluated plan; its one ledger holds every record the figures cite.
        measure_ids: Cost subject -> the catalogue measure that created it (None for a subject no measure created).
    """

    #: The three keys, in the order the document writes them.
    KEYS: ClassVar[Tuple[str, ...]] = ("input_values", "input_sources", "value_inputs")
    #: The two evaluations, by document key, and whether each is the staged plan.
    EVALUATIONS: ClassVar[Tuple[Tuple[str, bool], ...]] = (("reference", False), ("plan", True))
    #: The keys of a band of the document; every band of `reference`, `plan` and `comparison` has a list.
    BAND_KEYS: ClassVar[FrozenSet[str]] = frozenset({"min", "best", "max"})
    #: The year-0 categories of `totals.investment_year0_in_euro` and a row's `investment_in_euro`.
    INVESTMENT_CATEGORIES: ClassVar[FrozenSet[CostCategory]] = frozenset(
        category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.investment_gross
    )
    #: A `by_subject` column -> the category whose discounted flows it sums.
    SUBJECT_CATEGORY_COLUMNS: ClassVar[Mapping[str, CostCategory]] = {
        "subsidy_in_euro": CostCategory.SUBSIDY,
        "replacements_in_euro": CostCategory.REPLACEMENT,
        "maintenance_in_euro": CostCategory.MAINTENANCE,
        "fixed_operation_in_euro": CostCategory.FIXED_OPERATION,
        "residual_value_in_euro": CostCategory.RESIDUAL_VALUE,
    }
    #: The headline totals computed from the discounted cash flows of the whole evaluation.
    DISCOUNTED_TOTALS: ClassVar[Tuple[str, ...]] = ("npv_in_euro", "equivalent_annual_cost_in_euro", "monthly_equivalent_cost_in_euro")
    #: A difference of `comparison` -> the figure of `totals` both evaluations' lists of which it unites.
    COMPARED_TOTALS: ClassVar[Mapping[str, str]] = {
        "npv_delta_in_euro": "totals/npv_in_euro",
        "equivalent_annual_cost_delta_in_euro": "totals/equivalent_annual_cost_in_euro",
        "monthly_equivalent_cost_delta_in_euro": "totals/monthly_equivalent_cost_in_euro",
        "monthly_cost_year1_delta_in_euro": "totals/monthly_cost_year1_in_euro",
        "discounted_payback_year": "totals/npv_in_euro",
        "lifecycle_co2_delta_in_kg": "co2/lifecycle_in_kg",
    }
    #: The ledger parameter of the living area the warm-rent change is divided by.
    LIVING_AREA_PARAMETER: ClassVar[str] = f"economic_context.{TenancyFact.LIVING_AREA.value}"
    #: The keys an `input_values` entry copies from the record's `cost_provenance.json` form, in the order it writes
    #: them after `id`, `parameter` and `label`.
    RECORD_KEYS: ClassVar[Tuple[str, ...]] = (
        "value", "unit", "origin", "evidence_class", "author", "band_basis", "price_scope", "source_ids", "source_text", "detail",
        "derivation", "checked", "request_pointer", "request_stage",
    )
    #: The loan categories of a staged plan's timeline.
    LOAN_SERVICE: ClassVar[FrozenSet[CostCategory]] = frozenset({CostCategory.LOAN_INTEREST, CostCategory.LOAN_PRINCIPAL})

    def __init__(self, result: StagedResult, measure_ids: Mapping[str, Optional[str]]) -> None:
        """Keep the plan and its measures, and find the interest rate's and the horizon's records once.

        Raises:
            InputListError: If the plan has no provenance ledger (a result assembled by hand), so no figure can list inputs.
        """
        ledger = result.ledger
        if ledger is None:
            raise InputListError("The staged plan has no provenance ledger, so economics_result.json cannot list the inputs of its figures.")
        self._result = result
        self._ledger: ProvenanceLedger = ledger
        self._measure_ids = dict(measure_ids)
        discounting = {record.parameter for record in EngineDefaults.discounting_records(ledger)}
        self._discounting = [index for index, record in enumerate(ledger.records) if record.parameter in discounting]

    def sections(self, document: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the three sections for a built document, after checking that every band of it has a list.

        Args:
            document: The document as `StagedDocument.to_json` built it, figures withheld over an unknown investment
                included; a pointer whose figure is null is left out.

        Returns:
            `{"input_values": [...], "input_sources": [...], "value_inputs": {...}}`.

        Raises:
            InputListError: If a band has no list, a pointed record names no stage, or a cited source is in no registry.
            InputLabelError: If an input cannot be named from the name tables.
        """
        value_inputs = {pointer: ids for pointer, ids in self.pointers(document).items() if self.resolved(document, pointer) is not None}
        self.assert_every_band_listed(document, value_inputs)
        cited = sorted({record_id for ids in value_inputs.values() for record_id in ids})
        labels = self._labels()
        inputs = []
        for record_id in cited:
            record = self._ledger.get(record_id)
            self.assert_pointer_names_stage(record_id, record)
            inputs.append(self.input_entry(record_id, record, labels.label(record)))
        return {"input_values": inputs, "input_sources": self._sources(inputs), "value_inputs": value_inputs}

    def pointers(self, document: Mapping[str, Any]) -> Dict[str, List[int]]:
        """Return the pointer of every figure of `reference`, `plan` and `comparison` with the ids of its inputs, null figures included.

        Raises:
            InputListError: If the comparison states a difference this module does not know how to list.
        """
        pointers: Dict[str, List[int]] = {}
        for name, staged in self.EVALUATIONS:
            pointers.update(self._evaluation(name, document[name], staged))
        pointers.update(self._comparison(pointers, document["comparison"]))
        return pointers

    # ------------------------------------------------------------------ lists of one evaluation

    @staticmethod
    def ids_of(entries: Iterable[CashFlowEntry], *more: Iterable[int]) -> List[int]:
        """Return the ascending, unique ids the entries cite, together with further ids.

        Example: entries citing (3, 1) and (1, 7), with more = [(2,)], give [1, 2, 3, 7].
        """
        found: Set[int] = {record_id for entry in entries for record_id in entry.provenance_ids}
        for ids in more:
            found.update(ids)
        return sorted(found)

    def _discounted(self, entries: Sequence[CashFlowEntry], *more: Iterable[int]) -> List[int]:
        """Return the list of a discounted figure: its entries' ids and the discounting records, or [] without entries."""
        return self.ids_of(entries, self._discounting, *more) if entries else []

    def _evaluation(self, name: str, evaluation: Mapping[str, Any], staged: bool) -> Dict[str, List[int]]:
        """Return the pointers of one evaluation, `reference` or `plan`, each with its list.

        Args:
            name: The document key of the evaluation.
            evaluation: Its block of the document, for the keys and rows to point at.
            staged: Whether it is the staged plan.

        Returns:
            Pointer -> ids, before the pointers of null figures are dropped.
        """
        result = self._result.plan if staged else self._result.reference
        full = list(result.timeline.entries)
        scoped = list(result.scoped_timeline().entries)
        prefix = f"/{name}"
        pointers: Dict[str, List[int]] = {}
        for key in self.DISCOUNTED_TOTALS:
            pointers[f"{prefix}/totals/{key}"] = self._discounted(scoped)
        heat_entries = (
            [entry for entry in scoped if entry.subject in set(result.heat_cost_subjects) and entry.category is not CostCategory.FEED_IN_REVENUE]
            if result.heat_cost_npv_in_euro is not None
            else scoped
        )
        pointers[f"{prefix}/totals/levelized_cost_of_heat_in_euro_per_kwh"] = self._discounted(heat_entries, result.delivered_heat_provenance_ids)
        pointers[f"{prefix}/totals/monthly_cost_year1_in_euro"] = self.ids_of(entry for entry in scoped if entry.year == 1)
        pointers[f"{prefix}/totals/investment_year0_in_euro"] = self.ids_of(
            entry for entry in full if entry.year == 0 and entry.category in self.INVESTMENT_CATEGORIES
        )
        pointers[f"{prefix}/totals/sunk_cost_written_off_in_euro"] = self.ids_of((), *result.sunk_cost_provenance_ids_by_subject.values())
        for group in evaluation["by_group"]:
            pointers[f"{prefix}/by_group/{self.escaped(group)}"] = self._discounted(
                [entry for entry in scoped if CategorySpecs.BY_CATEGORY[entry.category].document_cost_group.value == group]
            )
        for category in evaluation["by_category"]:
            pointers[f"{prefix}/by_category/{self.escaped(category)}"] = self._discounted([entry for entry in scoped if entry.category.value == category])
        for payer in evaluation["by_payer"]:
            pointers[f"{prefix}/by_payer/{self.escaped(payer)}"] = self._discounted([entry for entry in full if entry.payer.name == payer])
        for index, row in enumerate(evaluation["by_subject"]):
            pointers.update(self._subject_row(f"{prefix}/by_subject/{index}", row["subject"], scoped, full, staged))
        for index, row in enumerate(evaluation["annual"]):
            pointers[f"{prefix}/annual/{index}"] = self._discounted([entry for entry in scoped if entry.year == row["year"]])
        for index, row in enumerate(evaluation["cumulative"]):
            pointers[f"{prefix}/cumulative/{index}"] = self._discounted([entry for entry in scoped if entry.year <= row["year"]])
        for index, row in enumerate(evaluation["energy_year1"]):
            subjects = bill_subjects(row["carrier"])
            pointers[f"{prefix}/energy_year1/{index}"] = self.ids_of(entry for entry in scoped if entry.year == 1 and entry.subject in subjects)
        pointers.update(self._co2(prefix, result, evaluation["co2"], staged))
        for index, row in enumerate(evaluation["subsidies"]):
            pointers[f"{prefix}/subsidies/{index}"] = self._subsidy_row(row, result, full, staged)
        if evaluation["financing"] is not None:
            for index, ids in enumerate(self._loans(full, staged)):
                pointers[f"{prefix}/financing/loans/{index}"] = ids
        return pointers

    def _subject_row(self, pointer: str, subject: str, scoped: Sequence[CashFlowEntry], full: Sequence[CashFlowEntry], staged: bool) -> Dict[str, List[int]]:
        """Return the pointers of one `by_subject` row: its net present value and each of its money columns.

        `investment_in_euro` is the subject's year-0 purchase, `investment_by_stage` every purchase a stage of the plan
        made (one list for the whole array); both are nominal, so they carry no discounting records. The category
        columns are net present values of their category's flows.
        """
        own = [entry for entry in scoped if entry.subject == subject]
        pointers = {
            f"{pointer}/npv_in_euro": self._discounted(own),
            f"{pointer}/investment_in_euro": self.ids_of(entry for entry in own if entry.year == 0 and entry.category in self.INVESTMENT_CATEGORIES),
            f"{pointer}/investment_by_stage": self.ids_of(
                entry
                for position, entry in enumerate(full)
                if staged
                and entry.subject == subject
                and entry.category in self.INVESTMENT_CATEGORIES
                and self._result.stage_of_timeline_entry(position) is not None
            ),
        }
        for column, category in self.SUBJECT_CATEGORY_COLUMNS.items():
            pointers[f"{pointer}/{column}"] = self._discounted([entry for entry in own if entry.category == category])
        return pointers

    def _co2(self, prefix: str, result: LifecycleCostResult, co2: Mapping[str, Any], staged: bool) -> Dict[str, List[int]]:
        """Return the pointers of the CO2 masses.

        The embodied mass lists the records of every subject's embodied CO2 and of what dates its installations: the
        service life, a kept asset's age and the horizon. An operational year lists, per billed
        carrier, its emission factor and the energy bought; on the plan those of the stage the house is in that year,
        and year 0, which has no operation, lists nothing. The lifecycle mass unites the two.
        """
        embodied = self.ids_of((), *result.lifecycle_co2_result.embodied_provenance_ids_by_subject.values())
        by_year: List[List[int]] = []
        for year in range(len(co2["by_year_in_kg"])):
            operating = self._result.per_stage[self._result.stage_of_year(year)] if staged else result
            by_year.append(self.ids_of((), *operating.lifecycle_co2_result.operational_provenance_ids_by_carrier.values()) if year > 0 else [])
        pointers = {f"{prefix}/co2/embodied_in_kg": embodied, f"{prefix}/co2/lifecycle_in_kg": self.ids_of((), embodied, *by_year)}
        pointers[f"{prefix}/co2/operational_year1_in_kg"] = by_year[1] if len(by_year) > 1 else []
        for year, ids in enumerate(by_year):
            pointers[f"{prefix}/co2/by_year_in_kg/{year}"] = ids
        return pointers

    def _subsidy_row(self, row: Mapping[str, Any], result: LifecycleCostResult, full: Sequence[CashFlowEntry], staged: bool) -> List[int]:
        """Return the list of one `subsidies[]` row: what stands behind its amount and its two maxima.

        These are the support the scheme booked for the row's measure (on the plan, in the row's stage) and the records
        of the scheme's maximum for each of that measure's subjects: the scheme, the answers that decide eligibility and
        the eligible cost. A row covers its measure, since `max_amount_for_measure_in_euro` sums over its subjects. A row
        that names no scheme (a plan priced without a catalogue) lists nothing.
        """
        scheme = row["scheme"]
        if scheme is None:
            return []
        booked = [
            entry
            for position, entry in enumerate(full)
            if entry.category == CostCategory.SUBSIDY
            and entry.subsidy_scheme_id == scheme
            and self._measure_ids.get(entry.subject) == row["measure_id"]
            and (not staged or self._result.stage_of_timeline_entry(position) == row["stage"])
        ]
        maxima = [
            decision.maximum_by_scheme[scheme].provenance_ids
            for stage, decision in PlanAttribution.decisions(self._result, result, staged)
            if stage == row["stage"] and self._measure_ids.get(decision.measure_subject) == row["measure_id"] and scheme in decision.maximum_by_scheme
        ]
        return self.ids_of(booked, *maxima)

    def _loans(self, full: Sequence[CashFlowEntry], staged: bool) -> List[List[int]]:
        """Return the list of every loan, in disbursement order: its disbursement and the instalments that repay it."""
        disbursement_years = sorted({entry.year for entry in full if entry.category == CostCategory.LOAN_DISBURSEMENT})
        by_loan: Dict[int, List[CashFlowEntry]] = {year: [] for year in disbursement_years}
        for position, entry in enumerate(full):
            if entry.category == CostCategory.LOAN_DISBURSEMENT:
                by_loan[entry.year].append(entry)
            elif entry.category in self.LOAN_SERVICE:
                borrowed = PlanAttribution.borrowing_year(self._result, position, entry.year, disbursement_years, staged)
                by_loan.setdefault(borrowed, []).append(entry)
        return [self.ids_of(by_loan[year]) for year in disbursement_years]

    def _comparison(self, pointers: Mapping[str, List[int]], comparison: Mapping[str, Any]) -> Dict[str, List[int]]:
        """Return the pointers of `comparison`: each difference unites both evaluations' lists of the figure it compares.

        Raises:
            InputListError: If the comparison states a difference this module does not know how to list.
        """
        listed: Dict[str, List[int]] = {}
        for key in comparison:
            if key == "cumulative_delta":
                for index in range(len(comparison[key])):
                    listed[f"/comparison/cumulative_delta/{index}"] = self._both(pointers, f"cumulative/{index}")
            elif key == "energy_bill_year1_delta_in_euro":
                rows = [ids for pointer, ids in pointers.items() if "/energy_year1/" in pointer]
                listed[f"/comparison/{key}"] = self.ids_of((), *rows)
            elif key == "warm_rent_change_in_euro_per_m2_month":
                listed[f"/comparison/{key}"] = self._warm_rent()
            elif key in self.COMPARED_TOTALS:
                listed[f"/comparison/{key}"] = self._both(pointers, self.COMPARED_TOTALS[key])
            else:
                raise InputListError(f"The comparison states {key!r}, which has no rule for the inputs of its figure.")
        return listed

    def _warm_rent(self) -> List[int]:
        """Return the list of the warm-rent change: what the tenant pays in both evaluations, and the living area.

        The change is the tenant's discounted costs of the plan minus those of the reference, per square metre and month,
        whoever's perspective the document takes. Example: a landlord's document lists the electricity price the tenant pays.
        """
        tenants = [
            entry for result in (self._result.reference, self._result.plan) for entry in result.timeline.entries if entry.payer is Actor.TENANT
        ]
        area = [index for index, record in enumerate(self._ledger.records) if record.parameter == self.LIVING_AREA_PARAMETER]
        return self._discounted(tenants, area)

    def _both(self, pointers: Mapping[str, List[int]], suffix: str) -> List[int]:
        """Return the union of the reference's and the plan's list under one pointer suffix."""
        return self.ids_of((), *(pointers.get(f"/{name}/{suffix}", []) for name, _staged in self.EVALUATIONS))

    # ------------------------------------------------------------------ pointers

    @staticmethod
    def escaped(token: str) -> str:
        """Return one reference token of a JSON Pointer (RFC 6901): "~" as "~0", "/" as "~1".

        Example: "Investment & financing" stays as it is; "a/b" becomes "a~1b".
        """
        return token.replace("~", "~0").replace("/", "~1")

    @staticmethod
    def resolved(document: Any, pointer: str) -> Any:
        """Return the value a JSON Pointer names in a document, or None when it names nothing or a null.

        Example: ``resolved({"plan": {"annual": [{"year": 0}]}}, "/plan/annual/0/year")`` is 0.
        """
        node = document
        for token in pointer.split("/")[1:]:
            key = token.replace("~1", "/").replace("~0", "~")
            if isinstance(node, list):
                if not key.isdigit() or int(key) >= len(node):
                    return None
                node = node[int(key)]
            elif isinstance(node, dict) and key in node:
                node = node[key]
            else:
                return None
        return node

    @classmethod
    def band_pointers(cls, node: Any, pointer: str = "") -> List[str]:
        """Return the pointer of every band in a part of the document, in document order.

        A band is an object with exactly the keys `min`, `best` and `max`, e.g. ``{"min": 1, "best": 2, "max": 3}``.
        """
        if isinstance(node, dict):
            if set(node) == cls.BAND_KEYS:
                return [pointer]
            return [found for key, value in node.items() for found in cls.band_pointers(value, f"{pointer}/{cls.escaped(str(key))}")]
        if isinstance(node, list):
            return [found for index, value in enumerate(node) for found in cls.band_pointers(value, f"{pointer}/{index}")]
        return []

    @classmethod
    def listing_pointer(cls, value_inputs: Mapping[str, Any], pointer: str) -> Optional[str]:
        """Return the pointer whose list covers a figure: the figure's own, else its longest prefix that ends at a "/".

        Example: with lists for "/plan/annual/3" only, "/plan/annual/3/by_group/Energy" is covered by "/plan/annual/3";
        "/plan/annual/30" is not.
        """
        candidate = pointer
        while candidate:
            if candidate in value_inputs:
                return candidate
            candidate = candidate.rsplit("/", 1)[0]
        return None

    @classmethod
    def assert_every_band_listed(cls, document: Mapping[str, Any], value_inputs: Mapping[str, Any]) -> None:
        """Raise unless every band of `reference`, `plan` and `comparison` has a list.

        The bands of `parameters` are inputs echoed, not figures, and have none.

        Raises:
            InputListError: Naming the first bands without a list.
        """
        missing = [
            pointer
            for key in ("reference", "plan", "comparison")
            for pointer in cls.band_pointers(document[key], f"/{key}")
            if cls.listing_pointer(value_inputs, pointer) is None
        ]
        if missing:
            raise InputListError(f"{len(missing)} figures of economics_result.json have no list of inputs, e.g. {missing[:5]}.")

    # ------------------------------------------------------------------ entries

    def _labels(self) -> InputLabels:
        """Return the labeller of this plan: its subjects by the asset class they are priced as, else their measure."""
        asset_classes: Dict[str, ComponentType] = {}
        for stage in self._result.stages:
            for subject_facts in stage.inputs.cost_facts:
                asset_classes.setdefault(subject_facts.subject, subject_facts.facts.asset_class)
        measures = {subject: measure for subject, measure in self._measure_ids.items() if measure is not None}
        return InputLabels(InputNames.load(), SubjectNaming(asset_classes, measures), self._result.subsidy_scheme_names)

    @staticmethod
    def assert_pointer_names_stage(record_id: int, record: ParameterProvenance) -> None:
        """Raise unless a record that points into a calculation request also names the stage whose request it is.

        Every stage of a plan has its own calculation request, so the pointer "/package/measures/0/cost" alone does not
        say which request to open.

        Raises:
            InputListError: Naming the record, if it has a pointer and no stage.
        """
        if record.request_pointer is not None and record.request_stage is None:
            raise InputListError(f"Input {record_id} ({record.parameter}) points into a calculation request but names no stage of the plan.")

    @staticmethod
    def input_entry(record_id: int, record: ParameterProvenance, label: str) -> Dict[str, Any]:
        """Return one `input_values` entry: the record as `cost_provenance.json` writes it, with its id and label.

        `data_file` is left out, since `parameter` names the row. Both documents write their entries here. Whether an
        entry names a stage differs between them, so each document checks that itself.
        """
        written = record.to_json()
        return {"id": record_id, "parameter": record.parameter, "label": label, **{key: written[key] for key in StagedInputs.RECORD_KEYS}}

    def _sources(self, inputs: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """Return the `input_sources` entry of every source the inputs cite, ascending by id.

        Raises:
            InputListError: If a cited source is in neither registry, or its registry entry names no author.
        """
        resolver = self._result.plan.source_resolver or {}
        source_ids = sorted({source_id for entry in inputs for source_id in entry["source_ids"]})
        unresolved = [source_id for source_id in source_ids if source_id not in resolver]
        if unresolved:
            raise InputListError(f"The inputs cite sources that are in no source registry: {unresolved}.")
        return [self.source_entry(resolver[source_id]) for source_id in source_ids]

    @staticmethod
    def source_entry(source: ResolvedSource) -> Dict[str, Any]:
        """Return one `input_sources` entry; `excerpts` is empty and `field_data` null until HiSim records either.

        Raises:
            InputListError: If the source names no author, which every registry entry states.
        """
        if source.author is None:
            raise InputListError(f"Source {source.source_id!r} names no author.")
        return {
            "id": source.source_id,
            "kind": source.kind,
            "citation": source.citation,
            "url": source.url,
            "publication_year": source.publication_year,
            "retrieved": source.retrieved,
            "author": source.author.value,
            "notes": source.notes,
            "excerpts": [],
            "field_data": None,
        }
