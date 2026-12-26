"""The cost subject of every economics-only measure: what is bought, how much of it, and whether it is ever bought again.

An economics-only measure (:mod:`hisim.renovisor.economics_only`) has no component in the simulated house that stands for its
purchase, so its price is read from the request. A measure that has one is marked (:mod:`hisim.renovisor.simulated_purchases`)
and priced as that component, never here. This module turns each such measure the package acts on into cost subjects
the engine prices (`SubjectCostFacts`, the subject named by the measure id), and the building parts it renews into
entries of the existing-asset register. A part the house has and the stage does not renew is a subject too, named
``existing_<subject>``: it costs nothing in year 0 and is renewed like for like at the end of its life.

Each measure states three things in :attr:`EconomicsOnlyCosts.COSTS`, none of them by default:

- **what is bought**: one asset class, or one per value of the option that chooses it (a roof covering by its
  ``type_of_system``), plus the add-ons an option switches on (a reflective paint on the roof);
- **its size basis** (:class:`SizeBasis`): an element's area in m2, an area the occurrence states, a rated power in
  kW, a number of units, or one flat job;
- **its renewal rule** (:class:`Renewal`): a building part the house has enters the register, so the comparison without
  the measure pays its like-for-like renewal and the measure replaces it; a new addition is renewed at the end of its
  life without a counterpart; an assessment is bought once and never again.

Every register entry is bound to one subject by name and every subject is answered by its own entry only
(`ComponentCostFacts.own_register_entry`), never by another asset of its class. Example: the insulated foundation edge
and the basement's external insulation are both ``GROUND_EXTERNAL_INSULATION``, and a planned energy management system is
bought although the house's battery already has a controller of that class.

The price is the request's per-m2 band (``package.measures[i].cost``) for an area-sized measure that carries one,
over the area, as for the envelope measures; every other price, and every service life, maintenance rate and
embodied-CO2 figure, is the cost database's row for the class. One embodied-CO2 figure is not: an insulation layer
(:attr:`CostPart.is_insulation_layer`) whose occurrence states its material and its thickness books that material's CO2
at that thickness, as the simulated layers do. A class the database has no row for in the request's
country leaves the subject unpriced, with a note naming the missing row: its investment is unknown, not zero. A band
prices the subject without a row too; then only the service life and the embodied CO2 are missing, and the note says so.

While ``not_implemented_yet.yaml`` lists a measure at measure level, no stage acts on it and nothing here runs for it,
so no existing calculation changes until the measure leaves the list together with its cost rows.
"""

import math
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Set, Tuple

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.context_resolution import ContextResolutionConstants
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ExistingAsset, InstallationYearOrigin
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.constants import AnywayShareByPlacement, RoofDefaults
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.cost_origins import RequestCostBand, RequestCostOrigins
from hisim.renovisor.house_needs import HouseNeeds
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.layers import LayerCarbon, SimulatedEnvelope, positive_number
from hisim.renovisor.oil_tank import OilTankRemoval
from hisim.renovisor.report import MappingReport
from hisim.renovisor.request import FaceRecords, InventorySchema, Measure, Request
from hisim.renovisor.simulated_purchases import PurchasePlace, SimulatedPurchases
from hisim.renovisor.vocabulary import RoofShape, ThermalElement
from hisim.renovisor.whitelist import ItemKind, TranslatorError, Whitelist


class SizeBasis(str, Enum):
    """How large one bought part is, and in which unit the cost row prices it.

    ``ELEMENT_AREA`` -- the area of one envelope element as the Building simulates it, in m2: the facade for a facade
    render. ``STATED_AREA`` -- the area option the occurrence states, in m2, else the element's area: the shaded
    window area. ``ROOF_COVERING_AREA`` -- the roof element's area, divided by the cosine of the roof pitch when that
    element is the ceiling under an unheated attic. ``FLOOR_AREA`` -- the conditioned floor area, in m2.
    ``PERIMETER_AREA`` -- the exposed edge of the ground floor times the height of the insulated strip, in m2. ``CAPACITY`` --
    a rated power the occurrence states, in kW. ``COOLING_CAPACITY`` -- the capacity of the cooling point nearest 35 °C, in kW,
    of an evaporative cooler. ``ONE_UNIT`` -- one unit, priced per unit: a consumer unit, a
    chimney. ``CARS_CHARGED_AT_HOME`` -- one unit per electric car the occurrence charges at home beyond those the household
    already charges there. ``FLAT`` -- one job, priced as a whole: an assessment.
    """

    ELEMENT_AREA = "element_area"
    STATED_AREA = "stated_area"
    ROOF_COVERING_AREA = "roof_covering_area"
    FLOOR_AREA = "floor_area"
    PERIMETER_AREA = "perimeter_area"
    CAPACITY = "capacity"
    COOLING_CAPACITY = "cooling_capacity"
    ONE_UNIT = "one_unit"
    CARS_CHARGED_AT_HOME = "cars_charged_at_home"
    FLAT = "flat"


class Renewal(str, Enum):
    """Whether a bought part replaces one the house has, and whether it is ever bought again.

    ``REGISTER`` -- it renews a part every house has (a facade finish, a roof covering, lamps, a fridge). The part
    enters the existing-asset register, dated by the inventory's ``installation_year`` or else at mid-life. A stage that
    does not renew it, such as the comparison without renovation, keeps it and pays a like-for-like renewal at the end
    of its service life; the stage that carries out the measure buys the new part instead of that renewal. Example: a
    slate roof of 1990 with a life of 60 years is renewed in 2050 unless a new covering replaces it before.
    ``REGISTER_WHEN_PRESENT`` -- as ``REGISTER`` when the inventory states the part (a ventilation system the house
    has), else as ``NEW``. ``NEW`` -- a new addition without a counterpart in the house: bought in year 0 and renewed at
    the end of its service life. ``ONE_OFF`` -- bought once and never again, with no residual value
    (`ComponentCostFacts.one_off`): an assessment, a chimney removal.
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
        default: The class when nothing states a value, or the only class. None when *by_value* leaves out values that are
            simulated: such an occurrence never comes here, and one that does is an error.
    """

    option: Optional[str]
    by_value: Mapping[Any, ComponentType]
    default: Optional[ComponentType]

    def classes(self) -> List[ComponentType]:
        """Return every class the choice can make, the default first; a new one of any of them renews the part."""
        first = [] if self.default is None else [self.default]
        return [*first, *(value for value in self.by_value.values() if value is not self.default)]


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
        when: The option that must be true, or a positive number, for an occurrence to have the part: a plan then buys
            it, and the house then has it. None for a part every occurrence has.
        element: The element an area basis reads; None for a basis that reads none.
        option: The option a ``STATED_AREA``, ``CAPACITY`` or ``COOLING_CAPACITY`` basis reads; None otherwise.
        is_insulation_layer: Whether the part is a layer of insulation sized in m2, whose embodied CO2 is that of the material
            and the thickness the occurrence states (:meth:`EconomicsOnlyCosts.layer_carbon`) rather than the class's.
    """

    #: The prefix of the subject of a part the house has and no measure renews.
    EXISTING_PREFIX: ClassVar[str] = "existing_"

    choice: ClassChoice
    size: SizeBasis
    renewal: Renewal
    suffix: Optional[str] = None
    when: Optional[str] = None
    element: Optional[ThermalElement] = None
    option: Optional[str] = None
    is_insulation_layer: bool = False

    def subject(self, measure_id: str) -> str:
        """Return the part's subject: the measure id, or ``<measure id>.<suffix>`` for an add-on."""
        return measure_id if self.suffix is None else f"{measure_id}.{self.suffix}"

    def existing_subject(self, measure_id: str) -> str:
        """Return the subject of the part the house has, as long as no measure renews it: ``existing_roof_covering``."""
        return f"{self.EXISTING_PREFIX}{self.subject(measure_id)}"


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
        unpriced_because: Why the part has no price; empty for a part with one.
        remarks: What else a reader should know of the part's cost, e.g. a register entry it lacks.
    """

    size: float
    size_unit: Units
    count: int
    size_statement: StatedProvenance
    unpriced_because: List[str] = field(default_factory=list)
    remarks: List[str] = field(default_factory=list)


class EconomicsOnlyCosts:
    """The cost subjects and register entries of the economics-only measures one stage acts on."""

    #: The steepest roof, in degrees: a steeper face the inventory lists is a wall that could carry modules.
    STEEPEST_ROOF_IN_DEGREE: ClassVar[float] = 60.0
    #: The height of the insulated strip around the ground floor, in metres: about 0.7 m below ground, to below the
    #: frost line, and 0.3 m of plinth above it.
    PERIMETER_STRIP_HEIGHT_IN_M: ClassVar[float] = 1.0
    #: The drivetrain and the charging locations of a car that needs a home charger.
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
    #: The note of a part priced by the request's band whose class the cost database has no row for.
    BAND_WITHOUT_ROW_NOTE: ClassVar[str] = (
        "priced from the request's cost block; HiSim's cost database has no row for {asset_class} in {country} yet, so its "
        "service life is the engine's fallback of {life:g} years, and its maintenance and embodied CO2 are unknown, not "
        "zero, and left out of every total"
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
    #: The note of a part the house has and the stage does not renew.
    EXISTING_PART_NOTE: ClassVar[str] = (
        "the house has it and no measure renews it, so it costs nothing in year 0 and is renewed like for like at the end of its service life"
    )
    #: The note of a choice nothing states, which the mapping report calls approximated.
    DEFAULT_CLASS_NOTE: ClassVar[str] = (
        "neither the measure nor the part the house has states {option}, so the part is priced as {asset_class}"
    )
    #: What the translation refuses with when an occurrence states a value that no part of the table has a class for.
    NO_CLASS_MESSAGE: ClassVar[str] = "the measure '{measure_id}' states {option} {value!r}, which is neither simulated nor priced from the request"
    #: The note of the type of a part the house has, which the inventory leaves unstated.
    ASSUMED_CLASS_NOTE: ClassVar[str] = "the inventory states no {option} of the part the house has, so it is taken to be {asset_class}{like}"
    #: The note of the size of a part the house has, which the inventory leaves unstated.
    ASSUMED_SIZE_NOTE: ClassVar[str] = "the inventory states no {option} of the part the house has, so it is taken to be of {size:g} {unit}{like}"
    #: What both add when the assumption is the part that replaces it.
    LIKE_THE_NEW_PART: ClassVar[str] = ", like the part that replaces it"
    #: The note of home chargers bought for a house whose inventory says nothing of its cars.
    NO_CARS_STATED_NOTE: ClassVar[str] = (
        "the inventory states no cars and none were assumed, so every electric car the plan charges at home gets a new home charger"
    )
    #: The note of an inventory option read for the part the house has.
    INVENTORY_USED_NOTE: ClassVar[str] = (
        "read by the lifecycle economics: the class, the size or the age of the part the house has, which is renewed like for "
        "like at the end of its service life until a measure replaces it"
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
    #: The only kind of air conditioner that HiSim does not simulate; every other one is priced as its component.
    UNSIMULATED_AIR_CONDITIONERS: ClassVar[Dict[str, ComponentType]] = {CoolingUnit.EVAPORATIVE: ComponentType.EVAPORATIVE_COOLER}
    #: An energy management system is HiSim's existing ENERGY_MANAGEMENT_SYSTEM class.
    TEMPERATURE_CONTROLS: ClassVar[Dict[str, ComponentType]] = {
        "traditional_thermostats": ComponentType.TRADITIONAL_THERMOSTATS,
        "smart_heating_control_system": ComponentType.SMART_HEATING_CONTROLS,
        "energy_management_system": ComponentType.ENERGY_MANAGEMENT_SYSTEM,
    }

    #: Every measure priced from the request -> what it buys. The keys are those of `EconomicsOnly.SPECS`, the insulation of the
    #: hot-water tank and the air conditioner (a test holds them equal), and every option a part reads is one of the spec's ``priced_by``.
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
        # Air sealing is priced per m2 of conditioned floor area: the leaks are spread over the whole dwelling.
        "shallow_air_tightness_measures": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.AIR_SEALING), SizeBasis.FLOOR_AREA, Renewal.NEW),)),
        "diy_sealing_of_air_leaks": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.DIY_AIR_LEAK_SEALING), SizeBasis.FLAT, Renewal.ONE_OFF),)),
        # One chimney per occurrence: the measure states no number of chimneys.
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
        # Not economics-only: the tank's smaller loss is simulated, but no component carries what the work costs.
        "hot_water_tank_and_pipe_insulation": MeasureCost(
            (CostPart(ClassChoice(None, {}, ComponentType.HOT_WATER_TANK_AND_PIPE_INSULATION), SizeBasis.FLAT, Renewal.NEW),)
        ),
        "hydraulic_balancing": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.HYDRAULIC_BALANCING), SizeBasis.FLAT, Renewal.ONE_OFF),)),
        "radiator_reflector_panels": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.RADIATOR_REFLECTOR_PANELS), SizeBasis.FLAT, Renewal.NEW),)),
        "low_energy_lighting": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.LOW_ENERGY_LIGHTING), SizeBasis.FLAT, Renewal.REGISTER),)),
        "white_appliances": MeasureCost((CostPart(ClassChoice(None, {}, ComponentType.WHITE_APPLIANCES), SizeBasis.FLAT, Renewal.REGISTER),)),
        "air_conditioners": MeasureCost((
            CostPart(ClassChoice(CoolingUnit.TYPE, UNSIMULATED_AIR_CONDITIONERS, None), SizeBasis.COOLING_CAPACITY,
                     Renewal.REGISTER_WHEN_PRESENT, option=CoolingUnit.COOLING_POINTS),
        )),
        "temperature_control_system": MeasureCost((
            CostPart(ClassChoice("type_of_system", TEMPERATURE_CONTROLS, ComponentType.SMART_HEATING_CONTROLS), SizeBasis.ONE_UNIT, Renewal.NEW),
        )),
        "other_electricity_generation": MeasureCost((
            CostPart(ClassChoice(None, {}, ComponentType.WINDTURBINE), SizeBasis.CAPACITY, Renewal.REGISTER_WHEN_PRESENT,
                     suffix="wind", when="rated_power_wind_in_watt", option="rated_power_wind_in_watt"),
            CostPart(ClassChoice(None, {}, ComponentType.SMALL_HYDRO_TURBINE), SizeBasis.CAPACITY, Renewal.REGISTER_WHEN_PRESENT,
                     suffix="hydro", when="rated_power_hydro_in_watt", option="rated_power_hydro_in_watt"),
        )),
        # The insulated strip along the outer walls: exposed edge times height. Its price holds for every material and thickness.
        "external_foundation_insulation": MeasureCost((
            CostPart(ClassChoice(None, {}, ComponentType.GROUND_EXTERNAL_INSULATION), SizeBasis.PERIMETER_AREA, Renewal.REGISTER_WHEN_PRESENT,
                     element=ThermalElement.FLOOR, is_insulation_layer=True),
        )),
        # The home charger of each electric car charged at home or mixed beyond those the household already charges there,
        # whose chargers it has; never the car: a household buys its car with or without a renovation.
        "vehicles": MeasureCost(
            (CostPart(ClassChoice(None, {}, ComponentType.HOME_CHARGER), SizeBasis.CARS_CHARGED_AT_HOME, Renewal.NEW, option="cars"),),
            nothing_bought=(
                "the plan charges no more electric cars at home than the household already does, so no home charger is bought; "
                "HiSim does not price the car"
            ),
        ),
    }

    #: The measures a stage acts on whose first part is sized by an area, so that a cost block of the request prices them.
    BAND_PRICED: ClassVar[FrozenSet[str]] = frozenset({
        "external_foundation_insulation",
        "facade_surface",
        "roof_covering",
        "shallow_air_tightness_measures",
        "window_shading",
        "window_thermal_covers",
    })
    #: The renewal rules of a part that may renew one the house has.
    COUNTERPART_RULES: ClassVar[Tuple[Renewal, ...]] = (Renewal.REGISTER, Renewal.REGISTER_WHEN_PRESENT)
    #: The bases that buy exactly one, each with the statement of why.
    STATEMENTS_OF_ONE: ClassVar[Dict[SizeBasis, str]] = {
        SizeBasis.FLAT: "one job, priced as a whole",
        SizeBasis.ONE_UNIT: "one unit: the measure states no number of units",
    }
    #: The unit of a size read from an option.
    STATED_SIZE_UNITS: ClassVar[Dict[SizeBasis, Units]] = {
        SizeBasis.STATED_AREA: Units.SQUARE_METER, SizeBasis.CAPACITY: Units.KILOWATT, SizeBasis.COOLING_CAPACITY: Units.KILOWATT,
    }
    #: What a rated power the request states is, for the record of where the size comes from.
    POWER_DETAILS: ClassVar[Dict[SizeBasis, str]] = {
        SizeBasis.CAPACITY: "the rated power in kW", SizeBasis.COOLING_CAPACITY: "the capacity of the cooling point nearest 35 °C in kW",
    }
    WATT_PER_KILOWATT: ClassVar[float] = 1000.0
    #: The options an insulation layer's embodied CO2 is computed from.
    MATERIAL_OPTION: ClassVar[str] = "material"
    THICKNESS_OPTION: ClassVar[str] = "thickness_in_mm"
    #: The size bases an area band of the request prices: the band is in euro per m2.
    AREA_BASES: ClassVar[Tuple[SizeBasis, ...]] = (
        SizeBasis.ELEMENT_AREA, SizeBasis.STATED_AREA, SizeBasis.ROOF_COVERING_AREA, SizeBasis.FLOOR_AREA, SizeBasis.PERIMETER_AREA,
    )

    def __init__(  # pylint: disable=too-many-arguments  # one stage's five inputs and the two data files, which a test replaces
        self,
        request: Request,
        applied: Any,
        envelope: SimulatedEnvelope,
        floor_area_in_m2: Optional[float],
        database: Optional[CostDatabase] = None,
        whitelist: Optional[Whitelist] = None,
        simulated: SimulatedPurchases = SimulatedPurchases(),
        simulated_before: SimulatedPurchases = SimulatedPurchases(),
    ) -> None:
        """Bind the stage's request, its applied package and the areas of the building it simulates.

        Args:
            request: The validated request.
            applied: The stage's applied package; its acted-on occurrences are priced.
            envelope: The areas of the Building the stage simulates.
            floor_area_in_m2: The conditioned floor area, or None when the Building carries none.
            database: The cost database whose rows decide which parts are priced and registered; the shipped one, which
                every RenoVisor calculation is priced against, when omitted.
            whitelist: The list *applied* was made with; the committed one when omitted. The part the house has of a
                measure it lists stays out of the economics, as the measure does.
            simulated: The marks of the package: its occurrences that are priced from a component, and not here.
            simulated_before: The marks of what the building has already, likewise.
        """
        self._request = request
        self._applied = applied
        self._envelope = envelope
        self._floor_area_in_m2 = floor_area_in_m2
        self._simulated = simulated
        self._simulated_before = simulated_before
        self._country = request.country.value
        self._database = database if database is not None else UnknownAge.database()
        self._listed = self.listed_measures(whitelist if whitelist is not None else Whitelist.load())
        acted_on = {line.id for line in applied.measures if line.status in MappingReport.ACTED_ON_STATUSES}
        self._occurrences = [
            measure for measure in applied.occurrences
            if measure.id in self.COSTS and measure.id in acted_on and not measure.stage_zero and measure.id not in simulated.measures()
        ]

    @staticmethod
    def listed_measures(whitelist: Whitelist) -> FrozenSet[str]:
        """Return the ids of the measures ``not_implemented_yet.yaml`` lists as a whole, not only one option or value."""
        return frozenset(entry.item for entry in whitelist.entries() if entry.kind is ItemKind.MEASURE and "." not in entry.item)

    @classmethod
    def stated_leaves(cls, document: Mapping[str, Any], whitelist: Whitelist) -> List[Tuple[str, Any, str]]:
        """Return the inventory options read for the parts the house has, for the ``used`` lines of the mapping report.

        Read are the type, the size and the installation year of every part a measure may renew. A measure the list
        names as a whole is skipped, since nothing reads its occurrence then. Example: a roof covering stated as
        ``{type_of_system: slate, installation_year: 1990}`` gives two leaves once ``roof_covering`` is off the list.

        Args:
            document: The request as read.
            whitelist: The list the translation asks.

        Returns:
            One ``(request path, value, sentence)`` per option, in the order of :attr:`COSTS`.
        """
        listed = cls.listed_measures(whitelist)
        stated = document.get(InventoryPaths.ROOT, {}).get("already_performed_measures") or {}
        leaves: List[Tuple[str, Any, str]] = []
        for measure_id, cost in cls.COSTS.items():
            parts = [part for part in cost.parts if part.renewal in cls.COUNTERPART_RULES]
            occurrence = stated.get(measure_id)
            if not parts or measure_id in listed or not isinstance(occurrence, Mapping):
                continue
            names = {name for part in parts for name in (part.choice.option, part.when, part.option) if name} | {UnknownAge.INSTALLATION_YEAR_KEY}
            leaves.extend(
                (InventoryPaths.occurrence_option(measure_id, name), value, cls.INVENTORY_USED_NOTE)
                for name, value in occurrence.items() if name in names and value is not None
            )
        return leaves

    def build(self, result: Any) -> Tuple[List[SubjectCostFacts], List[ExistingAsset]]:
        """Return the subjects and register entries of the measures without a component, and of the parts they leave alone.

        Two groups: every part an unmarked measure of the stage buys, and every part the house has that no measure of the stage
        renews (:meth:`_existing_parts`). Each subject is recorded on *result*: the subject map, the unpriced and
        costless subjects, the notes, the subjects of the comparison a bought part replaces, and an approximated line for
        every default the subject takes (a class or a size nothing states, a mid-life year). A plan that leaves
        oil heating also pays for the tank's removal (`OilTankRemoval`), which is part of its heating measure.

        Args:
            result: The `EconomicContextResult` being assembled.

        Returns:
            ``(subjects, register entries)``.
        """
        subjects: List[SubjectCostFacts] = []
        assets: List[ExistingAsset] = []
        for measure in self._occurrences:
            cost = self.COSTS[measure.id]
            parts = [part for part in cost.parts if self.applies(measure, part, self._stated_in_house(measure.id))]
            if not parts:
                self._declare_without_parts(measure.id, cost, result)
                continue
            for part in parts:
                facts, asset = self._part(measure, part, cost, result)
                subjects.append(facts)
                if asset is not None:
                    assets.append(asset)
        kept, kept_assets = self._existing_parts({item.subject for item in subjects}, result)
        removal = OilTankRemoval.subject(self._request.house_document, self._applied.house, result)
        return subjects + kept + ([] if removal is None else [removal]), assets + kept_assets

    def _declare_without_parts(self, measure_id: str, cost: MeasureCost, result: Any) -> None:
        """Give a measure none of whose parts applies its subject: costless when that means nothing is bought."""
        if cost.nothing_bought is not None:
            result.declare_nothing_bought(measure_id, cost.nothing_bought)
            return
        result.purchase_places.add(measure_id, PurchasePlace.REQUEST)
        result.subjects[measure_id] = measure_id
        result.unpriced_subjects.append(measure_id)
        result.subject_notes[measure_id] = self.UNSTATED_PARTS_NOTE.format(options=", ".join(str(part.when) for part in cost.parts))

    def _part(
        self, measure: Measure, part: CostPart, cost: MeasureCost, result: Any
    ) -> Tuple[SubjectCostFacts, Optional[ExistingAsset]]:
        """Build the subject of one part a measure buys and, for a part the house has, its register entry.

        Args:
            measure: The occurrence.
            part: The part it buys.
            cost: The measure's cost entry, for its scope.
            result: The result being assembled.

        Returns:
            ``(subject, register entry or None)``.
        """
        subject = part.subject(measure.id)
        asset_class = self._chosen_class(measure, part, result)
        sized = self._size(measure, part)
        facts = self._facts(part, asset_class, sized, self._band(measure.id) if part.suffix is None and part.size in self.AREA_BASES else None, measure)
        house = self._house_occurrence(measure.id, part)
        result.replaces_subjects[subject] = [] if house is None else [part.existing_subject(measure.id)]
        asset = None if house is None or facts.price_is_unknown else self._replaced_asset(house, part, facts, sized.remarks, result)
        self._record(subject, measure.id, facts, [cost.scope, *sized.unpriced_because, *sized.remarks], result)
        return SubjectCostFacts(subject=subject, facts=facts), asset

    def _existing_parts(self, bought: Set[str], result: Any) -> Tuple[List[SubjectCostFacts], List[ExistingAsset]]:
        """Return a subject and a register entry for every part the house has that no measure of the stage renews.

        The register holds the part as kept, so the engine charges nothing in year 0 and renews it like for like at the
        end of its service life. This is what the comparison without renovation pays for a roof that wears out, and what
        a plan pays until the stage that replaces the roof. A part that a simulated unit replaces, e.g. the evaporative cooler
        a split unit takes the place of, gets only its register entry, bound to that unit's subject. A part without a cost row is unpriced, as a bought one is. A
        measure ``not_implemented_yet.yaml`` lists leaves its part out, as does an element the house does not have.

        Args:
            bought: The subjects the stage's measures buy; the part one of them renews is not kept.
            result: The result being assembled; the subjects enter its map with no measure.

        Returns:
            ``(subjects, register entries)``, in the order of :attr:`COSTS`.
        """
        subjects: List[SubjectCostFacts] = []
        assets: List[ExistingAsset] = []
        for measure_id, cost in self.COSTS.items():
            for part in cost.parts:
                house = None if measure_id in self._listed or part.subject(measure_id) in bought else self._house_occurrence(measure_id, part)
                if house is None or (part.element is not None and self._envelope.area_of(part.element) is None):
                    continue
                successor = self._simulated.facts_of(measure_id)
                if successor is not None:
                    replaced = self._replaced_asset(house, part, successor, [], result)
                    assets.extend([] if replaced is None else [replaced])
                    continue
                subject = part.existing_subject(measure_id)
                asset_class = self._chosen_class(house, part, result)
                sized = self._size(house, part)
                if part.size is SizeBasis.STATED_AREA and self._stated_size(house, part) is None:
                    self.assume_size(house, str(part.option), sized.size, sized.size_unit, "", result)
                facts = self._facts(part, asset_class, sized, None, house)
                self._record(subject, None, facts, [self.EXISTING_PART_NOTE, cost.scope, *sized.unpriced_because, *sized.remarks], result)
                subjects.append(SubjectCostFacts(subject=subject, facts=facts))
                assets.append(self.register_entry(house, facts, subject, [], result))
        return subjects, assets

    def _facts(
        self, part: CostPart, asset_class: ComponentType, sized: SizedPart, band: Optional[RequestCostBand], occurrence: Measure
    ) -> ComponentCostFacts:
        """Return the cost facts of one part: priced by the request's band, else by the row, else unpriced.

        A class without a row takes the engine's fallback service life and no embodied CO2. Example: a render over
        173 m2 with a band of 20 to 40 EUR/m2 costs 3,460 to 6,920 EUR, whether the database has a row for it or not. A part
        with a price and a row books its layer's own embodied CO2 where the occurrence states the layer (:meth:`layer_carbon`).

        Args:
            part: The part.
            asset_class: The class it is bought as.
            sized: Its size; the reasons it is unpriced and the remarks on a missing row and on the layer's CO2 are added here.
            band: The per-m2 band of the request, or None.
            occurrence: The planned occurrence or the house's own: its measure names the band's place in the request, its
                options state the layer.

        Returns:
            The facts.
        """
        has_row = self._database.has_device_entry(asset_class, self._country)
        life_in_years = ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS
        if not has_row:
            missing = {"asset_class": asset_class.name, "country": self._country, "life": life_in_years}
            if band is None:
                sized.unpriced_because.append(self.NO_ROW_NOTE.format(**missing))
            else:
                sized.remarks.append(self.BAND_WITHOUT_ROW_NOTE.format(**missing))
        unpriced = bool(sized.unpriced_because)
        stated: Dict[str, StatedProvenance] = {"size": sized.size_statement}
        overrides: Dict[str, Any] = {}
        if not has_row:
            overrides.update(lifetime_override_in_years=life_in_years, lifetime_is_engine_fallback=True)
        if unpriced or not has_row:
            overrides.update(embodied_co2_override_in_kg=0.0)
        else:
            carbon = self.layer_carbon(occurrence, part, sized.size)
            sized.remarks.extend([carbon.note] if carbon.note else [])
            if carbon.mass_in_kg is not None:
                stated.update(carbon.stated)
                overrides.update(embodied_co2_override_in_kg=carbon.mass_in_kg, override_source=carbon.stated[LayerCarbon.FIELD].source_text)
        if unpriced:
            zero = UncertainValue.exact(0.0)
            overrides.update(
                investment_cost_override_in_euro=zero, installation_cost_override_in_euro=zero, price_is_unknown=True,
                override_source="; ".join(sized.unpriced_because),
            )
        elif band is not None:
            minimum, maximum = band.minimum_in_euro_per_m2 * sized.size, band.maximum_in_euro_per_m2 * sized.size
            overrides.update(
                investment_cost_override_in_euro=UncertainValue(best_estimate=(minimum + maximum) / 2.0, minimum=minimum, maximum=maximum),
                installation_cost_override_in_euro=UncertainValue.exact(0.0),
                override_source=f"the request's measures[{occurrence.id}].cost block, over {sized.size:g} m2",
            )
            stated["investment_cost_override_in_euro"] = band.investment_provenance(InventoryPaths.package_measure_of(self._request.document, occurrence.id))
        return ComponentCostFacts(
            asset_class=asset_class, size=sized.size, size_unit=sized.size_unit, count=sized.count, own_register_entry=True,
            one_off=part.renewal is Renewal.ONE_OFF, renewal_priced_by_successor=part.renewal in self.COUNTERPART_RULES,
            stated_provenance=stated, **overrides,
        )

    @classmethod
    def layer_carbon(cls, occurrence: Measure, part: CostPart, area_in_m2: float) -> LayerCarbon:
        """Return the embodied CO2 of a part that is an insulation layer, from the material and the thickness its occurrence states.

        Example: a foundation insulation stated as 100 mm of XPS over 59.34 m2 books 1,306 kg, where the Irish row of its class
        holds 13 kg/m2, 771 kg. With the material or the thickness unstated nothing says what is installed, so the class's
        figure stays.

        Args:
            occurrence: The planned occurrence or the house's own.
            part: The part.
            area_in_m2: The part's size.

        Returns:
            The CO2 with its origin and note; without a mass where the class's figure stays.
        """
        material, thickness_in_mm = occurrence.options.get(cls.MATERIAL_OPTION), occurrence.options.get(cls.THICKNESS_OPTION)
        if not part.is_insulation_layer or material is None or thickness_in_mm is None:
            return LayerCarbon(None, {})
        return LayerCarbon.of_material(material, thickness_in_mm, area_in_m2)

    @staticmethod
    def _record(subject: str, measure_id: Optional[str], facts: ComponentCostFacts, notes: List[Optional[str]], result: Any) -> None:
        """Enter one subject on *result*: its measure (None for a part of the house), its unpriced flag and its note."""
        result.subjects[subject] = measure_id
        if measure_id is not None:
            result.purchase_places.add(measure_id, PurchasePlace.REQUEST)
        if facts.price_is_unknown:
            result.unpriced_subjects.append(subject)
        stated = [text for text in notes if text]
        if stated:
            result.subject_notes[subject] = "; ".join(stated)

    def _house_occurrence(self, measure_id: str, part: CostPart) -> Optional[Measure]:
        """Return the house's own occurrence of a part a measure may renew, or None when the house does not have it or simulates it.

        A ``REGISTER`` part is always there, with whatever the inventory states of it; a ``REGISTER_WHEN_PRESENT`` part
        only when the inventory states it, and one with a ``when`` option only when that very option is stated. Example:
        an inventory with ``other_electricity_generation: {rated_power_wind_in_watt: 3000}`` gives the wind part and not
        the hydro part.
        """
        if part.renewal not in self.COUNTERPART_RULES or measure_id in self._simulated_before.measures():
            return None
        stated = self._stated_in_house(measure_id)
        if stated is None:
            return Measure(id=measure_id, options={}, stage_zero=True) if part.renewal is Renewal.REGISTER else None
        occurrence = Measure.of_occurrence(measure_id, stated, stage_zero=True)
        return occurrence if self.applies(occurrence, part, None) else None

    def _stated_in_house(self, measure_id: str) -> Optional[Mapping[str, Any]]:
        """Return the stage-0 occurrence of a measure: what the house has of it, or None when it has none or nobody said.

        Example: the mockup's ``facade_surface: {}`` is an empty mapping (the house has a facade, nothing more is known);
        ``ventilation_system: none`` and an absent key are None.
        """
        existing = self._inventory_entry(measure_id)
        return existing if isinstance(existing, Mapping) else None

    def _inventory_entry(self, measure_id: str) -> Any:
        """Return what the inventory writes for a measure: an occurrence, the word ``none``, or None when nobody said."""
        return (self._request.document.get(InventoryPaths.ROOT, {}).get("already_performed_measures") or {}).get(measure_id)

    def _is_unstated_in_house(self, measure_id: str, option: str) -> bool:
        """Return whether the inventory says nothing of one option: no occurrence, a null one, or one without the option.

        Example: for the cars of ``vehicles``, an absent key and ``vehicles: {}`` are True. ``vehicles: none`` is False: it
        states that the household has no car.
        """
        stated = self._stated_in_house(measure_id)
        if stated is None:
            return bool(self._inventory_entry(measure_id) != InventorySchema.NOT_PERFORMED)
        return stated.get(option) is None

    def _option_path(self, occurrence: Measure, option: str) -> str:
        """Return the request path of one option of a planned occurrence, or of the house's own."""
        if occurrence.stage_zero:
            return InventoryPaths.occurrence_option(occurrence.id, option)
        return f"{InventoryPaths.package_measure_of(self._request.document, occurrence.id)}.options.{option}"

    def _chosen_class(self, occurrence: Measure, part: CostPart, result: Any) -> ComponentType:
        """Return the class of one part of an occurrence: its own choice, else the house's, else the default.

        The default is recorded as an approximated line at the option's request path.

        Raises:
            TranslatorError: If nothing states a value the choice has a class for, and it has no default.
        """
        choice = part.choice
        if choice.option is None:
            assert choice.default is not None, f"{occurrence.id}: a part of one class names it"
            return choice.default
        for options in (occurrence.options, self._stated_in_house(occurrence.id) or {}):
            if options.get(choice.option) in choice.by_value:
                return choice.by_value[options[choice.option]]
        if choice.default is None:
            value = occurrence.options.get(choice.option)
            raise TranslatorError(self.NO_CLASS_MESSAGE.format(measure_id=occurrence.id, option=choice.option, value=value))
        name = choice.default.name
        note = (
            self.ASSUMED_CLASS_NOTE.format(option=choice.option, asset_class=name, like="") if occurrence.stage_zero
            else self.DEFAULT_CLASS_NOTE.format(option=choice.option, asset_class=name)
        )
        result.approximations.append((self._option_path(occurrence, choice.option), name, note))
        return choice.default

    def _size(self, occurrence: Measure, part: CostPart) -> SizedPart:
        """Return the size of one part of an occurrence by its basis, with the statement of where it came from.

        Raises:
            TranslatorError: If an area basis reads an element the house does not have, or the Building carries no
                conditioned floor area.
        """
        basis = part.size
        if basis in self.STATEMENTS_OF_ONE:
            return SizedPart(1.0, Units.ANY, 1, RequestCostOrigins.translator_computation(self.STATEMENTS_OF_ONE[basis]))
        if basis is SizeBasis.CARS_CHARGED_AT_HOME:
            chargers = self.home_chargers_bought(occurrence.options, self._stated_in_house(occurrence.id), str(part.option))
            statement = RequestCostOrigins.translator_computation(
                "the number of the occurrence's electric cars charged at home or mixed beyond those the household already charges there, "
                "one home charger each"
            )
            assumed = [self.NO_CARS_STATED_NOTE] if self._is_unstated_in_house(occurrence.id, str(part.option)) else []
            return SizedPart(1.0, Units.ANY, chargers, statement, remarks=assumed)
        if basis is SizeBasis.FLOOR_AREA:
            if self._floor_area_in_m2 is None:
                raise TranslatorError(f"the measure '{occurrence.id}' is sized by the conditioned floor area, which the Building does not carry")
            return SizedPart(self._floor_area_in_m2, Units.SQUARE_METER, 1, RequestCostOrigins.request_field(InventoryPaths.CONDITIONED_FLOOR_AREA))
        stated = self._stated_size(occurrence, part)
        if stated is not None:
            path = self._option_path(occurrence, str(part.option))
            return SizedPart(stated, self.STATED_SIZE_UNITS[basis], 1, RequestCostOrigins.request_field(path, self.POWER_DETAILS.get(basis)))
        return self._unsized(part) if basis in self.POWER_DETAILS else self._element_size(occurrence.id, part)

    def _unsized(self, part: CostPart) -> SizedPart:
        """Return one unpriced unit for a part whose rated power the request leaves unstated.

        It is booked in the unit its class is priced by, 1 kW, because the cost engine stops at a size in another unit.
        """
        unsized = RequestCostOrigins.translator_computation("one unit of unstated power")
        return SizedPart(1.0, self.STATED_SIZE_UNITS[part.size], 1, unsized, unpriced_because=[self.UNSIZED_NOTE.format(what=str(part.option))])

    def _element_size(self, measure_id: str, part: CostPart) -> SizedPart:
        """Return a part's size in m2 from the area of its envelope element: the element, the roof covering or the perimeter strip."""
        assert part.element is not None, f"{measure_id}: an area basis names its element"
        area = self._area(measure_id, part.element)
        if part.size is SizeBasis.ROOF_COVERING_AREA and self._is_under_unheated_attic(measure_id):
            pitch_in_degree, source = self._roof_pitch()
            return SizedPart(area / math.cos(math.radians(pitch_in_degree)), Units.SQUARE_METER, 1, RequestCostOrigins.translator_computation(
                f"the roof element's {area:g} m2 is the ceiling under an unheated attic ({self.ATTIC_PATH}), so the covering "
                f"is that area divided by the cosine of a {pitch_in_degree:g} degree pitch, {source}"
            ))
        if part.size is SizeBasis.PERIMETER_AREA:
            edge_in_m = self._envelope.exposed_edge_length_in_m(self._general().get("number_of_storeys"))
            return SizedPart(edge_in_m * self.PERIMETER_STRIP_HEIGHT_IN_M, Units.SQUARE_METER, 1, RequestCostOrigins.translator_computation(
                f"the exposed edge of the ground floor ({edge_in_m:.2f} m: facade, windows and doors divided by the number of storeys and "
                f"the room height) times a {self.PERIMETER_STRIP_HEIGHT_IN_M:g} m strip of insulation"
            ))
        return SizedPart(area, Units.SQUARE_METER, 1, RequestCostOrigins.element_area(part.element, self._envelope.stated_area(part.element) is not None))

    def _area(self, measure_id: str, element: ThermalElement) -> float:
        """Return one element's simulated area, refusing a measure on an element the house does not have."""
        area = self._envelope.area_of(element)
        if area is None:
            raise TranslatorError(
                f"the economics-only measure '{measure_id}' is sized by the element '{element.value}', but the house has none "
                f"of it: state the element's area (building_config.envelope_details.{element.value}.area_in_m2) or drop the measure"
            )
        return area

    def _is_under_unheated_attic(self, measure_id: str) -> bool:
        """Return whether the roof element is the ceiling under a cold, pitched roof space.

        The inventory states it, or a planned insulation of that ceiling needs it (:class:`~hisim.renovisor.house_needs.HouseNeeds`).
        The second counts only for a covering the package buys. The covering the house keeps costs the same with and without the
        package.
        """
        attic = self._general().get("attic")
        if attic is None and any(measure.id == measure_id for measure in self._request.measures):
            attic = {path: value for path, value, _ in HouseNeeds.assumptions(self._request.document)}.get(self.ATTIC_PATH)
        return attic == self.UNHEATED_ATTIC and self._request.house.building.roof.shape is not RoofShape.FLAT

    def _general(self) -> Mapping[str, Any]:
        """Return the general facts of the building the request states, e.g. its attic and its storeys."""
        general: Mapping[str, Any] = self._request.document.get(InventoryPaths.ROOT, {}).get("building_config", {}).get("general", {})
        return general

    def _roof_pitch(self) -> Tuple[float, str]:
        """Return the pitch of the roof in degrees, and where it came from.

        It is the pitch of the largest roof face the inventory lists. A flat face and one steeper than
        :attr:`STEEPEST_ROOF_IN_DEGREE` are no pitched roof, e.g. a garage roof or a wall; of faces without an area the
        first counts. Without a pitched face it is the pitch the translator gives a photovoltaic array on a pitched roof.
        """
        pitched = [
            face for face in FaceRecords.roof_faces(self._request.document[InventoryPaths.ROOT])
            if 0.0 < float(face["tilt_in_degree"]) <= self.STEEPEST_ROOF_IN_DEGREE
        ]
        if not pitched:
            return RoofDefaults.TILT_BY_ROOF_SHAPE[RoofShape.PITCHED.value], "assumed, since the inventory lists no pitched roof face"
        largest = max(pitched, key=lambda face: float(face.get(FaceRecords.FACE_AREA) or 0.0))
        return float(largest["tilt_in_degree"]), f"that of the largest roof face listed ({InventoryPaths.ROOF_FACES})"

    def _band(self, measure_id: str) -> Optional[RequestCostBand]:
        """Return the per-m2 band the package's entry of the measure carries, or None."""
        for raw in self._request.document.get(InventoryPaths.PACKAGE, {}).get("measures", []):
            if isinstance(raw, Mapping) and raw.get("id") == measure_id:
                return RequestCostBand.of_block(raw.get(RequestCostOrigins.COST_KEY))
        return None

    def _replaced_asset(
        self, house: Measure, part: CostPart, new: ComponentCostFacts, remarks: List[str], result: Any
    ) -> Optional[ExistingAsset]:
        """Return the register entry of the part the house has, which a new part replaces, or None.

        The entry is of the class and the size the inventory states; what it leaves unstated is taken from the new part,
        with an approximated line.
        Example: a 2.5 kW evaporative cooler of the house is registered with 2.5 kW when a 7 kW split unit replaces it. A
        counterpart whose class has no cost row stays out: the engine could not price its removal, and *remarks* says so.

        Args:
            house: The house's own occurrence.
            part: The part.
            new: The facts of the part that replaces it.
            remarks: The notes of the new part's subject; extended when the counterpart stays out.
            result: The result being assembled, for the approximated lines.

        Returns:
            The entry, bound to the new part's subject.
        """
        choice = part.choice
        asset_class = choice.default if choice.option is None else choice.by_value.get(house.options.get(choice.option))
        if asset_class is None:
            asset_class = new.asset_class
            note = self.ASSUMED_CLASS_NOTE.format(option=choice.option, asset_class=asset_class.name, like=self.LIKE_THE_NEW_PART)
            result.approximations.append((self._option_path(house, str(choice.option)), asset_class.name, note))
        if not self._database.has_device_entry(asset_class, self._country):
            remarks.append(self.UNREGISTERED_NOTE.format(asset_class=asset_class.name, country=self._country))
            return None
        size = self._stated_size(house, part)
        if size is None:
            size = new.size
            if part.size in self.STATED_SIZE_UNITS:
                self.assume_size(house, str(part.option), size, new.size_unit, self.LIKE_THE_NEW_PART, result)
        old = replace(new, asset_class=asset_class, size=size)
        replaced_by = choice.classes() if new.asset_class in choice.classes() else [new.asset_class]
        return self.register_entry(house, old, part.subject(house.id), replaced_by, result)

    def assume_size(self, house: Measure, option: str, size: float, size_unit: Units, like: str, result: Any) -> None:
        """Record the approximated line of a size the inventory leaves unstated, at the option's inventory path."""
        note = self.ASSUMED_SIZE_NOTE.format(option=option, size=size, unit=size_unit.value, like=like)
        result.approximations.append((self._option_path(house, option), size, note))

    def register_entry(
        self, house: Measure, old: ComponentCostFacts, subject: str, replaced_by: List[ComponentType], result: Any
    ) -> ExistingAsset:
        """Return the register entry of a part the house has, dated by the inventory or else at mid-life.

        Args:
            house: The house's own occurrence, for its ``installation_year``.
            old: The class and the size of the part.
            subject: The subject the entry is bound to: the part itself when it is kept, else the part that replaces it.
            replaced_by: The classes that replace it; empty for a kept part.
            result: The result being assembled, for the mid-life year's approximated line.

        Returns:
            The entry.
        """
        path = self._option_path(house, UnknownAge.INSTALLATION_YEAR_KEY)
        year = UnknownAge.stated_year(house.options)
        origin: InstallationYearOrigin = InstallationYearOrigin.REQUEST
        pointer: Optional[str] = InventoryPaths.pointer(path)
        if year is None:
            year, note = UnknownAge.installation_year(old.asset_class, self._country, self._request.house.building.construction_year)
            origin, pointer = InstallationYearOrigin.MID_LIFE_DEFAULT, None
            result.approximations.append((path, year, note))
        return ExistingAsset(
            asset_class=old.asset_class, size=old.size, size_unit=old.size_unit, installation_year=year, is_functional=True,
            replaced_by_asset_classes=replaced_by, anyway_share=AnywayShareByPlacement.LIKE_FOR_LIKE,
            installation_year_origin=origin, installation_year_request_pointer=pointer, subject=subject,
        )

    def _stated_size(self, occurrence: Measure, part: CostPart) -> Optional[float]:
        """Return the size an occurrence states for a part: an area in m2 or a rated power in kW, or None.

        Example: ``{"area_in_m2": 12.5}`` gives 12.5 for a window shading, and ``{"rated_power_wind_in_watt": 3000}`` gives
        3.0 for a wind turbine. A part whose basis reads no option gives None.

        Args:
            occurrence: The planned occurrence or the house's own.
            part: The part.

        Returns:
            The size in the unit of :attr:`STATED_SIZE_UNITS`, or None when nothing states one.
        """
        if part.size not in self.STATED_SIZE_UNITS:
            return None
        value = occurrence.options.get(str(part.option))
        if part.size is SizeBasis.STATED_AREA:
            return positive_number(value)
        watts = CoolingUnit.stated_capacity_in_watt(occurrence.options) if part.size is SizeBasis.COOLING_CAPACITY else positive_number(value)
        return None if watts is None else watts / self.WATT_PER_KILOWATT

    @classmethod
    def applies(cls, measure: Measure, part: CostPart, existing: Optional[Mapping[str, Any]]) -> bool:
        """Return whether an occurrence has one part: a planned one buys it, and the house has it by a stage-0 one.

        A part with a ``when`` option is there when that option is true or a positive number (a rated power); a home
        charger only when the occurrence charges more electric cars at home than the household already does. Every other
        part is always there. Example: ``roof_covering`` with ``reflective_paint: false`` buys its covering and not the
        paint, and a house whose ``other_electricity_generation`` states a wind power has a wind turbine and no hydro turbine.

        Args:
            measure: The occurrence.
            part: One part of its measure's cost entry.
            existing: What the house already has of the measure, or None when it has none or nobody said.

        Returns:
            Whether the occurrence has the part.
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
            existing: What the house already has of the measure, or None when it has none or nobody said.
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
