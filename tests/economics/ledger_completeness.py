"""The ledger completeness check of the cost provenance spec (§4.5, §5, §6).

Every entry cites, every record is rated or states its origin, and every value a calculator reads from the cost
database has a record.

`LedgerCompleteness.problems` checks one finished evaluation: (a) every `CashFlowEntry` of its timeline carries at
least one provenance id, (b) every record has an evidence class or is of an origin that goes without one (cost
provenance spec D13), and every DATABASE_ENTRY and ENGINE_DEFAULT record states its class and author.
`LedgerCompleteness.side_figure_problems` checks the figures no entry carries (spec §4.6): a non-zero operational or
embodied CO2 mass, a sunk cost, a levelized cost of heat and a subsidy maximum each name records of the ledger.

`DatabaseReadTracker` enforces (c), that no calculator reads a database value without a record. While it is installed
it watches the row objects the cost database hands out: a value field of a device or energy price row (the fields
a provenance block covers, `ProvenancedEntry.provenance_fields`), a rate of a country's escalation defaults and a
point of a CO2 price path. A read counts when the code that reads is outside the data layer itself, i.e. outside the
row types' own methods (`catalog_entries.py`, whose callers are charged instead), the database's lookup and record
helpers (`database.py`) and the structural copies of `dataclasses` and `copy`. Reads count only inside an evaluation
(`EconomicEvaluator.evaluate`, `StagedEvaluator.evaluate`); at the end of the outermost one, each counted read must
have its record in the evaluation's ledger, under the parameter the database's record helpers give it.
"""

from __future__ import annotations

import contextlib
import functools
import sys
from collections.abc import Mapping as AbstractMapping
from dataclasses import dataclass, field
from types import FrameType
from typing import Any, Callable, ClassVar, Dict, Iterator, List, Mapping, Optional, Set, Tuple

from hisim.economics import catalog_entries, database as database_module
from hisim.economics.catalog_entries import Co2PricePath, DeviceEntry, EnergyPriceEntry, EscalationDefaults, ProvenancedEntry
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator
from hisim.contracts.provenance import ParameterOrigin
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import LifecycleCostResult
from hisim.economics.staged import StagedEvaluator
from hisim.economics.timeline import CashFlowTimeline


class LedgerCompleteness:
    """Checks (a) and (b) of the completeness test on one timeline and its ledger."""

    #: The origins of a value HiSim did not source, which carry no evidence class (D13 and its step-3 addition).
    UNRATED_ORIGINS: ClassVar[Tuple[ParameterOrigin, ...]] = (
        ParameterOrigin.REQUEST,
        ParameterOrigin.CONFIG_OVERRIDE,
        ParameterOrigin.SCENARIO_OVERLAY,
        ParameterOrigin.SIMULATION_OUTPUT,
        ParameterOrigin.IN_MEMORY_DEFINITION,
    )

    @staticmethod
    def problems(label: str, timeline: CashFlowTimeline, ledger: ProvenanceLedger) -> List[str]:
        """Return one line per entry without an id and per record without the rating its origin needs.

        Example: an INVESTMENT entry of "HeatPump" in year 0 with ``provenance_ids=()`` gives the line
        ``"brownfield_net: entry year 0 INVESTMENT HeatPump cites no record"``.

        Args:
            label: What the evaluation is, e.g. the perspective id; it starts every line.
            timeline: The evaluation's timeline, every payer included.
            ledger: The ledger its entries point into.

        Returns:
            The problems, empty when the evaluation is complete.
        """
        lines: List[str] = []
        record_count = len(ledger)
        for entry in timeline.entries:
            if not entry.provenance_ids:
                lines.append(f"{label}: entry year {entry.year} {entry.category.value} {entry.subject} cites no record")
                continue
            for record_id in entry.provenance_ids:
                if not 0 <= record_id < record_count:
                    lines.append(
                        f"{label}: entry year {entry.year} {entry.category.value} {entry.subject} "
                        f"cites out-of-range record id {record_id} (ledger has {record_count})"
                    )
        for record in ledger.records:
            if record.origin.requires_evidence:
                if record.evidence_class is None or record.author is None:
                    lines.append(f"{label}: {record.origin.value} record {record.parameter} states no class or no author")
            elif record.origin not in LedgerCompleteness.UNRATED_ORIGINS and record.evidence_class is None:
                lines.append(f"{label}: {record.origin.value} record {record.parameter} has no class and an origin that needs one")
        return lines

    @staticmethod
    def side_figure_problems(label: str, result: LifecycleCostResult, ledger: ProvenanceLedger) -> List[str]:
        """Return one line per figure outside the timeline that has a value but names no record, or names an unknown one.

        Example: an operational mass of 1200 kg for ELECTRICITY with no entry in `operational_provenance_ids_by_carrier`
        gives ``"brownfield_net: operational CO2 of ELECTRICITY names no record"``.

        Args:
            label: What the evaluation is; it starts every line.
            result: One evaluation: a plain result, or a staged plan's plan, reference or stage.
            ledger: The ledger its ids point into.

        Returns:
            The problems, empty when every such figure names its inputs.
        """
        co2 = result.lifecycle_co2_result
        named = [
            (f"operational CO2 of {carrier}", co2.operational_provenance_ids_by_carrier.get(carrier, []))
            for carrier, mass in co2.operational_co2_by_carrier_in_kg.items()
            if mass != 0.0
        ]
        named += [
            (f"embodied CO2 of {subject}", co2.embodied_provenance_ids_by_subject.get(subject, []))
            for subject, mass in co2.embodied_by_subject_in_kg.items()
            if mass != 0.0
        ]
        if result.sunk_cost_written_off_in_euro.best_estimate != 0.0:
            named.append(("the sunk cost", [record_id for ids in result.sunk_cost_provenance_ids_by_subject.values() for record_id in ids]))
        named += [(f"the sunk cost of {subject}", ids) for subject, ids in result.sunk_cost_provenance_ids_by_subject.items()]
        if result.levelized_cost_of_heat_in_euro_per_kwh is not None:
            named.append(("the levelized cost of heat's heat", result.delivered_heat_provenance_ids))
        named += [
            (f"the maximum of {scheme_id} for {decision.measure_subject}", list(maximum.provenance_ids))
            for decision in result.subsidy_decisions
            for scheme_id, maximum in decision.maximum_by_scheme.items()
            if maximum.amount_in_euro is not None
        ]
        lines = [f"{label}: {figure} names no record" for figure, ids in named if not ids]
        lines += [f"{label}: {figure} names the unknown record {record_id}" for figure, ids in named for record_id in ids if not 0 <= record_id < len(ledger)]
        return lines

    @staticmethod
    def problems_of_result(label: str, result: Any) -> List[str]:
        """Return `problems` and `side_figure_problems` of a finished evaluation: a `LifecycleCostResult` or a `StagedResult`.

        Example: a staged plan's spliced timeline is checked against the plan's one ledger, and the side figures of its
        plan, its reference and every stage against the same ledger.

        Args:
            label: What the evaluation is; it starts every line.
            result: The value `EconomicEvaluator.evaluate` or `StagedEvaluator.evaluate` returned.

        Returns:
            The problems; a result without a ledger is one problem.
        """
        if result.ledger is None:
            return [f"{label}: the result carries no ledger"]
        if not hasattr(result, "plan"):
            return LedgerCompleteness.problems(label, result.timeline, result.ledger) + LedgerCompleteness.side_figure_problems(label, result, result.ledger)
        lines = LedgerCompleteness.problems(label, result.plan.timeline, result.ledger)
        evaluations = [("plan", result.plan), ("reference", result.reference), *((f"stage {index}", stage) for index, stage in enumerate(result.per_stage))]
        for part, evaluation in evaluations:
            lines += LedgerCompleteness.side_figure_problems(f"{label}/{part}", evaluation, result.ledger)
        return lines


@dataclass
class _Read:
    """One value a calculator read: the ledger parameter its record has, and where the read was made."""

    parameter: str
    reader: str


class _TrackedRates(AbstractMapping):
    """A read-only view of an escalation defaults table that reports each rate read as the parameter of its record."""

    def __init__(self, rates: Mapping[Any, float], prefix: str, tracker: "DatabaseReadTracker") -> None:
        self._rates = rates
        self._prefix = prefix
        self._tracker = tracker

    def __getitem__(self, key: Any) -> float:
        value = self._rates[key]
        self._tracker.note(lambda: f"{self._prefix}.{getattr(key, 'name', key)}", sys._getframe(1))  # pylint: disable=protected-access
        return value

    def __iter__(self) -> Iterator[Any]:
        return iter(self._rates)

    def __len__(self) -> int:
        return len(self._rates)

    def __contains__(self, key: object) -> bool:
        return key in self._rates


@dataclass
class DatabaseReadTracker:
    """Records the cost database values read inside evaluations and checks each has its record in the ledger."""

    #: Files of the data layer: a read made here is the row's own method, a lookup or a record helper, not a calculator.
    DATA_LAYER_FILES: ClassVar[Tuple[str, ...]] = (catalog_entries.__file__, database_module.__file__)
    #: Transparent wrapper files walked past to reach the true caller (row methods and collections.abc.Mapping helpers).
    TRANSPARENT_FILES: ClassVar[Tuple[str, ...]] = (
        catalog_entries.__file__,
        AbstractMapping.get.__code__.co_filename,
    )
    #: Standard-library modules whose reads are structural copies of a row, not reads of its value.
    COPYING_MODULES: ClassVar[Tuple[str, ...]] = ("dataclasses", "copy")

    reads: List[_Read] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    #: The results of the outermost evaluations, by the label of their evaluate method, for checks (a) and (b).
    results: List[Tuple[str, Any]] = field(default_factory=list)
    _depth: int = 0

    @staticmethod
    def parameter_of(entry: ProvenancedEntry, field_name: str) -> Optional[str]:
        """Return the ledger parameter of a value field of a device or price row, or None for another row type.

        Example: `per_unit` of `devices_DE.HEAT_PUMP@2024` is recorded with the specific investment, so its parameter
        is ``devices_DE.HEAT_PUMP@2024.specific_investment``.
        """
        if isinstance(entry, (DeviceEntry, EnergyPriceEntry)):
            return f"{entry.entry_key}.{entry.FILE_KEY_OF_FIELD.get(field_name, field_name)}"
        return None

    def note(self, parameter: Callable[[], str], frame: Optional[FrameType]) -> None:
        """Count one read if an evaluation is open and the reader is outside the data layer; `parameter` names its record."""
        if self._depth == 0:
            return
        while frame is not None and frame.f_code.co_filename in self.TRANSPARENT_FILES:
            frame = frame.f_back
        if frame is None or frame.f_code.co_filename in self.DATA_LAYER_FILES:
            return
        if frame.f_globals.get("__name__") in self.COPYING_MODULES:
            return
        self.reads.append(_Read(parameter(), f"{frame.f_globals.get('__name__')}:{frame.f_code.co_name}:{frame.f_lineno}"))

    def check(self, label: str, ledger: Optional[ProvenanceLedger]) -> None:
        """Move the reads counted so far into `problems` when the ledger holds no record for them."""
        recorded: Set[str] = {record.parameter for record in ledger.records} if ledger is not None else set()
        for read in self.reads:
            if read.parameter not in recorded:
                self.problems.append(f"{label}: {read.reader} read {read.parameter} without a record")
        self.reads.clear()

    def _window(self, evaluate: Callable[..., Any], label: str) -> Callable[..., Any]:
        """Wrap an evaluate method so reads count while it runs and are checked against its result's ledger."""

        @functools.wraps(evaluate)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            self._depth += 1
            succeeded = False
            result: Any = None
            try:
                result = evaluate(*args, **kwargs)
                succeeded = True
            finally:
                self._depth -= 1
                if self._depth == 0:
                    if succeeded:
                        self.check(label, getattr(result, "ledger", None))
                        self.results.append((label, result))
                    else:
                        self.reads.clear()
            return result

        return wrapped

    @contextlib.contextmanager
    def installed(self) -> Iterator["DatabaseReadTracker"]:
        """Watch the row types and the two evaluate methods for the duration of the block, then restore them."""
        tracker = self
        own_getattribute = ProvenancedEntry.__dict__.get("__getattribute__")
        original_getattribute = object.__getattribute__
        original_point_at = Co2PricePath.point_at
        original_evaluate = EconomicEvaluator.evaluate
        original_staged = StagedEvaluator.evaluate
        value_fields: Dict[type, Tuple[str, ...]] = {}

        def getattribute(entry: Any, name: str) -> Any:
            value = original_getattribute(entry, name)
            if name.startswith("_"):
                return value
            row_type = type(entry)
            if row_type not in value_fields:
                value_fields[row_type] = row_type.provenance_fields()
            if name not in value_fields[row_type] or value is None:
                return value
            if isinstance(entry, EscalationDefaults):
                file_key = EscalationDefaults.FILE_KEY_OF_FIELD[name]
                country = original_getattribute(entry, "country")
                return _TrackedRates(value, f"escalation_defaults_{country}.{file_key}", tracker)
            parameter = tracker.parameter_of(entry, name)
            if parameter is not None:
                tracker.note(lambda: parameter, sys._getframe(1))  # pylint: disable=protected-access
            return value

        def point_at(path: Co2PricePath, year: int) -> Optional[Tuple[int, float]]:
            point = original_point_at(path, year)
            if point is not None and point[0] in path.segment_by_year:
                tracker.note(lambda: CostDatabase.co2_price_record(path, year).parameter, sys._getframe(1))  # pylint: disable=protected-access
            return point

        ProvenancedEntry.__getattribute__ = getattribute  # type: ignore[method-assign]
        Co2PricePath.point_at = point_at  # type: ignore[method-assign, assignment]
        EconomicEvaluator.evaluate = self._window(original_evaluate, "evaluate")  # type: ignore[method-assign]
        StagedEvaluator.evaluate = self._window(original_staged, "staged")  # type: ignore[method-assign]
        try:
            yield self
        finally:
            if own_getattribute is None:
                del ProvenancedEntry.__getattribute__
            else:
                ProvenancedEntry.__getattribute__ = own_getattribute  # type: ignore[method-assign]
            Co2PricePath.point_at = original_point_at  # type: ignore[method-assign]
            EconomicEvaluator.evaluate = original_evaluate  # type: ignore[method-assign]
            StagedEvaluator.evaluate = original_staged  # type: ignore[method-assign]
