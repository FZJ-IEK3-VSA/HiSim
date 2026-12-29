"""Actor model: who pays which cost among owner-occupier, landlord and tenant.

After the timeline is built, an allocation ruleset stamps a payer on every entry and splits entries where a law splits
them. The German ruleset covers apportionable operating costs (BetrKV), energy pass-through (Heizkostenverordnung), the
CO2 cost split (CO2KostAufG) and the modernization levy (§559/§559e BGB); its percentages live in
``hisim/cost_database/allocation_DE_2024.json``. Allocation only moves money between payers, which
:func:`assert_zero_sum` checks.
"""

from __future__ import annotations

import enum
import json
import os
from dataclasses import dataclass, field, fields, replace
from types import MappingProxyType
from typing import ClassVar, Dict, FrozenSet, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple, Union

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.contracts.uncertainty import PerSlot, Slot, UncertainValue
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import LevyBindingMechanism, ModernizationLevySummary
from hisim.economics.sources import FieldEvidence
from hisim.economics.timeline import Actor, AllocationTarget, CashFlowEntry, CashFlowTimeline, CategorySpecs, CostCategory
from hisim.loadtypes import ComponentType

#: One pool's levy basis facts: (modernization cost, subsidies received, avoided maintenance).
LevyBasisParts = Tuple[UncertainValue, UncertainValue, UncertainValue]


@dataclass(frozen=True)
class ModernizationLevySubjectBasis:
    """One measure's contribution to the §559/§559e levy basis.

    §559e BGB charges a different rate for heating measures than §559 does for everything else, so the levy basis is
    kept per measure. The evaluator fills one record per costed subject (one costed thing on the timeline, such as a
    heat pump); the ruleset decides which paragraph each record falls under.

    `asset_class_name` is the enum name of `loadtypes.ComponentType` (e.g. ``"HEAT_PUMP"``), because that is what the
    allocation data file lists. It is ``None`` for support that belongs to no single measure, such as the financing
    repayment grant; such a record is never a heating measure and stays under §559.
    """

    subject: str
    asset_class_name: Optional[str] = None
    modernization_cost_in_euro: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    subsidies_received_in_euro: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    avoided_maintenance_in_euro: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    #: The records of the anyway credit that `avoided_maintenance_in_euro` is, since a staged evaluation books no entry of it.
    avoided_maintenance_provenance_ids: Tuple[int, ...] = ()

    #: The year-0 categories whose sum is the modernization cost of the levy basis.
    MODERNIZATION_COST_CATEGORIES: ClassVar[FrozenSet[CostCategory]] = frozenset(
        {CostCategory.INVESTMENT, CostCategory.PLANNING, CostCategory.REMOVAL}
    )

    def plus(self, other: "ModernizationLevySubjectBasis") -> "ModernizationLevySubjectBasis":
        """Return this record with the amounts and records of another one of the same subject added.

        The asset class is the one that either of them names.
        """
        return ModernizationLevySubjectBasis(
            subject=self.subject,
            asset_class_name=other.asset_class_name or self.asset_class_name,
            modernization_cost_in_euro=self.modernization_cost_in_euro + other.modernization_cost_in_euro,
            subsidies_received_in_euro=self.subsidies_received_in_euro + other.subsidies_received_in_euro,
            avoided_maintenance_in_euro=self.avoided_maintenance_in_euro + other.avoided_maintenance_in_euro,
            avoided_maintenance_provenance_ids=self.avoided_maintenance_provenance_ids + other.avoided_maintenance_provenance_ids,
        )

    @staticmethod
    def basis_provenance_ids(entries: Sequence[CashFlowEntry], credit_provenance_ids: Iterable[int]) -> Tuple[int, ...]:
        """Return the records the levy basis is computed from: its modernization cost, its support and its credit.

        Example: a year-0 INVESTMENT citing (3, 4), a year-0 PLANNING citing (3,), a year-2 SUBSIDY citing (9,) and a
        year-5 MAINTENANCE citing (6,) give, with the credit's (11,), the ids (3, 4, 9, 11). The modernization cost is
        the year-0 investment, planning and removal; the support is every SUBSIDY entry, of every year, as §559 BGB
        deducts what was received; the avoided maintenance is the anyway credit, whose entry a staged evaluation does
        not book, so its records are passed in.

        Args:
            entries: The finished timeline before allocation.
            credit_provenance_ids: The records of every anyway credit that entered the basis.

        Returns:
            The sorted, distinct ids.
        """
        return ProvenanceLedger.union_of_ids(
            [credit_provenance_ids]
            + [
                entry.provenance_ids
                for entry in entries
                if entry.category is CostCategory.SUBSIDY
                or (entry.year == 0 and entry.category in ModernizationLevySubjectBasis.MODERNIZATION_COST_CATEGORIES)
            ]
        )


@dataclass(frozen=True)
class ModernizationLevyBasis:
    """The parts the modernization levy is computed from, as nominal, undiscounted euro bands.

    The modernization levy is the share of a landlord's modernization cost that may be passed on to the tenant as a
    rent increase (§559 BGB). `subsidies` is the sum of every SUBSIDY entry on the finished timeline, since §559
    deducts the support actually received. `by_subject` attributes the same money to the measure that produced it,
    because §559e levies heating measures at a different rate and cap than envelope measures; support belonging to no
    single measure (the financing repayment grant) has a record with asset class None. `of_contributions` adds the three
    totals and `by_subject` up from the same amounts. `provenance_ids` are the records the three parts are computed from
    (`ModernizationLevySubjectBasis.basis_provenance_ids`).
    """

    modernization_cost: UncertainValue
    subsidies: UncertainValue
    avoided_maintenance: UncertainValue
    provenance_ids: Tuple[int, ...]
    by_subject: Tuple[ModernizationLevySubjectBasis, ...]

    @classmethod
    def of_contributions(
        cls, contributions: Iterable[ModernizationLevySubjectBasis], entries: Sequence[CashFlowEntry]
    ) -> "ModernizationLevyBasis":
        """Return the basis that costs, credits and the support on a finished timeline add up to.

        Example: 16,000 and 1,000 euro of cost and a credit of 4,000 euro for a heat pump, and a SUBSIDY entry of
        -5,000 euro for it, give one record with 17,000, 5,000 and 4,000, which are the totals as well.

        Args:
            contributions: What each subject adds to the modernization cost and to the avoided maintenance, one amount
                after the other, in the order they are added up in; support is not among them.
            entries: The finished timeline before allocation, whose SUBSIDY entries are the support.

        Returns:
            The totals, and one record per subject in the order the subjects first appear.
        """
        support = (
            ModernizationLevySubjectBasis(subject=entry.subject, subsidies_received_in_euro=entry.amount_in_euro.as_revenue())
            for entry in entries
            if entry.category is CostCategory.SUBSIDY
        )
        parts = [*contributions, *support]
        by_subject: Dict[str, ModernizationLevySubjectBasis] = {}
        for part in parts:
            known = by_subject.get(part.subject)
            by_subject[part.subject] = part if known is None else known.plus(part)
        return cls(
            modernization_cost=UncertainValue.sum(part.modernization_cost_in_euro for part in parts),
            subsidies=UncertainValue.sum(part.subsidies_received_in_euro for part in parts),
            avoided_maintenance=UncertainValue.sum(part.avoided_maintenance_in_euro for part in parts),
            provenance_ids=ModernizationLevySubjectBasis.basis_provenance_ids(
                entries, [record_id for part in parts for record_id in part.avoided_maintenance_provenance_ids]
            ),
            by_subject=tuple(by_subject.values()),
        )


class TenancyFact(str, enum.Enum):
    """A building or tenancy fact the allocation rules read; the value is its field of `AllocationContext`.

    The caller states each one in the evaluation inputs (`bridge.EconomicContext`; the RenoVisor translator fills the
    living area from the request's floor area), and with it where the value comes from
    (`EvaluationInputs.stated_origins`); a fact stated without an origin is the setup's, citing the economic context. The emission intensity selects
    the CO2KostAufG tier, the living area turns the levy caps per m2 into euro, and the cold rent selects the cap.
    """

    BUILDING_EMISSIONS = "building_specific_emissions_in_kg_per_m2_a"
    LIVING_AREA = "living_area_in_m2"
    COLD_RENT = "current_cold_rent_in_euro_per_m2_month"

    @property
    def unit(self) -> str:
        """Return the unit the ledger records the fact in, e.g. "m2" for the living area."""
        return {
            TenancyFact.BUILDING_EMISSIONS: "kg/(m2*a)",
            TenancyFact.LIVING_AREA: "m2",
            TenancyFact.COLD_RENT: "EUR/(m2*month)",
        }[self]

    def record(self, value: float, stated: Optional[StatedProvenance] = None) -> ParameterProvenance:
        """Return the record of the fact's value, e.g. ``economic_context.living_area_in_m2`` = 70 m2.

        Example: a setup's living area of 70 m2 is a CONFIG_OVERRIDE with the source text "stated in the economic
        context (living_area_in_m2)"; the RenoVisor translator states it as a REQUEST naming the request field.

        Args:
            value: The value the evaluation inputs state, in the fact's unit.
            stated: The origin the builder of the inputs states for it, or None for the setup's own statement.

        Returns:
            The record, not yet interned.
        """
        statement = stated or StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text=f"stated in the economic context ({self.value})")
        return statement.record(f"economic_context.{self.value}", float(value), self.unit)


@dataclass
class AllocationContext:
    """Building and tenancy facts the allocation rules need.

    Holds the tenancy facts that cap the modernization levy (living area, current cold rent per m² and month), the
    building's simulated emission intensity that selects the CO2KostAufG tier, and the three levy-basis figures from
    the evaluator. It is built once per perspective in ``evaluator.py``. A missing optional fact has a stated fallback:
    without an emission intensity the tenant pays the whole carbon price, and without a living area the levy is
    uncapped.

    `levy_subjects` breaks the three aggregate levy-basis figures down by measure. When it is empty the whole
    levy is charged under §559; when it is non-empty it decides the §559/§559e split and must add up to the aggregates.
    """

    horizon_years: int
    # Simulated building emission intensity for the CO2KostAufG split (§6.3):
    building_specific_emissions_in_kg_per_m2_a: Optional[float] = None
    heated_floor_area_in_m2: Optional[float] = None
    living_area_in_m2: Optional[float] = None
    current_cold_rent_in_euro_per_m2_month: Optional[float] = None
    # Basis facts for the modernization levy (§6.4), provided by the evaluator:
    modernization_cost_in_euro: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    subsidies_received_in_euro: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    avoided_maintenance_in_euro: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    #: Per-measure breakdown of the three figures above, for the §559/§559e split.
    levy_subjects: Sequence[ModernizationLevySubjectBasis] = ()
    #: The records the levy entries cite: those of the levy basis, of the ruleset's levy rule and of the living area
    #: and cold rent that set its caps.
    levy_provenance_ids: Tuple[int, ...] = ()
    #: The records the split carbon-price entries cite: the tier and the emission intensity that chose it, or the
    #: engine's share where no tier applies. Filled by `AllocationRuleset.with_recorded_inputs`.
    co2_split_provenance_ids: Tuple[int, ...] = ()
    #: The record the split maintenance entries cite: the apportionable maintenance share.
    maintenance_split_provenance_ids: Tuple[int, ...] = ()
    #: Where the building facts come from, by `TenancyFact` value, as the builder of the evaluation inputs states it
    #: (`EvaluationInputs.stated_origins`); a fact without an entry is the setup's statement.
    stated_origins: Mapping[str, StatedProvenance] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Check that the per-measure levy breakdown adds up to the aggregate levy basis.

        A breakdown that lost a measure would silently move its euros between §559 and §559e, so the mismatch is
        refused when the context is built.

        Raises:
            ValueError: If the breakdown's per-slot sums differ from the aggregates beyond float tolerance. An empty
                breakdown is never checked.
        """
        if not self.levy_subjects:
            return
        for name in ("modernization_cost_in_euro", "subsidies_received_in_euro", "avoided_maintenance_in_euro"):
            aggregate: UncertainValue = getattr(self, name)
            parts = UncertainValue.sum(getattr(part, name) for part in self.levy_subjects)
            for slot in Slot:
                expected = aggregate.slot(slot)
                found = parts.slot(slot)
                if abs(expected - found) > 1e-6 * max(1.0, abs(expected)):
                    raise ValueError(
                        f"AllocationContext.levy_subjects do not add up to {name} in slot {slot.value}: "
                        f"aggregate={expected}, breakdown={found} over "
                        f"{[part.subject for part in self.levy_subjects]}."
                    )


class AllocationRuleset(Protocol):
    """Country-specific allocation of timeline entries to payers.

    A ruleset turns a timeline without payers into one with payers. The legal percentages are data files; a ruleset
    encodes the structure (which category is whose, whether a levy exists). It is a `Protocol`, so a new country's
    ruleset needs no shared base class.
    """

    def allocate(self, timeline: CashFlowTimeline, ctx: AllocationContext) -> CashFlowTimeline:
        """Return a new timeline with payers stamped and entries split where a law splits them.

        The input must not be mutated, since the same timeline is evaluated under several perspectives. Entries may be
        split and transfer pairs added, but the money must still add up as :func:`assert_zero_sum` states.
        """
        ...  # pylint: disable=unnecessary-ellipsis

    def modernization_levy_outcome(self, ctx: AllocationContext) -> Optional["ModernizationLevyOutcome"]:
        """Return the levy this ruleset would charge, or None where the country's law has no levy.

        The levy amount is already on the timeline as a transfer pair; this adds what a report needs beside it, namely
        whether a statutory ceiling decided it and which one.
        """
        ...  # pylint: disable=unnecessary-ellipsis

    def rent_increases(self, purchases: Sequence[Tuple[int, AllocationContext]]) -> List["RentIncrease"]:
        """Return the rent increase each of several modernizations of one house causes; empty where the law has no levy.

        Each item is the first year the increase is paid in and the facts of that modernization, in ascending years. A
        staged plan asks this once for all its stages, since the statutory caps hold for the increases together.
        """
        ...  # pylint: disable=unnecessary-ellipsis

    def levy_rule_records(self) -> List[ParameterProvenance]:
        """Return one ledger record per parameter of the levy rule the levy is computed with; empty without a levy."""
        ...  # pylint: disable=unnecessary-ellipsis

    def with_recorded_inputs(self, ctx: AllocationContext, ledger: ProvenanceLedger) -> AllocationContext:
        """Record every value the allocation reads besides the timeline, and return the context citing them.

        The levy rule, the facts that cap the levy and the shares that split entries are recorded in the ledger, and
        their ids are added to the context's `levy_provenance_ids`, `co2_split_provenance_ids` and
        `maintenance_split_provenance_ids`, which the levy and the split entries cite.
        """
        ...  # pylint: disable=unnecessary-ellipsis


class OwnerOccupierRuleset:
    """The trivial allocation: the owner-occupier pays everything.

    Stamping the payer explicitly makes ``npv_by_payer`` well-defined for owner-occupier perspectives and lets the
    zero-sum check run over every perspective.
    """

    def allocate(self, timeline: CashFlowTimeline, ctx: AllocationContext) -> CashFlowTimeline:  # pylint: disable=unused-argument
        """Everything -> OWNER_OCCUPIER."""
        return CashFlowTimeline(
            entries=[entry.with_payer(Actor.OWNER_OCCUPIER) for entry in timeline.entries],
            validate=timeline.validate,
        )

    def modernization_levy_outcome(  # pylint: disable=unused-argument
        self, ctx: AllocationContext
    ) -> Optional["ModernizationLevyOutcome"]:
        """None: an owner-occupier charges no rent increase to themselves."""
        return None

    def rent_increases(self, purchases: Sequence[Tuple[int, AllocationContext]]) -> List["RentIncrease"]:  # pylint: disable=unused-argument
        """No increases: an owner-occupier charges no rent."""
        return []

    def levy_rule_records(self) -> List[ParameterProvenance]:
        """No records: an owner-occupier has no levy rule."""
        return []

    def with_recorded_inputs(self, ctx: AllocationContext, ledger: ProvenanceLedger) -> AllocationContext:  # pylint: disable=unused-argument
        """Return the context unchanged: an owner-occupier's allocation reads nothing but the timeline."""
        return ctx


@dataclass
class ModernizationLevyParameters:
    """Parameters of the §559/§559e BGB modernization levy (defaults as of 2024, pending legal verification).

    German law lets a landlord turn part of a modernization investment into a permanent rent increase: a percentage of
    the eligible cost per year, capped in euro per m² and month, with a lower cap for already cheap flats. The values
    come from ``allocation_DE_2024.json``. ``duration_in_years = None`` means the increase never ends, which is the
    statutory default.

    The caps limit by how much the rent rises within `cap_window_in_years` years (§559 Abs. 3a: six), so increases that
    begin less than that apart share them. Example: an increase that begins in year 1 uses up the caps for one of year 5,
    but not for one of year 7.

    §559e adds a second rate and cap for heating measures: 10 % per year instead of 8 %, with the resulting increase
    limited to 0.50 EUR/m²/month on top of the general cap. `heating_measure_component_types` lists the
    `loadtypes.ComponentType` enum names that count as heating measures; an empty set means none do.
    """

    levy_rate_per_year: float = 0.08  # general §559
    cap_in_euro_per_m2_per_month: float = 3.00  # cap on the rent increase, per m² living area
    cap_low_rent_in_euro_per_m2_per_month: float = 2.00  # cap below the low-rent threshold
    cap_low_rent_threshold_in_euro_per_m2: float = 7.00  # cold rent per m²/month below which the low cap applies
    maintenance_deduction_share: float = 0.30  # avoided-maintenance share deducted from the basis
    duration_in_years: Optional[int] = None  # None = permanent rent increase
    heating_levy_rate_per_year: float = 0.10  # §559e rate for heating modernization
    heating_cap_in_euro_per_m2_per_month: float = 0.50  # §559e cap on the heating-attributable increase
    #: `ComponentType` names the §559e rate applies to; empty = no §559e measures (see class doc).
    heating_measure_component_types: FrozenSet[str] = frozenset()
    cap_window_in_years: int = 6  # the years within which all increases together stay below the caps (§559 Abs. 3a)

    #: Unit of each field as the ledger records it: "1/a" a rate per year, "EUR/(m2*month)" euro per m2 of living area
    #: and month, "1" a share, "a" years, None a categorical value.
    UNITS: ClassVar[Mapping[str, Optional[str]]] = MappingProxyType({
        "levy_rate_per_year": "1/a",
        "cap_in_euro_per_m2_per_month": "EUR/(m2*month)",
        "cap_low_rent_in_euro_per_m2_per_month": "EUR/(m2*month)",
        "cap_low_rent_threshold_in_euro_per_m2": "EUR/(m2*month)",
        "maintenance_deduction_share": "1",
        "duration_in_years": "a",
        "heating_levy_rate_per_year": "1/a",
        "heating_cap_in_euro_per_m2_per_month": "EUR/(m2*month)",
        "heating_measure_component_types": None,
        "cap_window_in_years": "a",
    })
    #: The value recorded for `duration_in_years` = None, the statutory permanent rent increase.
    PERMANENT_DURATION: ClassVar[str] = "permanent"

    def recorded_values(self) -> List[Tuple[str, Union[float, str], Optional[str]]]:
        """Return each field as the ledger records it: its name, its value and its unit.

        Example: the shipped parameters give ``("levy_rate_per_year", 0.08, "1/a")`` first and
        ``("cap_window_in_years", 6.0, "a")`` last. A number is a float, the
        permanent duration is "permanent" without a unit, and the §559e list is its names sorted and joined by commas,
        because a record holds a number or a string.

        Returns:
            One triple per field, in field order.
        """
        values: List[Tuple[str, Union[float, str], Optional[str]]] = []
        for parameter_field in fields(self):
            raw = getattr(self, parameter_field.name)
            unit = ModernizationLevyParameters.UNITS[parameter_field.name]
            if raw is None:
                values.append((parameter_field.name, ModernizationLevyParameters.PERMANENT_DURATION, None))
            elif isinstance(raw, frozenset):
                values.append((parameter_field.name, ",".join(sorted(raw)), unit))
            else:
                values.append((parameter_field.name, float(raw), unit))
        return values


@dataclass
class ModernizationLevyOutcome:
    """One year's rent increase, split into its §559 and §559e legs after both caps.

    Returned by :meth:`DE2024Ruleset.compute_modernization_levy`. The timeline books only the sum as one transfer pair,
    so the legs are visible only here. All amounts are annual nominal euro bands (a band is a minimum, best estimate
    and maximum triple; each of the three is a slot).

    `total_in_euro` is the amount actually charged and the one consumers should read. It is summed per slot before the
    legs are reordered into valid bands, so it can differ from `general + heating` when the general cap binds in only
    some slots. The uncapped legs are the plain `basis x rate` products; the two cap fields are the caps as resolved
    for this context, in euro per year, and are None when no living area was given.
    """

    general_levy_in_euro: UncertainValue
    heating_levy_in_euro: UncertainValue
    total_in_euro: UncertainValue
    uncapped_general_levy_in_euro: UncertainValue
    uncapped_heating_levy_in_euro: UncertainValue
    #: The capped (heating, general) legs of each world in euro per year, before any reordering into bands: what the
    #: increase uses up of the caps in that world.
    legs_by_slot: PerSlot[Tuple[float, float]]
    heating_cap_in_euro_per_year: Optional[float] = None
    total_cap_in_euro_per_year: Optional[float] = None
    #: The general §559 Abs. 3a ceiling that applied, in EUR per m² and month, or None when no
    #: living area was known and therefore no cap was evaluated.
    cap_in_euro_per_m2_per_month: Optional[float] = None
    #: Which mechanism set the levy in each world, keyed by `Slot`. Caps apply per slot, so one run can be
    #: cap-decided in the expensive world and rate-decided in the cheap one. The headline answer is the
    #: BEST_ESTIMATE entry read through `LevyBindingMechanism.names_a_cap`. Every slot is None when no living
    #: area was known. A world cut by both ceilings names both, joined by `LevyBindingMechanism.BOTH_CAPS_JOINER`.
    binding_mechanism_by_slot: PerSlot[Optional[str]] = field(
        default_factory=lambda: PerSlot(None, None, None)
    )

    @staticmethod
    def summary_of(outcome: Optional["ModernizationLevyOutcome"]) -> Optional[ModernizationLevySummary]:
        """Return what a result states of a rent increase beside its cash flows, or None without an increase.

        Example: a levy of 384 euro a year below the caps gives the amount, its two legs, the general cap per m2 and month
        and, for each world, the sentence naming the rate that set it.

        Args:
            outcome: The increase, or None where the law has no levy.

        Returns:
            The summary, or None for None and for an increase of zero.
        """
        if outcome is None or outcome.total_in_euro.maximum <= 0:
            return None
        return ModernizationLevySummary(
            annual_amount_in_euro=outcome.total_in_euro,
            general_leg_in_euro=outcome.general_levy_in_euro,
            heating_leg_in_euro=outcome.heating_levy_in_euro,
            cap_in_euro_per_m2_per_month=outcome.cap_in_euro_per_m2_per_month,
            binding_mechanism_by_slot=outcome.binding_mechanism_by_slot,
        )

    @staticmethod
    def legs_together(outcomes: Sequence["ModernizationLevyOutcome"]) -> PerSlot[Tuple[float, float]]:
        """Return the summed (heating, general) legs of several increases in each world; zeros for none.

        Example: increases of (0, 384) and (187, 0) euro in every world give (187, 384).
        """
        summed: PerSlot[Tuple[float, float]] = PerSlot((0.0, 0.0), (0.0, 0.0), (0.0, 0.0))
        for outcome in outcomes:
            summed = summed.zip(outcome.legs_by_slot, lambda so_far, legs: (so_far[0] + legs[0], so_far[1] + legs[1]))
        return summed

    @staticmethod
    def together(outcomes: Sequence["ModernizationLevyOutcome"]) -> "ModernizationLevyOutcome":
        """Return several increases paid at the same time as one: their legs and totals summed world by world.

        Bands are formed after the sum, so the total of increases that share a cap stays below it in every world. The
        caps are those of the last increase; the verdict of a world names every cap that cut one of the increases, else the
        rate of the largest.

        Args:
            outcomes: The increases, at least one, in the order they begin.

        Returns:
            Their sum; a single increase unchanged.
        """
        if len(outcomes) == 1:
            return outcomes[0]
        legs = ModernizationLevyOutcome.legs_together(outcomes)
        largest_first = sorted(outcomes, key=lambda outcome: -outcome.total_in_euro.best_estimate)
        verdicts: PerSlot[List[Optional[str]]] = PerSlot([], [], [])
        for outcome in largest_first:
            verdicts = verdicts.zip(outcome.binding_mechanism_by_slot, lambda found, verdict: [*found, verdict])
        return replace(
            outcomes[-1],
            general_levy_in_euro=legs.map(lambda pair: pair[1]).envelope(),
            heating_levy_in_euro=legs.map(lambda pair: pair[0]).envelope(),
            total_in_euro=legs.map(lambda pair: pair[0] + pair[1]).envelope(),
            uncapped_general_levy_in_euro=UncertainValue.sum(outcome.uncapped_general_levy_in_euro for outcome in outcomes),
            uncapped_heating_levy_in_euro=UncertainValue.sum(outcome.uncapped_heating_levy_in_euro for outcome in outcomes),
            legs_by_slot=legs,
            binding_mechanism_by_slot=verdicts.map(LevyBindingMechanism.of_several),
        )


@dataclass(frozen=True)
class RentIncrease:
    """The rent increase one modernization causes, and the years it is paid in.

    Example: insulation of 4,800 euro bought in year 0 raises the rent by 384 euro a year from year 1 on. The increase
    is permanent, so `last_year` is None, and a heat pump bought later adds an increase of its own.

    Attributes:
        first_year: The first year the tenant pays it, at least 1.
        last_year: The last one, or None for a permanent increase.
        outcome: Its amount after the caps.
        provenance_ids: The records it is computed from: those of its own basis and rule and, since they share the caps,
            those of the increases that began within the cap window before it.
    """

    first_year: int
    last_year: Optional[int]
    outcome: ModernizationLevyOutcome
    provenance_ids: Tuple[int, ...]

    def is_paid_in(self, year: int) -> bool:
        """Return whether the tenant pays the increase in a year."""
        return self.first_year <= year and (self.last_year is None or year <= self.last_year)

    @staticmethod
    def largest(increases: Sequence["RentIncrease"], horizon_years: int) -> Optional[ModernizationLevyOutcome]:
        """Return all increases together in the last year they are highest, or None when none is paid within the horizon.

        Example: 384 euro from year 1 and 187 euro from year 5 on are 571 euro.
        """
        paid = [[increase.outcome for increase in increases if increase.is_paid_in(year)] for year in range(horizon_years, 0, -1)]
        together = [ModernizationLevyOutcome.together(outcomes) for outcomes in paid if outcomes]
        return max(together, key=lambda outcome: outcome.total_in_euro.best_estimate, default=None)

    @staticmethod
    def entries(increases: Sequence["RentIncrease"], horizon_years: int) -> List[CashFlowEntry]:
        """Return one transfer pair per year for all increases paid in it: the tenant pays, the landlord receives.

        The pair nets to zero in the best-estimate slot. Its amount is nominal and not escalated. All increases of a year
        are one pair, and so are the §559 and §559e legs: with a banded basis a single leg can come out with its slots out
        of order, while the sum stays below the caps in every slot.

        Args:
            increases: The increases, in the order they begin.
            horizon_years: The last year of the period.

        Returns:
            The tenant's and the landlord's entry of every year with an increase, in year order.
        """
        entries: List[CashFlowEntry] = []
        for year in range(1, horizon_years + 1):
            paid = [increase for increase in increases if increase.is_paid_in(year)]
            amount = ModernizationLevyOutcome.together([increase.outcome for increase in paid]).total_in_euro if paid else UncertainValue.exact(0.0)
            if amount.maximum <= 0:
                continue
            tenant = CashFlowEntry(
                year=year,
                amount_in_euro=amount,
                category=CostCategory.MODERNIZATION_LEVY,
                subject="modernization levy",
                payer=Actor.TENANT,
                provenance_ids=ProvenanceLedger.union_of_ids(increase.provenance_ids for increase in paid),
            )
            entries += [tenant, replace(tenant, amount_in_euro=tenant.amount_in_euro.as_revenue(), payer=Actor.LANDLORD)]
        return entries


def _heating_measure_component_types(raw: List[str], path: str) -> FrozenSet[str]:
    """Validate the §559e heating-measure list against `loadtypes.ComponentType`.

    A typo would silently move a heat pump into the 8 % paragraph, so every entry is checked at load time and the error
    names the file, the bad name and the closest valid names.

    Args:
        raw: The ``heating_measure_component_types`` list from the allocation data file.
        path: Path of that file, quoted in the error message.

    Returns:
        The validated `ComponentType` names as a frozen set.

    Raises:
        CostDataError: If the list is not a list of strings, or names something that is not a `ComponentType`.
    """
    if not isinstance(raw, list):
        raise CostDataError(
            f"{path}: modernization_levy.heating_measure_component_types must be a list of "
            f"ComponentType names, got {type(raw).__name__}."
        )
    known = {member.name for member in ComponentType}
    names = set()
    for item in raw:
        if not isinstance(item, str) or item not in known:
            close = sorted(name for name in known if isinstance(item, str) and item.split("_")[0] in name)
            raise CostDataError(
                f"{path}: modernization_levy.heating_measure_component_types names {item!r}, "
                f"which is not a ComponentType"
                + (f"; did you mean one of {close}?" if close else ".")
            )
        names.add(item)
    return frozenset(names)


@dataclass
class Co2CostSplitTier:
    """One tier of the CO2KostAufG table that splits the carbon-price component of the heating bill.

    A tier holds an upper bound on the building's specific emissions and the tenant's share below it. The worse the
    building, the less the tenant pays, because the law puts the carbon cost on whoever can renovate. Tiers are read in
    ascending order; the last tier has ``None`` as its bound, meaning open-ended.
    """

    max_emissions_in_kg_per_m2_a: Optional[float]  # None = open-ended top tier
    tenant_share: float  # fraction of the CO2-price component the tenant pays, in [0, 1]


def split_between_tenant_and_landlord(entry: CashFlowEntry, tenant_share: float, share_provenance_ids: Tuple[int, ...]) -> List[CashFlowEntry]:
    """Return an entry split into the tenant's share and the landlord's rest, each citing the share's records too.

    Example: a 100 EUR carbon-price entry citing (3,) with a tenant share of 0.7 citing (8, 9) becomes a 70 EUR
    TENANT entry and a 30 EUR LANDLORD entry, both citing (3, 8, 9). A share of 1 or 0 leaves one entry, since the
    other part would be zero.

    Args:
        entry: The unallocated entry.
        tenant_share: The tenant's share in [0, 1], dimensionless.
        share_provenance_ids: The records of the share, appended to the entry's own ids where not already cited.

    Returns:
        The tenant's part first, then the landlord's.
    """
    provenance_ids = entry.provenance_ids + tuple(record_id for record_id in share_provenance_ids if record_id not in entry.provenance_ids)
    split: List[CashFlowEntry] = []
    if tenant_share > 0:
        split.append(replace(entry.scaled(tenant_share).with_payer(Actor.TENANT), provenance_ids=provenance_ids))
    if tenant_share < 1:
        split.append(replace(entry.scaled(1.0 - tenant_share).with_payer(Actor.LANDLORD), provenance_ids=provenance_ids))
    return split


def allocation_entries_for_target(
    entry: CashFlowEntry,
    target: str,
    tenant_co2_share: float,
    maintenance_apportionable_share: float,
    co2_split_provenance_ids: Tuple[int, ...] = (),
    maintenance_split_provenance_ids: Tuple[int, ...] = (),
) -> List[CashFlowEntry]:
    """Return the allocated copies of one timeline entry for its declared `AllocationTarget`.

    This is the only switch over the allocation target vocabulary: every declared target has an explicit branch, and
    an unknown target raises instead of silently charging the landlord. Split targets scale the entry into
    complementary tenant and landlord shares (`split_between_tenant_and_landlord`), which also cite the records of
    their share; a target of ``SYSTEM`` keeps the entry on the system payer.

    Args:
        entry: The unallocated timeline entry to assign.
        target: Its `AllocationTarget` value from `timeline.CategorySpecs.BY_CATEGORY`.
        tenant_co2_share: Tenant share of the CO2 price in [0, 1].
        maintenance_apportionable_share: Tenant share of maintenance in [0, 1].
        co2_split_provenance_ids: The records of the tenant's CO2 share, cited by the split carbon-price entries.
        maintenance_split_provenance_ids: The records of the maintenance share, cited by the split maintenance entries.

    Returns:
        The entry re-tagged or split in input order.

    Raises:
        CostDataError: If the target is unknown or asks to allocate a matched transfer pair from one entry.
    """
    if target == AllocationTarget.LANDLORD:
        return [entry.with_payer(Actor.LANDLORD)]
    if target == AllocationTarget.TENANT:
        return [entry.with_payer(Actor.TENANT)]
    if target == AllocationTarget.CO2_SPLIT:
        return split_between_tenant_and_landlord(entry, tenant_co2_share, co2_split_provenance_ids)
    if target == AllocationTarget.MAINTENANCE_SPLIT:
        return split_between_tenant_and_landlord(entry, maintenance_apportionable_share, maintenance_split_provenance_ids)
    if target == AllocationTarget.SYSTEM:
        return [entry]
    if target == AllocationTarget.TRANSFER_PAIR:
        raise CostDataError(
            f"Cost category {entry.category.value!r} is booked as a matched transfer pair by "
            "modernization_levy_entries and cannot be allocated from one timeline entry."
        )
    raise CostDataError(
        f"Unknown allocation target {target!r} for cost category {entry.category.value!r}; "
        "allocation_entries_for_target must handle every AllocationTarget."
    )


class DE2024Ruleset:
    """German allocation for rented buildings: BetrKV, HeizKV, CO2KostAufG and §559/§559e BGB.

    Capital costs stay with the landlord. Apportionable operating costs (chimney sweep, metering and billing) and the
    energy bill go to the tenant. The carbon-price component is split by the CO2KostAufG tier table, maintenance by a
    configurable apportionable share, and the modernization levy adds a tenant-to-landlord transfer.

    The category-to-payer mapping is read from `timeline.CategorySpecs.BY_CATEGORY` through each category's
    `AllocationTarget`; every target has an explicit branch and an unknown target fails fast. ``CO2_DAMAGE`` is a
    socio-economic shadow cost, not a payment, and stays with ``SYSTEM``.
    """

    #: Default location of allocation ruleset parameter files.
    DEFAULT_ALLOCATION_PATH = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cost_database"
    )
    #: The allocation file the ruleset is loaded from, in `DEFAULT_ALLOCATION_PATH` or the given directory.
    FILE_NAME: ClassVar[str] = "allocation_DE_2024.json"
    #: The key of the levy rule in the allocation file, and of its provenance block.
    LEVY_KEY: ClassVar[str] = "modernization_levy"

    LANDLORD_CATEGORIES = frozenset(
        category
        for category, spec in CategorySpecs.BY_CATEGORY.items()
        if spec.allocation_target == AllocationTarget.LANDLORD
    )
    TENANT_CATEGORIES = frozenset(
        category
        for category, spec in CategorySpecs.BY_CATEGORY.items()
        if spec.allocation_target == AllocationTarget.TENANT
    )

    #: The key of the tenant-share table of the CO2KostAufG in the allocation file, and of its provenance block.
    CO2_TIERS_KEY: ClassVar[str] = "co2_cost_split_tiers"
    #: The key of the tenant's share of maintenance in the allocation file, and of its provenance block.
    MAINTENANCE_SHARE_KEY: ClassVar[str] = "maintenance_apportionable_share"
    #: The fields of ``allocation_DE_2024.json`` a ruleset is built from; each needs its own provenance block.
    PROVENANCE_KEYS: Tuple[str, ...] = (MAINTENANCE_SHARE_KEY, LEVY_KEY, CO2_TIERS_KEY)

    def __init__(
        self,
        levy: Optional[ModernizationLevyParameters] = None,
        co2_tiers: Optional[List[Co2CostSplitTier]] = None,
        maintenance_apportionable_share: float = 0.5,
        apply_modernization_levy: bool = True,
        evidence: Optional[FieldEvidence] = None,
        is_engine_fallback: bool = False,
    ) -> None:
        """Create a ruleset from explicit parameters; production code uses :meth:`load` or :func:`get_ruleset` instead.

        Direct construction is how the non-German fallback and tests get a ruleset without a levy or tier table. An
        empty ``co2_tiers`` list is allowed: :meth:`tenant_co2_share` then charges the whole carbon price to the
        tenant. `evidence` holds the provenance blocks of the file the ruleset was loaded from. A ruleset without them
        records its values as the engine's defaults if it is the engine's fallback for a country without an allocation
        file (`is_engine_fallback`), else as an in-memory definition (a ruleset built in Python, as tests do).
        """
        self.levy = levy or ModernizationLevyParameters()
        self.co2_tiers = co2_tiers or []
        self.maintenance_apportionable_share = maintenance_apportionable_share
        self.apply_modernization_levy = apply_modernization_levy
        self.evidence = evidence
        self.is_engine_fallback = is_engine_fallback

    @classmethod
    def load(cls, base_path: Optional[str] = None) -> "DE2024Ruleset":
        """Load the ruleset from ``allocation_DE_2024.json``.

        The ``modernization_levy`` block, including the §559e fields (``heating_levy_rate_per_year``,
        ``heating_cap_in_euro_per_m2_per_month``, ``heating_measure_component_types``) and ``cap_window_in_years``, and the
        ``co2_cost_split_tiers`` block are mandatory; ``maintenance_apportionable_share`` defaults to 0.5.

        Args:
            base_path: Directory holding ``allocation_DE_2024.json``; defaults to the shipped ``cost_database``.

        Returns:
            The ruleset parameterized from the file.

        Raises:
            OSError: If the file does not exist.
            KeyError: If a mandatory block or field is missing.
            CostDataError: If ``heating_measure_component_types`` names something that is not a
                `loadtypes.ComponentType`, or a field of `PROVENANCE_KEYS` has no valid provenance block
                (`sources.FieldEvidence`).
        """
        path = os.path.join(base_path or DE2024Ruleset.DEFAULT_ALLOCATION_PATH, DE2024Ruleset.FILE_NAME)
        with open(path, encoding="utf-8") as file:
            raw = json.load(file)
        # The sources are resolved by the data-file check (`validation.validate_cost_database`), which holds the registry.
        evidence = FieldEvidence.from_row(raw, DE2024Ruleset.PROVENANCE_KEYS, path)
        levy_raw = raw["modernization_levy"]
        levy = ModernizationLevyParameters(
            levy_rate_per_year=levy_raw["levy_rate_per_year"],
            cap_in_euro_per_m2_per_month=levy_raw["cap_in_euro_per_m2_per_month"],
            cap_low_rent_in_euro_per_m2_per_month=levy_raw["cap_low_rent_in_euro_per_m2_per_month"],
            cap_low_rent_threshold_in_euro_per_m2=levy_raw["cap_low_rent_threshold_in_euro_per_m2"],
            maintenance_deduction_share=levy_raw["maintenance_deduction_share"],
            duration_in_years=levy_raw.get("duration_in_years"),
            heating_levy_rate_per_year=levy_raw["heating_levy_rate_per_year"],
            heating_cap_in_euro_per_m2_per_month=levy_raw["heating_cap_in_euro_per_m2_per_month"],
            heating_measure_component_types=_heating_measure_component_types(
                levy_raw["heating_measure_component_types"], path
            ),
            cap_window_in_years=levy_raw["cap_window_in_years"],
        )
        tiers = [
            Co2CostSplitTier(
                max_emissions_in_kg_per_m2_a=tier.get("max_emissions_in_kg_per_m2_a"),
                tenant_share=tier["tenant_share"],
            )
            for tier in raw["co2_cost_split_tiers"]
        ]
        return cls(
            levy=levy,
            co2_tiers=tiers,
            maintenance_apportionable_share=raw.get("maintenance_apportionable_share", 0.5),
            evidence=evidence,
        )

    def tenant_co2_share(self, emissions_in_kg_per_m2_a: Optional[float]) -> float:
        """Return the tenant's share of the carbon-price component for the building's emission intensity.

        Example: in the shipped table a building below 12 kg CO2/m²·a puts 100 % on the tenant, and the share falls in
        steps to 5 % for the worst tier. The intensity is simulated, so a retrofit variant can move the building to
        another tier.

        Args:
            emissions_in_kg_per_m2_a: The building's simulated specific emissions in kg CO2 per m² floor area and year,
                or None if the run did not produce them.

        Returns:
            The tenant's share in [0, 1]; the engine's `TENANT_CO2_SHARE_WITHOUT_TIER` (1.0, the pre-2023 rule) when
            no intensity is known or no tier table is configured.
        """
        tier = self.co2_tier_for(emissions_in_kg_per_m2_a)
        return EngineDefaults.TENANT_CO2_SHARE_WITHOUT_TIER if tier is None else tier.tenant_share

    def co2_tier_for(self, emissions_in_kg_per_m2_a: Optional[float]) -> Optional[Co2CostSplitTier]:
        """Return the CO2KostAufG tier a building's emission intensity falls into, or None if no tier applies.

        Example: in the shipped table 34 kg CO2/(m2*a) falls into the tier below 37, which puts 50 % on the tenant.
        The first tier whose bound lies above the intensity wins; an intensity above every bound falls into the last.

        Args:
            emissions_in_kg_per_m2_a: The building's specific emissions in kg CO2 per m2 and year, or None if unknown.

        Returns:
            The tier, or None when the intensity is unknown or the ruleset has no tier table.
        """
        if emissions_in_kg_per_m2_a is None or not self.co2_tiers:
            return None
        for tier in self.co2_tiers:
            if tier.max_emissions_in_kg_per_m2_a is None or emissions_in_kg_per_m2_a < tier.max_emissions_in_kg_per_m2_a:
                return tier
        return self.co2_tiers[-1]

    def rule_record(self, key: str, name: Optional[str], value: Union[float, str], unit: Optional[str], detail: Optional[str]) -> ParameterProvenance:
        """Return the record of one value of the allocation rule, under the file's key and the field's name.

        A ruleset loaded from ``allocation_DE_2024.json`` records a DATABASE_ENTRY citing the sources, class and author
        of the key's provenance block, e.g. ``allocation_DE_2024.maintenance_apportionable_share`` = 0.5. A ruleset built
        in Python records an IN_MEMORY_DEFINITION under the same path, whose detail says so.

        Args:
            key: The key of the value's block in the file, e.g. "co2_cost_split_tiers".
            name: The field under the key, e.g. "tenant_share", or None when the key holds the value itself.
            value: The value as recorded.
            unit: Its unit, or None for a categorical value.
            detail: What the record says beside the value, or None.

        Returns:
            The record, not yet interned.
        """
        path = f"{os.path.splitext(DE2024Ruleset.FILE_NAME)[0]}.{key}" + (f".{name}" if name is not None else "")
        if self.evidence is None:
            return ParameterProvenance(
                parameter=path,
                value=value,
                origin=ParameterOrigin.IN_MEMORY_DEFINITION,
                detail=detail or f"{key} of a ruleset built in Python",
                unit=unit,
            )
        statement = self.evidence.statement_for(key)
        return ParameterProvenance(
            parameter=path,
            value=value,
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file=f"{DE2024Ruleset.FILE_NAME}#{key}",
            source_ids=statement.source_ids,
            detail=detail,
            unit=unit,
            evidence_class=statement.evidence_class,
            author=statement.authorship.author,
            checked=statement.authorship.checked,
            band_basis=statement.band_basis,
            derivation=statement.derivation,
        )

    def co2_split_records(
        self, emissions_in_kg_per_m2_a: Optional[float], emissions_origin: Optional[StatedProvenance] = None
    ) -> List[ParameterProvenance]:
        """Return the records of the tenant's share of the CO2 price: the tier and the intensity that chose it.

        Example: at 34 kg CO2/(m2*a) the shipped table gives the tier record
        ``allocation_DE_2024.co2_cost_split_tiers.tenant_share`` = 0.5, whose detail names the tier's bound, and the
        intensity's record ``economic_context.building_specific_emissions_in_kg_per_m2_a`` = 34. Where no tier applies
        (intensity unknown or no tier table configured) the share is the ENGINE_DEFAULT `TENANT_CO2_SHARE_WITHOUT_TIER`
        alone, since no tier lookup consumed the intensity.

        Args:
            emissions_in_kg_per_m2_a: The building's specific emissions in kg CO2 per m2 and year, or None if unknown.
            emissions_origin: Where the intensity comes from, or None for the setup's statement (`TenancyFact.record`).

        Returns:
            The records, not yet interned: the share's first.
        """
        tier = self.co2_tier_for(emissions_in_kg_per_m2_a)
        if tier is None:
            return [EngineDefaults.default_record(EngineParameter.TENANT_CO2_SHARE_WITHOUT_TIER)]
        bound = tier.max_emissions_in_kg_per_m2_a
        assert emissions_in_kg_per_m2_a is not None
        return [
            self.rule_record(
                DE2024Ruleset.CO2_TIERS_KEY,
                "tenant_share",
                tier.tenant_share,
                "1",
                "the tier of buildings " + ("above every bound" if bound is None else f"below {bound:g} kg/(m2*a)"),
            ),
            TenancyFact.BUILDING_EMISSIONS.record(emissions_in_kg_per_m2_a, emissions_origin),
        ]

    def maintenance_share_record(self) -> ParameterProvenance:
        """Return the record of the tenant's share of maintenance: the file's, the engine's fallback or in memory."""
        if self.is_engine_fallback:
            return EngineDefaults.default_record(EngineParameter.FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE)
        return self.rule_record(DE2024Ruleset.MAINTENANCE_SHARE_KEY, None, self.maintenance_apportionable_share, "1", None)

    def with_recorded_inputs(self, ctx: AllocationContext, ledger: ProvenanceLedger) -> AllocationContext:
        """Record the levy rule, the facts that cap the levy and the two split shares, and return the context citing them.

        The living area turns the levy caps into euro and the cold rent selects the general cap, so both are recorded
        only when the levy applies and a living area is stated: without one the levy is uncapped and neither is read.

        Args:
            ctx: The allocation context, with the levy basis's records in `levy_provenance_ids`.
            ledger: The evaluation's ledger.

        Returns:
            A copy of the context whose levy and split ids cite the new records too.
        """
        levy_ids = [ledger.record(record) for record in self.levy_rule_records()]
        if self.apply_modernization_levy and ctx.living_area_in_m2 is not None:
            levy_ids.append(ledger.record(TenancyFact.LIVING_AREA.record(ctx.living_area_in_m2, ctx.stated_origins.get(TenancyFact.LIVING_AREA.value))))
            if ctx.current_cold_rent_in_euro_per_m2_month is not None:
                rent_origin = ctx.stated_origins.get(TenancyFact.COLD_RENT.value)
                levy_ids.append(ledger.record(TenancyFact.COLD_RENT.record(ctx.current_cold_rent_in_euro_per_m2_month, rent_origin)))
        return replace(
            ctx,
            levy_provenance_ids=ProvenanceLedger.union_of_ids([ctx.levy_provenance_ids, levy_ids]),
            co2_split_provenance_ids=tuple(
                ledger.record(record)
                for record in self.co2_split_records(
                    ctx.building_specific_emissions_in_kg_per_m2_a, ctx.stated_origins.get(TenancyFact.BUILDING_EMISSIONS.value)
                )
            ),
            maintenance_split_provenance_ids=(ledger.record(self.maintenance_share_record()),),
        )

    def allocate(self, timeline: CashFlowTimeline, ctx: AllocationContext) -> CashFlowTimeline:
        """Stamp payers, split CO2 costs and maintenance, and add the modernization levy.

        Each entry is dispatched by its category's declared `AllocationTarget`: the carbon price (by the CO2KostAufG
        tier) and maintenance (by the apportionable share) are split into two entries of the same year and category
        with complementary shares, while retagged entries keep their order. The levy is appended last as a
        tenant-pays / landlord-receives transfer pair per year; it is the only part that creates entries.

        Args:
            timeline: The finished timeline, all entries still paid by SYSTEM.
            ctx: Tenancy and building facts, plus the levy basis figures.

        Returns:
            A new timeline in input order, with split entries expanded in place and levy pairs appended. ``CO2_DAMAGE``
                entries keep the SYSTEM payer.
        """
        allocated = CashFlowTimeline(validate=timeline.validate)
        tenant_co2 = self.tenant_co2_share(ctx.building_specific_emissions_in_kg_per_m2_a)
        for entry in timeline.entries:
            target = CategorySpecs.BY_CATEGORY[entry.category].allocation_target
            allocated.extend(
                allocation_entries_for_target(
                    entry,
                    target,
                    tenant_co2,
                    self.maintenance_apportionable_share,
                    ctx.co2_split_provenance_ids,
                    ctx.maintenance_split_provenance_ids,
                )
            )
        if self.apply_modernization_levy:
            allocated.extend(self.modernization_levy_entries(ctx))
        return allocated

    def is_heating_measure(self, asset_class_name: Optional[str]) -> bool:
        """Return True if a measure of this `ComponentType` name is levied under §559e.

        The lookup is against the data file's ``heating_measure_component_types``. A measure without a known asset
        class (``None``) is never a heating measure, so it stays under §559.
        """
        if asset_class_name is None:
            return False
        return asset_class_name in self.levy.heating_measure_component_types

    def levy_basis(
        self,
        modernization_cost: UncertainValue,
        subsidies: UncertainValue,
        avoided_maintenance: UncertainValue,
    ) -> UncertainValue:
        """Return the levy basis: modernization cost minus subsidies minus avoided maintenance, floored at zero.

        This is the deduction rule of §559 Abs. 2 BGB, which §559e repeats for heating measures, so both paragraphs
        call it. Only the configured share of the avoided maintenance is deducted, and subsidies are deducted as
        received nominal support. The floor applies per slot.

        Args:
            modernization_cost: Allocatable modernization cost of the pool, nominal euro.
            subsidies: Support received for that pool, as a positive band.
            avoided_maintenance: Maintenance the measure avoided, as a positive band; the configured share of it is
                deducted.

        Returns:
            The levy basis band, zero in every slot where the deductions exceed the cost.
        """
        basis = (
            modernization_cost
            + subsidies.as_revenue()
            + avoided_maintenance.scale(self.levy.maintenance_deduction_share).as_revenue()
        )
        return UncertainValue(
            best_estimate=max(0.0, basis.best_estimate), minimum=max(0.0, basis.minimum), maximum=max(0.0, basis.maximum)
        )

    def general_cap_rate(self, ctx: AllocationContext) -> float:
        """Return the §559 Abs. 3a cap in EUR/m²/month: 3, or 2 below the low-rent threshold.

        The tier is chosen from the current cold rent, not the rent after the increase. An unknown rent keeps the
        higher cap.
        """
        rent = ctx.current_cold_rent_in_euro_per_m2_month
        if rent is not None and rent < self.levy.cap_low_rent_threshold_in_euro_per_m2:
            return self.levy.cap_low_rent_in_euro_per_m2_per_month
        return self.levy.cap_in_euro_per_m2_per_month

    def levy_pools(self, ctx: AllocationContext) -> Tuple[LevyBasisParts, LevyBasisParts]:
        """Split the levy basis into the §559e (heating) and §559 (general) pools.

        Without a per-measure breakdown the whole basis is general. With one, each measure's three figures are added to
        one pool or the other, in list order.

        Returns:
            ``(heating, general)``, each a ``(modernization_cost, subsidies, avoided_maintenance)`` triple of bands.
        """
        zero = UncertainValue.exact(0.0)
        if not ctx.levy_subjects:
            return (zero, zero, zero), (
                ctx.modernization_cost_in_euro,
                ctx.subsidies_received_in_euro,
                ctx.avoided_maintenance_in_euro,
            )
        pools = {True: [zero, zero, zero], False: [zero, zero, zero]}
        for part in ctx.levy_subjects:
            pool = pools[self.is_heating_measure(part.asset_class_name)]
            pool[0] = pool[0] + part.modernization_cost_in_euro
            pool[1] = pool[1] + part.subsidies_received_in_euro
            pool[2] = pool[2] + part.avoided_maintenance_in_euro
        heating, general = pools[True], pools[False]
        return (heating[0], heating[1], heating[2]), (general[0], general[1], general[2])

    def compute_modernization_levy(self, ctx: AllocationContext, sharing_caps: Sequence[ModernizationLevyOutcome] = ()) -> ModernizationLevyOutcome:
        """Return the annual rent increase, split into its §559 and §559e legs and capped.

        Both paragraphs use :meth:`levy_basis` and differ in rate and cap: §559 charges 8 %/year of the general pool,
        §559e 10 %/year of the heating pool. Two caps then apply in order:

        1. the heating cap: the §559e leg alone may not exceed 0.50 EUR/m²/month;
        2. the general cap: 3 EUR/m²/month (2 below the low-rent threshold) on the whole increase.

        When the general cap binds, the §559 leg is reduced first, so doing a heating measure never lowers the
        landlord's total increase. The heating leg is cut only when it alone exceeds the general cap. Caps apply per
        slot, so a cap can bind in the expensive world and not in the cheap one.

        Example with an earlier increase: at 100 m² the general cap is 3,600 euro a year. A renovation worth 1,000 euro a
        year adds only 600 if an increase of 3,000 began within the cap window before it.

        Args:
            ctx: Levy basis facts, per-measure breakdown, living area and current cold rent.
            sharing_caps: The earlier increases that began within the cap window; what they use up of a cap is not
                available to this one.

        Returns:
            The two capped legs and the total as annual nominal euro bands, the two uncapped legs, and the resolved
                caps. Without a living area both legs are uncapped and the cap fields are None.
        """
        heating_parts, general_parts = self.levy_pools(ctx)
        heating = self.levy_basis(*heating_parts).scale(self.levy.heating_levy_rate_per_year)
        general = self.levy_basis(*general_parts).scale(self.levy.levy_rate_per_year)
        raw_pairs: PerSlot[Tuple[float, float]] = heating.per_slot().zip(general.per_slot())
        if ctx.living_area_in_m2 is None:
            return ModernizationLevyOutcome(
                general_levy_in_euro=general,
                heating_levy_in_euro=heating,
                total_in_euro=general + heating,
                uncapped_general_levy_in_euro=general,
                uncapped_heating_levy_in_euro=heating,
                legs_by_slot=raw_pairs,
            )
        months_of_area = 12.0 * ctx.living_area_in_m2
        heating_cap = self.levy.heating_cap_in_euro_per_m2_per_month * months_of_area
        cap_rate = self.general_cap_rate(ctx)
        total_cap = cap_rate * months_of_area
        # What the earlier increases leave of the heating cap and of the general cap, in each world.
        rooms: PerSlot[Tuple[float, float]] = ModernizationLevyOutcome.legs_together(sharing_caps).map(
            lambda used: (max(0.0, heating_cap - used[0]), max(0.0, total_cap - (used[0] + used[1])))
        )

        def cap_pair(raw: Tuple[float, float], room: Tuple[float, float]) -> Tuple[float, float]:
            """Cap one world's heating and general legs in order."""
            heating_slot = min(raw[0], *room)
            return heating_slot, min(raw[1], room[1] - heating_slot)

        capped = raw_pairs.zip(rooms, cap_pair)

        def verdict(cut: Tuple[Tuple[float, float], Tuple[float, float]], room: Tuple[float, float]) -> str:
            """Return one world's binding-mechanism sentence."""
            raw, slots = cut
            return self._binding_mechanism(
                heating_raw=raw[0],
                general_raw=raw[1],
                heating_capped=slots[0],
                general_capped=slots[1],
                heating_cap=room[0],
                total_cap=room[1],
                cap_rate=cap_rate,
            )

        verdicts = raw_pairs.zip(capped).zip(rooms, verdict)
        mechanisms: PerSlot[Optional[str]] = PerSlot(
            low=verdicts.low,
            best_estimate=verdicts.best_estimate,
            high=verdicts.high,
        )
        return ModernizationLevyOutcome(
            general_levy_in_euro=capped.map(lambda policy: policy[1]).envelope(),
            heating_levy_in_euro=capped.map(lambda policy: policy[0]).envelope(),
            total_in_euro=capped.map(lambda policy: policy[0] + policy[1]).envelope(),
            uncapped_general_levy_in_euro=general,
            uncapped_heating_levy_in_euro=heating,
            legs_by_slot=capped,
            heating_cap_in_euro_per_year=heating_cap,
            total_cap_in_euro_per_year=total_cap,
            cap_in_euro_per_m2_per_month=cap_rate,
            # The per-world verdict, because a cap applied per slot can decide one world and leave
            # the next one to the percentage of the modernization cost.
            binding_mechanism_by_slot=mechanisms,
        )

    def _binding_mechanism(
        self,
        heating_raw: float,
        general_raw: float,
        heating_capped: float,
        general_capped: float,
        heating_cap: float,
        total_cap: float,
        cap_rate: float,
    ) -> str:
        """Return a sentence naming the ceiling, or the rate, that set the levy in one world.

        The §559e ceiling applies to the heating leg alone and the §559 Abs. 3a ceiling to both legs together. The
        heating leg can be cut by either, whichever is lower; the general leg only by the general ceiling. If both
        removed euros, both are named. If neither did, the verdict names the statutory rate.

        Args:
            heating_raw: The §559e leg before any cap, in euro per year.
            general_raw: The §559 leg before any cap, in euro per year.
            heating_capped: The §559e leg after both caps.
            general_capped: The §559 leg after both caps.
            heating_cap: What the §559e ceiling leaves for this increase, in euro per year.
            total_cap: What the general ceiling leaves for it, in euro per year.
            cap_rate: The general ceiling in EUR per m² and month, used in the wording.

        Returns:
            A short sentence ready to be rendered verbatim.
        """
        tolerance = LevyBindingMechanism.TOLERANCE_IN_EURO
        heating_cut = heating_raw - heating_capped > tolerance
        general_cut = general_raw - general_capped > tolerance
        clauses = []
        # The §559e ceiling can only be what bound the heating leg when it is the lower of the
        # two; above the general cap it is never reached, and the euros were removed by §559.
        if heating_cut and heating_cap <= total_cap:
            clauses.append(
                f"{LevyBindingMechanism.HEATING_CAP} "
                f"{self.levy.heating_cap_in_euro_per_m2_per_month:,.2f} EUR/m2*mo"
            )
        if general_cut or (heating_cut and heating_cap > total_cap):
            clauses.append(f"{LevyBindingMechanism.GENERAL_CAP} {cap_rate:,.2f} EUR/m2*mo")
        if clauses:
            return LevyBindingMechanism.BOTH_CAPS_JOINER.join(clauses)
        rate = (
            self.levy.heating_levy_rate_per_year
            if heating_capped > general_capped
            else self.levy.levy_rate_per_year
        )
        return f"{rate:.0%} {LevyBindingMechanism.RATE_BELOW_CAP}"

    def modernization_levy_outcome(self, ctx: AllocationContext) -> Optional[ModernizationLevyOutcome]:
        """Return the §559/§559e outcome via :meth:`compute_modernization_levy`, under the protocol's name."""
        return self.compute_modernization_levy(ctx)

    def levy_rule_records(self) -> List[ParameterProvenance]:
        """Return one record per parameter of the levy rule (`ModernizationLevyParameters.recorded_values`).

        Example: the shipped ruleset records ``allocation_DE_2024.modernization_levy.levy_rate_per_year`` = 0.08 (1/a)
        as DATABASE_ENTRY, citing the sources, class and author of the file's `modernization_levy` block, and so on for
        the caps, the deduction share, the duration and the §559e list. Every parameter is recorded, because the levy
        is computed under the whole rule: a cap that does not bind still decided that the rate did. A ruleset built in
        Python records IN_MEMORY_DEFINITION records; a ruleset without a levy records none.

        Returns:
            The records, not yet interned, in field order.
        """
        if not self.apply_modernization_levy:
            return []
        return [
            self.rule_record(DE2024Ruleset.LEVY_KEY, name, value, unit, "levy rule of a ruleset built in Python" if self.evidence is None else None)
            for name, value, unit in self.levy.recorded_values()
        ]

    def rent_increases(self, purchases: Sequence[Tuple[int, AllocationContext]]) -> List[RentIncrease]:
        """Return the rent increase each of several modernizations causes, under caps they share within the cap window.

        Example: a renovation whose increase begins in year 1 at the general cap leaves nothing for one of year 4, while
        one of year 7 has the whole cap again, since the six years of §559 Abs. 3a BGB are over.

        Args:
            purchases: The first year an increase is paid in and the facts of its modernization, in ascending years.

        Returns:
            The increases in the same order, without modernizations whose cost leaves nothing to levy; empty for a
                ruleset without a levy. An increase the caps cut to zero is included, as its verdict names the cap.
        """
        increases: List[RentIncrease] = []
        for first_year, ctx in purchases if self.apply_modernization_levy else ():
            sharing = [earlier for earlier in increases if first_year - earlier.first_year < self.levy.cap_window_in_years]
            outcome = self.compute_modernization_levy(ctx, [earlier.outcome for earlier in sharing])
            if outcome.uncapped_general_levy_in_euro.maximum > 0 or outcome.uncapped_heating_levy_in_euro.maximum > 0:
                duration = self.levy.duration_in_years
                ids = ProvenanceLedger.union_of_ids([ctx.levy_provenance_ids, *(earlier.provenance_ids for earlier in sharing)])
                increases.append(RentIncrease(first_year, first_year + duration - 1 if duration else None, outcome, ids))
        return increases

    def modernization_levy_entries(self, ctx: AllocationContext) -> List[CashFlowEntry]:
        """Return the §559/§559e levy as transfer pairs: the tenant pays a rent increase, the landlord receives it.

        The increase begins in year 1; :meth:`RentIncrease.entries` books it. Per-paragraph figures are read from
        :meth:`compute_modernization_levy`, not from entries.

        Args:
            ctx: Supplies the levy basis, the living area and current rent for the caps, the horizon and the records the
                levy is computed from, which both entries of a pair cite.

        Returns:
            Two entries per levy year in nominal euro, from year 1 for the levy duration or the horizon, whichever is
                shorter (a duration of None runs to the horizon). Empty when the levy is zero in every slot.
        """
        return RentIncrease.entries(self.rent_increases([(1, ctx)]), ctx.horizon_years)


def get_ruleset(actor_scope_is_rented: bool, country: str, base_path: Optional[str] = None) -> AllocationRuleset:
    """Return the allocation ruleset: DE_2024 for rented German buildings, owner-occupier otherwise.

    Rented buildings outside Germany get a generic fallback: the German ruleset with no levy, no CO2 tier table (the
    tenant pays the whole carbon price) and no apportionable maintenance. It is structurally plausible, not legally
    right.

    Args:
        actor_scope_is_rented: True for LANDLORD/TENANT scopes, False for owner-occupier.
        country: ISO country code of the run.
        base_path: Optional override for the allocation parameter directory.

    Returns:
        The ruleset to allocate with.
    """
    if not actor_scope_is_rented:
        return OwnerOccupierRuleset()
    if country == "DE":
        return DE2024Ruleset.load(base_path)
    # Generic fallback for rented buildings outside Germany: landlord pays capex and maintenance, tenant pays
    # energy; no levy, no CO2 split table.
    return DE2024Ruleset(
        levy=ModernizationLevyParameters(levy_rate_per_year=0.0, heating_levy_rate_per_year=0.0),
        co2_tiers=[],
        maintenance_apportionable_share=EngineDefaults.FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE,
        apply_modernization_levy=False,
        is_engine_fallback=True,
    )


def assert_zero_sum(
    system_npv: UncertainValue,
    payer_npvs: List[UncertainValue],
    tolerance: float = 1e-6,
    require_per_slot_equality: bool = False,
) -> None:
    """Assert that allocation moved money between payers without creating any.

    Two checks:

    1. best-estimate slot: the payer NPVs sum exactly to the system NPV;
    2. minimum and maximum: the system band lies inside the band of the payer sum::

           sum(payer NPVs).minimum <= system.minimum   and   system.maximum <= sum(...).maximum

    Equality cannot hold in the outer slots once a transfer pair is added: the tenant leg carries the levy band ``L``
    and the landlord leg ``L.as_revenue() = (-L.max, -L.best_estimate, -L.min)``, so the pair sums to ``(L.min - L.max,
    0, L.max - L.min)`` and only widens the band. Rulesets that only retag payers should pass
    ``require_per_slot_equality=True``. This is a test helper, used by ``tests/test_economics_invariants.py``, not a
    runtime guard.

    Args:
        system_npv: The NPV before allocation (all SYSTEM).
        payer_npvs: The NPV of each payer after allocation.
        tolerance: Relative float tolerance, scaled by the magnitude of the compared value.
        require_per_slot_equality: Demand equality in all three slots instead of containment.

    Raises:
        AssertionError: Naming the slot and both values, when the invariant does not hold.
    """
    total = UncertainValue.sum(payer_npvs)

    def _scaled_tolerance(value: float) -> float:
        return tolerance * max(1.0, abs(value))

    if abs(system_npv.best_estimate - total.best_estimate) > _scaled_tolerance(system_npv.best_estimate):
        raise AssertionError(
            f"Zero-sum invariant violated in slot best_estimate: system={system_npv.best_estimate}, "
            f"payers={total.best_estimate}."
        )
    if require_per_slot_equality:
        for slot in (Slot.LOW, Slot.HIGH):
            system_value = system_npv.slot(slot)
            payer_value = total.slot(slot)
            if abs(system_value - payer_value) > _scaled_tolerance(system_value):
                raise AssertionError(
                    f"Zero-sum invariant violated in slot {slot.value}: system={system_value}, "
                    f"payers={payer_value}."
                )
        return
    if total.minimum > system_npv.minimum + _scaled_tolerance(system_npv.minimum):
        raise AssertionError(
            f"Zero-sum envelope violated: the payer sum's minimum ({total.minimum}) is above the "
            f"system minimum ({system_npv.minimum}); allocation may only widen the band."
        )
    if system_npv.maximum > total.maximum + _scaled_tolerance(system_npv.maximum):
        raise AssertionError(
            f"Zero-sum envelope violated: the system maximum ({system_npv.maximum}) is above the "
            f"payer sum's maximum ({total.maximum}); allocation may only widen the band."
        )
