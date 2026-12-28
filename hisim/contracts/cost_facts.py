"""Cost-fact contracts that components and meters declare for the lifecycle cost engine.

Components declare what they are (asset class, size, technical attributes) and meters declare what crossed the system
boundary; prices, lifetimes and emission factors come from the cost engine's data files. Keeping these contracts in
``hisim.contracts`` lets ``hisim.component``, every component class, and ``hisim.setup_rules`` declare and validate
cost relevance without importing ``hisim.economics``.
"""

from __future__ import annotations

import enum
import json
import math
from dataclasses import dataclass, field
from datetime import timedelta
from types import MappingProxyType
from typing import Any, ClassVar, Dict, FrozenSet, Mapping, Optional, Tuple, Union

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units

#: Largest admissible maintenance rate, a dimensionless share of gross investment per year.
MAX_MAINTENANCE_RATE_PER_YEAR: float = 1.0

#: Component class names for which ``hisim.economics.adapter.FactsExtractors.BY_CLASS_NAME`` provides a
#: compatibility extractor. Pinned equal to ``frozenset(FactsExtractors.BY_CLASS_NAME)`` by
#: ``tests/test_economics_adapter_contract.py`` so ``hisim.setup_rules``
#: can enforce ``CB-09`` without importing ``hisim.economics``.
ADAPTER_PRICED_CLASS_NAMES: FrozenSet[str] = frozenset(
    {
        "MoreAdvancedHeatPumpHPLib",
        "Battery",
        "PVSystem",
        "GenericBoiler",
        "DistrictHeating",
        "ElectricHeating",
        "HeatDistribution",
        "SimpleHotWaterStorage",
        "StratifiedHotWaterStorage",
        "SimpleDHWStorage",
        "StratifiedDHWStorage",
        "SolarThermalSystem",
        "AirConditioner",
        "ElectricityMeter",
        "GasMeter",
        "L2GenericEnergyManagementSystem",
        "Electrolyzer",
        "Transformer",
    }
)


def check_maintenance_rate_per_year(rate: UncertainValue, context: str) -> None:
    """Refuse a yearly maintenance rate outside the dimensionless interval [0, 1] in every band slot.

    A maintenance rate is a share of the gross investment; an absolute yearly amount such as a metering fee belongs
    in `fixed_operation_cost_in_euro_per_year`. The band is already ordered, so its minimum and maximum bound the
    best estimate too. For example, 0.015 [0.01 | 0.025] passes and 2.4 is refused.

    Args:
        rate: The parsed rate band, from a data row, a scenario overlay, or a component override.
        context: The file, row, or field location quoted in the error.

    Raises:
        CostDataError: If any slot is negative or above `MAX_MAINTENANCE_RATE_PER_YEAR`.
    """
    if rate.minimum < 0.0 or rate.maximum > MAX_MAINTENANCE_RATE_PER_YEAR:
        raise CostDataError(
            f"{context}: maintenance_rate_per_year must lie within [0, "
            f"{MAX_MAINTENANCE_RATE_PER_YEAR}] in every band slot, got {rate!r}; an absolute yearly "
            "fee belongs in fixed_operation_cost_in_euro_per_year."
        )


class CostRelevance(str, enum.Enum):
    """A component class's mandatory declaration of its cost role.

    Every `Component` subclass declares it as a `ClassVar`, so a forgotten `get_cost_facts` cannot silently drop a
    component from the cost results: an `UNDECLARED` component, or a `PRICED` one whose facts do not build, aborts a
    lifecycle-cost run before the first timestep. `UNDECLARED` is only the base-class default and is never accepted.
    `hisim.economics.adapter.effective_cost_relevance` reports the declaration without inferring anything, and
    ``tests/test_economics_adapter_contract.py`` requires every component class to declare it in its own body.
    """

    UNDECLARED = "UNDECLARED"
    PRICED = "PRICED"  # must return ComponentCostFacts
    FREE_OF_COST = "FREE_OF_COST"  # controllers, weather, idealized devices
    METER = "METER"  # must provide EnergyFlowFacts / BillingDeterminants


class PricedPeriod:
    """How long a run with lifecycle costs may simulate: one year at most, a leap year included.

    The limit counts days, not calendar years. The cost model takes 365 days as a full year and books a run of 366 days
    as one year too, without scaling it down.
    """

    _LONGEST: ClassVar[timedelta] = timedelta(days=366)

    @classmethod
    def refusal(cls, duration: timedelta) -> Optional[str]:
        """Return the sentence that refuses lifecycle costs for a run of this length, or None for a run of up to a year.

        The cost model takes the energy of the run as the energy of one year and scales a shorter run up to it. It has
        no rule for a second simulated year. For example, 730 days are refused, 366 days are not. The setup rule
        ``CB-15`` (``hisim/setup_rules/components.py``) and the bridge share the sentence.

        Args:
            duration: The time the run simulates.
        """
        if duration <= cls._LONGEST:
            return None
        # 15 digits, because a run one second over the limit must not read as "366 days".
        return (
            f"The run simulates {duration / timedelta(days=1):.15g} days and asks for lifecycle costs, which are computed from the energy of "
            f"one year ({cls._LONGEST.days} days at most). Shorten the simulated time to one calendar year at most."
        )

    @classmethod
    def require(cls, duration: timedelta) -> None:
        """Refuse a run longer than a year with a ``CostDataError`` that holds the sentence of :meth:`refusal`."""
        refusal = cls.refusal(duration)
        if refusal is not None:
            raise CostDataError(refusal)


def describe_undeclared_class_name(class_name: str, module_name: str) -> str:
    """Return one sentence naming an undeclared component class, its module, and what its author must write.

    Takes plain strings so frozen run records and ``hisim.economics.bridge`` can produce the exact same
    diagnostic as :func:`describe_undeclared_class` without holding a live component class object.

    Args:
        class_name: The component class's ``__name__``.
        module_name: The component class's ``__module__``.

    Returns:
        The message, without trailing newline or bullet, usable as an `UnresolvedSubject.reason`.
    """
    return (
        f"{class_name} (module {module_name}) declares no "
        "cost_relevance, so nothing can say whether it costs money: declare "
        "cost_relevance = CostRelevance.PRICED, CostRelevance.METER or "
        "CostRelevance.FREE_OF_COST in the class body (roadmap/cost_spec.md §9.2)"
    )


def describe_undeclared_class(component_class: type) -> str:
    """Return one sentence naming an undeclared component class, its module, and what its author must write.

    Shared by the pre-run check (the setup rule ``CB-08``, ``hisim/setup_rules/components.py``) and the bridge so both
    report the defect the same way.

    Args:
        component_class: The `Component` subclass that carries no own `cost_relevance`.

    Returns:
        The message, without trailing newline or bullet, usable as an `UnresolvedSubject.reason`.
    """
    return describe_undeclared_class_name(component_class.__name__, component_class.__module__)


def describe_unpriceable_class(component_class: type) -> str:
    """Return one sentence naming a PRICED class with no facts source, its module, and what its author must write.

    Shared by the pre-run check (the setup rule ``CB-09``, ``hisim/setup_rules/components.py``) and the adapter so both
    report the defect the same way.

    Args:
        component_class: The `Component` subclass declaring PRICED with no facts source.

    Returns:
        The message, without trailing newline or bullet.
    """
    return (
        f"{component_class.__name__} (module {component_class.__module__}) declares "
        "cost_relevance PRICED, but it implements no get_cost_facts() of its own and has no entry "
        "in hisim.economics.adapter.FactsExtractors.BY_CLASS_NAME, so nothing can tell the cost "
        "model what it is: implement get_cost_facts() on the class or register an extractor for it "
        "(roadmap/cost_spec.md §9.1)"
    )


def missing_meter_column_error(component_name: str, field_name: str, role: str) -> CostDataError:
    """Return the error for a meter output that the meter's class declares but the run does not contain.

    A meter is the only place a carrier is billed from, so a missing column must not be skipped: the bill would
    silently lack a flow. The error makes the meter an unresolved subject and the evaluation refuses to price the rest.
    It lives here so both the bridge (reading via `metered_exchanges()`) and a meter implementing `get_energy_flow_facts` raise
    the same error; a component may not import the bridge.

    Args:
        component_name: The meter instance whose column is missing.
        field_name: The output field name that was looked for.
        role: What the column carries, in plain words ("bought energy", "peak power").

    Returns:
        The `CostDataError`; the caller raises it so the traceback points at the lookup.
    """
    return CostDataError(
        f"Meter {component_name}: the {role} column {field_name!r} declared by its class "
        "is not among this run's outputs, so the flow it measures cannot be read. Billing the "
        "carrier without it would publish a bill that silently omits that flow, so the meter "
        "becomes an unresolved subject and the evaluation aborts instead (D7)."
    )


def coerce_uncertain(
    value: Optional[Union[float, int, UncertainValue]],
) -> Optional[UncertainValue]:
    """Turn a plain number into an exact band; None stays None.

    Lets a component author write ``investment_cost_override_in_euro=4200``. None means "no override", which differs
    from an override of zero.
    """
    if value is None or isinstance(value, UncertainValue):
        return value
    return UncertainValue.exact(float(value))


@dataclass
class ComponentCostFacts:
    """Facts a component declares about itself for cost and emission evaluation; never prices.

    The component names its cost-database row (`asset_class`), its size (`size` in `size_unit`), and optionally
    per-field overrides where it knows better than the database. Each override replaces one field only.
    `purchase_cost_override_in_euro` prices only the year-0 purchase as a whole (e.g. a reader's quote covering device,
    installation, planning and removal); later purchases are priced from the database. `override_source` is required
    when any override is set (strict mode) and is recorded in the provenance ledger. `technical_attributes` holds
    values subsidy conditions read, such as an SCOP or a U-value, and must be JSON-serializable. `stated_provenance`
    says, per field, where the builder of the facts took a value from (`provenance.StatedProvenance`): the bridge
    states the size of a simulated component as a simulation output, the RenoVisor translator an area or a price band
    of the request as a request value. A field without a statement is the setup's own (CONFIG_OVERRIDE).

    Envelope measures (insulation, windows, doors, ventilation) use the same type, sized in m², wrapped in
    `hisim.economics.evaluator.SubjectCostFacts` and injected into `EvaluationInputs` directly.
    """

    #: Size units the cost database can price against.
    SUPPORTED_SIZE_UNITS: ClassVar[Tuple[Units, ...]] = (
        Units.KILOWATT,
        Units.KWH,
        Units.LITER,
        Units.SQUARE_METER,
        Units.ANY,
    )

    asset_class: ComponentType  # key into the cost database
    size: float  # capacity in `size_unit`
    size_unit: Units  # KILOWATT / KWH / LITER / SQUARE_METER / ANY
    kpi_tag: Optional[KpiTagEnumClass] = None
    count: int = 1
    # Per-field overrides. Monetary overrides are UncertainValue triplets (§3.9); a plain number is accepted
    # and means exact (min = best_estimate = max):
    investment_cost_override_in_euro: Optional[UncertainValue] = None
    installation_cost_override_in_euro: Optional[UncertainValue] = None
    lifetime_override_in_years: Optional[float] = None
    maintenance_rate_override: Optional[UncertainValue] = None
    fixed_operation_cost_override_in_euro_per_year: Optional[UncertainValue] = None
    embodied_co2_override_in_kg: Optional[float] = None
    # The whole year-0 purchase as one stated amount (device, installation, planning and removal of what it
    # replaces), e.g. a reader's quote for a measure. Unlike `investment_cost_override_in_euro` it prices that
    # one purchase only: replacements, maintenance and the lifetime stay what the database or other overrides say.
    purchase_cost_override_in_euro: Optional[UncertainValue] = None
    # Provenance of the overrides (§3.10). Mandatory whenever any override is set
    # (enforced in strict mode, §9.3); recorded in the provenance ledger.
    override_source: Optional[str] = None
    # True when `lifetime_override_in_years` is the engine's fallback, used because the cost database has no
    # entry for the class, rather than a stated lifetime; the result document then says `engine_fallback`.
    lifetime_is_engine_fallback: bool = False
    # True when the subject's price is unknown rather than zero: the investment override is a placeholder zero
    # because nobody stated a price (e.g. an envelope measure without a cost block). The engine books it at
    # zero, but a fixed-amount grant capped at the eligible cost cannot be valued against it (`is_unpriced`).
    price_is_unknown: bool = False
    # True for an old part of the house whose renewal may be priced like the part a plan replaces it with, when nobody
    # states a price for the renewal: windows, a roof covering. False for the insulation of a facade, a roof or a floor,
    # since a plan that adds it does not renew an old one. Only the staged evaluation knows both parts
    # (`hisim.economics.staged_renewal_prices.RenewalPrices`).
    renewal_priced_by_successor: bool = False
    # The asset class whose service life this subject is renewed on, when it is part of another subject's
    # system rather than a device with a life of its own: the battery's energy-management controller is renewed
    # with the battery. The engine reads that class's `service_life_in_years`; `lifetime_override_in_years` wins.
    lifetime_of_asset_class: Optional[ComponentType] = None
    # True for a subject matched only against the register entry bound to its own name (`ExistingAsset.subject`)
    # and bought new when no entry is bound to it, whatever else the register holds of its class. The staged
    # evaluator sets it for the increment a later stage adds to a kept subject: it is part of the unit it enlarges,
    # so it neither replaces another part nor takes an inventory entry. The RenoVisor translator sets it for a part
    # whose class other parts of the house share: a planned energy management system is bought although the battery's
    # controller has that class. Every other subject without an entry of its own is answered by asset class from the
    # entries bound to nobody.
    own_register_entry: bool = False
    # The share of the house's sold energy that per-kWh (OPERATIONAL) subsidies of this subject are paid on, in
    # (0, 1]. 1.0 for every subject except the pieces of one a staged plan split: the unit a later stage enlarges
    # and each increment are paid on their size share of the energy the enlarged installation sells, so the same
    # kWh is never paid twice.
    share_of_energy_sold: float = 1.0
    # The share of its year-0 purchase (device, installation and planning) the subject costs because the rest of the work
    # is in the price of another subject bought in the same year, in [0, 1]. Example: outer insulation is priced with new
    # render and the scaffold, so cladding of 150 EUR/m2 beside it costs 40, a share of 0.27. Everything after that
    # purchase, renewals included, is priced whole. `share_is_beside_subject` names the other subject; a staged plan that
    # buys the two in different years sets the share back to 1.0 (`StagedEvaluator`). A stated purchase price wins.
    purchase_share: float = 1.0
    share_is_beside_subject: Optional[str] = None
    # True for a purchase made once and never renewed, such as an assessment or the removal of a chimney: the engine
    # books its year-0 investment and nothing after it, no replacement and no residual value at the horizon, whatever
    # service life its row states. False for every subject that wears out and is bought again.
    one_off: bool = False
    # Technical attributes consumed by subsidy eligibility conditions (§5.4).
    technical_attributes: Dict[str, Any] = field(default_factory=dict)
    # Where the builder of the facts took a value from, by field (`STATABLE_FIELDS`); the statement of `size` covers
    # `count` too. A field without one is recorded as the setup's statement (CONFIG_OVERRIDE).
    stated_provenance: Dict[str, StatedProvenance] = field(default_factory=dict)

    #: The per-field overrides, in declaration order: the authoritative list `has_overrides` reads.
    OVERRIDE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "investment_cost_override_in_euro",
        "installation_cost_override_in_euro",
        "lifetime_override_in_years",
        "maintenance_rate_override",
        "fixed_operation_cost_override_in_euro_per_year",
        "embodied_co2_override_in_kg",
        "purchase_cost_override_in_euro",
    )
    #: The unit of each override as the subject is priced with it, which its ledger record states.
    OVERRIDE_UNITS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "investment_cost_override_in_euro": "EUR",
            "installation_cost_override_in_euro": "EUR",
            "lifetime_override_in_years": "a",
            "maintenance_rate_override": "1/a",
            "fixed_operation_cost_override_in_euro_per_year": "EUR/a",
            "embodied_co2_override_in_kg": "kg",
            "purchase_cost_override_in_euro": "EUR",
        }
    )
    #: The fields `stated_provenance` may state an origin for: the size (and with it the count), every override, the
    #: purchase share, which needs one below 1, and the technical attributes, which subsidy conditions read. One technical
    #: attribute may also be stated on its own, as `attribute_field` names it.
    STATABLE_FIELDS: ClassVar[Tuple[str, ...]] = ("size", *OVERRIDE_FIELDS, "purchase_share", "technical_attributes")
    #: The prefix of the key one technical attribute's statement is stored under, e.g. "technical_attributes.placement".
    ATTRIBUTE_FIELD_PREFIX: ClassVar[str] = "technical_attributes."
    #: The source text of a size or count whose builder states no origin for it: the facts themselves state it.
    SIZE_STATED_IN_FACTS: ClassVar[str] = "stated in the subject's cost facts"

    def __post_init__(self) -> None:
        """Validate the facts locally and turn plain-number overrides into exact bands.

        Runs when the component is registered, long before the timestep loop. Whether the database has an entry for the
        asset class is checked later by the pre-run resolution check. A size of exactly zero is allowed and means "not
        installed" (see `is_not_installed`).

        Raises:
            ValueError: If the asset class is not a `ComponentType`, the size is negative or not finite, the size unit
                is not priceable, `count` is below 1, the maintenance-rate override leaves [0, 1] in any slot, a
                purchase-cost override is negative in any slot, a lifetime override is not positive, the share of
                energy sold is outside (0, 1], the purchase share is outside [0, 1] or lies below 1 without its subject
                and origin, the technical attributes are not JSON-serializable, or
                `stated_provenance` names a field outside `STATABLE_FIELDS` or holds something else than a
                `StatedProvenance`.
        """
        self.investment_cost_override_in_euro = coerce_uncertain(self.investment_cost_override_in_euro)
        self.installation_cost_override_in_euro = coerce_uncertain(self.installation_cost_override_in_euro)
        self.purchase_cost_override_in_euro = coerce_uncertain(self.purchase_cost_override_in_euro)
        self.maintenance_rate_override = coerce_uncertain(self.maintenance_rate_override)
        self.fixed_operation_cost_override_in_euro_per_year = coerce_uncertain(
            self.fixed_operation_cost_override_in_euro_per_year
        )
        if not isinstance(self.asset_class, ComponentType):
            raise ValueError(f"asset_class must be a ComponentType, got {self.asset_class!r}.")
        if not math.isfinite(self.size) or self.size < 0:
            raise ValueError(
                f"ComponentCostFacts.size must be finite and >= 0, got {self.size!r} "
                "(a size of exactly 0 is allowed and means 'not installed')."
            )
        if self.size_unit not in ComponentCostFacts.SUPPORTED_SIZE_UNITS:
            raise ValueError(
                f"size_unit {self.size_unit!r} is not supported for costing; "
                f"expected one of {[u.value for u in ComponentCostFacts.SUPPORTED_SIZE_UNITS]}."
            )
        if self.count < 1:
            raise ValueError("count must be >= 1.")
        if self.maintenance_rate_override is not None:
            check_maintenance_rate_per_year(
                self.maintenance_rate_override, "ComponentCostFacts.maintenance_rate_override"
            )
        if self.purchase_cost_override_in_euro is not None and self.purchase_cost_override_in_euro.minimum < 0:
            raise ValueError("purchase_cost_override_in_euro must be non-negative in every slot.")
        if self.lifetime_override_in_years is not None and self.lifetime_override_in_years <= 0:
            raise ValueError("lifetime_override_in_years must be > 0.")
        if self.lifetime_of_asset_class is not None and not isinstance(self.lifetime_of_asset_class, ComponentType):
            raise ValueError(f"lifetime_of_asset_class must be a ComponentType, got {self.lifetime_of_asset_class!r}.")
        if not 0.0 < self.share_of_energy_sold <= 1.0:
            raise ValueError(f"share_of_energy_sold must lie in (0, 1], got {self.share_of_energy_sold!r}.")
        if not 0.0 <= self.purchase_share <= 1.0:
            raise ValueError(f"purchase_share must lie in [0, 1], got {self.purchase_share!r}.")
        if self.purchase_share < 1.0 and (self.share_is_beside_subject is None or "purchase_share" not in self.stated_provenance):
            raise ValueError("a purchase_share below 1 needs share_is_beside_subject and a stated origin of the share.")
        if self.lifetime_is_engine_fallback and self.lifetime_override_in_years is None:
            raise ValueError("lifetime_is_engine_fallback needs the fallback in lifetime_override_in_years.")
        try:
            json.dumps(self.technical_attributes)
        except (TypeError, ValueError) as err:
            raise ValueError("technical_attributes must be JSON-serializable.") from err
        unknown = sorted(
            name
            for name in self.stated_provenance
            if name not in self.STATABLE_FIELDS and not (name.startswith(self.ATTRIBUTE_FIELD_PREFIX) and name != self.ATTRIBUTE_FIELD_PREFIX)
        )
        if unknown:
            raise ValueError(
                f"stated_provenance names {unknown}, which are no fields it may state; expected {list(self.STATABLE_FIELDS)} "
                f"or one technical attribute as {self.ATTRIBUTE_FIELD_PREFIX}<attribute>."
            )
        if not all(isinstance(statement, StatedProvenance) for statement in self.stated_provenance.values()):
            raise ValueError("stated_provenance must map each field to a StatedProvenance.")

    @classmethod
    def attribute_field(cls, attribute: str) -> str:
        """Return the `stated_provenance` key of one technical attribute, e.g. "technical_attributes.placement" for "placement".

        A statement under this key covers that attribute alone and wins over the one under "technical_attributes",
        which covers them all (`SubsidyInputRecords.fact_record`).
        """
        return f"{cls.ATTRIBUTE_FIELD_PREFIX}{attribute}"

    def override_record(self, subject: str, field_name: str, value: Union[UncertainValue, float]) -> ParameterProvenance:
        """Return the record of one override as the subject is priced with it, with the origin its builder states.

        Example: an envelope measure whose facts state ``stated_provenance={"investment_cost_override_in_euro":
        StatedProvenance(ParameterOrigin.REQUEST, source_text="materials team, IE 2025")}`` records its investment as a
        REQUEST with that source text and its `override_source` as detail; without a statement the record is the
        setup's CONFIG_OVERRIDE with `override_source` as its source text (`ParameterProvenance.of_override`).

        Args:
            subject: The cost subject the facts belong to.
            field_name: One of `OVERRIDE_FIELDS`.
            value: The value as the subject is priced with it.

        Returns:
            The record, not yet interned.
        """
        return ParameterProvenance.of_override(
            subject, field_name, value, self.override_source, self.OVERRIDE_UNITS[field_name], self.stated_provenance.get(field_name)
        )

    def purchase_share_record(self, subject: str) -> Optional[ParameterProvenance]:
        """Return the record of `purchase_share`, with the origin its builder states, or None when the whole price is paid.

        Example: cladding beside outer insulation is ``facade_surface.purchase_share`` = 0.27, with the comparison of the
        two prices as its source text.
        """
        if self.purchase_share == 1.0:
            return None
        return self.stated_provenance["purchase_share"].record(f"{subject}.purchase_share", self.purchase_share, "1")

    def count_says_something(self) -> bool:
        """Return whether the number of units tells a reader more than the size does.

        Example: 140 m2 of facade insulation priced per m2 are the whole purchase, and "1 unit" of it says nothing; three
        balconies of 5 m2 each, two heat pumps of 9 kW each, or a thing priced per piece (`Units.ANY`), are not described
        without their number.

        Returns:
            False for a single unit measured in another unit than pieces, such as m2, kW, kWh or litres.
        """
        return self.count != 1 or self.size_unit is Units.ANY

    def size_records(self, subject: str) -> Tuple[ParameterProvenance, ...]:
        """Return the records of the subject's size and count, with the origin the builder of the facts states for the size.

        Example: two heat pumps the bridge extracted at 9 kW are ``HeatPump.size`` = 9 kW and ``HeatPump.count`` = 2, both
        SIMULATION_OUTPUT with the bridge's detail; a single one is its size alone (`count_says_something`). Facts a setup
        writes with no statement are recorded as CONFIG_OVERRIDE, the source text `SIZE_STATED_IN_FACTS`. The count shares the size's statement, since whoever
        states how large a subject is states how many there are, but not its request pointer, which names the field of
        the size (`StatedProvenance.for_another_value`).

        Args:
            subject: The cost subject the facts belong to.

        Returns:
            The size record (unit: the size unit's value) and, where the count says something, the count record (unit
                "1"), not yet interned.
        """
        statement = self.stated_provenance.get("size") or StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text=self.SIZE_STATED_IN_FACTS)
        size = statement.record(f"{subject}.size", float(self.size), self.size_unit.value)
        if not self.count_says_something():
            return (size,)
        return (size, statement.for_another_value().record(f"{subject}.count", float(self.count), "1"))

    def is_not_installed(self) -> bool:
        """Return True when the component is configured at zero size, i.e. declared but not built.

        Example: a building sizer with ``share_of_maximum_pv_potential = 0`` still constructs a PV system at 0 kWp. The
        extraction side skips such a component with a reason instead of pricing it.

        Returns:
            True when `size` is exactly zero.
        """
        return self.size == 0.0

    def is_unpriced(self) -> bool:
        """Return True when nobody stated what the subject costs, so its price is unknown rather than zero.

        `price_is_unknown` marks a placeholder zero; a stated `purchase_cost_override_in_euro` prices the subject
        anyway. The subsidy engine leaves a fixed grant capped at the eligible cost undecided for such a subject.

        Returns:
            True for a flagged subject without a stated purchase price.
        """
        return self.price_is_unknown and self.purchase_cost_override_in_euro is None

    def has_overrides(self) -> bool:
        """Return True if any per-field override is set; strict mode then requires `override_source`.

        :attr:`OVERRIDE_FIELDS` lists the override fields; `override_source` and `technical_attributes` are not
        overrides.
        """
        return any(getattr(self, name) is not None for name in self.OVERRIDE_FIELDS)


@dataclass
class EnergyFlowFacts:
    """Energy a meter measured at a carrier boundary over the simulated period.

    Meter components (`ElectricityMeter`, `GasMeter`, `FuelMeter`, `HeatingMeter`, the EMS as district meter) report
    it. Only metered energy is billed, so an internal flow between components can never be counted twice. Quantities
    are exact floats, since the simulation measures them. `simulated_cost_in_euro` and
    `simulated_revenue_in_euro` hold the integral of load × price for dynamic tariffs and are used instead of energy ×
    average price when set. Totals cover the simulated period; the evaluator annualizes a shorter period with a
    warning.
    """

    carrier: EnergyCarrier
    energy_bought_in_kwh: float  # simulated-period total, integrated by the meter
    energy_sold_in_kwh: float = 0.0
    # Optional: cost already computed against a dynamic tariff during simulation; if set, used
    # as the year-1 cost instead of energy * static price.
    simulated_cost_in_euro: Optional[float] = None
    simulated_revenue_in_euro: Optional[float] = None

    def __post_init__(self) -> None:
        """Reject a NaN or infinite energy total so it cannot spread into every KPI.

        Raises:
            ValueError: If either energy total is NaN or infinite.
        """
        if not math.isfinite(self.energy_bought_in_kwh) or not math.isfinite(self.energy_sold_in_kwh):
            raise ValueError("Energy flows must be finite.")
