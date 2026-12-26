"""The closed vocabularies a calculation request carries, spelled as the catalogue spells them.

A *vocabulary* here is a finite set of strings that may appear in a RenoVisor calculation request:
the seventeen heat generators, the three heat distribution systems, and so on. Decision D-B of
``roadmap/renovisor/challenges.md`` §13 fixed the wire spelling as the measure catalogue's own --
lowercase ``snake_case`` -- and reconciled it with HiSim's ``UPPER_SNAKE`` convention by giving
every enum here the catalogue's string as its *value* while keeping the member name in HiSim's
spelling::

    from hisim.renovisor.vocabulary import HeatGenerator
    HeatGenerator.AIR_SOURCE_HEAT_PUMP.value    # 'air_source_heat_pump', what the request carries
    HeatGenerator.AIR_SOURCE_HEAT_PUMP.name     # 'AIR_SOURCE_HEAT_PUMP', how HiSim would spell it

So the "map" between the two vocabularies is the enum definition itself, there is no value table
anywhere, and the energy-system file keeps writing member names. Where a request value must reach
a HiSim enum that already exists, the vocabulary carries the translation as a property of the
member rather than as a lookup table: :attr:`HeatDistributionType.hisim_member` is the whole
mapping of §3.7 of the contract.

Nothing is added here that a request cannot carry. Every value below is a string the vendored
``measures.yaml`` (at the contract commit ``hisim/renovisor/contract/PINNED.yaml`` records) or
``calculation-request.schema.json`` spells, and ``tests/renovisor/test_vocabulary.py`` asserts
that member for member, so the two cannot drift.
"""

from enum import Enum
from typing import Optional, Tuple

from hisim import loadtypes as lt
from hisim.loadtypes import HeatDistributionSystemType


class HeatGenerator(str, Enum):
    """The device that produces space heat, as the house model's ``heating.type_of_system`` names it.

    These are sixteen of the eighteen values of the catalogue's ``heating_system.type_of_system``
    option, which a home inventory states under ``already_performed_measures.heating_system`` and a
    package installs with the ``heating_system`` measure (route E: one vocabulary for both). The two
    the catalogue added with contract ``12da9bb`` are no member: ``electric_storage_heater`` is
    written as its stand-in (``MeasureRegistry.GENERATOR_STAND_INS``), and ``micro_chp`` is refused
    (``SemanticChecks.UNSUPPORTED_GENERATORS``). v1's ``solid_fuel_heating`` is gone with the v1
    request: the catalogue has no such value.

    Not every member has its own model. Which ones are approximated by another and which are
    accepted without acting on them is not decided here but in ``not_implemented_yet.yaml``; this
    class only says what the word is.
    """

    AIR_SOURCE_HEAT_PUMP = "air_source_heat_pump"
    GROUND_SOURCE_HEAT_PUMP = "ground_source_heat_pump"
    HYBRID_HEAT_PUMP = "hybrid_heat_pump"
    ELECTRIC_HEATING = "electric_heating"
    BIOMASS_HEATING = "biomass_heating"
    PELLET_HEATING = "pellet_heating"
    WOODCHIP_HEATING = "woodchip_heating"
    DISTRICT_HEATING = "district_heating"
    HVO_HEATING = "hvo_heating"
    HYDROGEN_HEATING = "hydrogen_heating"
    CONVENTIONAL_GAS_HEATING = "conventional_gas_heating"
    CONVENTIONAL_OIL_HEATING = "conventional_oil_heating"
    CONVENTIONAL_LPG_HEATING = "conventional_lpg_heating"
    CONDENSING_GAS_HEATING = "condensing_gas_heating"
    CONDENSING_OIL_HEATING = "condensing_oil_heating"
    CONDENSING_LPG_HEATING = "condensing_lpg_heating"

    @classmethod
    def heat_pumps(cls) -> Tuple["HeatGenerator", ...]:
        """Return the three generators that are heat pumps.

        The translator writes a flow temperature only for them, and a request may state a rated
        SCOP only for them (renovisorissues #8).
        """
        return (cls.AIR_SOURCE_HEAT_PUMP, cls.GROUND_SOURCE_HEAT_PUMP, cls.HYBRID_HEAT_PUMP)

    @classmethod
    def without_water_circuit(cls) -> Tuple["HeatGenerator", ...]:
        """Return the generators that heat without a water circuit, so a house heated by them has no emitters.

        Direct electric heating heats the room air: its twin has no heat distribution controller, so it has no
        design-supply class (:meth:`design_supply_class`) and the request's set-point check skips it
        (``SemanticChecks.GENERATORS_WITHOUT_WATER_CIRCUIT``). ``tests/renovisor/test_translate.py`` pins this
        tuple to the translated twins.
        """
        return (cls.ELECTRIC_HEATING,)

    def design_supply_class(self) -> lt.DesignSupplyClass:
        """Return the design-supply class of this generator: which column of the emitters' design point table it feeds.

        A heat pump (:meth:`heat_pumps`) is ``LOW_TEMPERATURE``, every other generator with a water circuit
        ``CONVENTIONAL`` (owner decision D11 of 2026-12-10, ``roadmap/emitters_and_room_temperature_spec.md``
        §4.8.4). For example, radiators designed for ``air_source_heat_pump`` are 55/45 °C, for
        ``condensing_gas_heating`` 70/55 °C (``EmitterDesign.for_type_and_class``). The translator uses it for the
        emitters' design point before the run. The run's own controller reads the same class from the generator
        twin's sizing fact ``generator_design_supply_class`` when its field is left ``AUTO``, as in HiSim's own twins;
        a translated file states the field explicitly. ``tests/renovisor/test_vocabulary.py`` holds the two equal for
        every generator.

        Returns:
            The class.

        Raises:
            ValueError: For a generator without a water circuit (:meth:`without_water_circuit`), direct electric
                heating, which heats the room air, so it has no emitters to design.
        """
        if self in HeatGenerator.without_water_circuit():
            raise ValueError(f"{self.value} has no water circuit, so it has no design-supply class")
        if self in HeatGenerator.heat_pumps():
            return lt.DesignSupplyClass.LOW_TEMPERATURE
        return lt.DesignSupplyClass.CONVENTIONAL

    @classmethod
    def boilers(cls) -> Tuple["HeatGenerator", ...]:
        """Return the eleven generators that burn a fuel in a boiler HiSim simulates.

        The translator runs them on a boiler twin, whose installation year picks the boiler's
        efficiency row (``translate._boiler_installation_year``).
        """
        return (
            cls.CONDENSING_GAS_HEATING,
            cls.CONVENTIONAL_GAS_HEATING,
            cls.CONVENTIONAL_LPG_HEATING,
            cls.CONDENSING_LPG_HEATING,
            cls.CONVENTIONAL_OIL_HEATING,
            cls.CONDENSING_OIL_HEATING,
            cls.HVO_HEATING,
            cls.PELLET_HEATING,
            cls.BIOMASS_HEATING,
            cls.WOODCHIP_HEATING,
            cls.HYDROGEN_HEATING,
        )


class HeatDistributionType(str, Enum):
    """How the heat reaches the rooms, as ``heat_distribution.type_of_system`` names it.

    ``SURFACE_HEATING`` is underfloor or wall heating, ``LOW_TEMPERATURE_RADIATOR`` an oversized
    radiator sized for a heat pump, and ``CONVENTIONAL_RADIATOR`` an ordinary one. HiSim owns the
    same vocabulary under different spellings, so the member carries the HiSim member it becomes
    (:attr:`hisim_member`) and the translator writes that member's *name* into the energy-system
    file, which is what ``HeatDistributionController.config.heating_system`` reads.
    """

    SURFACE_HEATING = "surface_heating"
    LOW_TEMPERATURE_RADIATOR = "low_temperature_radiator"
    CONVENTIONAL_RADIATOR = "conventional_radiator"

    @property
    def hisim_member(self) -> HeatDistributionSystemType:
        """Return the HiSim member this request value names.

        Returns:
            ``FLOORHEATING`` for surface heating, ``LOW_TEMPERATURE_RADIATOR`` for the
            low-temperature radiator and ``RADIATOR`` for the conventional one -- the mapping of
            the contract's §3.7, held once and nowhere else.
        """
        if self is HeatDistributionType.SURFACE_HEATING:
            return HeatDistributionSystemType.FLOORHEATING
        if self is HeatDistributionType.LOW_TEMPERATURE_RADIATOR:
            return HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR
        return HeatDistributionSystemType.RADIATOR


class HotWaterSupply(str, Enum):
    """How domestic hot water is produced, as ``hot_water.supply`` names it.

    ``TOGETHER_WITH_HEATING_SYSTEM`` is the common case, in which the generator that heats the
    rooms also makes the hot water. ``SEPARATE_HEAT_PUMP`` is a dedicated hot-water heat pump and
    ``SEPARATE_DIRECT_ELECTRIC`` an immersion heater.
    """

    TOGETHER_WITH_HEATING_SYSTEM = "together_with_heating_system"
    SEPARATE_HEAT_PUMP = "separate_heat_pump"
    SEPARATE_DIRECT_ELECTRIC = "separate_direct_electric"


class VentilationType(str, Enum):
    """The ventilation the dwelling has, as ``ventilation.type_of_system`` names it.

    ``NATURAL`` is windows and leakage alone; ``WINDOW_TRICKLE_VENT`` adds permanent slot vents;
    ``MECHANICAL_EXTRACT`` is a constant-rate extract fan, ``DEMAND_CONTROLLED_EXTRACT`` the same
    with humidity or CO2 control, and ``MECHANICAL_VENTILATION_WITH_HEAT_RECOVERY`` a balanced
    supply-and-extract unit with a heat exchanger.
    """

    NATURAL = "natural"
    WINDOW_TRICKLE_VENT = "window_trickle_vent"
    MECHANICAL_EXTRACT = "mechanical_extract"
    DEMAND_CONTROLLED_EXTRACT = "demand_controlled_extract"
    MECHANICAL_VENTILATION_WITH_HEAT_RECOVERY = "mechanical_ventilation_with_heat_recovery"


class AirTightness(str, Enum):
    """How airtight the envelope is, as ``ventilation.air_tightness`` names it.

    ``AS_BUILT`` is the building as it stands, ``DIY_SEALED`` the result of the homeowner's own
    draught-proofing, and ``PROFESSIONALLY_SEALED`` the result of a measured airtightness job.
    """

    AS_BUILT = "as_built"
    DIY_SEALED = "diy_sealed"
    PROFESSIONALLY_SEALED = "professionally_sealed"


class TemperatureControl(str, Enum):
    """The heating control the dwelling has, as ``temperature_control.type_of_system`` names it.

    ``TRADITIONAL_THERMOSTATS`` is a room thermostat and thermostatic valves;
    ``SMART_HEATING_CONTROL_SYSTEM`` is a scheduling controller with setback. ``ENERGY_MANAGEMENT_SYSTEM`` also runs a heat
    pump on surplus solar power.
    """

    TRADITIONAL_THERMOSTATS = "traditional_thermostats"
    SMART_HEATING_CONTROL_SYSTEM = "smart_heating_control_system"
    ENERGY_MANAGEMENT_SYSTEM = "energy_management_system"


class WhiteAppliances(str, Enum):
    """The state of the large household appliances, as ``appliances.white_appliances`` names it.

    ``EXISTING`` keeps whatever the household has; ``NEW_EFFICIENT`` is the replacement the
    catalogue's ``white_appliances`` measure describes.
    """

    EXISTING = "existing"
    NEW_EFFICIENT = "new_efficient"


class SolarThermalSupplies(str, Enum):
    """What a solar thermal collector feeds, as ``solar_thermal_system.supplies`` names it.

    ``DHW_ONLY`` preheats domestic hot water and touches nothing about space heating, which is by
    far the common case; ``DHW_AND_SPACE_HEATING`` also feeds the heating circuit.
    """

    DHW_ONLY = "dhw_only"
    DHW_AND_SPACE_HEATING = "dhw_and_space_heating"


class CollectorType(str, Enum):
    """The kind of solar thermal collector, as ``solar_thermal_system.collector_type`` names it.

    ``FLAT_PLATE`` is the glazed flat absorber, ``EVACUATED_TUBE`` the vacuum tube array.
    """

    FLAT_PLATE = "flat_plate"
    EVACUATED_TUBE = "evacuated_tube"


class TabulaBuildingType(str, Enum):
    """The TABULA typology of the building, as ``building_config.general.tabula_building_type`` states it.

    The inventory names the typology itself (contract ``12da9bb``), and the translator takes it
    verbatim (calculation-request.md §7.3): single-family house, terraced house, multi-family house
    and apartment block.
    """

    SFH = "SFH"
    TH = "TH"
    MFH = "MFH"
    AB = "AB"


class RetrofitStatus(str, Enum):
    """How far the envelope has been refurbished, as ``building.retrofit_status`` names it.

    Each value selects one TABULA refurbishment variant -- the code's last three digits -- whose
    row supplies every element U-value the request leaves out, and the row's air infiltration and
    thermal-bridge surcharge in every case (§3.4 and §5.3 of the calculation-request
    specification). Absent, the house is ``UNRENOVATED``.
    """

    UNRENOVATED = "unrenovated"
    USUAL_REFURB = "usual_refurb"
    ADVANCED_REFURB = "advanced_refurb"

    @property
    def variant(self) -> str:
        """Return the TABULA variant this status selects: ``001``, ``002`` or ``003``."""
        return {
            RetrofitStatus.UNRENOVATED: "001",
            RetrofitStatus.USUAL_REFURB: "002",
            RetrofitStatus.ADVANCED_REFURB: "003",
        }[self]

    @classmethod
    def of_variant(cls, variant: str) -> Optional["RetrofitStatus"]:
        """Return the status that selects one TABULA variant, or ``None`` for a variant none selects."""
        return next((status for status in cls if status.variant == variant), None)


class RoofShape(str, Enum):
    """The shape of the main roof, as ``building.roof.shape`` names it.

    It has no ``Building`` target: its only effect is the default tilt of a photovoltaic array or
    a solar thermal collector mounted on it (:mod:`hisim.renovisor.constants`).
    """

    PITCHED = "pitched"
    FLAT = "flat"


class FrameMaterial(str, Enum):
    """What a window or door frame is made of, as ``frame_material`` names it.

    Provenance and a measure write target only: ``Building`` has no frame parameter, and the
    element's U-value carries the whole opening.
    """

    WOOD = "wood"
    PLASTIC = "plastic"
    METAL = "metal"
    COMPOSITE = "composite"


class Country(str, Enum):
    """The country the dwelling stands in, as ``location.country`` names it.

    It selects the weather (``Weather.for_location``) and the TABULA country. ``ES`` is in the
    request schema and HiSim has houses, weather and most prices for it, but does not simulate
    closed roller shutters in its summer yet, so a Spanish request is refused with ``location.country.unsupported`` (``SemanticChecks.NOT_SERVED_YET``).
    """

    IE = "IE"
    ES = "ES"
    NL = "NL"


class Provenance(str, Enum):
    """Where a value in ``result.json`` came from, per decision Q21.

    ``SIMULATED`` means HiSim computed it from the simulation, ``MOCKED`` that it is a constant
    standing in for a model that does not exist, and ``PARTIAL`` that a real computation used at
    least one mocked or unreviewed input. This is the only vocabulary in this module that no
    request carries: it belongs to the result payload, and lives here because it is a contract
    vocabulary like the others.
    """

    SIMULATED = "SIMULATED"
    MOCKED = "MOCKED"
    PARTIAL = "PARTIAL"


class PartialReason(str, Enum):
    """Why a value of ``result.json`` is ``PARTIAL``.

    ``SHORT_RUN`` -- the simulated period is shorter than a year and the figure was extrapolated to one.
    ``UNREVIEWED_INPUT`` -- at least one input is a value of HiSim's cost database that nobody has
    checked against its sources: an AI's estimate, or the owner's choice between two of them. ``ENERGY_EFFECT_NOT_SIMULATED`` -- the package carries out a measure that
    changes energy use but has no physics in HiSim (:attr:`EnergyEffect.NOT_SIMULATED`), so the figure leaves out
    its effect on energy use. A leaf lists its reasons in this order, and lists none unless it is
    ``PARTIAL``.
    """

    SHORT_RUN = "short_run"
    UNREVIEWED_INPUT = "unreviewed_input"
    ENERGY_EFFECT_NOT_SIMULATED = "energy_effect_not_simulated"


class EnergyEffect(str, Enum):
    """Whether a measure priced in the lifecycle economics only changes energy use in reality.

    ``NONE`` -- the measure changes no energy use, so pricing it without a simulation target is exact: a facade
    render, a consumer unit, an assessment. ``NOT_SIMULATED`` -- it does change energy use, but HiSim has no physics
    for it yet, so its cost is counted and its effect on energy use is left out: hydraulic balancing lowers the use,
    a dehumidifier raises it. Every economics-only measure states one of the two; there is no default, because a
    forgotten statement would hide the missing effect.
    """

    NONE = "none"
    NOT_SIMULATED = "not_simulated"


class ReportStatus(str, Enum):
    """What the translation did with one request leaf, one measure or one option.

    ``USED`` -- taken as given and written to a HiSim target. ``APPROXIMATED`` -- represented by
    something close but not equal, with the note saying what stands in for what. ``DEFAULTED`` --
    absent from the request and replaced by a documented default, with the value in the line.
    ``NOT_IMPLEMENTED_YET`` -- accepted, written into the house, and left without a target; only
    an entry of ``not_implemented_yet.yaml`` may produce it, and the line carries that entry's
    note verbatim.
    """

    USED = "used"
    APPROXIMATED = "approximated"
    DEFAULTED = "defaulted"
    NOT_IMPLEMENTED_YET = "not_implemented_yet"

    @classmethod
    def worst_of(cls, *statuses: "ReportStatus") -> "ReportStatus":
        """Return the least favourable of several statuses.

        The order is ``used`` < ``defaulted`` < ``approximated`` < ``not_implemented_yet``: a
        default is a documented substitution of an absent value, an approximation replaces a
        value that *was* given, and a not-implemented item drops it. The capability document
        announces the worst status any probe observed, so that a run can never report an option
        worse than the document promised.

        Args:
            *statuses: The statuses observed; at least one.

        Returns:
            The worst of them.

        Raises:
            ValueError: When no status is given, because there is no neutral element to return.
        """
        if not statuses:
            raise ValueError("worst_of needs at least one status")
        order = (cls.USED, cls.DEFAULTED, cls.APPROXIMATED, cls.NOT_IMPLEMENTED_YET)
        return max(statuses, key=order.index)


class ThermalElement(str, Enum):
    """One of the five envelope elements ``house.building`` carries.

    Every envelope measure resolves onto exactly one of them. Each may carry a U-value, which
    lands on ``Building.config.<element>_u_value_in_watt_per_m2_per_kelvin``; one the request
    leaves out stays the TABULA row's of the selected variant. An area lands on
    ``<element>_area_in_m2``.
    The value is the request's own block name, so the element is its own path segment.
    """

    ROOF = "roof"
    FACADE = "facade"
    FLOOR = "floor"
    WINDOW = "window"
    DOOR = "door"
