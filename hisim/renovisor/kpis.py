"""The ``kpis`` block of ``result.json``: simulated figures and grades, one derived, four constants.

The contract asks for thirteen key performance indicators; HiSim computes three of them, derives a
fourth from the material table, and has no model at all behind the rest (challenge C22). Decision
A12 settled what to do about that: the constants are published with ``provenance: MOCKED`` and are
the *contract's own* examples rather than numbers invented here, so the frontend that asked for the
field gets the value it documented, clearly marked as not a simulation result. Since 2026-09-25
they are held as HiSim's own placeholders (:class:`MockedKpis`), no longer read out of the
superseded contract draft, and the two qualitative ones sit on the contract's shared Rating 1..5.
The comfort grades and summer heat protection are graded from the simulated year on that scale
(:class:`~hisim.renovisor.constants.ComfortGrades`). Decision R8 settled the remaining case: a
field with neither a computation nor a mocked constant is absent from the payload and is listed
under ``result.json["missing"]`` with the reason.

The three simulated figures and where they come from, two of them KPIs by name (decision Q22 fixed the boundaries)::

    energy_demand_in_kilowatt_hour_per_year  <- "Purchased energy consumption for simulated period"
    emissions_in_kg_co2_per_year             <- the lifecycle cost engine (:meth:`_emissions`)
    self_sufficiency_in_percent              <- "Self-sufficiency rate according to solar htw berlin"

The two names are HiSim internals that a later refactor may rename, which is exactly the drift the
bindings table is guarded against, so they are gathered in :class:`KpiSources`. The rate's name is the
constant the KPI preparation itself publishes under; ``tests/renovisor/test_kpis.py`` greps the others
out of ``kpi_preparation.py``: a rename becomes a failing build rather than a field that quietly
disappears from every result.

Two properties of the period matter for every annual figure (requirement A14). A caller may run
one January day, so an annual figure from such a run is the simulated figure divided by the share
of a year it covered -- an extrapolation, published as ``PARTIAL`` with the period stated beside
it. A *rate* is not extrapolated: forty per cent self-sufficiency over a day is forty per cent
over that day, and dividing it by the period fraction would produce a nonsense above a hundred.
"""

import json
import math
from dataclasses import dataclass, field as dataclass_field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.components.building.building import Building
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.kpi_names import ElectricityRateKpiNames
from hisim.contracts.provenance import ParameterProvenance
from hisim.economics.codec import require_schema_version
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import EvaluationMatrix
from hisim.postprocessing.kpi_computation.kpi_address import ALL_KPIS_FILE_NAME, KpiFinder
from hisim.renovisor.constants import ComfortGrades, GradeScale
from hisim.renovisor.economics_only import EconomicsOnly
from hisim.renovisor.emitters import DesignDaySupply
from hisim.renovisor.layers import EnvelopeLayers, LayerCarbon
from hisim.renovisor.provenance import MissingField, Period, ProvenancedValue
from hisim.renovisor.vocabulary import Provenance


class KpiField(str, Enum):
    """The names the payload's ``kpis`` block uses, in HiSim spelling (decision C3).

    They differ from the vendored contract's current spelling -- ``energy_demand_kwh`` there,
    ``energy_demand_in_kilowatt_hour_per_year`` here -- because C3 made HiSim's unit-spelling
    convention the contract's, and the contract PR of step 7 adopts these names. Writing them as
    an enum rather than as string literals means the payload builder, the missing-field list and
    the translation map all address the same field by the same constant.
    """

    ENERGY_DEMAND = "energy_demand_in_kilowatt_hour_per_year"
    EMISSIONS = "emissions_in_kg_co2_per_year"
    SELF_SUFFICIENCY = "self_sufficiency_in_percent"
    EMBODIED_CO2 = "embodied_co2_in_kg"
    ENERGY_LABEL = "energy_label"
    DISRUPTION_DAYS = "disruption_days_by_level"
    INDOOR_AIR_QUALITY = "indoor_air_quality"
    THERMAL_INSULATION_EFFECT = "thermal_insulation_effect"
    SUMMER_HEAT_PROTECTION = "summer_heat_protection"
    COMFORT = "comfort"
    UNDERHEATING = "underheating"
    GENERATOR_REACH = "generator_reach"


class KpiDocument:
    """The run's ``all_kpis.json``, addressed by KPI name rather than by key.

    ``WRITE_KPIS_TO_JSON`` writes a three-level document -- building object, then KPI group, then
    one entry per KPI -- whose innermost key of every component KPI is *qualified with its source
    component*, ``"<name> (<source.name>)"`` (``roadmap/kpi_address_spec.md``). The entries
    themselves always carry their plain ``name``, so that is what this class looks values up by,
    through :class:`~hisim.postprocessing.kpi_computation.kpi_address.KpiFinder`, the one index of
    a KPI collection in the repository.

    A RenoVisor calculation is one dwelling, so a name is expected once in the whole document, and a
    name found twice raises. Some names stand for both the dwelling and each of its components, such
    as ``"PV production"`` of the building and of every array; a reader that means the dwelling's own
    figure says so with ``derived=True``.

    Args:
        document: The parsed ``all_kpis.json``.
    """

    #: The file ``WRITE_KPIS_TO_JSON`` writes into the simulation's result directory.
    FILE_NAME: ClassVar[str] = ALL_KPIS_FILE_NAME

    #: The key every entry carries its plain, unqualified KPI name under.
    NAME_KEY: ClassVar[str] = "name"

    #: The key every entry carries its value under.
    VALUE_KEY: ClassVar[str] = "value"

    #: The key every entry carries its unit under.
    UNIT_KEY: ClassVar[str] = "unit"

    def __init__(self, document: Mapping[str, Any]) -> None:
        """Index the document with the repository's one KPI index, :class:`KpiFinder`.

        The finder refuses a document that is not the collection ``WRITE_KPIS_TO_JSON`` writes --
        a level that is not an object, an entry without a name or a value, a key its entry does
        not address -- rather than skipping it.

        Raises:
            ValueError: If the finder refuses the document.
        """
        self._finder = KpiFinder(document)

    def _entry(self, name: str, *, derived: bool) -> Optional[Mapping[str, Any]]:
        """Return the one entry of the document carrying the KPI name, or ``None`` when none does.

        Args:
            name: The KPI's plain name.
            derived: Whether the dwelling's own figure is meant, the entry without a source component. Entries of
                components may then stand beside it; they never stand in for it.

        Raises:
            ValueError: If several entries could be meant, if they belong to several buildings, or if ``derived`` is asked
                for and only components report the name. The message names every entry.
        """
        found = self._finder.entries(name=name)
        if not found:
            return None
        meant = self._finder.entries(name=name, derived=True) if derived else found
        if len(meant) != 1 or len({address.building for address, _ in found}) > 1:
            addresses = ", ".join(address.dotted for address, _ in found)
            raise ValueError(
                f"all_kpis.json carries {len(found)} KPIs named '{name}' ({addresses}), {len(meant)} of which a RenoVisor "
                "field could read; it reads exactly one of one dwelling, and taking another would publish it as the dwelling's."
            )
        return meant[0][1]

    @classmethod
    def load(cls, results_directory: Path) -> Optional["KpiDocument"]:
        """Read ``all_kpis.json`` out of a run's result directory.

        Args:
            results_directory: The simulation's own output directory.

        Returns:
            The document, or ``None`` when the run wrote none -- which happens when
            ``WRITE_KPIS_TO_JSON`` was not among the options, and makes every KPI field absent
            rather than zero.
        """
        path = results_directory / cls.FILE_NAME
        if not path.is_file():
            return None
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def number(self, name: str, *, derived: bool = False) -> Optional[float]:
        """Return one KPI's value as a number, or ``None`` when it is absent or has no value.

        Args:
            name: The KPI's plain name, e.g. ``"Self-sufficiency rate according to solar htw berlin"``.
            derived: Whether the dwelling's own figure is meant and never one of a component.

        Returns:
            The value, or ``None``.

        Raises:
            ValueError: If not exactly one entry can be meant (:meth:`_entry`), or if the value is not a number.
        """
        entry = self._entry(name, derived=derived)
        value = None if entry is None else entry[self.VALUE_KEY]
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"The KPI '{name}' in {self.FILE_NAME} has the value {value!r}, which is not a number.")
        return float(value)

    def unit(self, name: str, *, derived: bool = False) -> Optional[str]:
        """Return one KPI's unit as the run wrote it, or ``None`` when it is absent or empty.

        Args:
            name: The KPI's plain name.
            derived: Whether the dwelling's own figure is meant and never one of a component.

        Returns:
            The unit, e.g. ``"°C*h"``, or ``None``.

        Raises:
            ValueError: If not exactly one entry can be meant (:meth:`_entry`).
        """
        entry = self._entry(name, derived=derived)
        unit = None if entry is None else entry.get(self.UNIT_KEY)
        return unit if isinstance(unit, str) and unit else None

    def has(self, name: str, *, derived: bool = False) -> bool:
        """Return whether the document carries a KPI of that name; ``derived`` asks for the dwelling's own figure.

        Raises:
            ValueError: If not exactly one entry can be meant, as :meth:`number` and :meth:`unit` do:
                ambiguity is an error wherever it is read.
        """
        return self._entry(name, derived=derived) is not None

    def names(self) -> Tuple[str, ...]:
        """Return every KPI name the document carries, sorted, each once."""
        return tuple(sorted({address.name for address in self._finder.addresses()}))


class KpiSources:
    """Which HiSim KPI each contract field reads, and what its boundary is.

    One table, so that the mapping is a thing a test can check rather than a set of string
    literals scattered through a builder. Every name here either comes from
    :mod:`hisim.contracts.kpi_names` or has to appear verbatim in
    ``hisim/postprocessing/kpi_computation/kpi_preparation.py``; the unit test greps the source
    file for each of the latter, which is the same drift guard the bindings table carries
    (challenge C22).
    """

    #: Delivered energy, summed over carriers by HiSim itself: grid electricity plus grid gas plus
    #: every other heating fuel a meter reported. The boundary is "energy bought" (decision Q22),
    #: which is what this KPI is: ``kpi_preparation.py`` builds it from the three meter KPIs of
    #: :attr:`ENERGY_DEMAND_CARRIER_NAMES`, summing each tag over every meter of that tag, so a
    #: dwelling with an oil meter and a pellet meter is counted once per meter and not once per
    #: fuel. Reading the aggregate rather than re-summing the three is deliberate: the summation
    #: has meter-collision rules this module would otherwise have to copy.
    ENERGY_DEMAND_NAME: ClassVar[str] = "Purchased energy consumption for simulated period"

    #: The three per-carrier meter KPIs the aggregate above is built from, named so the payload's
    #: ``source`` can state the boundary and so the drift test covers them too.
    ENERGY_DEMAND_CARRIER_NAMES: ClassVar[Tuple[str, ...]] = (
        "Total energy from grid",
        "Total gas demand from grid",
        "Total energy consumption",
    )

    #: The two names below are energy and a rate, which no
    #: price or emission factor touches; the operational CO2 comes from the lifecycle cost
    #: engine instead (:class:`LifecycleCo2`), which prices and weighs the run against
    #: ``energy_prices_<country>.json`` for the country the economic parameters name.

    #: The share of the dwelling's electricity that came from its own generation, in per cent
    #: (decision A10: a number, not a grade). A rate, so it is never scaled to a year.
    SELF_SUFFICIENCY_NAME: ClassVar[str] = ElectricityRateKpiNames.SELF_SUFFICIENCY_RATE

    @classmethod
    def annual_names(cls) -> Dict[KpiField, str]:
        """Return the fields that are annual totals, and the KPI each one reads.

        Returns:
            Field -> HiSim KPI name. A value read through this table is divided by the period's
            share of a year and is ``PARTIAL`` whenever that share is not one.
        """
        return {KpiField.ENERGY_DEMAND: cls.ENERGY_DEMAND_NAME}

    @classmethod
    def rate_names(cls) -> Dict[KpiField, str]:
        """Return the fields that are rates, and the KPI each one reads.

        Returns:
            Field -> HiSim KPI name. A value read through this table is published as it stands.
        """
        return {KpiField.SELF_SUFFICIENCY: cls.SELF_SUFFICIENCY_NAME}

    @classmethod
    def all_names(cls) -> Tuple[str, ...]:
        """Return every HiSim KPI name this module depends on, sorted.

        Returns:
            The names the drift test looks for in ``kpi_preparation.py``: the self-sufficiency as the constant of
            :class:`~hisim.contracts.kpi_names.ElectricityRateKpiNames`, every other one as its literal text.
        """
        names = set(cls.annual_names().values()) | set(cls.rate_names().values())
        names |= set(cls.ENERGY_DEMAND_CARRIER_NAMES)
        return tuple(sorted(names))


class ComfortSources:
    """The two Building KPIs the comfort grades read (decision of 2026-09-23, hisim-sska).

    Both are degree-hours of the simulated indoor air temperature, published by the Building
    under names that do not change with its setpoints. The names are the Building's own constants
    rather than a copy of them, so a renamed KPI renames the lookup with it. They are graded by
    :class:`~hisim.renovisor.constants.ComfortGrades`, and only from a full year: the heating
    grade needs the winter and the two summer grades need the summer.
    """

    #: Degree-hours more than 1 K below the house's own heating setpoint, over the simulated period.
    UNDERHEATING_NAME: ClassVar[str] = Building.UNDERHEATING_DEGREE_HOURS_KPI
    #: Degree-hours above 26 °C (DIN 4108-2, region B), over the simulated period.
    OVERHEATING_NAME: ClassVar[str] = Building.OVERHEATING_DEGREE_HOURS_KPI

    #: The unit the ``source`` quotes when ``all_kpis.json`` names none: the Building's own.
    FALLBACK_UNIT: ClassVar[str] = Building.DEGREE_HOURS_UNIT

    #: The decimals the degree-hours are rounded to. The ``source`` shows the rounded value and
    #: the grade is taken from it, so the number a reader sees is the number graded.
    DECIMALS: ClassVar[int] = 1

    #: Why a grade is absent from a run shorter than a year.
    SHORT_RUN_REASON: ClassVar[str] = (
        "the comfort grades need a full simulated year, winter and summer; a shorter run is not graded"
    )

    @classmethod
    def rounded(cls, degree_hours: float) -> float:
        """Return the degree-hours rounded to :attr:`DECIMALS`.

        Args:
            degree_hours: The degree-hours of the simulated year.

        Returns:
            The rounded degree-hours, which is both what the ``source`` shows and what is graded.
        """
        return round(degree_hours, cls.DECIMALS)


class HeatingAdequacySources:
    """The KPIs of the two nested fields the emitter spec adds to the payload, and what each leaf reads.

    ``underheating`` is how cold the room air got in the heating season, the Building's four KPIs of
    ``roadmap/emitters_and_room_temperature_spec.md`` §4.5. ``generator_reach`` is whether the generator could heat the
    emitters: flag (a), the design-day supply the emitters need against the hottest the generator delivers, read
    from the realized record (:class:`~hisim.renovisor.emitters.DesignDaySupply`); (b) the hours the circuit's
    supply stayed below the heating curve and (c) the hours and energy the emitters fell short of the building's
    demand, both heat-distribution KPIs; and (d) the heat pump's backup heating rod, its electricity and its share
    of the heat pump's heat, both over space heating and hot water together (the space-heating share alone is no
    KPI of the heat pump yet). The KPI names are the components' own constants, so a renamed KPI renames the lookup
    with it.
    """

    #: The ``underheating`` leaves -> the Building KPI each reads.
    UNDERHEATING: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "hours_below_threshold_in_hours": Building.HEATING_SEASON_UNDERHEATING_HOURS_KPI,
            "degree_hours_below_threshold_in_kelvin_hours": Building.HEATING_SEASON_UNDERHEATING_DEGREE_HOURS_KPI,
            "minimal_air_temperature_in_celsius": Building.HEATING_SEASON_MINIMAL_AIR_TEMPERATURE_KPI,
            "fifth_percentile_air_temperature_in_celsius": Building.HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE_KPI,
        }
    )

    #: The ``generator_reach`` leaves of flag (a), which the realized record answers.
    REQUIRED_SUPPLY: ClassVar[str] = "design_day_supply_temperature_in_celsius"
    MAXIMAL_SUPPLY: ClassVar[str] = "maximal_supply_temperature_in_celsius"
    CANNOT_REACH: ClassVar[str] = "cannot_reach_design_day_supply"

    #: The ``generator_reach`` leaves of (b), (c) and (d) -> the KPI each reads.
    GENERATOR_REACH_KPIS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "supply_below_heating_curve_in_hours": HeatDistribution.SUPPLY_BELOW_CURVE_HOURS_KPI,
            "emitter_shortfall_in_hours": HeatDistribution.EMITTER_SHORTFALL_HOURS_KPI,
            "emitter_shortfall_in_kilowatt_hour": HeatDistribution.EMITTER_SHORTFALL_ENERGY_KPI,
            "backup_heating_rod_electricity_in_kilowatt_hour": MoreAdvancedHeatPumpHPLib.HEATING_ROD_ELECTRICITY_KPI,
            "backup_heating_rod_share_of_heat_in_percent": MoreAdvancedHeatPumpHPLib.HEATING_ROD_SHARE_OF_HEAT_KPI,
        }
    )

    #: Why flag (a) is absent from a house heated without a water circuit.
    NO_WATER_CIRCUIT_REASON: ClassVar[str] = (
        "the house has no water circuit (direct electric heating), so its emitters need no supply temperature"
    )

    #: Why the reachable supply and the flag are absent for a generator HiSim gives no maximal supply.
    NO_MAXIMAL_SUPPLY_REASON: ClassVar[str] = "the {generator} states no maximal supply temperature"


class MockedKpis:
    """HiSim's placeholders for the three KPIs it has no model for, each with the reason for its value.

    Decision A12 allows a mocked KPI; it does not allow an invented one. Until 2026-09-25 the values
    were read at build time out of the contract's ``openapi.yaml``, the examples the frontend wrote
    for its own fields. HiSim no longer vendors that superseded draft (owner decision 2026-09-25,
    hisim-4p3n), so the values are held here, each still the contract's own example, and each
    published with ``provenance: MOCKED`` and a ``source`` saying it is HiSim's placeholder and
    which bead replaces it::

        MockedKpis.of(KpiField.INDOOR_AIR_QUALITY)   # (3, "HiSim's placeholder, …")

    The field names are HiSim's own (owner decision 2026-09-25): the contract's
    ``disruption_by_level_in_days`` is this payload's ``disruption_days_by_level``.
    """

    #: The decision that allows a mocked value at all, quoted in every mocked source string.
    DECISION: ClassVar[str] = "A12"

    #: The bead that replaces the placeholders by computed values.
    TRACKED: ClassVar[str] = "hisim-kuna"

    # Reason: the contract's own example of the field -- ``Kpis.disruption_by_level_in_days``
    # ``examples[0]`` of openapi.yaml, the same at renovisor-api-contract@4383e21 and @882a8c1:
    # whole days per disruption level, 0 meaning the level does not occur. It describes no package;
    # HiSim has no model of how long a measure disrupts a home.
    DISRUPTION_DAYS_BY_LEVEL: ClassVar[Mapping[str, int]] = MappingProxyType(
        {"none": 6, "minor": 12, "moderate": 5, "major": 0}
    )

    # Reason: the middle of the contract's shared ``Rating`` 1..5 (5 best), which is also that
    # schema's own example (openapi.yaml ``Rating`` ``examples[0]`` at renovisor-api-contract@882a8c1).
    # HiSim models no indoor air, so the one value that claims neither a good nor a bad home is used.
    INDOOR_AIR_QUALITY: ClassVar[int] = 3

    # Reason: as for :attr:`INDOOR_AIR_QUALITY`, the middle of ``Rating`` 1..5 and its own example.
    # A grade of the envelope's improvement is computable (hisim-kuna) and not computed yet.
    THERMAL_INSULATION_EFFECT: ClassVar[int] = 3

    #: What each value is, for the ``source`` a reader sees, by field.
    DESCRIPTIONS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "disruption_days_by_level": "the contract's example of the field, days per disruption level",
            "indoor_air_quality": "the middle of the contract's Rating 1..5 and that schema's example",
            "thermal_insulation_effect": "the middle of the contract's Rating 1..5 and that schema's example",
        }
    )

    @classmethod
    def values(cls) -> Dict[str, Any]:
        """Return every mocked field's value, by field name, as a fresh copy."""
        return {
            "disruption_days_by_level": dict(cls.DISRUPTION_DAYS_BY_LEVEL),
            "indoor_air_quality": cls.INDOOR_AIR_QUALITY,
            "thermal_insulation_effect": cls.THERMAL_INSULATION_EFFECT,
        }

    @classmethod
    def source(cls, field_name: str) -> str:
        """Return the ``source`` one mocked field is published with.

        Args:
            field_name: The field's name in the ``kpis`` block.

        Returns:
            One sentence: HiSim's placeholder, what the value is, the bead and the decision.
        """
        return (
            f"HiSim's placeholder, not computed: {cls.DESCRIPTIONS[field_name]} "
            f"({cls.TRACKED}; {cls.DECISION})"
        )

    @classmethod
    def of(cls, field_name: str) -> Tuple[Any, str]:
        """Return one mocked field's value and its source.

        Args:
            field_name: The field's name in the ``kpis`` block.

        Returns:
            ``(value, source)``, the value a fresh copy the caller may keep.

        Raises:
            KeyError: When the field is not one of the mocked ones.
        """
        return cls.values()[field_name], cls.source(field_name)


@dataclass(frozen=True)
class KpiBlock:
    """The finished ``kpis`` block and the fields that could not be filled.

    Args:
        values: The JSON-ready block, field name -> a provenance object, or -> a map of them for
            the one nested field (``comfort``).
        missing: One entry per contract field this run could not produce, already prefixed with
            ``kpis.``.
        inputs: Field name -> the records of its inputs, in the order of their ids in the ledger they come from: the
            operational CO2's emission factors and energy bought from the cost engine's ledger, the embodied carbon's
            footprints, thicknesses and areas from a ledger of the block's own, since the cost engine never sees
            them. A field without recorded inputs is absent; `result_inputs.ResultInputs` lists them in ``result.json``.
    """

    values: Dict[str, Any]
    missing: Tuple[MissingField, ...]
    inputs: Dict[str, Tuple[ParameterProvenance, ...]] = dataclass_field(default_factory=dict)


class LifecycleCo2:
    """The cost engine's parallel CO2 accounting, read out of one run's result directory.

    The engine runs a mass balance alongside the money: operational carbon per carrier and per
    year from the run's own energy flows, with the emission factors of the country the
    ``EconomicParameters`` named. The payload's operational CO2 comes from here.

    Args:
        block: The ``lifecycle_co2`` object of the perspective the payload reads.
        ledger: The cost engine's provenance ledger of the same perspective, out of ``cost_provenance.json``, whose
            records `OPERATIONAL_IDS` cites.
    """

    #: The engine's primary export, in the run's result directory.
    FILE_NAME: ClassVar[str] = "lifecycle_costs.json"

    #: The perspective the payload reads: the RenoVisor default of step 10 §1 -- the existing
    #: building, subsidies applied where a catalogue says so, cash financing. It is the same
    #: perspective ``economics_result.json`` is written under, so the KPI half and the money half
    #: of a calculation cannot describe different worlds.
    PERSPECTIVE_ID: ClassVar[str] = "brownfield_net"

    #: The keys inside it.
    BLOCK: ClassVar[str] = "lifecycle_co2"
    OPERATIONAL_BY_YEAR: ClassVar[str] = "operational_co2_by_year_in_kg"
    OPERATIONAL_BY_CARRIER: ClassVar[str] = "operational_co2_by_carrier_in_kg"
    FACTORS: ClassVar[str] = "emission_factor_by_carrier_in_kg_per_kwh"
    OPERATIONAL_IDS: ClassVar[str] = "operational_provenance_ids_by_carrier"

    #: The engine's provenance ledgers, one per perspective, beside `FILE_NAME`.
    PROVENANCE_FILE_NAME: ClassVar[str] = "cost_provenance.json"

    #: The index of the first simulated year in the by-year array; index 0 is the investment
    #: year and is always zero.
    FIRST_YEAR: ClassVar[int] = 1

    def __init__(self, block: Mapping[str, Any], ledger: ProvenanceLedger) -> None:
        """Store the parsed ``lifecycle_co2`` object and the ledger its ids resolve in."""
        self._block = dict(block)
        self._ledger = ledger

    @classmethod
    def load(cls, results_directory: Path) -> Optional["LifecycleCo2"]:
        """Read the engine's CO2 accounting out of one run's result directory.

        Args:
            results_directory: The simulation's own output directory.

        Returns:
            The accounting, or ``None`` when the run wrote no lifecycle result -- which is what
            a run without ``COMPUTE_LIFECYCLE_COSTS`` leaves behind, and makes the operational
            CO2 absent with the reason rather than fall back to the German factors.

        Raises:
            CostDataError: If the lifecycle result is damaged or not of the schema version this HiSim reads.
            ValueError: If the run wrote a lifecycle result but no provenance ledger of its perspective, so the
                figure's inputs could not be listed.
        """
        path = results_directory / cls.FILE_NAME
        if not path.is_file():
            return None
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except OSError:
            return None
        except ValueError as error:
            raise CostDataError(
                f"{path} is damaged ({type(error).__name__}: {error}). Run the economic evaluation again."
            ) from error
        require_schema_version(document, expected=EvaluationMatrix.SCHEMA_VERSION, source=str(path))
        perspective = cls._perspective(document)
        if perspective is None:
            return None
        block = perspective.get(cls.BLOCK)
        if not isinstance(block, Mapping):
            return None
        perspective_id = next(key for key, value in document.items() if value is perspective)
        ledgers_path = results_directory / cls.PROVENANCE_FILE_NAME
        ledgers = json.loads(ledgers_path.read_text(encoding="utf-8")) if ledgers_path.is_file() else {}
        if perspective_id not in ledgers:
            raise ValueError(f"{ledgers_path} holds no ledger of the perspective {perspective_id!r} the operational CO2 is read from.")
        return cls(block, ProvenanceLedger.from_json(ledgers[perspective_id]))

    @classmethod
    def _perspective(cls, document: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        """The perspective the operational CO2 is read from: the default one, or any of them.

        The engine evaluates the greenfield perspectives for a run with no existing-asset
        register and the brownfield ones for a run that has one, so no single id is present in
        every document. Falling back to the first perspective the document carries is safe for
        *this* figure and only for this figure: operational CO2 per year is the emission factor
        of a carrier times the kilowatt-hours that crossed the meter, and every perspective of
        one run prices the same meter, so the by-year array is identical in all of them. Nothing
        monetary is read here, and the embodied half of the payload's carbon comes from the
        insulation layers rather than from this file.

        Args:
            document: The parsed ``lifecycle_costs.json``.

        Returns:
            The perspective object, or ``None`` when the document carries none at all.
        """
        preferred = document.get(cls.PERSPECTIVE_ID)
        if isinstance(preferred, Mapping):
            return preferred
        for value in document.values():
            if isinstance(value, Mapping) and isinstance(value.get(cls.BLOCK), Mapping):
                return value
        return None

    def annual_operational_in_kg(self) -> Optional[float]:
        """Return the operational CO2 of one year, in kilograms.

        Returns:
            The first simulated year of the engine's by-year array, which the engine has
            already extrapolated from the simulated period; ``None`` when the array is absent
            or too short.
        """
        series = self._block.get(self.OPERATIONAL_BY_YEAR)
        if not isinstance(series, list) or len(series) <= self.FIRST_YEAR:
            return None
        value = series[self.FIRST_YEAR]
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    def operational_inputs(self) -> Tuple[ParameterProvenance, ...]:
        """Return the records of the operational CO2's inputs: per carrier its emission factor and the energy bought.

        Raises:
            ValueError: If the accounting cites no inputs, as one written before the engine recorded them.
        """
        raw = self._block.get(self.OPERATIONAL_IDS)
        if not isinstance(raw, Mapping):
            raise ValueError(f"{self.FILE_NAME} names no {self.OPERATIONAL_IDS}, so the operational CO2 cannot list its inputs.")
        return tuple(self._ledger.get(record_id) for record_id in ProvenanceLedger.union_of_ids(raw.values()))

    def carriers(self) -> Dict[str, float]:
        """Return the operational CO2 over the whole horizon, per energy carrier."""
        raw = self._block.get(self.OPERATIONAL_BY_CARRIER)
        if not isinstance(raw, Mapping):
            return {}
        return {str(name): float(value) for name, value in raw.items()}

    def factors(self) -> Dict[str, float]:
        """Return the emission factor the engine used for each carrier, in kg CO2 per kWh."""
        raw = self._block.get(self.FACTORS)
        if not isinstance(raw, Mapping):
            return {}
        return {str(name): float(value) for name, value in raw.items()}

    def describe_carriers(self) -> str:
        """Return the carriers and their factors as one phrase for the payload's ``source``.

        Returns:
            E.g. ``"carriers: ELECTRICITY at 0.28 kg/kWh"`` -- the multiplication behind the
            mass, so a reader can check it rather than take it.
        """
        factors = self.factors()
        names = sorted(self.carriers())
        if not names:
            return "the engine names no carrier"
        described = ", ".join(
            f"{name} at {factors[name]:g} kg/kWh" if name in factors else name for name in names
        )
        return f"carriers: {described}"


class KpiBuilder:
    """Builds the ``kpis`` block of one calculation's ``result.json``.

    The builder reads nothing itself beyond what it is handed: the run's KPI document, the period
    it covered, the insulation layers the package added and the material table. That is what lets
    the unit tests drive it with a synthetic KPI document and a two-layer package instead of a
    simulation.

    Args:
        document: The run's ``all_kpis.json``, or ``None`` when it wrote none.
        period: The simulated period, which decides scaling and provenance.
        layers: The package's insulation layers, for the embodied-carbon figure. Each carries
            the material's own CO2 footprint, because the request sends the material's
            properties rather than its id (rule 5 of the contract).
        lifecycle_co2: The cost engine's parallel CO2 accounting, which is where the
            operational carbon comes from; ``None`` when the run wrote none, in which case the
            field is absent with the reason.
        country: The country the dwelling is in, which the economic parameters named and whose
            emission factors the engine therefore used. It appears in the field's ``source``.
        design_day_supply: Flag (a) of the run, read from its realized record; ``None`` when the house
            has no water circuit or the record was not read.
        unread_record_reason: Why the run's realized record was not read
            (:class:`~hisim.renovisor.result.RecordReading`), which is then the reason flag (a) is absent for;
            ``None`` when it was read.
        energy_effect_not_simulated: The measures of the package that change energy use without HiSim simulating it
            (the mapping report's list of that name). Every simulated figure such a measure could change is
            ``PARTIAL`` and its source names the measures: the energy demand, the emissions and the self-sufficiency
            for all of them, the figures of the rooms and their heating for those that act there.
    """

    #: The prefix every missing KPI field carries in ``result.json["missing"]``.
    MISSING_PREFIX: ClassVar[str] = "kpis"

    #: Why there is no energy label. HiSim implements no BER or DEAP procedure, and a letter
    #: derived from a kilowatt-hour figure by some other rule would be a rating nobody issued.
    ENERGY_LABEL_REASON: ClassVar[str] = (
        f"no BER/DEAP procedure in HiSim; no letter is invented ({MockedKpis.DECISION})"
    )

    #: Why there is no embodied-carbon figure when the package adds no insulation. Decision R8
    #: forbids the plausible zero, and a building that was not insulated has no embodied carbon
    #: to report rather than none of it.
    EMBODIED_CO2_ABSENT_REASON: ClassVar[str] = "the package adds no insulation layer (R8)"

    #: When the run writes the self-sufficiency KPI without a value, and the reason the field is then absent for.
    UNDEFINED_RATE_CONDITION: ClassVar[str] = "the run consumed no electricity or has no electricity meter"
    UNDEFINED_RATE_REASON: ClassVar[str] = f"the self-sufficiency is undefined: {UNDEFINED_RATE_CONDITION}"

    #: The mocked fields, each valued with HiSim's placeholder (:class:`MockedKpis`).
    MOCKED_SCALAR_FIELDS: ClassVar[Tuple[KpiField, ...]] = (
        KpiField.DISRUPTION_DAYS,
        KpiField.INDOOR_AIR_QUALITY,
        KpiField.THERMAL_INSULATION_EFFECT,
    )

    #: What a figure's source says of the measures whose effect it leaves out.
    NOT_SIMULATED_CLAUSE: ClassVar[str] = "; leaves out the effect on {what} of {measures}, which HiSim does not simulate"

    def __init__(
        self,
        document: Optional[KpiDocument],
        period: Period,
        layers: EnvelopeLayers,
        lifecycle_co2: Optional["LifecycleCo2"],
        country: str,
        design_day_supply: Optional[DesignDaySupply] = None,
        unread_record_reason: Optional[str] = None,
        energy_effect_not_simulated: Sequence[str] = (),
    ) -> None:
        """Store the inputs; nothing is read until :meth:`build`."""
        self._not_simulated = tuple(energy_effect_not_simulated)
        self._design_day_supply = design_day_supply
        self._unread_record_reason = unread_record_reason
        self._document = document
        self._period = period
        self._layers = layers
        self._lifecycle_co2 = lifecycle_co2
        self._country = country
        self._missing: List[MissingField] = []
        self._inputs: Dict[str, Tuple[ParameterProvenance, ...]] = {}

    def build(self) -> KpiBlock:
        """Return the ``kpis`` block and the fields that could not be filled.

        Returns:
            The :class:`KpiBlock`. Fields appear in the order of :class:`KpiField`, which is the
            order the contract's schema lists them in, so two runs of one request produce the same
            bytes (requirement R10).
        """
        self._missing = []
        self._inputs = {}
        values: Dict[str, Any] = {}
        for field, name in KpiSources.annual_names().items():
            self._put(values, field, self._annual(field, name))
        self._put(values, KpiField.EMISSIONS, self._emissions())
        for field, name in KpiSources.rate_names().items():
            self._put(values, field, self._rate(name))
        self._put(values, KpiField.EMBODIED_CO2, self._embodied_co2())
        values[KpiField.ENERGY_LABEL.value] = ProvenancedValue(
            value=None, provenance=Provenance.MOCKED, source=self.ENERGY_LABEL_REASON
        ).to_json()
        for field in self.MOCKED_SCALAR_FIELDS:
            values[field.value] = self._mocked(field.value)
        self._put(
            values,
            KpiField.SUMMER_HEAT_PROTECTION,
            self._graded(
                KpiField.SUMMER_HEAT_PROTECTION.value,
                ComfortSources.OVERHEATING_NAME,
                ComfortGrades.SUMMER_HEAT_PROTECTION,
            ),
        )
        self._put(values, KpiField.COMFORT, self._comfort())
        self._put(values, KpiField.UNDERHEATING, self._kpi_leaves(KpiField.UNDERHEATING, HeatingAdequacySources.UNDERHEATING))
        self._put(values, KpiField.GENERATOR_REACH, self._generator_reach())
        return KpiBlock(values=values, missing=tuple(self._missing), inputs=dict(self._inputs))

    def _put(self, values: Dict[str, Any], field: KpiField, value: Optional[Dict[str, Any]]) -> None:
        """Write one field into the block, or leave it out when the builder produced nothing.

        A ``None`` here means the field's own builder already recorded why it is absent, so this
        method only has to respect that decision rather than repeat it.

        Args:
            values: The block being assembled.
            field: The field.
            value: Its JSON-ready value, or ``None`` when it is absent.
        """
        if value is not None:
            values[field.value] = value

    def _absent(self, field: KpiField, reason: str) -> None:
        """Record that one field is absent from the payload, with the reason.

        Args:
            field: The field.
            reason: One sentence saying what is missing.
        """
        self._missing.append(MissingField(field=f"{self.MISSING_PREFIX}.{field.value}", reason=reason))

    def _annual(self, field: KpiField, name: str) -> Optional[Dict[str, Any]]:
        """Return one annual total, scaled from the simulated period to a year.

        Args:
            field: The contract field, for the absence record.
            name: The HiSim KPI to read.

        Returns:
            The provenance object, or ``None`` when the KPI is absent from the run.
        """
        value = self._document.number(name, derived=True) if self._document is not None else None
        if value is None:
            self._absent(field, f"the run's {KpiDocument.FILE_NAME} has no KPI '{name}'")
            return None
        fraction = self._period.fraction_of_year
        if fraction <= 0.0:
            self._absent(field, "the simulated period is empty, so no annual figure can be derived from it")
            return None
        source = f"{KpiDocument.FILE_NAME}: '{name}'"
        clause, incomplete = self._energy_effect()
        if field is KpiField.ENERGY_DEMAND:
            source += (
                "; delivered energy bought over every carrier (Q22), summed by HiSim from "
                + ", ".join(f"'{carrier}'" for carrier in KpiSources.ENERGY_DEMAND_CARRIER_NAMES)
            )
        if not self._period.is_full_year():
            source += f"; scaled to a year by 1 / {fraction:.6g}"
        return ProvenancedValue.computed(
            value / fraction,
            source + clause,
            self._period,
            short_run=not self._period.is_full_year(),
            energy_effect_not_simulated=incomplete,
        ).to_json()

    def _energy_effect(self) -> Tuple[str, bool]:
        """Return what an energy figure's source says of the package's unsimulated measures, and whether there is one.

        It holds for the energy demand, the emissions and the self-sufficiency: every such measure changes how much
        energy the home buys, generates or uses itself. Example: ``("; leaves out the effect on energy use of
        hydraulic_balancing, which HiSim does not simulate", True)``, or ``("", False)`` without such a measure.
        """
        return self._left_out("energy use", self._not_simulated)

    def _room_effect(self) -> Tuple[str, bool]:
        """Return the same for a figure of the rooms and their heating: the comfort grades, the underheating, the generator's reach.

        A measure that changes the home's electricity only, such as a car charged at home, is not named there.
        """
        measures = tuple(measure for measure in self._not_simulated if measure not in EconomicsOnly.ELECTRICITY_ONLY)
        return self._left_out("the rooms and their heating", measures)

    @classmethod
    def _left_out(cls, what: str, measures: Sequence[str]) -> Tuple[str, bool]:
        """Return the source clause for the measures whose effect a figure leaves out, and whether there is one."""
        return (cls.NOT_SIMULATED_CLAUSE.format(what=what, measures=", ".join(measures)), True) if measures else ("", False)

    def _rate(self, name: str) -> Optional[Dict[str, Any]]:
        """Return one rate, published as the run computed it.

        Args:
            name: The HiSim KPI to read.

        Returns:
            The provenance object, or ``None`` when the run has no such KPI or gives it no value.
        """
        value = self._document.number(name, derived=True) if self._document is not None else None
        if value is None:
            undefined = self._document is not None and self._document.has(name, derived=True)
            self._absent(
                KpiField.SELF_SUFFICIENCY,
                self.UNDEFINED_RATE_REASON if undefined else f"the run's {KpiDocument.FILE_NAME} has no KPI '{name}'",
            )
            return None
        clause, incomplete = self._energy_effect()
        return ProvenancedValue.computed(
            value,
            f"{KpiDocument.FILE_NAME}: '{name}'; a rate, so it is not scaled to a year{clause}",
            self._period,
            energy_effect_not_simulated=incomplete,
        ).to_json()

    def _emissions(self) -> Optional[Dict[str, Any]]:
        """Return the operational CO2 of one year, from the lifecycle cost engine.

        Decision Q22 defines the figure as operational carbon per year, and the engine is the
        only place in HiSim that computes it with the dwelling's own country factors: it reads
        ``energy_prices_<country>.json`` through the ``EconomicParameters`` the run attached. The
        engine has already extrapolated a part-year run to a year, which is exactly what makes
        such a run ``PARTIAL``: the number is a year of the weather and the occupancy those few
        days happened to contain. An emission factor an AI estimated and nobody checked makes it
        ``PARTIAL`` too, whatever the period; the figure's inputs are the factors and the
        energy bought the engine cites.

        Returns:
            The provenance object, or ``None`` when the run wrote no lifecycle result.
        """
        if self._lifecycle_co2 is None:
            self._absent(
                KpiField.EMISSIONS,
                f"the run wrote no {LifecycleCo2.FILE_NAME}, so the cost engine's operational "
                "CO2 accounting is not there",
            )
            return None
        value = self._lifecycle_co2.annual_operational_in_kg()
        if value is None:
            self._absent(
                KpiField.EMISSIONS,
                f"{LifecycleCo2.FILE_NAME} carries no year-1 operational CO2 under "
                f"'{LifecycleCo2.PERSPECTIVE_ID}'",
            )
            return None
        source = (
            f"{LifecycleCo2.FILE_NAME}: {LifecycleCo2.PERSPECTIVE_ID}."
            f"{LifecycleCo2.BLOCK}.{LifecycleCo2.OPERATIONAL_BY_YEAR}[{LifecycleCo2.FIRST_YEAR}], "
            f"operational CO2 per year (Q22) with the '{self._country}' emission factors the "
            f"cost engine was given; {self._lifecycle_co2.describe_carriers()}"
        )
        if not self._period.is_full_year():
            source += (
                f"; the engine extrapolated it from the simulated period "
                f"({self._period.fraction_of_year:.6g} of a year)"
            )
        inputs = self._lifecycle_co2.operational_inputs()
        self._inputs[KpiField.EMISSIONS.value] = inputs
        clause, incomplete = self._energy_effect()
        return ProvenancedValue.computed(
            value,
            source + clause,
            self._period,
            short_run=not self._period.is_full_year(),
            inputs=inputs,
            energy_effect_not_simulated=incomplete,
        ).to_json()

    def _embodied_co2(self) -> Optional[Dict[str, Any]]:
        """Return the embodied carbon of the package's insulation layers.

        Decision Q22 made embodied carbon a field of its own rather than a term inside the
        operational figure, and the request's own material objects are where it comes from:
        ``co2_footprint_a1_a3_c3_c4_kg_m2`` is an EN 15804+A2 figure per square metre at the
        thickness for U = 0.3, so the product is the footprint, scaled to the installed
        thickness, times the element's area. A
        material whose row states no footprint, or not the thickness it holds for, or a layer whose element area
        neither the realized record nor the request states, makes the whole field absent -- a
        partial sum over some of a building's insulation would read as the whole building's
        carbon.

        Returns:
            The provenance object, or ``None`` when the field is absent.
        """
        if self._layers.is_empty():
            self._absent(KpiField.EMBODIED_CO2, self.EMBODIED_CO2_ABSENT_REASON)
            return None
        unresolved = self._layers.unresolved()
        if unresolved:
            self._absent(
                KpiField.EMBODIED_CO2,
                "no element area for " + ", ".join(layer.describe() for layer in unresolved),
            )
            return None
        without = self._layers.without_footprint()
        if without:
            self._absent(
                KpiField.EMBODIED_CO2,
                "the contract's material table states no co2_footprint_a1_a3_c3_c4_kg_m2, or not the thickness_for_u_0_3_cm it holds for, for "
                + ", ".join(layer.describe() for layer in without),
            )
            return None
        total = self._layers.total_embodied_co2_in_kg()
        if total is None:
            self._absent(KpiField.EMBODIED_CO2, "the package's embodied carbon is incomplete")
            return None
        ledger = ProvenanceLedger()
        inputs = tuple(ledger.get(record_id) for record_id in self._layers.record_embodied_co2_inputs(ledger))
        self._inputs[KpiField.EMBODIED_CO2.value] = inputs
        source = (
            "the request's own material properties, co2_footprint_a1_a3_c3_c4_kg_m2 x installed thickness / thickness_for_u_0_3_cm x element area"
            f", for {LayerCarbon.MATERIAL_ONLY}: "
        ) + self._layers.describe_terms()
        return ProvenancedValue.computed(total, source, inputs=inputs).to_json()

    def _mocked(self, field_name: str) -> Dict[str, Any]:
        """Return one mocked field, valued with HiSim's placeholder.

        Args:
            field_name: The field's name in the ``kpis`` block.

        Returns:
            The provenance object, ``MOCKED``, with the source naming the placeholder's reason.
        """
        value, source = MockedKpis.of(field_name)
        return ProvenancedValue(value=value, provenance=Provenance.MOCKED, source=source).to_json()

    def _graded(self, path: str, name: str, scale: GradeScale[Any]) -> Optional[Dict[str, Any]]:
        """Return one comfort grade of a full simulated year, or record why there is none.

        A full-year period is graded unscaled, unlike the annual energies (:meth:`_annual`), which
        are divided by the period's fraction of a year. The grade limits are for a year, and a
        period :meth:`Period.is_full_year` admits (within one per cent) is that year: dividing a
        calendar year of 365 days by its fraction of 365.25 would only push a value on a limit
        into the worse grade.

        Args:
            path: The field's path inside ``kpis``, e.g. ``comfort.heating``, for the absence
                record.
            name: The Building KPI of degree-hours to grade (:class:`ComfortSources`).
            scale: The grade scale from :class:`ComfortGrades`.

        Returns:
            The provenance object, or ``None`` when the run is shorter than a year, lacks the KPI
            or carries a non-finite value for it.
        """
        field = f"{self.MISSING_PREFIX}.{path}"
        if not self._period.is_full_year():
            self._missing.append(MissingField(field=field, reason=ComfortSources.SHORT_RUN_REASON))
            return None
        degree_hours = self._document.number(name) if self._document is not None else None
        if degree_hours is None:
            self._missing.append(
                MissingField(field=field, reason=f"the run's {KpiDocument.FILE_NAME} has no KPI '{name}'")
            )
            return None
        if not math.isfinite(degree_hours):
            self._missing.append(
                MissingField(
                    field=field,
                    reason=f"the run's {KpiDocument.FILE_NAME} has a non-finite '{name}' = {degree_hours!r}",
                )
            )
            return None
        rounded = ComfortSources.rounded(degree_hours)
        unit = (self._document.unit(name) if self._document is not None else None) or ComfortSources.FALLBACK_UNIT
        decimals = ComfortSources.DECIMALS
        clause, incomplete = self._room_effect()
        return ProvenancedValue.computed(
            scale.grade(rounded),
            f"{KpiDocument.FILE_NAME}: '{name}' = {rounded:.{decimals}f} {unit} over the simulated "
            f"year; Rating 5..1, 5 the best: {scale.describe()} (hisim-sska, TO BE REVIEWED){clause}",
            self._period,
            energy_effect_not_simulated=incomplete,
        ).to_json()

    def _comfort(self) -> Optional[Dict[str, Any]]:
        """Return the nested ``comfort`` object: a heating and a summer grade of the simulated year.

        Both are integers on the contract's ``Rating`` 1..5, 5 the best; ``cooling`` is graded on
        the very scale ``summer_heat_protection`` is, so the two always agree.

        Returns:
            ``{"heating": {...}, "cooling": {...}}`` with the leaves that could be graded, or
            ``None`` when neither could.
        """
        leaves: Dict[str, Any] = {}
        for leaf, name, scale in (
            ("heating", ComfortSources.UNDERHEATING_NAME, ComfortGrades.HEATING),
            ("cooling", ComfortSources.OVERHEATING_NAME, ComfortGrades.SUMMER),
        ):
            value = self._graded(f"{KpiField.COMFORT.value}.{leaf}", name, scale)
            if value is not None:
                leaves[leaf] = value
        return leaves or None

    def _kpi_leaves(self, field: KpiField, sources: Mapping[str, str]) -> Optional[Dict[str, Any]]:
        """Return the leaves of one nested field, each a KPI of the run published as it stands, over the period.

        A leaf whose KPI the run's ``all_kpis.json`` does not carry, or carries without a number, is left out and
        listed under ``missing`` as ``kpis.<field>.<leaf>``. The values are the period's own (hours, energies, the
        lowest temperature), never scaled to a year.

        Args:
            field: The nested field.
            sources: Its leaves -> the KPI each reads.

        Returns:
            The leaves that could be read, or ``None`` when none could.
        """
        leaves: Dict[str, Any] = {}
        clause, incomplete = self._room_effect()
        for leaf, name in sources.items():
            value = self._document.number(name) if self._document is not None else None
            if value is None:
                self._missing.append(
                    MissingField(
                        field=f"{self.MISSING_PREFIX}.{field.value}.{leaf}",
                        reason=f"the run's {KpiDocument.FILE_NAME} has no KPI '{name}'",
                    )
                )
                continue
            leaves[leaf] = ProvenancedValue.computed(
                value,
                f"{KpiDocument.FILE_NAME}: '{name}', over the simulated period{clause}",
                self._period,
                energy_effect_not_simulated=incomplete,
            ).to_json()
        return leaves or None

    def _generator_reach(self) -> Optional[Dict[str, Any]]:
        """Return the nested ``generator_reach`` object: flag (a) and the KPIs (b), (c) and (d) of the emitter spec.

        Flag (a) compares the supply the emitters need on the design day with the hottest supply the generator
        delivers there (:class:`~hisim.renovisor.emitters.DesignDaySupply`); the run has gone ahead either way
        (owner decision D6). Its three leaves are absent, with the reason, for a house without a water circuit or
        a run whose realized record was not read (the reason says why), and the reach and the flag for a generator
        with no stated maximal supply.

        Returns:
            The leaves that could be filled, or ``None`` when none could.
        """
        field = KpiField.GENERATOR_REACH
        leaves: Dict[str, Any] = {}
        flag_leaves = (
            HeatingAdequacySources.REQUIRED_SUPPLY,
            HeatingAdequacySources.MAXIMAL_SUPPLY,
            HeatingAdequacySources.CANNOT_REACH,
        )
        supply = self._design_day_supply
        if supply is None:
            reason = (
                HeatingAdequacySources.NO_WATER_CIRCUIT_REASON
                if self._unread_record_reason is None
                else self._unread_record_reason
            )
            for leaf in flag_leaves:
                self._missing.append(MissingField(field=f"{self.MISSING_PREFIX}.{field.value}.{leaf}", reason=reason))
        else:
            clause, incomplete = self._room_effect()
            leaves[HeatingAdequacySources.REQUIRED_SUPPLY] = ProvenancedValue.computed(
                supply.required_supply_temperature_in_celsius, supply.source + clause, energy_effect_not_simulated=incomplete
            ).to_json()
            cannot_reach = supply.cannot_reach()
            if supply.maximal_supply_temperature_in_celsius is None or cannot_reach is None:
                reason = HeatingAdequacySources.NO_MAXIMAL_SUPPLY_REASON.format(generator=supply.generator)
                for leaf in flag_leaves[1:]:
                    self._missing.append(
                        MissingField(field=f"{self.MISSING_PREFIX}.{field.value}.{leaf}", reason=reason)
                    )
            else:
                leaves[HeatingAdequacySources.MAXIMAL_SUPPLY] = ProvenancedValue(
                    value=supply.maximal_supply_temperature_in_celsius,
                    provenance=Provenance.SIMULATED,
                    source=supply.source,
                ).to_json()
                leaves[HeatingAdequacySources.CANNOT_REACH] = ProvenancedValue.computed(
                    cannot_reach,
                    f"{HeatingAdequacySources.REQUIRED_SUPPLY} > {HeatingAdequacySources.MAXIMAL_SUPPLY}; the run "
                    f"went ahead either way (emitter spec D6){clause}",
                    energy_effect_not_simulated=incomplete,
                ).to_json()
        leaves.update(self._kpi_leaves(field, HeatingAdequacySources.GENERATOR_REACH_KPIS) or {})
        return leaves or None


@dataclass(frozen=True)
class PayloadFieldRow:
    """One field ``result.json`` can carry: where its number comes from and what it will be.

    Two readers need this before the first real payload exists. The translation map is generated
    offline, with no simulation and therefore no ``result.json`` to show, and the capability
    document's ``results`` section is the same statement served to the frontend over
    ``GET /measures``: every field the payload can carry, the source its number is read from, and
    whether that number will be a simulation result, a constant, a partly-estimated figure, or
    nothing at all. Both are generated from these rows rather than from a second hand-kept list,
    so a field added to the payload without a row here is a failing build.

    A row says one of two things. Either the field is published, and then it carries the
    provenance it is published with and the conditions that change it; or it is never published,
    and then it carries the sentence ``result.json["missing"]`` states instead. A field that is
    published *sometimes* carries both: its provenance, and the reason and the condition of its
    absence, as embodied carbon does.

    Args:
        block: Which block of ``result.json`` the field sits in -- ``kpis`` or ``costs``, the
            same prefix its ``missing`` entry carries.
        field: The field's name inside that block.
        source: Where its value comes from, in one phrase; empty for a field that is never
            published and therefore has no source to name.
        provenance: The provenance it is published with, or ``None`` when no run fills it in.
        conditions: The circumstances that change the published provenance, one sentence each.
        reason: The sentence ``result.json["missing"]`` usually carries when the field is absent, or
            ``None`` when it never is. A field whose KPI is not in the run's file names that KPI instead.
        when: When the field is absent, in one phrase, or ``None`` when it never is.
    """

    #: The word the ``provenance`` key carries for a field no run publishes.
    ABSENT: ClassVar[str] = "absent"

    #: What joins the provenance and its conditions in :meth:`describe`.
    DESCRIPTION_SEPARATOR: ClassVar[str] = "; "

    block: str
    field: str
    source: str
    provenance: Optional[Provenance] = None
    conditions: Tuple[str, ...] = ()
    reason: Optional[str] = None
    when: Optional[str] = None

    def path(self) -> str:
        """Return the field's dotted path in the payload, e.g. ``kpis.energy_label``."""
        return f"{self.block}.{self.field}"

    def published(self) -> str:
        """Return the provenance word: one of the three, or :attr:`ABSENT`."""
        return self.provenance.value if self.provenance is not None else self.ABSENT

    def describe(self) -> str:
        """Return the provenance with its conditions as one phrase, for a page a person reads.

        Returns:
            The provenance word, then every condition and, when the field can be absent, the
            circumstance it is absent under, joined by :attr:`DESCRIPTION_SEPARATOR`.
        """
        parts = [self.published(), *self.conditions]
        if self.when is not None:
            parts.append(self.when)
        return self.DESCRIPTION_SEPARATOR.join(parts)

    def to_json(self) -> Dict[str, Any]:
        """Return one entry of the capability document's ``results`` section.

        Returns:
            ``{"field", "provenance"}`` always, plus ``"source"``, ``"conditions"``, ``"reason"``
            and ``"when"`` where this row has them. The shape is the one
            shared ``measure-capabilities.openapi.yaml`` declares as ``ResultField``.
        """
        entry: Dict[str, Any] = {"field": self.path(), "provenance": self.published()}
        if self.source:
            entry["source"] = self.source
        if self.conditions:
            entry["conditions"] = list(self.conditions)
        if self.reason is not None:
            entry["reason"] = self.reason
        if self.when is not None:
            entry["when"] = self.when
        return entry


class KpiSchema:
    """The published shape of the ``kpis`` block, without running anything.

    The rows restate, in one phrase each, what :class:`KpiBuilder` does -- deliberately, because
    the audience is a frontend developer reading a page or a JSON document rather than a Python
    method. Every phrase is built from :class:`KpiSources` and from the builder's own reason
    constants, so the two cannot drift apart silently, and the unit test asserts that every
    :class:`KpiField` has a row.
    """

    #: Which block of ``result.json`` these rows describe; the prefix their ``missing`` entries
    #: carry, so the two documents address one field by one path.
    BLOCK: ClassVar[str] = KpiBuilder.MISSING_PREFIX

    #: What an annual figure does when the run is shorter than a year, which is every run of the
    #: one-day pair the examples use.
    SCALED_CONDITION: ClassVar[str] = (
        "PARTIAL when the period is shorter than a year, and the annual figure is scaled from it"
    )

    #: When a figure computed from cost-database values is PARTIAL whatever the period: the Irish
    #: emission factors, for one, are AI estimates nobody has checked yet.
    UNREVIEWED_CONDITION: ClassVar[str] = "PARTIAL when an input is a cost-database value an AI estimated and nobody checked"

    #: When an energy figure is PARTIAL whatever the period, and when a figure of the rooms and their heating is.
    ENERGY_EFFECT_CONDITION: ClassVar[str] = (
        "PARTIAL when the package carries out a measure that changes energy use without HiSim simulating it; the source names it"
    )
    ROOM_EFFECT_CONDITION: ClassVar[str] = (
        "PARTIAL when the package carries out a measure that changes the rooms or their heating without HiSim simulating it; the "
        "source names it"
    )

    #: When the embodied-carbon figure is absent instead of published. A partial sum over some of
    #: a building's insulation would read as the whole building's carbon, so it is all or nothing.
    EMBODIED_CO2_WHEN: ClassVar[str] = (
        "absent when the package insulates nothing, or when a layer's element area or its "
        "material's CO2 footprint, or the thickness that footprint holds for, is unknown"
    )

    #: When the comfort grades are absent: they need a whole year, winter and summer, and a finite
    #: sum of degree-hours to grade.
    COMFORT_WHEN: ClassVar[str] = (
        "absent when the period is shorter than a full year, or when the run's all_kpis.json lacks "
        "the degree-hours KPI or carries a non-finite value for it"
    )

    #: When a leaf of a nested KPI field is absent: its KPI is not in the run's document.
    KPI_LEAF_WHEN: ClassVar[str] = "a leaf is absent when the run's all_kpis.json lacks its KPI"

    #: When the leaves of ``generator_reach`` are absent.
    GENERATOR_REACH_WHEN: ClassVar[str] = (
        "flag (a), the supply below the curve and the emitter shortfall are absent for a house without a water "
        "circuit (direct electric heating); flag (a) also when the run's realized record does not load, with the "
        "loader's error as the reason; the reach and the flag for a generator with no stated maximal supply "
        "(district heating); the backup rod's leaves for a generator that is not a heat pump"
    )

    #: When the self-sufficiency is absent.
    SELF_SUFFICIENCY_WHEN: ClassVar[str] = (
        f"absent when {KpiBuilder.UNDEFINED_RATE_CONDITION}, or when the run's all_kpis.json lacks the KPI"
    )

    #: The energy label's one condition: the field exists and its value is always null.
    ENERGY_LABEL_CONDITION: ClassVar[str] = "the value is always null; no letter is invented"

    @classmethod
    def rows(cls) -> Tuple[PayloadFieldRow, ...]:
        """Return one row per field of the ``kpis`` block, in payload order."""
        return (
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.ENERGY_DEMAND.value,
                f"all_kpis.json '{KpiSources.ENERGY_DEMAND_NAME}' (energy bought, Q22)",
                Provenance.SIMULATED,
                conditions=(cls.SCALED_CONDITION, cls.ENERGY_EFFECT_CONDITION),
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.EMISSIONS.value,
                f"{LifecycleCo2.FILE_NAME} {LifecycleCo2.PERSPECTIVE_ID}.{LifecycleCo2.BLOCK} "
                "(operational CO2 per year, the cost engine's own country factors, Q22)",
                Provenance.SIMULATED,
                conditions=(cls.SCALED_CONDITION, cls.UNREVIEWED_CONDITION, cls.ENERGY_EFFECT_CONDITION),
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.SELF_SUFFICIENCY.value,
                f"all_kpis.json '{KpiSources.SELF_SUFFICIENCY_NAME}' (a rate, never scaled)",
                Provenance.SIMULATED,
                reason=KpiBuilder.UNDEFINED_RATE_REASON,
                when=cls.SELF_SUFFICIENCY_WHEN,
                conditions=(cls.ENERGY_EFFECT_CONDITION,),
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.EMBODIED_CO2.value,
                "the request material's co2_footprint_a1_a3_c3_c4_kg_m2 at the installed thickness x element area, for "
                f"{LayerCarbon.MATERIAL_ONLY}",
                Provenance.SIMULATED,
                reason=KpiBuilder.EMBODIED_CO2_ABSENT_REASON,
                when=cls.EMBODIED_CO2_WHEN,
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.ENERGY_LABEL.value,
                KpiBuilder.ENERGY_LABEL_REASON,
                Provenance.MOCKED,
                conditions=(cls.ENERGY_LABEL_CONDITION,),
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.DISRUPTION_DAYS.value,
                MockedKpis.source(KpiField.DISRUPTION_DAYS.value),
                Provenance.MOCKED,
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.INDOOR_AIR_QUALITY.value,
                MockedKpis.source(KpiField.INDOOR_AIR_QUALITY.value),
                Provenance.MOCKED,
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.THERMAL_INSULATION_EFFECT.value,
                MockedKpis.source(KpiField.THERMAL_INSULATION_EFFECT.value),
                Provenance.MOCKED,
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.SUMMER_HEAT_PROTECTION.value,
                f"all_kpis.json '{ComfortSources.OVERHEATING_NAME}' over the simulated year, graded 5..1: "
                + ComfortGrades.SUMMER_HEAT_PROTECTION.describe(),
                Provenance.SIMULATED,
                reason=ComfortSources.SHORT_RUN_REASON,
                when=cls.COMFORT_WHEN,
                conditions=(cls.ROOM_EFFECT_CONDITION,),
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.COMFORT.value,
                f"heating: all_kpis.json '{ComfortSources.UNDERHEATING_NAME}' over the simulated year, "
                "graded 5..1: "
                + ComfortGrades.HEATING.describe()
                + f"; cooling: '{ComfortSources.OVERHEATING_NAME}' over the simulated year, graded 5..1 on "
                "summer_heat_protection's own scale: "
                + ComfortGrades.SUMMER.describe(),
                Provenance.SIMULATED,
                reason=ComfortSources.SHORT_RUN_REASON,
                when=cls.COMFORT_WHEN,
                conditions=(cls.ROOM_EFFECT_CONDITION,),
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.UNDERHEATING.value,
                "; ".join(
                    f"{leaf}: all_kpis.json '{name}'" for leaf, name in HeatingAdequacySources.UNDERHEATING.items()
                )
                + "; over the simulated period's heating season",
                Provenance.SIMULATED,
                reason="the run's all_kpis.json has no KPI of that leaf",
                when=cls.KPI_LEAF_WHEN,
                conditions=(cls.ROOM_EFFECT_CONDITION,),
            ),
            PayloadFieldRow(
                cls.BLOCK,
                KpiField.GENERATOR_REACH.value,
                f"{HeatingAdequacySources.REQUIRED_SUPPLY}, {HeatingAdequacySources.MAXIMAL_SUPPLY} and "
                f"{HeatingAdequacySources.CANNOT_REACH}: realized.energy_system.yaml, the heating curve's supply on the "
                "design day against the heat pump's maximal_space_heating_supply_temperature_in_celsius or the "
                "boiler's maximal_flow_temperature_in_celsius (flag (a) of the emitter spec); "
                + "; ".join(
                    f"{leaf}: all_kpis.json '{name}'"
                    for leaf, name in HeatingAdequacySources.GENERATOR_REACH_KPIS.items()
                ),
                Provenance.SIMULATED,
                reason=HeatingAdequacySources.NO_WATER_CIRCUIT_REASON,
                when=cls.GENERATOR_REACH_WHEN,
                conditions=(cls.ROOM_EFFECT_CONDITION,),
            ),
        )
