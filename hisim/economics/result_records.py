"""The records a lifecycle cost result is made of, which the calculators build and `results.py` holds.

They are the per-subject cost breakdown and its metadata, the CO2 accounting and the energy volumes. `results.py`
imports the aggregation calculator, and the calculators build these records, so the records stand in a module of their
own that imports neither.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Dict, List, Mapping, Optional

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.timeline import CostCategory, SubjectKind
from hisim.loadtypes import ComponentType


@dataclass(frozen=True)
class SubjectMetadata:
    """The non-timeline metadata of one component subject needed to build its `ComponentCostBreakdown`.

    A cash-flow entry carries its subject's name and kind, but not its asset class or KPI tag, so the result keeps
    these two beside the timeline.
    """

    asset_class: Optional[ComponentType] = None
    kpi_tag: Optional[KpiTagEnumClass] = None

    @classmethod
    def from_facts_map(cls, facts_by_subject: Mapping[str, ComponentCostFacts]) -> Dict[str, "SubjectMetadata"]:
        """Extract per-subject breakdown metadata from a map of declared `ComponentCostFacts`."""
        return {
            subject: cls(asset_class=facts.asset_class, kpi_tag=facts.kpi_tag)
            for subject, facts in facts_by_subject.items()
        }

    def to_json(self) -> Dict[str, Optional[str]]:
        """Serialize for lifecycle_costs.json."""
        return {
            "asset_class": self.asset_class.value if self.asset_class else None,
            "kpi_tag": self.kpi_tag.value if self.kpi_tag else None,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Optional[str]]) -> "SubjectMetadata":
        """Inverse of `to_json`."""
        asset_class, kpi_tag = raw["asset_class"], raw["kpi_tag"]
        return cls(
            asset_class=ComponentType(asset_class) if asset_class is not None else None,
            kpi_tag=KpiTagEnumClass(kpi_tag) if kpi_tag is not None else None,
        )


@dataclass
class ComponentCostBreakdown:
    """Costs of one timeline subject, pivoted from the canonical timeline.

    A subject is what a cash-flow entry is booked under: a component, an energy carrier, or a synthetic subject such as
    `financing`, `replacement reserve` or `co2 damage`. Because it is a pivot, the breakdowns sum exactly to the
    perspective totals. `npv_by_category` and the two NPV totals are discounted and signed (support and residual values
    negative); the next two fields (`investment_gross_in_euro`, `subsidies_nominal_in_euro`) are undiscounted display
    figures where support is positive and separate from the gross investment, and `subsidies_npv_in_euro` is the same
    support discounted to present value.
    """

    subject: str  # component name, or carrier for energy subjects
    subject_kind: SubjectKind
    asset_class: Optional[ComponentType]
    kpi_tag: Optional[KpiTagEnumClass]
    npv_by_category: Dict[CostCategory, UncertainValue]
    total_npv_in_euro: UncertainValue
    equivalent_annual_cost_in_euro: UncertainValue
    # Undiscounted display figures for "what does X cost to buy" views:
    investment_gross_in_euro: UncertainValue
    #: Support received for this subject, **nominal** euros summed across years, positive band.
    #: The same unit the levy basis deducts.
    subsidies_nominal_in_euro: UncertainValue
    #: The same support **discounted** to present value, positive band — the exact mirror of
    #: `npv_by_category[SUBSIDY]`, which is negative-signed.
    subsidies_npv_in_euro: UncertainValue
    annual_cost_series_nominal_in_euro: List[UncertainValue]
    lifecycle_co2_in_kg: float

    def to_json(self) -> dict:
        """Serialize for component_costs.json; every band keeps its min/best_estimate/max triplet."""
        return {
            "subject": self.subject,
            "subject_kind": self.subject_kind.value,
            "asset_class": self.asset_class.value if self.asset_class else None,
            "kpi_tag": self.kpi_tag.value if self.kpi_tag else None,
            "npv_by_category": {category.value: value.to_json() for category, value in self.npv_by_category.items()},
            "total_npv_in_euro": self.total_npv_in_euro.to_json(),
            "equivalent_annual_cost_in_euro": self.equivalent_annual_cost_in_euro.to_json(),
            "investment_gross_in_euro": self.investment_gross_in_euro.to_json(),
            "subsidies_nominal_in_euro": self.subsidies_nominal_in_euro.to_json(),
            "subsidies_npv_in_euro": self.subsidies_npv_in_euro.to_json(),
            "annual_cost_series_nominal_in_euro": [
                value.to_json() for value in self.annual_cost_series_nominal_in_euro
            ],
            "lifecycle_co2_in_kg": self.lifecycle_co2_in_kg,
        }


@dataclass(frozen=True)
class EmbodiedCo2Basis:
    """The multiplication behind one subject's embodied CO2: factor x size, once per installation.

    Lets the CO2 section print `factor x size = kg per installation` and multiply by the number of installations.
    `size` is the installed size (`facts.size x facts.count`, so three identical devices are one record of three
    units). `factor_in_kg_per_unit` is always `per_installation_in_kg / size`, also when the data states an absolute
    mass. `installations` counts the year-0 installation plus every replacement within the horizon. `__post_init__`
    enforces the identity, since the section prints it as a multiplication a reader can check.
    """

    #: Tolerance of the `factor x size = per installation` check, in kg. Absolute rather than
    #: relative because the product is a float division multiplied straight back out, so the only
    #: error it can carry is the rounding of one division — orders of magnitude below a gram.
    IDENTITY_TOLERANCE_IN_KG: ClassVar[float] = 1e-6

    factor_in_kg_per_unit: float
    size: float
    size_unit: str
    per_installation_in_kg: float
    installations: int = 1

    def __post_init__(self) -> None:
        """Refuse a record whose factor, size and mass do not multiply out.

        Raises:
            ValueError: If `abs(factor_in_kg_per_unit * size - per_installation_in_kg)` exceeds
                `IDENTITY_TOLERANCE_IN_KG`.
        """
        product = self.factor_in_kg_per_unit * self.size
        if abs(product - self.per_installation_in_kg) > self.IDENTITY_TOLERANCE_IN_KG:
            raise ValueError(
                f"EmbodiedCo2Basis states {self.factor_in_kg_per_unit:g} kg per {self.size_unit} "
                f"x {self.size:g} {self.size_unit} = {product:g} kg, but carries "
                f"{self.per_installation_in_kg:g} kg per installation. The record is printed as "
                "that multiplication, so the three numbers have to be one statement."
            )

    def to_json(self) -> dict:
        """Serialize for lifecycle_costs.json."""
        return {
            "factor_in_kg_per_unit": self.factor_in_kg_per_unit,
            "size": self.size,
            "size_unit": self.size_unit,
            "per_installation_in_kg": self.per_installation_in_kg,
            "installations": self.installations,
        }

    @staticmethod
    def from_json(raw: dict) -> "EmbodiedCo2Basis":
        """Inverse of `to_json`."""
        return EmbodiedCo2Basis(
            factor_in_kg_per_unit=float(raw["factor_in_kg_per_unit"]),
            size=float(raw["size"]),
            size_unit=str(raw.get("size_unit", "")),
            per_installation_in_kg=float(raw["per_installation_in_kg"]),
            installations=int(raw.get("installations", 1)),
        )


@dataclass
class LifecycleCo2Result:
    """Lifecycle CO2 masses of one evaluation, undiscounted and in kilograms.

    Runs alongside the money in one build: `calculators/investment.py` adds the embodied mass at installation and every
    replacement, `calculators/energy.py` the operational mass per carrier, and `calculators/co2.py` adds them up.
    Nothing is discounted, because a physical quantity is summed over the horizon. The CO2 damage cost (a macroeconomic
    euro figure) and the CO2 price (a real cash flow) are on the timeline and are never added together. Emission
    factors are constant over the horizon; grid decarbonization is not modelled.
    """

    embodied_co2_in_kg: float = 0.0  # install + replacements, no discounting
    operational_co2_by_year_in_kg: List[float] = field(default_factory=list)  # index = year 0..T (year 0 stays zero)
    operational_co2_by_carrier_in_kg: Dict[str, float] = field(default_factory=dict)
    total_co2_in_kg: float = 0.0
    embodied_by_subject_in_kg: Dict[str, float] = field(default_factory=dict)
    #: The conversion factors behind the two mass maps above, so the report can state every mass
    #: as one visible multiplication instead of asserting it. Keyed like the maps they explain —
    #: carrier value for the operational factors, timeline subject for the embodied ones. Empty
    #: when those optional fields are absent from a stored result, in which case the factors table is
    #: skipped rather than reconstructed by division.
    emission_factor_by_carrier_in_kg_per_kwh: Dict[str, float] = field(default_factory=dict)
    embodied_basis_by_subject: Dict[str, "EmbodiedCo2Basis"] = field(default_factory=dict)
    #: The ledger ids of the embodied CO2 each subject books: its device row's `embodied_co2` or its override's
    #: record, keyed like `embodied_by_subject_in_kg`. A subject whose mass no record states (priced wholly by
    #: overrides, 0 kg) is absent, as in a result built without provenance ids.
    embodied_provenance_ids_by_subject: Dict[str, List[int]] = field(default_factory=dict)
    #: The ledger ids of each carrier's operational mass: its emission factor and the annualized energy bought, keyed
    #: like `operational_co2_by_carrier_in_kg`. The by-year series and the lifecycle total are sums of these masses, so
    #: their inputs are the union over the carriers (and, for the total, the embodied ids). Empty for a result
    #: built without provenance ids.
    operational_provenance_ids_by_carrier: Dict[str, List[int]] = field(default_factory=dict)

    def to_json(self) -> dict:
        """Serialize for lifecycle_costs.json.

        The operational by-year array is kg per year indexed 0..T (year 0 is zero); the by-carrier map is kg over the
        whole horizon. The embodied and the operational ids point into the perspective's ledger in
        ``cost_provenance.json``.
        """
        return {
            "embodied_co2_in_kg": self.embodied_co2_in_kg,
            "operational_co2_by_year_in_kg": self.operational_co2_by_year_in_kg,
            "operational_co2_by_carrier_in_kg": self.operational_co2_by_carrier_in_kg,
            "total_co2_in_kg": self.total_co2_in_kg,
            "embodied_by_subject_in_kg": self.embodied_by_subject_in_kg,
            "emission_factor_by_carrier_in_kg_per_kwh": dict(self.emission_factor_by_carrier_in_kg_per_kwh),
            "embodied_basis_by_subject": {
                subject: basis.to_json() for subject, basis in self.embodied_basis_by_subject.items()
            },
            "embodied_provenance_ids_by_subject": {
                subject: list(ids) for subject, ids in self.embodied_provenance_ids_by_subject.items()
            },
            "operational_provenance_ids_by_carrier": {
                carrier: list(ids) for carrier, ids in self.operational_provenance_ids_by_carrier.items()
            },
        }


@dataclass(frozen=True)
class AnnualEnergyQuantities:
    """One carrier's annualized energy volumes, as the engine priced them.

    Simulated quantities scaled to a full year (`calculators/annualization.py`), so per-unit figures
    derived from them (EUR/kWh, EUR/m²a) are per year. Carried on the result so views and plausibility checks need not
    read `EvaluationInputs`.
    """

    bought_in_kwh: float
    sold_in_kwh: float = 0.0

    def to_json(self) -> dict:
        """Serialize for lifecycle_costs.json."""
        return {"bought_in_kwh": self.bought_in_kwh, "sold_in_kwh": self.sold_in_kwh}
