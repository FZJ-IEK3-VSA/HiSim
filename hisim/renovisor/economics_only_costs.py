"""The cost subject of every economics-only measure: what is bought, how much of it, and whether it is ever bought again.

An economics-only measure (:mod:`hisim.renovisor.economics_only`) writes no simulation component, so the lifecycle
economics is the only place it appears. This module turns each such measure the package acts on into cost subjects
the engine prices (`SubjectCostFacts`, the subject named by the measure id), and the building parts it renews into
entries of the existing-asset register. Bead hisim-economics-only-cost-facts-x4n6.

Each measure states three things in :attr:`EconomicsOnlyCosts.COSTS`, none of them by default:

- **what is bought**: one asset class, or one per value of the option that chooses it (a roof covering by its
  ``type_of_system``), plus the add-ons an option switches on (a reflective paint on the roof);
- **its size basis** (:class:`SizeBasis`): an element's area in m2, an area the occurrence states, a rated power in
  kW, a number of units, or one flat job;
- **its renewal rule** (:class:`Renewal`): a building part every house has enters the register, so the engine renews
  it like for like and credits the renewal the building would have paid anyway; a new addition is renewed at the end
  of its life without a counterpart; an assessment is bought once and never again.

The price is the request's per-m2 band (``package.measures[i].cost``) for an area-sized measure that carries one,
over the area, as for the envelope measures; every other price, and every service life, maintenance rate and
embodied-CO2 figure, is the cost database's row for the class. A class the database has no row for in the request's
country leaves the subject unpriced, with a note naming the missing row: its investment is unknown, not zero.

While ``not_implemented_yet.yaml`` lists a measure at measure level, no stage acts on it and nothing here runs for it,
so no existing calculation changes until the measure leaves the list together with its cost rows.
"""

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

from hisim.economics.calculators.context_resolution import ContextResolutionConstants
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ComponentCostFacts, ExistingAsset, InstallationYearOrigin
from hisim.economics.provenance import StatedProvenance
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.constants import AnywayShareByPlacement
from hisim.renovisor.cost_origins import RequestCostBand, RequestCostOrigins
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.layers import SimulatedEnvelope, positive_number
from hisim.renovisor.report import MappingReport
from hisim.renovisor.request import Measure, Request
from hisim.renovisor.vocabulary import RoofShape, ThermalElement
from hisim.renovisor.whitelist import TranslatorError


class SizeBasis(str, Enum):
    """How large one bought part is, and in which unit the cost row prices it.

    ``ELEMENT_AREA`` -- the area of one envelope element as the Building simulates it, in m2: the facade for a facade
    render. ``STATED_AREA`` -- the area option the occurrence states, in m2, else the element's area: the shaded
    window area. ``ROOF_COVERING_AREA`` -- the roof element's area, divided by the cosine of the roof pitch when that
    element is the ceiling under an unheated attic. ``FLOOR_AREA`` -- the conditioned floor area, in m2.
    ``PERIMETER_AREA`` -- the ground floor's perimeter times the height of the insulated strip, in m2. ``CAPACITY`` --
    a rated power the occurrence states, in kW. ``ONE_UNIT`` -- one unit, priced per unit: a consumer unit, a
    chimney. ``CARS_CHARGED_AT_HOME`` -- one unit per electric car the occurrence charges at home beyond those the household
    already charges there. ``FLAT`` -- one job, priced as a whole: an assessment.
    """

    ELEMENT_AREA = "element_area"
    STATED_AREA = "stated_area"
    ROOF_COVERING_AREA = "roof_covering_area"
    FLOOR_AREA = "floor_area"
    PERIMETER_AREA = "perimeter_area"
    CAPACITY = "capacity"
    ONE_UNIT = "one_unit"
    CARS_CHARGED_AT_HOME = "cars_charged_at_home"
    FLAT = "flat"


class Renewal(str, Enum):
    """Whether a bought part replaces one the house has, and whether it is ever bought again.

    ``REGISTER`` -- it renews a part every house has (a facade finish, a roof covering, a consumer unit): the part
    enters the existing-asset register, dated by the inventory's ``installation_year`` or else at mid-life, so the
    engine renews it like for like and credits the anyway cost. ``REGISTER_WHEN_PRESENT`` -- as ``REGISTER`` when the
    inventory states the part (a ventilation system the house has), else as ``NEW``. ``NEW`` -- a new addition without
    a counterpart in the house: bought in year 0 and renewed at the end of its service life. ``ONE_OFF`` -- bought once
    and never again, with no residual value (`ComponentCostFacts.one_off`): an assessment, a chimney removal.
    """

    REGISTER = "register"
    REGISTER_WHEN_PRESENT = "register_when_present"
    NEW = "new"
    ONE_OFF = "one_off"


@dataclass(frozen=True)
class ClassChoice:
    """Which asset class a part is bought as, chosen by one option of the occurrence.

    Example: ``ClassChoice("extent", {"complete": CHIMNEY_REMOVAL_COMPLETE, "internal": CHIMNEY_REMOVAL_INTERNAL},
    CHIMNEY_REMOVAL_COMPLETE)`` buys an internal removal for ``extent: internal``. An occurrence that states no value
    takes the value of the part the house has, which a like-for-like renewal keeps, else *default*, and the mapping
    report calls the choice approximated.

    Args:
        option: The option that chooses the class, or None for a part of one class.
        by_value: Option value -> asset class; empty when *option* is None.
        default: The class when nothing states a value, or the only class.
    """

    option: Optional[str]
    by_value: Mapping[Any, ComponentType]
    default: ComponentType

    def classes(self) -> List[ComponentType]:
        """Return every class the choice can make, the default first; a new one of any of them renews the part."""
        return [self.default, *(value for value in self.by_value.values() if value is not self.default)]


@dataclass(frozen=True)
class CostPart:
    """One thing an economics-only measure buys.

    Example: ``roof_covering`` buys its covering (no suffix, subject ``roof_covering``) and, when ``reflective_paint``
    is true, a paint (suffix ``reflective_paint``, subject ``roof_covering.reflective_paint``).

    Args:
        choice: The asset class.
        size: The size basis.
        renewal: The renewal rule.
        suffix: None for the measure's main part, whose subject is the measure id; else the add-on's name.
        when: The option that must be true for the part to be bought; None for a part always bought.
        element: The element an area basis reads; None for a basis that reads none.
        option: The option a ``STATED_AREA`` or ``CAPACITY`` basis reads; None otherwise.
    """

    choice: ClassChoice
    size: SizeBasis
    renewal: Renewal
    suffix: Optional[str] = None
    when: Optional[str] = None
    element: Optional[ThermalElement] = None
    option: Optional[str] = None

    def subject(self, measure_id: str) -> str:
        """Return the part's subject: the measure id, or ``<measure id>.<suffix>`` for an add-on."""
        return measure_id if self.suffix is None else f"{measure_id}.{self.suffix}"


@dataclass(frozen=True)
class MeasureCost:
    """What one economics-only measure buys.

    Args:
        parts: The parts, the main part first; empty for a measure that buys nothing.
        nothing_bought: The note of a measure none of whose parts applies, which then costs nothing; None when such an
            occurrence is unpriced instead, because its size is unknown rather than zero.
        scope: What the price covers, beyond the class's display name, for every subject of the measure; None when
            the name says it all.
    """

    parts: Tuple[CostPart, ...]
    nothing_bought: Optional[str] = None
    scope: Optional[str] = None


@dataclass
class SizedPart:
    """One part's size, with where it came from and why the part is unpriced, if it is.

    Attributes:
        size: The size in *size_unit*.
        size_unit: The unit the cost row prices the class in.
        count: How many units.
        size_statement: Where the size came from.
        notes: Why the part is unpriced, or what its row lacks; empty for a part fully priced.
    """

    size: float
    size_unit: Units
    count: int
    size_statement: StatedProvenance
    notes: List[str] = field(default_factory=list)


class EconomicsOnlyCosts:
    """The cost subjects and register entries of the economics-only measures one stage acts on."""

    #: The roof pitch, in degrees, of a pitched roof over an unheated attic: the tilt the translator gives a
    #: photovoltaic array on a pitched roof (calculation-request.md §3.4), so the two agree about one roof.
    ROOF_PITCH_IN_DEGREE: ClassVar[float] = 30.0
    #: The height of the insulated strip around the ground floor, in metres: about 0.7 m below ground, to below the
    #: frost line, and 0.3 m of plinth above it. Proposed for owner confirmation (bead x4n6).
    PERIMETER_STRIP_HEIGHT_IN_M: ClassVar[float] = 1.0
    #: The ground floor's perimeter per square root of its area: 4 for a square footprint, the shortest perimeter a
    #: floor of that area can have. Proposed for owner confirmation (bead x4n6).
    PERIMETER_PER_ROOT_AREA: ClassVar[float] = 4.0
    #: The drivetrain and the charging locations of a car that needs a home charger (owner, 2026-12-21).
    ELECTRIC_DRIVETRAIN: ClassVar[str] = "electric"
    HOME_CHARGING: ClassVar[Tuple[str, ...]] = ("home", "mixed")
    #: The inventory's attic value that makes the roof element the ceiling under a cold roof space.
    UNHEATED_ATTIC: ClassVar[str] = "unconditioned"
    #: The request path of that value.
    ATTIC_PATH: ClassVar[str] = f"{InventoryPaths.GENERAL}.attic"

    #: The note of a part whose class the cost database has no row for in the request's country.
    NO_ROW_NOTE: ClassVar[str] = (
        "HiSim's cost database has no row for {asset_class} in {country} yet, so the subject is in the economics with "
        "an investment of zero and flagged unpriced: its cost and embodied CO2 are unknown, not zero, and are left out "
        "of every total, and its service life is the engine's fallback of {life:g} years"
    )
    #: The note of a part whose size the request leaves unstated.
    UNSIZED_NOTE: ClassVar[str] = (
        "the request states no {what}, so the part cannot be sized and is unpriced; it is booked as one unit"
    )
    #: The note of a part the house has that the register holds no entry for, because the database cannot price it.
    UNREGISTERED_NOTE: ClassVar[str] = (
        "the part it renews ({asset_class}) has no row in HiSim's cost database for {country}, so it is not in the "
        "existing-asset register: the renewal is booked as a new purchase, without the anyway-cost credit"
    )
    #: The note of a choice nothing states, which the mapping report calls approximated.
    DEFAULT_CLASS_NOTE: ClassVar[str] = (
        "neither the measure nor the part the house has states {option}, so the part is priced as {asset_class}"
    )
    #: The note of a measure whose parts all depend on options none of which the occurrence states.
    UNSTATED_PARTS_NOTE: ClassVar[str] = (
        "the occurrence states none of the options that say what it buys ({options}), so it is unpriced"
    )

    #: The finishes of a facade, each one of four classes (catalogue ``facade_surface.finish``).
    FACADE_FINISHES: ClassVar[Dict[str, ComponentType]] = {
        "render_full_height": ComponentType.FACADE_RENDER,
        "render_above_facing_masonry": ComponentType.FACADE_RENDER,
        "impervious_cladding_full_height": ComponentType.FACADE_IMPERVIOUS_CLADDING,
        "impervious_cladding_above_facing_masonry": ComponentType.FACADE_IMPERVIOUS_CLADDING,
        "facing_masonry_tooled_flush_joints": ComponentType.FACADE_FACING_MASONRY,
        "facing_masonry_recessed_joints": ComponentType.FACADE_FACING_MASONRY,
        "facing_masonry_flush_sills_and_copings": ComponentType.FACADE_FACING_MASONRY,
        "ventilated_facade": ComponentType.VENTILATED_FACADE,
    }
    ROOF_COVERINGS: ClassVar[Dict[str, ComponentType]] = {
        "concrete_tiles": ComponentType.ROOF_COVERING_CONCRETE_TILES,
        "clay_tiles": ComponentType.ROOF_COVERING_CLAY_TILES,
        "slate": ComponentType.ROOF_COVERING_SLATE,
        "metal": ComponentType.ROOF_COVERING_METAL,
        "bitumen_membrane": ComponentType.ROOF_COVERING_BITUMEN_MEMBRANE,
        "green_roof": ComponentType.GREEN_ROOF,
    }
    #: A heat-recovery system is HiSim's existing VENTILATION_SYSTEM class.
    VENTILATION_SYSTEMS: ClassVar[Dict[str, ComponentType]] = {
        "mechanical_extract": ComponentType.MECHANICAL_EXTRACT_VENTILATION,
        "demand_controlled_extract": ComponentType.DEMAND_CONTROLLED_EXTRACT_VENTILATION,
        "intermittent_extract_ventilation": ComponentType.INTERMITTENT_EXTRACT_VENTILATION,
        "mechanical_ventilation_with_heat_recovery": ComponentType.VENTILATION_SYSTEM,
        "window_trickle_vent": ComponentType.WINDOW_TRICKLE_VENTS,
        "passive_stack_ventilation": ComponentType.PASSIVE_STACK_VENTILATION,
    }
    SHADING_SYSTEMS: ClassVar[Dict[str, ComponentType]] = {
        "outside_automated_exterior": ComponentType.SHADING_OUTSIDE_AUTOMATED_EXTERIOR,
        "outside_automated_in_wall": ComponentType.SHADING_OUTSIDE_AUTOMATED_IN_WALL,
        "outside_automated_in_wall_insulated": ComponentType.SHADING_OUTSIDE_AUTOMATED_IN_WALL_INSULATED,
        "outside_manual_exterior": ComponentType.SHADING_OUTSIDE_MANUAL_EXTERIOR,
        "outside_manual_in_wall": ComponentType.SHADING_OUTSIDE_MANUAL_IN_WALL,
        "outside_manual_in_wall_insulated": ComponentType.SHADING_OUTSIDE_MANUAL_IN_WALL_INSULATED,
        "inside_permanent": ComponentType.SHADING_INSIDE_PERMANENT,
        "inside_manual": ComponentType.SHADING_INSIDE_MANUAL,
        "inside_automatic": ComponentType.SHADING_INSIDE_AUTOMATIC,
    }
    AIR_CONDITIONERS: ClassVar[Dict[str, ComponentType]] = {
        "split": ComponentType.AIR_CONDITIONER_SPLIT,
        "multi_split": ComponentType.AIR_CONDITIONER_MULTI_SPLIT,
        "vrf": ComponentType.AIR_CONDITIONER_VRF,
        "evaporative_cooling": ComponentType.EVAPORATIVE_COOLER,
    }
    #: An energy management system is HiSim's existing ENERGY_MANAGEMENT_SYSTEM class.
    TEMPERATURE_CONTROLS: ClassVar[Dict[str, ComponentType]] = {
        "traditional_thermostats": ComponentType.TRADITIONAL_THERMOSTATS,
        "smart_heating_control_system": ComponentType.SMART_HEATING_CONTROLS,
        "energy_management_system": ComponentType.ENERGY_MANAGEMENT_SYSTEM,
    }

    #: Every economics-only measure -> what it buys. The keys are those of `EconomicsOnly.SPECS` (a test holds them
    #: equal), and every option a part reads is one of the spec's ``priced_by``.
    COSTS: ClassVar[Dict[str, MeasureCost]] = {
        "facade_surface": MeasureCost((
            CostPart(ClassChoice("finish", FACADE_FINISHES, ComponentType.FACADE_RENDER), SizeBasis.ELEMENT_AREA, Renewal.REGISTER,
                     element=ThermalElement.FACADE),
            CostPart(ClassChoice(None, {}, ComponentType.FACADE_HYDROPHOBIC_COATING), SizeBasis.ELEMENT_AREA, Renewal.NEW,
                     suffix="hydrophobic_coating", when="hydrophobic_coating", element=ThermalElement.FACADE),
        )),
        "roof_covering": MeasureCost((
            CostPart(ClassChoice("type_of_system", ROOF_COVERINGS, ComponentType.ROOF_COVERING_CONCRETE_TILES), SizeBasis.ROOF_COVERING_AREA,
                     Renewal.REGISTER, element=ThermalElement.ROOF),
            CostPart(ClassChoice(None, {}, ComponentType.ROOF_REFLECTIVE_PAINT), SizeBasis.ROOF_COVERING_AREA, Renewal.NEW,
                     suffix="reflective_paint", when="reflective_paint", element=ThermalElement.ROOF),
        )),
        "consumer_unit": MeasureCost(
            (CostPart(ClassChoice(None, {}, ComponentType.CONSUMER_UNIT), SizeBasis.ONE_UNIT, Renewal.REGISTER),),
            scope=(
                "the price covers the whole job: the consumer unit (fuse box) and the electrical installation behind "
                "it, renewed together, as the catalogue's example of the measure says; not the box alone"
            ),
        ),
        "hygrothermal_assessment": MeasureCost((
            CostPart(ClassChoice(None, {}, ComponentType.HYGROTHERMAL_ASSESSMENT), SizeBasis.FLAT, Renewal.ONE_OFF),
            CostPart(ClassChoice(None, {}, ComponentType.MOULD_GROWTH_ASSESSMENT), SizeBasis.FLAT, Renewal.ONE_OFF,
                     suffix="includes_mould_growth", when="includes_mould_growth"),
        )),
        "ventilation_concept": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.VENTILATION_CONCEPT), SizeBasis.FLAT, Renewal.ONE_OFF),)),
        "wooden_beam_end_survey": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.WOODEN_BEAM_END_SURVEY), SizeBasis.FLAT, Renewal.ONE_OFF),)),
        "airtightness_test": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.AIRTIGHTNESS_TEST), SizeBasis.FLAT, Renewal.ONE_OFF),)),
        "overheating_risk_assessment": MeasureCost(
            (CostPart(ClassChoice(None, {}, ComponentType.OVERHEATING_RISK_ASSESSMENT), SizeBasis.FLAT, Renewal.ONE_OFF),)
        ),
        "electrical_grid_capacity_check": MeasureCost(
            (CostPart(ClassChoice(None, {}, ComponentType.ELECTRICAL_GRID_CAPACITY_CHECK), SizeBasis.FLAT, Renewal.ONE_OFF),)
        ),
        "window_shading": MeasureCost((
            CostPart(ClassChoice("type_of_system", SHADING_SYSTEMS, ComponentType.SHADING_OUTSIDE_MANUAL_IN_WALL), SizeBasis.STATED_AREA,
                     Renewal.REGISTER_WHEN_PRESENT, element=ThermalElement.WINDOW, option="area_in_m2"),
        )),
        "window_thermal_covers": MeasureCost((
            CostPart(ClassChoice(None, {}, ComponentType.WINDOW_THERMAL_COVERS), SizeBasis.ELEMENT_AREA, Renewal.REGISTER_WHEN_PRESENT,
                     element=ThermalElement.WINDOW),
        )),
        "ventilation_system": MeasureCost((
            CostPart(ClassChoice("type_of_system", VENTILATION_SYSTEMS, ComponentType.VENTILATION_SYSTEM), SizeBasis.ONE_UNIT,
                     Renewal.REGISTER_WHEN_PRESENT),
        )),
        # Air sealing is priced per m2 of conditioned floor area: proposed for owner confirmation (bead x4n6).
        "shallow_air_tightness_measures": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.AIR_SEALING), SizeBasis.FLOOR_AREA, Renewal.NEW),)),
        "diy_sealing_of_air_leaks": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.DIY_AIR_LEAK_SEALING), SizeBasis.FLAT, Renewal.ONE_OFF),)),
        # One chimney per occurrence: proposed for owner confirmation (bead x4n6).
        "chimney_removal": MeasureCost((
            CostPart(
                ClassChoice("extent", {"complete": ComponentType.CHIMNEY_REMOVAL_COMPLETE, "internal": ComponentType.CHIMNEY_REMOVAL_INTERNAL},
                            ComponentType.CHIMNEY_REMOVAL_COMPLETE),
                SizeBasis.ONE_UNIT, Renewal.ONE_OFF,
            ),
        )),
        "dehumidifier": MeasureCost((
            CostPart(
                ClassChoice("type_of_system", {"stand_alone_dehumidifier": ComponentType.DEHUMIDIFIER_STAND_ALONE,
                                               "ventilating_dehumidifier": ComponentType.DEHUMIDIFIER_VENTILATING},
                            ComponentType.DEHUMIDIFIER_STAND_ALONE),
                SizeBasis.ONE_UNIT, Renewal.NEW,
            ),
        )),
        "hydraulic_balancing": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.HYDRAULIC_BALANCING), SizeBasis.FLAT, Renewal.ONE_OFF),)),
        "radiator_reflector_panels": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.RADIATOR_REFLECTOR_PANELS), SizeBasis.FLAT, Renewal.NEW),)),
        "low_energy_lighting": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.LOW_ENERGY_LIGHTING), SizeBasis.FLAT, Renewal.NEW),)),
        "white_appliances": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.WHITE_APPLIANCES), SizeBasis.FLAT, Renewal.NEW),)),
        "air_conditioners": MeasureCost((
            CostPart(ClassChoice("type_of_system", AIR_CONDITIONERS, ComponentType.AIR_CONDITIONER_SPLIT), SizeBasis.CAPACITY,
                     Renewal.REGISTER_WHEN_PRESENT, option="cooling_rating_points"),
        )),
        "temperature_control_system": MeasureCost((
            CostPart(ClassChoice("type_of_system", TEMPERATURE_CONTROLS, ComponentType.SMART_HEATING_CONTROLS), SizeBasis.ONE_UNIT, Renewal.NEW),
        )),
        "optimize_behaviour_for_self_consumption_of_pv": MeasureCost(
            (), nothing_bought="a change of behaviour, not a purchase: it costs nothing to carry out"
        ),
        "other_electricity_generation": MeasureCost((
            CostPart(ClassChoice(None, {}, ComponentType.WINDTURBINE), SizeBasis.CAPACITY, Renewal.REGISTER_WHEN_PRESENT,
                     suffix="wind", when="rated_power_wind_in_watt", option="rated_power_wind_in_watt"),
            CostPart(ClassChoice(None, {}, ComponentType.SMALL_HYDRO_TURBINE), SizeBasis.CAPACITY, Renewal.REGISTER_WHEN_PRESENT,
                     suffix="hydro", when="rated_power_hydro_in_watt", option="rated_power_hydro_in_watt"),
        )),
        # The insulated strip around the ground floor: perimeter times height, proposed for owner confirmation.
        "external_foundation_insulation": MeasureCost((
            CostPart(ClassChoice(None, {}, ComponentType.GROUND_EXTERNAL_INSULATION), SizeBasis.PERIMETER_AREA, Renewal.REGISTER_WHEN_PRESENT,
                     element=ThermalElement.FLOOR),
        )),
        # The home charger of each electric car charged at home or mixed beyond those the household already charges
        # there, whose chargers it has; never the car (owner, 2026-12-21).
        "vehicles": MeasureCost(
            (CostPart(ClassChoice(None, {}, ComponentType.HOME_CHARGER), SizeBasis.CARS_CHARGED_AT_HOME, Renewal.NEW, option="cars"),),
            nothing_bought=(
                "the plan charges no more electric cars at home than the household already does, so no home charger is bought; "
                "HiSim does not price the car"
            ),
        ),
    }

    #: The size bases an area band of the request prices: the band is in euro per m2.
    AREA_BASES: ClassVar[Tuple[SizeBasis, ...]] = (
        SizeBasis.ELEMENT_AREA, SizeBasis.STATED_AREA, SizeBasis.ROOF_COVERING_AREA, SizeBasis.FLOOR_AREA, SizeBasis.PERIMETER_AREA,
    )

    def __init__(
        self,
        request: Request,
        applied: Any,
        envelope: SimulatedEnvelope,
        floor_area_in_m2: Optional[float],
        database: Optional[CostDatabase] = None,
    ) -> None:
        """Bind the stage's request, its applied package and the areas of the building it simulates.

        Args:
            request: The validated request.
            applied: The stage's applied package; its acted-on occurrences are priced.
            envelope: The areas of the Building the stage simulates.
            floor_area_in_m2: The conditioned floor area, or None when the Building carries none.
            database: The cost database whose rows decide which parts are priced and registered; the shipped one, which
                every RenoVisor calculation is priced against, when omitted.
        """
        self._request = request
        self._applied = applied
        self._envelope = envelope
        self._floor_area_in_m2 = floor_area_in_m2
        self._country = request.country.value
        self._database = database if database is not None else UnknownAge.database()
        acted_on = {line.id for line in applied.measures if line.status in MappingReport.ACTED_ON_STATUSES}
        self._occurrences = [
            measure for measure in applied.occurrences if measure.id in self.COSTS and measure.id in acted_on and not measure.stage_zero
        ]

    def build(self, result: Any) -> Tuple[List[SubjectCostFacts], List[ExistingAsset]]:
        """Return the subjects and register entries of every economics-only measure the stage acts on.

        Each subject is recorded on *result*: the subject map, the unpriced and costless subjects, the notes, and an
        approximated line for every default the subject takes (a class nothing states, a mid-life year).

        Args:
            result: The `EconomicContextResult` being assembled.

        Returns:
            ``(subjects, register entries)``.
        """
        subjects: List[SubjectCostFacts] = []
        assets: List[ExistingAsset] = []
        for measure in self._occurrences:
            cost = self.COSTS[measure.id]
            parts = [part for part in cost.parts if self.applies(measure, part, self._existing_occurrence(measure.id))]
            if not parts:
                self._declare_without_parts(measure.id, cost, result)
                continue
            for part in parts:
                facts, asset = self._part(measure, part, cost, result)
                subjects.append(facts)
                if asset is not None:
                    assets.append(asset)
        return subjects, assets

    def _declare_without_parts(self, measure_id: str, cost: MeasureCost, result: Any) -> None:
        """Give a measure none of whose parts applies its subject: costless when that means nothing is bought."""
        result.subjects[measure_id] = measure_id
        if cost.nothing_bought is not None:
            result.costless_subjects.append(measure_id)
            result.subject_notes[measure_id] = cost.nothing_bought
            return
        result.unpriced_subjects.append(measure_id)
        result.subject_notes[measure_id] = self.UNSTATED_PARTS_NOTE.format(options=", ".join(str(part.when) for part in cost.parts))

    def _part(
        self, measure: Measure, part: CostPart, cost: MeasureCost, result: Any
    ) -> Tuple[SubjectCostFacts, Optional[ExistingAsset]]:
        """Build one part's subject and, for a part the house has, its register entry.

        Args:
            measure: The occurrence.
            part: The part it buys.
            cost: The measure's cost entry, for its scope.
            result: The result being assembled.

        Returns:
            ``(subject, register entry or None)``.
        """
        subject = part.subject(measure.id)
        existing = self._existing_occurrence(measure.id)
        asset_class = self._chosen_class(measure, part, existing, result)
        sized = self._size(measure, part)
        band = self._band(measure.id) if part.suffix is None and part.size in self.AREA_BASES else None
        has_row = self._database.has_device_entry(asset_class, self._country)
        if not has_row:
            sized.notes.append(self.NO_ROW_NOTE.format(
                asset_class=asset_class.name, country=self._country, life=ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS
            ))
        unpriced = bool(sized.notes)
        remarks: List[str] = []
        asset = None if unpriced else self._register_entry(measure, part, asset_class, existing, sized, result, remarks)
        stated: Dict[str, StatedProvenance] = {"size": sized.size_statement}
        overrides: Dict[str, Any] = {}
        if unpriced:
            zero = UncertainValue.exact(0.0)
            overrides = {
                "investment_cost_override_in_euro": zero, "installation_cost_override_in_euro": zero, "embodied_co2_override_in_kg": 0.0,
                "lifetime_override_in_years": None if has_row else ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS,
                "lifetime_is_engine_fallback": not has_row, "price_is_unknown": True, "override_source": "; ".join(sized.notes),
            }
            result.unpriced_subjects.append(subject)
        elif band is not None:
            minimum, maximum = band.minimum_in_euro_per_m2 * sized.size, band.maximum_in_euro_per_m2 * sized.size
            overrides = {
                "investment_cost_override_in_euro": UncertainValue(best_estimate=(minimum + maximum) / 2.0, minimum=minimum, maximum=maximum),
                "installation_cost_override_in_euro": UncertainValue.exact(0.0),
                "override_source": f"the request's measures[{measure.id}].cost block, over {sized.size:g} m2",
            }
            stated["investment_cost_override_in_euro"] = band.investment_provenance(InventoryPaths.package_measure_of(self._request.document, measure.id))
        notes = [text for text in (cost.scope, *sized.notes, *remarks) if text]
        if notes:
            result.subject_notes[subject] = "; ".join(notes)
        result.subjects[subject] = measure.id
        facts = ComponentCostFacts(
            asset_class=asset_class, size=sized.size, size_unit=sized.size_unit, count=sized.count,
            one_off=part.renewal is Renewal.ONE_OFF, stated_provenance=stated, **overrides,
        )
        return SubjectCostFacts(subject=subject, facts=facts), asset

    def _existing_occurrence(self, measure_id: str) -> Optional[Mapping[str, Any]]:
        """Return the stage-0 occurrence of a measure: what the house has of it, or None when it has none or nobody said.

        Example: the mockup's ``facade_surface: {}`` is an empty mapping (the house has a facade, nothing more is known);
        ``ventilation_system: none`` and an absent key are None.
        """
        measures = self._request.document.get(InventoryPaths.ROOT, {}).get("already_performed_measures") or {}
        existing = measures.get(measure_id)
        return existing if isinstance(existing, Mapping) else None

    def _chosen_class(self, measure: Measure, part: CostPart, existing: Optional[Mapping[str, Any]], result: Any) -> ComponentType:
        """Return the class one part is bought as: the occurrence's choice, else the house's, else the default.

        The default is recorded as an approximated line at the option's request path.
        """
        choice = part.choice
        if choice.option is None:
            return choice.default
        for options in (measure.options, existing or {}):
            if options.get(choice.option) in choice.by_value:
                return choice.by_value[options[choice.option]]
        path = f"{InventoryPaths.package_measure_of(self._request.document, measure.id)}.options.{choice.option}"
        result.approximations.append((path, choice.default.name, self.DEFAULT_CLASS_NOTE.format(option=choice.option, asset_class=choice.default.name)))
        return choice.default

    def _size(self, measure: Measure, part: CostPart) -> SizedPart:
        """Return one part's size by its basis, with the statement of where it came from.

        Raises:
            TranslatorError: If an area basis reads an element the house does not have, or the Building carries no
                conditioned floor area.
        """
        basis = part.size
        if basis is SizeBasis.FLAT:
            return SizedPart(1.0, Units.ANY, 1, RequestCostOrigins.translator_computation("one job, priced as a whole"))
        if basis is SizeBasis.ONE_UNIT:
            return SizedPart(1.0, Units.ANY, 1, RequestCostOrigins.translator_computation("one unit: the measure states no number of units"))
        if basis is SizeBasis.CARS_CHARGED_AT_HOME:
            chargers = self.home_chargers_bought(measure.options, self._existing_occurrence(measure.id), str(part.option))
            return SizedPart(1.0, Units.ANY, chargers, RequestCostOrigins.translator_computation(
                "the number of the occurrence's electric cars charged at home or mixed beyond those the household already charges there, "
                "one home charger each"
            ))
        if basis is SizeBasis.CAPACITY:
            return self._capacity(measure, part)
        if basis is SizeBasis.FLOOR_AREA:
            if self._floor_area_in_m2 is None:
                raise TranslatorError(f"the measure '{measure.id}' is sized by the conditioned floor area, which the Building does not carry")
            return SizedPart(self._floor_area_in_m2, Units.SQUARE_METER, 1, RequestCostOrigins.request_field(InventoryPaths.CONDITIONED_FLOOR_AREA))
        assert part.element is not None, f"{measure.id}: an area basis names its element"
        if basis is SizeBasis.STATED_AREA:
            stated = positive_number(measure.options.get(str(part.option)))
            if stated is not None:
                path = f"{InventoryPaths.package_measure_of(self._request.document, measure.id)}.options.{part.option}"
                return SizedPart(stated, Units.SQUARE_METER, 1, RequestCostOrigins.request_field(path))
        area = self._area(measure.id, part.element)
        statement = RequestCostOrigins.element_area(part.element, self._envelope.stated_area(part.element) is not None)
        if basis is SizeBasis.ROOF_COVERING_AREA and self._is_under_unheated_attic():
            factor = 1.0 / math.cos(math.radians(self.ROOF_PITCH_IN_DEGREE))
            return SizedPart(area * factor, Units.SQUARE_METER, 1, RequestCostOrigins.translator_computation(
                f"the roof element's {area:g} m2 is the ceiling under an unheated attic ({self.ATTIC_PATH}), so the covering "
                f"is that area divided by the cosine of a {self.ROOF_PITCH_IN_DEGREE:g} degree pitch"
            ))
        if basis is SizeBasis.PERIMETER_AREA:
            perimeter_in_m = self.PERIMETER_PER_ROOT_AREA * math.sqrt(area)
            return SizedPart(perimeter_in_m * self.PERIMETER_STRIP_HEIGHT_IN_M, Units.SQUARE_METER, 1, RequestCostOrigins.translator_computation(
                f"the perimeter of a square ground floor of {area:g} m2 ({perimeter_in_m:.2f} m) times a "
                f"{self.PERIMETER_STRIP_HEIGHT_IN_M:g} m strip of insulation"
            ))
        return SizedPart(area, Units.SQUARE_METER, 1, statement)

    def _capacity(self, measure: Measure, part: CostPart) -> SizedPart:
        """Return a part sized by a rated power in kW, or one unpriced unit when the occurrence states no power."""
        option = str(part.option)
        value = measure.options.get(option)
        watts = self.largest_capacity_in_watt(value) if isinstance(value, list) else positive_number(value)
        if watts is None:
            unsized = RequestCostOrigins.translator_computation("one unit of unstated power")
            return SizedPart(1.0, Units.ANY, 1, unsized, notes=[self.UNSIZED_NOTE.format(what=option)])
        path = f"{InventoryPaths.package_measure_of(self._request.document, measure.id)}.options.{option}"
        return SizedPart(watts / 1000.0, Units.KILOWATT, 1, RequestCostOrigins.request_field(path, "the rated power in kW"))

    def _area(self, measure_id: str, element: ThermalElement) -> float:
        """Return one element's simulated area, refusing a measure on an element the house does not have."""
        area = self._envelope.area_of(element)
        if area is None:
            raise TranslatorError(
                f"the economics-only measure '{measure_id}' is sized by the element '{element.value}', but the house has none "
                f"of it: state the element's area (building_config.envelope_details.{element.value}.area_in_m2) or drop the measure"
            )
        return area

    def _is_under_unheated_attic(self) -> bool:
        """Return whether the roof element is the ceiling under a cold, pitched roof space, as the inventory states."""
        general = self._request.document.get(InventoryPaths.ROOT, {}).get("building_config", {}).get("general", {})
        return general.get("attic") == self.UNHEATED_ATTIC and self._request.house.building.roof.shape is not RoofShape.FLAT

    def _band(self, measure_id: str) -> Optional[RequestCostBand]:
        """Return the per-m2 band the package's entry of the measure carries, or None."""
        for raw in self._request.document.get(InventoryPaths.PACKAGE, {}).get("measures", []):
            if isinstance(raw, Mapping) and raw.get("id") == measure_id:
                return RequestCostBand.of_block(raw.get(RequestCostOrigins.COST_KEY))
        return None

    def _register_entry(  # pylint: disable=too-many-arguments  # one part, its class, the house's part, its size, two outputs
        self,
        measure: Measure,
        part: CostPart,
        asset_class: ComponentType,
        existing: Optional[Mapping[str, Any]],
        sized: SizedPart,
        result: Any,
        remarks: List[str],
    ) -> Optional[ExistingAsset]:
        """Return the register entry of the part the house has, which this part renews, or None.

        A ``REGISTER`` part's counterpart is always there; a ``REGISTER_WHEN_PRESENT`` part's only when the inventory
        states one. The entry is of the class the house's part has (its own option value, else the new part's class),
        dated by the inventory's ``installation_year`` or else at mid-life, and any class of the choice replaces it like
        for like. A counterpart whose class has no cost row stays out: the engine could not price its removal or its
        renewal, and *remarks* says so.
        """
        if part.renewal is Renewal.REGISTER_WHEN_PRESENT and existing is None:
            return None
        if part.renewal not in (Renewal.REGISTER, Renewal.REGISTER_WHEN_PRESENT):
            return None
        options = existing or {}
        choice = part.choice
        existing_class = choice.by_value.get(options.get(choice.option), asset_class) if choice.option is not None else asset_class
        if not self._database.has_device_entry(existing_class, self._country):
            remarks.append(self.UNREGISTERED_NOTE.format(asset_class=existing_class.name, country=self._country))
            return None
        path = InventoryPaths.occurrence_option(measure.id, UnknownAge.INSTALLATION_YEAR_KEY)
        year = UnknownAge.stated_year(options)
        origin: InstallationYearOrigin = InstallationYearOrigin.REQUEST
        pointer: Optional[str] = InventoryPaths.pointer(path)
        if year is None:
            year, note = UnknownAge.installation_year(existing_class, self._country, self._request.house.building.construction_year)
            origin, pointer = InstallationYearOrigin.MID_LIFE_DEFAULT, None
            result.approximations.append((path, year, note))
        return ExistingAsset(
            asset_class=existing_class, size=sized.size, size_unit=sized.size_unit, installation_year=year, is_functional=True,
            replaced_by_asset_classes=choice.classes(), anyway_share=AnywayShareByPlacement.LIKE_FOR_LIKE,
            installation_year_origin=origin, installation_year_request_pointer=pointer,
        )

    @classmethod
    def applies(cls, measure: Measure, part: CostPart, existing: Optional[Mapping[str, Any]]) -> bool:
        """Return whether an occurrence buys one part.

        A part with a ``when`` option is bought when that option is true or a positive number (a rated power); a home
        charger only when the occurrence charges more electric cars at home than the household already does. Every other
        part is always bought. Example: ``roof_covering`` with ``reflective_paint: false`` buys its covering and not the
        paint.

        Args:
            measure: The occurrence.
            part: One part of its measure's cost entry.
            existing: What the house has of the measure, or None when it has none or nobody said.

        Returns:
            Whether the part is bought.
        """
        if part.size is SizeBasis.CARS_CHARGED_AT_HOME and cls.home_chargers_bought(measure.options, existing, str(part.option)) == 0:
            return False
        if part.when is None:
            return True
        value = measure.options.get(part.when)
        return value is True or positive_number(value) is not None

    @classmethod
    def home_chargers_bought(cls, planned: Mapping[str, Any], existing: Optional[Mapping[str, Any]], option: str) -> int:
        """Return the number of home chargers a plan buys: its cars charged at home beyond those the household has.

        A plan lists every car the household has after the measure, so a car charged at home before is in both lists,
        and its charger is there already. Example: two electric cars charged at home after the measure and one before
        buy one charger; one before and one after buy none.

        Args:
            planned: The options of the planned occurrence.
            existing: What the house has of the measure, or None when it has none or nobody said.
            option: The option that lists the cars.

        Returns:
            The number of chargers, 0 when the plan charges fewer cars at home than the household does.
        """
        before = cls.cars_charged_at_home(existing.get(option)) if existing is not None else 0
        return max(0, cls.cars_charged_at_home(planned.get(option)) - before)

    @classmethod
    def cars_charged_at_home(cls, cars: Any) -> int:
        """Return the number of electric cars charged at home or mixed in an occurrence's ``cars`` list.

        Example: an electric car charged at home, one charged at work and a diesel car charged at home give 1.

        Args:
            cars: The ``cars`` option, a list of car records, or anything else for none.

        Returns:
            The count.
        """
        if not isinstance(cars, list):
            return 0
        return sum(
            1 for car in cars
            if isinstance(car, Mapping) and car.get("drivetrain") == cls.ELECTRIC_DRIVETRAIN and car.get("charging_location") in cls.HOME_CHARGING
        )

    @staticmethod
    def largest_capacity_in_watt(points: Any) -> Optional[float]:
        """Return the largest ``capacity_in_watt`` of a list of rating points, or None when none states one.

        Example: points of 3500 W at 35 °C and 4100 W at 20 °C give 4100.0.

        Args:
            points: The ``cooling_rating_points`` option.

        Returns:
            The capacity in watts, or None.
        """
        capacities = [positive_number(point.get("capacity_in_watt")) for point in points if isinstance(point, Mapping)] if isinstance(points, list) else []
        stated = [capacity for capacity in capacities if capacity is not None]
        return max(stated) if stated else None
