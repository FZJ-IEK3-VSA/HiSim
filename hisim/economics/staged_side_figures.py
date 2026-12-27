"""The figures of a staged plan that its spliced timeline does not carry, and the ledger ids each is computed from.

Every money KPI of a plan is a filter of its spliced timeline, so its inputs are the records its entries cite. Three
figures are not: the CO2 masses, the sunk cost written off and the heat the levelized cost of heat divides by. Each is
composed here from the stages' own evaluations, by the rules the timeline is spliced with: what a year uses follows the
stage active in it, what is bought or renewed the stage installed in it. With each figure stand the ids of the records
it rests on, which all point into the plan's one ledger (cost provenance spec §4.6).

Example: a plan whose package (stage 1) is bought in year 1, so that its baseline (stage 0) is active in year 1 and the
package in years 2 to 20, has the baseline's operational CO2 in year 1 and the package's afterwards; its gas mass cites the baseline's gas
emission factor and gas bought, its electricity mass the package's.
"""

from __future__ import annotations

from collections import Counter
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.result_records import LifecycleCo2Result
from hisim.economics.results import LifecycleCostResult
from hisim.economics.staged_years import StageYears


class PlanSideFigures:
    """Composes the plan's CO2 accounting, sunk-cost ids, heat and delivered-heat ids from its stages' evaluations."""

    @staticmethod
    def surviving_replacements(
        result: LifecycleCostResult, index: int, from_year: int, charged: Mapping[str, float], installed: Sequence[int]
    ) -> List[Tuple[str, int, UncertainValue]]:
        """Return the replacements of one stage's own evaluation that the plan makes, in their plan years.

        Every stage is evaluated as if it lasted the whole horizon, so its evaluation also holds replacements that fall
        in another stage's years. The plan makes a replacement only while its stage is the last one installed: from its
        start year on, the next stage schedules the remaining ones from its own register. A replacement of something the
        stage bought is dated from the stage's start; one of something the stage inherited already stands in its plan year.

        Example: stage 0 keeps a gas boiler due in year 5 and stage 1 replaces it by a heat pump in year 3. The boiler's
        replacement is not made.

        Args:
            result: The stage's own evaluation.
            index: The stage's index.
            from_year: The stage's start year.
            charged: The subjects the stage pays for (`StagedEvaluator._charged_subjects`).
            installed: The last stage installed in each horizon year 0..T (`StageYears.installed`).

        Returns:
            ``(subject, plan year, amount in the evaluation's own money)`` per replacement, in the evaluation's order.
        """
        horizon = len(installed) - 1
        moved = ((subject, year + from_year if charged.get(subject, 0.0) > 0.0 else year, amount) for subject, year, amount in result.replacement_flows)
        return [(subject, year, amount) for subject, year, amount in moved if 0 <= year < horizon and installed[year] == index]

    @classmethod
    def installations(
        cls, result: LifecycleCostResult, index: int, from_year: int, charged: Mapping[str, float], installed: Sequence[int]
    ) -> Dict[str, int]:
        """Return how many times the plan installs each subject of one stage: its purchase plus its surviving replacements.

        The stage's purchase counts when the stage pays for the subject and starts within the horizon; a subject the
        stage keeps or inherits is not bought.

        Example: a heat pump bought in year 0 and living 16 years is installed twice in 20 years. The old gas boiler of
        the stage before is installed not at all when the heat pump comes in year 0.

        Args:
            result: The stage's own evaluation.
            index: The stage's index.
            from_year: The stage's start year.
            charged: The subjects the stage pays for.
            installed: The last stage installed in each horizon year 0..T.

        Returns:
            Subject -> number of installations, for every subject the evaluation states a basis of its embodied mass for.
        """
        own = Counter(subject for subject, _year, _amount in result.replacement_flows)
        surviving = Counter(subject for subject, _year, _amount in cls.surviving_replacements(result, index, from_year, charged, installed))
        counts: Dict[str, int] = {}
        for subject, basis in result.lifecycle_co2_result.embodied_basis_by_subject.items():
            purchases = basis.installations - own[subject]
            bought = charged.get(subject, 0.0) > 0.0 and from_year < len(installed)
            counts[subject] = (purchases if bought else 0) + surviving[subject]
        return counts

    @classmethod
    def splice_co2(
        cls, per_stage: Sequence[LifecycleCostResult], from_years: Sequence[int], charged_by_stage: Sequence[Mapping[str, float]], years: StageYears
    ) -> LifecycleCo2Result:
        """Compose the plan's CO2 accounting from the stages', with its ledger ids.

        Masses are not cash flows, so they are composed here. Operational emissions of year `y` are the active stage's.
        Embodied emissions are the mass of one installation times the installations the plan makes (`installations`),
        summed over the stages. Per-carrier totals are apportioned by active years, which is exact because emission factors
        are constant over the horizon. A carrier's ids are the union of its ids in every stage active in some year 1..T; a
        subject's embodied ids are joined over the stages that install it.

        Example: stage 0 (gas boiler) active in year 1, stage 1 (heat pump) in years 2..20: year 1 is stage 0's mass,
        GAS's total is 1/20 of stage 0's twenty-year GAS mass and cites stage 0's GAS factor and energy. The heat pump's
        embodied mass counts, and the boiler's replacement in year 5 does not.

        Args:
            per_stage: Each stage's own evaluation, in stage order.
            from_years: Each stage's start year.
            charged_by_stage: The subjects each stage pays for.
            years: Which stage is installed and which is active in each horizon year 0..T.

        Returns:
            The plan's CO2 accounting.
        """
        active, horizon = years.active, len(years.active) - 1
        by_year: List[float] = []
        for year in range(horizon + 1):
            series = per_stage[active[year]].lifecycle_co2_result.operational_co2_by_year_in_kg
            by_year.append(series[year] if year < len(series) else 0.0)
        by_carrier: Dict[str, float] = {}
        operational_ids: Dict[str, Tuple[int, ...]] = {}
        factors: Dict[str, float] = {}
        for index, result in enumerate(per_stage):
            years_active = sum(1 for year in range(1, horizon + 1) if active[year] == index)
            if years_active == 0 or horizon == 0:
                continue
            co2 = result.lifecycle_co2_result
            factors.update(co2.emission_factor_by_carrier_in_kg_per_kwh)
            for carrier, mass in co2.operational_co2_by_carrier_in_kg.items():
                by_carrier[carrier] = by_carrier.get(carrier, 0.0) + mass * years_active / horizon
                operational_ids[carrier] = ProvenanceLedger.union_of_ids(
                    [operational_ids.get(carrier, ()), co2.operational_provenance_ids_by_carrier.get(carrier, ())]
                )
        embodied_by_subject: Dict[str, float] = {}
        embodied_ids: Dict[str, Tuple[int, ...]] = {}
        for index, result in enumerate(per_stage):
            co2 = result.lifecycle_co2_result
            counts = cls.installations(result, index, from_years[index], charged_by_stage[index], years.installed)
            for subject, count in counts.items():
                if count == 0:
                    continue
                mass = co2.embodied_basis_by_subject[subject].per_installation_in_kg * count
                embodied_by_subject[subject] = embodied_by_subject.get(subject, 0.0) + mass
                ids = tuple(co2.embodied_provenance_ids_by_subject.get(subject, ()))
                embodied_ids[subject] = ProvenanceLedger.union_of_ids([embodied_ids.get(subject, ()), ids])
        embodied = sum(embodied_by_subject.values())
        return LifecycleCo2Result(
            embodied_co2_in_kg=embodied,
            operational_co2_by_year_in_kg=by_year,
            operational_co2_by_carrier_in_kg=by_carrier,
            total_co2_in_kg=embodied + sum(by_year),
            embodied_by_subject_in_kg=embodied_by_subject,
            emission_factor_by_carrier_in_kg_per_kwh=factors,
            embodied_provenance_ids_by_subject={subject: list(ids) for subject, ids in embodied_ids.items() if ids},
            operational_provenance_ids_by_carrier={carrier: list(ids) for carrier, ids in operational_ids.items()},
        )

    @staticmethod
    def sunk_cost_ids(per_stage: Sequence[LifecycleCostResult]) -> Dict[str, List[int]]:
        """Return the ledger ids of the plan's sunk cost per subject: every stage's, joined.

        The plan's sunk cost is the sum of what each stage writes off (an asset an earlier stage removed is no longer
        in a later stage's register), so its inputs are every stage's, a subject listed by two stages citing both.

        Example: stage 1 writes off the gas boiler its heat pump replaces, citing the boiler row's price and life, the
        register's size and the boiler's installation year: the plan lists those ids under "HeatPump".

        Args:
            per_stage: Each stage's own evaluation, in stage order.

        Returns:
            Subject -> the distinct ids, ascending, in the order the stages first name the subjects.
        """
        joined: Dict[str, Tuple[int, ...]] = {}
        for result in per_stage:
            for subject, ids in result.sunk_cost_provenance_ids_by_subject.items():
                joined[subject] = ProvenanceLedger.union_of_ids([joined.get(subject, ()), ids])
        return {subject: list(ids) for subject, ids in joined.items()}

    @staticmethod
    def delivered_heat_ids(per_stage: Sequence[LifecycleCostResult], active: Sequence[int], horizon: int) -> List[int]:
        """Return the ledger ids of the heat the plan's levelized cost of heat divides by.

        The plan divides by its equivalent annual heat, the annuity of the heat of the stage active in each year 1..T
        (`equivalent_annual_heat`), so it cites the heat record of every stage active in some year;
        the discounting records are listed with every present value already.

        Example: stage 0 active in year 1 and stage 1 in years 2..20 cite both stages' ``simulation.useful_heat_delivered``.

        Args:
            per_stage: Each stage's own evaluation, in stage order.
            active: Which stage is active in each horizon year 0..T.
            horizon: The last year index of the horizon.

        Returns:
            The distinct ids, ascending; empty when no active stage states its heat.
        """
        stages = {active[year] for year in range(1, horizon + 1)}
        return list(ProvenanceLedger.union_of_ids(per_stage[index].delivered_heat_provenance_ids for index in sorted(stages)))

    @staticmethod
    def equivalent_annual_heat(heat_by_stage_in_kwh: Sequence[Optional[float]], active: Sequence[int], parameters: EconomicParameters) -> Optional[float]:
        """Return the plan's heat as one annual figure: the annuity of its discounted per-year heat.

        The plan's levelized cost of heat is NPV(costs) / NPV(heat), with each year's heat that of the stage active in
        it. The aggregation divides `total_npv x annuity` by this figure, `annuity x sum_y heat_active[y] x df_y` over
        years 1..T with the discount factors `CashFlowTimeline.npv` uses, so the annuity cancels. When every year's
        heat is the same, that figure is returned unchanged, to avoid rounding and match the unstaged evaluation.

        Args:
            heat_by_stage_in_kwh: The annual heat of each stage in kWh/a, None for one that states none.
            active: Which stage is active in each horizon year (`StageYears.active`).
            parameters: The assumptions: interest rate, horizon and annuity factor.

        Returns:
            The equivalent annual heat in kWh/a, or None when any active stage states no heat (the heat-cost figure is
                then omitted).
        """
        years = range(1, parameters.observation_period_in_years + 1)
        stated = [heat_by_stage_in_kwh[active[year]] for year in years]
        heat_by_year = [heat for heat in stated if heat is not None]
        if len(heat_by_year) < len(stated):
            return None
        if len(set(heat_by_year)) == 1:
            return heat_by_year[0]
        discounted = sum(heat * parameters.discount_factor(year) for year, heat in zip(years, heat_by_year, strict=True))
        return parameters.annuity_factor() * discounted
