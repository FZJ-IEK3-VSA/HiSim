"""Which figures of `economics_result.json` leave out the energy effect of a measure HiSim does not simulate.

A measure that changes energy use but has no physics in HiSim yet is priced: hydraulic balancing lowers the use, a
dehumidifier raises it. Its investment, maintenance and replacements are in every figure, while the energy the plan
is priced with is simulated without it. The document states every figure anyway, since each is a real price of the plan
with its energy as simulated, and marks exactly those that would be others if the effect were simulated.
"""

from dataclasses import replace
from typing import Any, ClassVar, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.results import LifecycleCostResult
from hisim.economics.staged import StagedResult
from hisim.economics.staged_figures import CostGroups
from hisim.economics.staged_inputs import StagedInputs


class MissingEnergyEffect:
    """Marks the rows and the figures of one plan that leave out an energy effect HiSim does not simulate.

    Every `by_subject` row carries `energy_effect_not_simulated`, true on the rows of such a measure, and the document's
    top-level `energy_effect_not_simulated` names the measures and the figures. A figure is marked when a cash flow or
    CO2 mass it is built from

    - rests on a simulated energy quantity (its ledger record is named ``simulation.<...>``), and
    - falls in a year in which the house is run with such a measure, from the year after its purchase on.

    So a measure bought in year 1 or later leaves year 1 unmarked, and no investment is ever marked. A measure of `stages[0]` is
    part of the reference too, whose figures are then marked as well. A difference between the plan and the reference is
    marked from the first year in which the two are run as different houses: as long as the plan is still in stage 0, both
    lack the same effect and it cancels.

    Which figure is built from which cash flows is what `StagedInputs` knows. This class asks it about a copy of the
    plan that holds the affected cash flows only: the figures that still list a simulated quantity are the marked ones.

    Example::

        effect = MissingEnergyEffect(result, [[], ["hydraulic_balancing"]])
        effect.reason({"reference": {...}, "plan": {...}, "comparison": {...}})
        # {"code": "energy_effect_not_simulated", "measure_ids": ["hydraulic_balancing"],
        #  "figures": ["/plan/totals/npv_in_euro", ...],
        #  "series": [{"series": "/plan/annual", "member": "/by_group/Energy", "from_year": 4, "to_year": 20}, ...],
        #  "note": "..."}

    Args:
        result: The priced plan.
        measures_by_stage: Per stage, the measures of its package that change energy use without HiSim simulating it,
            as its economics stage record lists them. A stage's package repeats the measures of the stages before it.
            Empty when no stage has one.

    Raises:
        ValueError: If there is a list for some stages only.
    """

    #: The `code` of the reason: the plan carries out measures whose energy effect is not simulated.
    CODE: ClassVar[str] = "energy_effect_not_simulated"

    #: The key of the flag on every `by_subject` row, and of the document's top-level reason.
    KEY: ClassVar[str] = "energy_effect_not_simulated"

    #: What the ledger names every simulated energy quantity by, e.g. ``simulation.ELECTRICITY.energy_bought``.
    SIMULATED_PREFIX: ClassVar[str] = "simulation."

    #: The arrays with one row per year 0..T, whose marked years are stated as ranges.
    ANNUAL_SERIES: ClassVar[Tuple[str, ...]] = (
        "/reference/annual", "/reference/cumulative", "/reference/co2/by_year_in_kg",
        "/plan/annual", "/plan/cumulative", "/plan/co2/by_year_in_kg", "/comparison/cumulative_delta",
    )

    #: Where a row of an annual series splits its total by cost group.
    GROUP_MEMBER: ClassVar[str] = "/by_group/"

    #: The payback year. Its band is null both for a plan that never pays back, which the effect might change, and for
    #: one whose investment is unknown, which has no figure to mark.
    PAYBACK_YEAR: ClassVar[str] = "/comparison/discounted_payback_year"

    #: The sentence the reason carries.
    NOTE: ClassVar[str] = (
        "the plan carries out measures that change energy use but have no physics in HiSim yet ({measures}): their cost "
        "is counted, but the energy the plan is priced with is simulated without their effect on energy use, which the "
        "listed figures therefore leave out"
    )

    def __init__(self, result: StagedResult, measures_by_stage: Sequence[Iterable[str]]) -> None:
        """Keep the plan and each stage's measures."""
        if measures_by_stage and len(measures_by_stage) != len(result.stages):
            raise ValueError(f"The plan has {len(result.stages)} stages, but {len(measures_by_stage)} lists of measures without a simulated energy effect.")
        self._result = result
        records = result.ledger.records if result.ledger is not None else []
        #: The ledger ids of the simulated energy quantities.
        self._simulated: Set[int] = {index for index, record in enumerate(records) if record.parameter.startswith(self.SIMULATED_PREFIX)}
        self._by_stage: List[FrozenSet[str]] = (
            [frozenset(measures) if result.stage_starts_within_horizon(index) else frozenset() for index, measures in enumerate(measures_by_stage)]
            if measures_by_stage
            else [frozenset()] * len(result.stages)
        )

    def flagged(self, rows: Iterable[Mapping[str, Any]], staged: bool) -> List[Dict[str, Any]]:
        """Return `by_subject` rows with `energy_effect_not_simulated`: whether the row's measure is one of them.

        Example: the plan's row of `hydraulic_balancing` is true; a kept boiler's row, which has no measure, is false.
        The reference carries out the measures of `stages[0]` only, so a row of it is true for those alone.

        Args:
            rows: The rows, each with its `measure_id`.
            staged: Whether they are the plan's rows rather than the reference's.
        """
        measures = frozenset().union(*(self._by_stage if staged else self._by_stage[:1]))
        return [{**row, self.KEY: row["measure_id"] in measures} for row in rows]

    def reason(self, evaluations: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """Return the document's top-level `energy_effect_not_simulated`, or None when the plan has no such measure.

        Args:
            evaluations: The document's `reference`, `plan` and `comparison`, figures withheld over an unknown
                investment included; a null figure is not marked.

        Returns:
            None, or `{"code", "measure_ids", "figures", "series", "note"}`: the measures sorted and distinct, the
                JSON Pointers of the marked figures, and the marked years of the annual series.
        """
        measures = sorted(frozenset().union(*self._by_stage))
        if not measures:
            return None
        figures, series = self._figures(evaluations)
        return {
            "code": self.CODE,
            "measure_ids": measures,
            "figures": figures,
            "series": series,
            "note": self.NOTE.format(measures=", ".join(measures)),
        }

    def _figures(self, evaluations: Mapping[str, Any]) -> Tuple[List[str], List[Dict[str, Any]]]:
        """Return the marked figures: the pointers of single figures and rows, and the year ranges of the annual series."""
        figures: List[str] = []
        years: Dict[Tuple[str, str], Set[int]] = {}
        for differing, names in ((False, ("reference", "plan")), (True, ("comparison",))):
            affected = self._affected(differing)
            groups = {"reference": self.groups_by_year(affected.reference), "plan": self.groups_by_year(affected.plan)}
            for pointer in self._pointers(affected, evaluations):
                name = pointer.split("/")[1]
                value = StagedInputs.resolved(evaluations, pointer)
                if name not in names or value is None:
                    continue
                series, _, index = pointer.rpartition("/")
                if series not in self.ANNUAL_SERIES:
                    figures.append(pointer)
                    continue
                for member in StagedInputs.band_pointers(value):
                    group = member.partition(self.GROUP_MEMBER)[2]
                    if not group or (int(index), group) in groups[name]:
                        years.setdefault((series, member), set()).add(int(index))
        if evaluations["comparison"]["npv_delta_in_euro"] is None and self.PAYBACK_YEAR in figures:
            figures.remove(self.PAYBACK_YEAR)
        series_years = [
            {"series": series, "member": member, "from_year": first, "to_year": last}
            for (series, member), found in years.items()
            for first, last in self.ranges(found)
        ]
        return figures, series_years

    def _pointers(self, affected: StagedResult, evaluations: Mapping[str, Any]) -> List[str]:
        """Return the pointers of the figures that rest on the affected cash flows, CO2 masses, heat or energy volumes.

        Two figures state simulated energy beside the money, whoever pays for it: the levelized cost of heat divides by
        the heat delivered, and an `energy_year1` row states the energy bought and sold. A landlord's document books no
        energy bill, so its lists cite no simulated quantity there, and both are marked by the quantity itself.
        """
        pointers = [pointer for pointer, ids in StagedInputs(affected, {}).pointers(evaluations).items() if self._simulated & set(ids)]
        for name, result in (("reference", affected.reference), ("plan", affected.plan)):
            if self._simulated & set(result.delivered_heat_provenance_ids):
                pointers.append(f"/{name}/totals/levelized_cost_of_heat_in_euro_per_kwh")
            pointers += [
                f"/{name}/energy_year1/{index}" for index, row in enumerate(evaluations[name]["energy_year1"])
                if row["carrier"] in result.annual_energy_quantities_by_carrier
            ]
        return list(dict.fromkeys(pointers))

    def _affected(self, differing: bool) -> StagedResult:
        """Return the plan with only those cash flows, CO2 masses and heat that a missing energy effect would change.

        Args:
            differing: Whether to keep only the years in which the plan has left stage 0, for the figures of the
                `comparison`; before, the plan and the reference are the same house.

        Returns:
            A copy for `StagedInputs` to list; its totals are the full plan's and mean nothing.
        """
        result = self._result
        years = [(year, stage) for year, stage in enumerate(result.active_stage_by_year) if stage != 0 or not differing]
        stages = {index for index, measures in enumerate(self._by_stage) if measures and (index != 0 or not differing)}
        return replace(
            result,
            reference=self._restricted(result.reference, {year for year, _stage in years if self._by_stage[0]}),
            plan=self._restricted(result.plan, {year for year, stage in years if stage in stages}),
            # A plan's CO2 of a year is that of the stage it is in, whatever the year.
            per_stage=tuple(
                self._restricted(stage, set(range(len(result.active_stage_by_year))) if index in stages else set())
                for index, stage in enumerate(result.per_stage)
            ),
            stage_by_entry=(),
        )

    def _restricted(self, evaluation: LifecycleCostResult, years: Set[int]) -> LifecycleCostResult:
        """Return an evaluation with only what rests on a simulated quantity in one of the given years.

        That is its nonzero cash flows of those years, the energy volumes of year 1 if it is one of them, and, if there
        is any such year, the CO2 of the carriers that emit and the heat delivered.
        """
        co2 = evaluation.lifecycle_co2_result
        emitting = {
            carrier: ids for carrier, ids in co2.operational_provenance_ids_by_carrier.items()
            if years and co2.operational_co2_by_carrier_in_kg[carrier] != 0.0
        }
        entries = [
            entry for entry in evaluation.timeline.entries
            if entry.year in years and self._simulated & set(entry.provenance_ids) and entry.amount_in_euro != UncertainValue.exact(0.0)
        ]
        return replace(
            evaluation,
            timeline=replace(evaluation.timeline, entries=entries),
            lifecycle_co2_result=replace(co2, operational_provenance_ids_by_carrier=emitting),
            annual_energy_quantities_by_carrier={
                carrier: volumes for carrier, volumes in evaluation.annual_energy_quantities_by_carrier.items()
                if 1 in years and (volumes.bought_in_kwh or volumes.sold_in_kwh)
            },
            delivered_heat_provenance_ids=evaluation.delivered_heat_provenance_ids if years else [],
        )

    @staticmethod
    def groups_by_year(evaluation: LifecycleCostResult) -> Set[Tuple[int, str]]:
        """Return the (year, cost group) pairs an evaluation's cash flows in scope fall into.

        Example: electricity billed in the years 1 and 2 gives ``{(1, "Energy"), (2, "Energy")}``.
        """
        return {(entry.year, StagedInputs.escaped(CostGroups.of(entry.category).value)) for entry in evaluation.scoped_timeline().entries}

    @staticmethod
    def ranges(years: Iterable[int]) -> List[Tuple[int, int]]:
        """Return the first and last year of every unbroken run of years, ascending.

        Example: ``ranges({1, 2, 3, 7})`` is ``[(1, 3), (7, 7)]``.
        """
        runs: List[Tuple[int, int]] = []
        for year in sorted(set(years)):
            if runs and year == runs[-1][1] + 1:
                runs[-1] = (runs[-1][0], year)
            else:
                runs.append((year, year))
        return runs
