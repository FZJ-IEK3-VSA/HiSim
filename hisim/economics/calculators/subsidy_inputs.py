"""The ledger records of what a subsidy award rests on besides its scheme.

Covers the answers and the facts its eligibility and caps read, and the energy a per-kWh award is paid on.

A scheme's eligibility conditions read the applicant's and the building's answers (`SubsidyContext`) and the measure's
cost facts, its eligible cost is prorated by the residential share and capped per dwelling unit, a per-unit amount is
priced on the measure's size, and a per-kWh (OPERATIONAL) payment on the energy the installation sells. Each of these
values becomes a record the award's SUBSIDY entries cite (cost provenance spec §4.5). An answer is recorded with the
origin its caller states for it (`SubsidyContext.stated_origins`, e.g. REQUEST for the RenoVisor translator), else as
the engine's default where it equals the context's default value, else as the setup's own statement
(CONFIG_OVERRIDE), like a fact of the economic context.
"""

from __future__ import annotations

from dataclasses import is_dataclass
from types import MappingProxyType
from typing import Any, ClassVar, List, Mapping, Optional, Tuple, Union

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.economics.calculators.annualization import SimulatedEnergyRecords
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.engine_defaults import EngineDefaults
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import BenefitKind, SubsidyContext, SubsidyScheme, question_targets, scheme_context_fields


class SubsidyInputRecords:
    """Records the inputs of one award besides its scheme and returns their ledger ids.

    Example: the German BEG income bonus reads ``applicant.taxable_household_income_in_euro`` (35000 EUR/a, stated by
    the setup), prorates by the residential share and caps per dwelling unit, so its entries cite
    ``subsidy_context.applicant.taxable_household_income_in_euro``, ``subsidy_context.building.residential_floor_area_in_m2``,
    ``subsidy_context.building.commercial_floor_area_in_m2`` and ``subsidy_context.building.dwelling_units``.

    The roots of a condition field are recorded so: an ``applicant.*`` or ``building.*`` answer as
    ``subsidy_context.<field>``; the measure's size as the subject's size record (`ComponentCostFacts.size_records`);
    any other ``measure.*`` field as ``<subject>.<field>``, with the origin the facts state for it
    (`ComponentCostFacts.stated_provenance`, e.g. for ``technical_attributes``) or as the setup's statement. A
    ``package.*`` field is not recorded: the evaluator computes it from the subjects the evaluation itself installs, so
    it is no input. An unanswered field has no value and no record.
    """

    #: First element of the dotted path of an answer's record.
    CONTEXT_PREFIX: ClassVar[str] = "subsidy_context"
    #: The source text of an answer the setup states itself.
    CONTEXT_SOURCE_TEXT: ClassVar[str] = "stated in the subsidy context ({field})"
    #: The source text of a measure fact whose builder states no origin for it.
    FACTS_SOURCE_TEXT: ClassVar[str] = "stated in the subject's cost facts ({field})"
    #: What the record of an answer at the context's default value says.
    DEFAULT_DETAIL: ClassVar[str] = "the subsidy context's value when the caller states none"
    #: The root of the fields the evaluator computes, which are not recorded.
    PACKAGE_ROOT: ClassVar[str] = "package"
    #: The root of the measure's own cost facts.
    MEASURE_ROOT: ClassVar[str] = "measure"
    #: The measure field a per-unit amount is priced on.
    MEASURE_SIZE: ClassVar[str] = "measure.size"
    #: The benefit kinds whose amount is a price per unit of the measure's size.
    PER_SIZE_BENEFITS: ClassVar[Tuple[BenefitKind, ...]] = (BenefitKind.PER_UNIT, BenefitKind.TIERED_PER_UNIT)
    #: The unit of each numeric answer; a categorical answer (a text, a yes or no) has none. A numeric answer missing
    #: here is refused by the ledger, which records no number without its unit.
    UNITS: ClassVar[Mapping[str, str]] = MappingProxyType({
        "applicant.taxable_household_income_in_euro": "EUR/a",
        "applicant.household_size": "1",
        "building.dwelling_units": "1",
        "building.heated_floor_area_in_m2": "m2",
        "building.residential_floor_area_in_m2": "m2",
        "building.commercial_floor_area_in_m2": "m2",
        "building.construction_year": ParameterProvenance.CALENDAR_YEAR_UNIT,
        "building.existing_heating.installation_year": ParameterProvenance.CALENDAR_YEAR_UNIT,
        "building.existing_heating.stated_age_in_years": "a",
        "building.existing_heating.stated_service_life_in_years": "a",
        "building.existing_heating.anyway_share": "1",
        "building.existing_heating.removal_cost_in_euro": "EUR",
        "building.existing_heating.replacement_cost_override_in_euro": "EUR",
    })
    #: The unit of each numeric field of a measure's cost facts a condition reads, below the ``measure`` root.
    FACT_UNITS: ClassVar[Mapping[str, str]] = MappingProxyType({
        "technical_attributes.scop": "1",
        "technical_attributes.u_value": "W/(m2*K)",
        "technical_attributes.achieved_u_value_in_watt_per_m2_per_kelvin": "W/(m2*K)",
        "technical_attributes.layer_resistance_in_m2_kelvin_per_watt": "m2*K/W",
    })
    #: What the record of a subject's share of the energy sold says.
    SHARE_OF_ENERGY_SOLD_DETAIL: ClassVar[str] = (
        "the subject's share of the energy the installation sells: its size over the installation's when a staged plan "
        "splits it into pieces, else 1"
    )

    @staticmethod
    def fields_read(scheme: SubsidyScheme) -> Tuple[str, ...]:
        """Return the condition fields an award of the scheme rests on, a derived field replaced by the fields behind it.

        Example: a share scheme prorated by the residential share and capped per dwelling unit, with the condition
        ``applicant.actor == OWNER_OCCUPIER``, reads ``applicant.actor``, ``building.commercial_floor_area_in_m2``,
        ``building.dwelling_units`` and ``building.residential_floor_area_in_m2``; a per-unit scheme also reads
        ``measure.size``.

        Args:
            scheme: The awarding scheme.

        Returns:
            The fields, each once, sorted.
        """
        names: List[str] = list(scheme_context_fields(scheme))
        if scheme.region is not None:
            names.append("applicant.region")
        if scheme.benefit_kind in SubsidyInputRecords.PER_SIZE_BENEFITS:
            names.append(SubsidyInputRecords.MEASURE_SIZE)
        return tuple(sorted({target for name in names for target in question_targets(name)}))

    @staticmethod
    def recorded_value(answer: Any) -> Union[float, str]:
        """Return an answer as a ledger record states it: a number as a float, a truth value, a text or a list as text.

        Example: ``True`` is ``"true"``, ``3`` is ``3.0``, ``("HeatPump", "Radiator")`` is ``"HeatPump, Radiator"``.

        Args:
            answer: A resolved condition field, enums already unwrapped to their values.

        Returns:
            The value of the record.

        Raises:
            TypeError: If the answer is of another type, e.g. a whole nested object a condition tests for presence.
        """
        if isinstance(answer, bool):
            return "true" if answer else "false"
        if isinstance(answer, (int, float)):
            return float(answer)
        if isinstance(answer, str):
            return answer
        if isinstance(answer, (tuple, list)):
            return ", ".join(str(item) for item in answer)
        if (is_dataclass(answer) and not isinstance(answer, type)) or isinstance(answer, Mapping):
            return "present"
        raise TypeError(f"A subsidy answer of type {type(answer).__name__} cannot be recorded: {answer!r}.")

    @staticmethod
    def answer_record(context: SubsidyContext, field_name: str, value: Union[float, str]) -> ParameterProvenance:
        """Return the record of one ``applicant.*`` or ``building.*`` answer.

        Example: ``building.construction_year`` = 1985 that a setup states is a CONFIG_OVERRIDE with the source text
        "stated in the subsidy context (building.construction_year)"; ``building.dwelling_units`` = 1 that nobody
        states is the context's default, an ENGINE_DEFAULT citing the engine's default table.

        Args:
            context: The context the answer was read from, with its stated origins.
            field_name: The condition field.
            value: The answer as `recorded_value` gives it.

        Returns:
            The record, not yet interned.
        """
        parameter = f"{SubsidyInputRecords.CONTEXT_PREFIX}.{field_name}"
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        unit = SubsidyInputRecords.UNITS.get(field_name) if is_number else None
        statement = context.stated_origin(field_name)
        if statement is not None:
            return statement.record(parameter, value, unit)
        known, default = SubsidyContext().resolve_field(field_name, None)
        if known and SubsidyInputRecords.recorded_value(default) == value:
            return EngineDefaults.default_value_record(parameter, value, unit, SubsidyInputRecords.DEFAULT_DETAIL)
        source_text = SubsidyInputRecords.CONTEXT_SOURCE_TEXT.format(field=field_name)
        return StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text=source_text).record(parameter, value, unit)

    @staticmethod
    def fact_record(subject: str, facts: ComponentCostFacts, field_path: str, value: Union[float, str]) -> ParameterProvenance:
        """Return the record of one field of the measure's cost facts that a condition reads, other than its size.

        Example: ``technical_attributes.scop`` = 4.2 of the subject "HeatPump" is ``HeatPump.technical_attributes.scop``
        (unit "1", `FACT_UNITS`), with the origin the facts state for ``technical_attributes.scop``, else the one they
        state for ``technical_attributes``, else a CONFIG_OVERRIDE with the source text "stated in the subject's cost
        facts (technical_attributes.scop)".

        Args:
            subject: The cost subject.
            facts: Its cost facts.
            field_path: The field below the ``measure`` root, e.g. "technical_attributes.scop" or "asset_class".
            value: The value as `recorded_value` gives it.

        Returns:
            The record, not yet interned.
        """
        statement = facts.stated_provenance.get(field_path) or facts.stated_provenance.get(field_path.split(".", 1)[0])
        if statement is None:
            statement = StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text=SubsidyInputRecords.FACTS_SOURCE_TEXT.format(field=field_path))
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        unit = SubsidyInputRecords.FACT_UNITS.get(field_path) if is_number else None
        return statement.record(f"{subject}.{field_path}", value, unit)

    @staticmethod
    def record_answers(
        ledger: ProvenanceLedger, scheme: SubsidyScheme, context: SubsidyContext, subject: str, facts: ComponentCostFacts
    ) -> Tuple[int, ...]:
        """Record every answered field an award of the scheme rests on and return the ids, ascending.

        Args:
            ledger: The evaluation's provenance ledger.
            scheme: The awarding scheme.
            context: The answers the scheme was assessed against.
            subject: The measure's cost subject.
            facts: The measure's cost facts.

        Returns:
            The ids of the answers' and the facts' records; empty for a scheme that reads none.
        """
        ids: List[int] = []
        for field_name in SubsidyInputRecords.fields_read(scheme):
            root = field_name.split(".", 1)[0]
            if root == SubsidyInputRecords.PACKAGE_ROOT:
                continue
            if field_name == SubsidyInputRecords.MEASURE_SIZE:
                ids.append(ledger.record(facts.size_records(subject)[0]))
                continue
            known, answer = context.resolve_field(field_name, facts)
            if not known:
                continue
            value = SubsidyInputRecords.recorded_value(answer)
            if root == SubsidyInputRecords.MEASURE_ROOT:
                ids.append(ledger.record(SubsidyInputRecords.fact_record(subject, facts, field_name.split(".", 1)[1], value)))
            else:
                ids.append(ledger.record(SubsidyInputRecords.answer_record(context, field_name, value)))
        return ProvenanceLedger.union_of_ids([ids])

    @staticmethod
    def share_of_energy_sold_record(subject: str, share: float) -> ParameterProvenance:
        """Return the record of the share of the energy sold a subject's per-kWh subsidies are paid on.

        Example: the original unit of a PV array a later stage enlarges from 6 to 10 kWp is ``PV.share_of_energy_sold``
        = 0.6, SIMULATION_OUTPUT; an array sold whole records 1.0.

        Args:
            subject: The cost subject.
            share: `ComponentCostFacts.share_of_energy_sold`, in (0, 1].

        Returns:
            The record, not yet interned.
        """
        return ParameterProvenance(
            parameter=f"{subject}.share_of_energy_sold",
            value=float(share),
            origin=ParameterOrigin.SIMULATION_OUTPUT,
            detail=SubsidyInputRecords.SHARE_OF_ENERGY_SOLD_DETAIL,
            unit="1",
        )

    @staticmethod
    def record_energy_sold(
        ledger: ProvenanceLedger,
        carrier: EnergyCarrier,
        annual_energy_sold_in_kwh: Optional[float],
        fraction: float,
        subject: str,
        share: float,
    ) -> Tuple[int, ...]:
        """Record the energy a per-kWh award is paid on and the subject's share of it, and return the two ids.

        The energy is the installation's annualized sale of the carrier (`SimulatedEnergyRecords.sold`, the record the
        feed-in revenue cites), the share the subject's piece of it. A carrier the installation sells nothing of has
        no energy record; the payment is then 0 and rests on the share alone.

        Args:
            ledger: The evaluation's provenance ledger.
            carrier: The carrier the award pays on.
            annual_energy_sold_in_kwh: The annualized energy sold, in kWh/a, before the share; None if none is sold.
            fraction: The simulated period fraction it was annualized with.
            subject: The cost subject the award belongs to.
            share: The subject's share of the energy sold.

        Returns:
            The ids, ascending.
        """
        ids = [ledger.record(SubsidyInputRecords.share_of_energy_sold_record(subject, share))]
        if annual_energy_sold_in_kwh is not None:
            ids.append(ledger.record(SimulatedEnergyRecords.sold(carrier, annual_energy_sold_in_kwh, fraction)))
        return ProvenanceLedger.union_of_ids([ids])
