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

from hisim.components.heating_curve import HeatDistributionSystemType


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

    def usual_design_flow_temperatures_in_celsius(self) -> Tuple[float, float]:
        """Return the lowest and the highest design flow temperature usual for this emitter type, in °C.

        Surface heating 30 to 45 °C: EN 1264-3 limits the floor surface to 29 °C in occupied zones,
        which keeps a floor's design supply below about 45 °C. Low-temperature radiators 35 to 55 °C:
        they are sized for heat-pump flow temperatures, which EN 14825 rates between its
        low-temperature (W35) and its medium-temperature application (W55). Conventional radiators
        55 to 75 °C, the catalogue's own note on them. A value outside its type's range is used as
        stated, and the mapping report names the mismatch (:meth:`design_flow_temperature_mismatch`).

        Returns:
            ``(lowest, highest)``, both in °C.
        """
        if self is HeatDistributionType.SURFACE_HEATING:
            return (30.0, 45.0)
        if self is HeatDistributionType.LOW_TEMPERATURE_RADIATOR:
            return (35.0, 55.0)
        return (55.0, 75.0)

    def design_flow_temperature_mismatch(self, design_flow_temperature_in_celsius: float) -> Optional[str]:
        """Return the report's clause for a design flow temperature outside this type's usual range, or ``None``.

        For example, conventional radiators stated at 45 °C give "45 °C lies outside the 55-75 °C
        usual for conventional_radiator emitters; it is used as stated".

        Args:
            design_flow_temperature_in_celsius: The stated design flow temperature, in °C.

        Returns:
            The clause, or ``None`` when the value lies within
            :meth:`usual_design_flow_temperatures_in_celsius`.
        """
        lowest, highest = self.usual_design_flow_temperatures_in_celsius()
        if lowest <= design_flow_temperature_in_celsius <= highest:
            return None
        return (
            f"{design_flow_temperature_in_celsius:g} °C lies outside the {lowest:g}-{highest:g} °C usual for "
            f"{self.value} emitters; it is used as stated"
        )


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
    ``SMART_HEATING_CONTROL_SYSTEM`` is a scheduling controller with setback.
    """

    TRADITIONAL_THERMOSTATS = "traditional_thermostats"
    SMART_HEATING_CONTROL_SYSTEM = "smart_heating_control_system"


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


class ShadingSystem(str, Enum):
    """Where a window shading device sits and how it is worked, as ``window_shading.type_of_system`` names it.

    The six ``OUTSIDE_*`` devices sit in front of the glass: ``*_EXTERIOR`` on the face of the wall or the window
    (external venetian blinds, awnings, hinged shutters), ``*_IN_WALL`` a roller shutter or blind whose box is built
    into the wall above the window, ``*_IN_WALL_INSULATED`` the same with an insulated box. The three ``INSIDE_*``
    devices are blinds, curtains or films on the room side. ``MANUAL`` and ``AUTOMATED``/``AUTOMATIC`` say how a
    movable device is drawn, ``PERMANENT`` that it is fixed in place. The physics of each lives in
    :class:`hisim.renovisor.constants.ShadingDevices`.
    """

    OUTSIDE_AUTOMATED_EXTERIOR = "outside_automated_exterior"
    OUTSIDE_AUTOMATED_IN_WALL = "outside_automated_in_wall"
    OUTSIDE_AUTOMATED_IN_WALL_INSULATED = "outside_automated_in_wall_insulated"
    OUTSIDE_MANUAL_EXTERIOR = "outside_manual_exterior"
    OUTSIDE_MANUAL_IN_WALL = "outside_manual_in_wall"
    OUTSIDE_MANUAL_IN_WALL_INSULATED = "outside_manual_in_wall_insulated"
    INSIDE_PERMANENT = "inside_permanent"
    INSIDE_MANUAL = "inside_manual"
    INSIDE_AUTOMATIC = "inside_automatic"

    @property
    def is_outside(self) -> bool:
        """Return whether the device sits in front of the glass rather than on the room side."""
        return self.value.startswith("outside_")

    @property
    def is_permanent(self) -> bool:
        """Return whether the device is fixed in place, so it shades all the time rather than when drawn."""
        return self is ShadingSystem.INSIDE_PERMANENT

    @property
    def is_automated(self) -> bool:
        """Return whether a control draws the device rather than the residents."""
        return "_automat" in self.value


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
    request schema and has no ``.N.`` TABULA typology, so a Spanish request is refused with
    ``location.country.unsupported`` until one is chosen -- a data gap, not a feature gap.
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
