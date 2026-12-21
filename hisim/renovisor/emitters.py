"""The emitters of a translated house on the design day, and whether its generator can heat them.

The decisions are D2, D3, D5, D6, D11 and D12 of ``roadmap/emitters_and_room_temperature_spec.md`` (owner,
2026-11-03, amended 2026-11-07 and 2026-12-10, and the decisions of 2026-11-30 on flag (a)):

* A package without the emitter measure (``heat_distribution_system.type_of_system``) keeps the emitters of the
  base case, the request's house before any measure: the translator writes the base case's heating load as
  their rating, ``HeatDistributionController.config.emitter_design_load_in_watt`` (D2). An envelope
  renovation then leaves them oversized, and the heating curve derived from them runs cooler.
* A package with the measure gets new emitters: the field stays ``AUTO`` and its rule sizes them to give
  ``EmitterDesign.EMITTER_SIZING_MARGIN`` (1.1) times the package's own heating load in rooms at the house's set
  temperature, a rating stated at 20 °C (D3 amended 2026-11-07 and 2026-12-08). So does a package that gives a
  house without a water circuit its first one, a heat pump in a directly electrically heated house for example,
  with or without the measure (owner decision 2026-12-05).
* A request without measures is its own base case: its emitters are rated at its own heating load.
* The emitters' design point follows their type and the design-supply class of the generator they were designed
  for (D11, :class:`EmitterDesignPoint`): kept emitters keep the base case's generator's (D12), the house's own and
  new emitters take the class of the generator beside them. The translator writes the class of every origin as
  ``HeatDistributionController.config.emitter_design_supply_class``, so no translated file leaves it ``AUTO``.
  Radiators are 70/55 °C under a boiler and 55/45 °C under a heat pump.
* The heat pump is rated at the supply its emitters need on the design day, ``T_dd`` (§4.3 of the spec), which the
  translator writes as its ``flow_temperature_in_celsius`` (§4.6).
* After the run, ``result.json`` compares ``T_dd`` with the hottest supply the generator can deliver on the
  design day and flags a generator that cannot reach it; the run is never refused for it (D6).

The translator half (:class:`HouseDesignCondition`, :class:`EmitterRating`, :class:`EmitterDesignPoint`,
:class:`DesignDay`) computes before
the run through the same ``BuildingInformation`` the building's sizing fact comes from, and rates new emitters and
derives ``T_dd`` by calling the functions the run itself calls (owner decision 2026-12-08); the result half
(:class:`GeneratorReach`, :class:`RealizedDesignDay`) reads the realized record, the run's own account of what it
built. A test holds the two to the same ``T_dd``.
"""

import math
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, ClassVar, Mapping, NamedTuple, Optional

from hisim.components.heat_distribution_system import HeatDistributionControllerConfig
from hisim.components.heating_curve import EmitterDesign, HeatingCurveController
from hisim.loadtypes import DesignSupplyClass, HeatDistributionSystemType
from hisim.renovisor.layers import SimulatedEnvelope
from hisim.renovisor.vocabulary import HeatGenerator
from hisim.renovisor.whitelist import TranslatorError


class HouseDesignCondition(NamedTuple):
    """What a house needs on the design day: its heating load and the room temperature it is heated to.

    Attributes:
        heating_load_in_watt: The building's heat loss at the heating reference temperature, in W; the sizing
            fact ``heating_load_in_watt`` the run's ``Building`` contributes.
        room_set_temperature_in_celsius: The room temperature the building is heated to, in °C; the heating
            curve's lowest supply and the room of its design point.
    """

    heating_load_in_watt: float
    room_set_temperature_in_celsius: float

    @staticmethod
    def of(
        building_config: Mapping[str, Any],
        heating_reference_temperature_in_celsius: float,
        *,
        room_set_temperature_in_celsius: float,
    ) -> "HouseDesignCondition":
        """Return the design condition of the house a translated ``Building`` entry describes.

        It is computed as the run's ``Building`` computes its sizing facts: one ``BuildingInformation`` over the
        configuration rebuilt from the ``for_tabula_code`` arguments and the config block
        (:class:`~hisim.renovisor.layers.SimulatedEnvelope`), with the outside design temperature the weather
        hands to the building. For example, the mockup's Irish house of 1975 without measures, at -3 °C and
        21 °C, has a heating load of 16,781 W.

        Args:
            building_config: The ``Building`` configuration fields, the config block merged with the constructor
                arguments.
            heating_reference_temperature_in_celsius: The outside design temperature the weather carries, in °C.
            room_set_temperature_in_celsius: The heating set point the room thermostat owns, in °C.

        Returns:
            The heating load and the room set temperature.

        Raises:
            ValueError: If the configuration names no TABULA archetype.
        """
        information = SimulatedEnvelope(building_config, heating_reference_temperature_in_celsius).information()
        return HouseDesignCondition(
            heating_load_in_watt=float(information.max_thermal_building_demand_in_watt),
            room_set_temperature_in_celsius=room_set_temperature_in_celsius,
        )


class EmitterOrigin(Enum):
    """Where the emitters of a translated house come from, which decides their rating Q_n (emitter spec D2, D3).

    ``OWN``: a request with no acted-on measures is its own base case and keeps its own emitters. ``KEPT``: a package
    without the emitter measure keeps the emitters of the house before any measure. ``NEW_BY_MEASURE``: the
    ``heat_distribution_system`` measure installs new emitters. ``FIRST_WATER_CIRCUIT``: the house before any measure
    has no water circuit (direct electric heating), so the emitters of a package that brings one are new, with or
    without the measure (owner decision 2026-12-05).
    """

    OWN = "own"
    KEPT = "kept"
    NEW_BY_MEASURE = "new_by_measure"
    FIRST_WATER_CIRCUIT = "first_water_circuit"

    def is_new(self) -> bool:
        """Return whether the emitters are new, so that the sized field's own rule rates them."""
        return self in (EmitterOrigin.NEW_BY_MEASURE, EmitterOrigin.FIRST_WATER_CIRCUIT)


class EmitterRating:
    """The rating the emitters of a package get, Q_n: the base case's load when kept, sized to the package when new.

    The rule is the owner's (D2, D3 amended 2026-11-07 and 2026-12-08, and 2026-12-05 for a house without a water
    circuit). Kept emitters were sized for the house before any measure and are not resized by an envelope
    renovation, so the translator writes the base case's heating load as their rating, without a margin, as the
    spec's examples take it. New emitters are left to the sized field's own rule,
    ``HeatDistributionControllerConfig.emitter_design_load_for``: they give ``EmitterDesign.EMITTER_SIZING_MARGIN``
    times the package's heating load in the house's own room, a rating stated at 20 °C. :meth:`in_watt` calls that
    function, so the translator states the value the rule resolves to and derives the design-day supply before the
    run.
    """

    #: The configuration field of ``HeatDistributionController`` that carries the rating.
    FIELD: ClassVar[str] = "emitter_design_load_in_watt"

    #: The mapping report's path for the rating: a derived value, not a request leaf.
    REPORT_PATH: ClassVar[str] = "house.heat_distribution.emitter_design_load_in_watt"

    #: The report's note per origin of the emitters; ``{rating}``, ``{margin}``, ``{load}``, ``{room}``,
    #: ``{rated_room}`` and ``{design_point}`` are the resolved rating, the margin, the package's heating load, the
    #: room set temperature, the room of a rating (EN 442-2) and the emitters' design point with its source
    #: (:meth:`EmitterDesignPoint.describe`), the rating and the load in W, the rooms in °C.
    NOTES: ClassVar[Mapping[EmitterOrigin, str]] = MappingProxyType(
        {
            EmitterOrigin.OWN: (
                "the request has no measures, so the house is its own base case and its emitters are rated at its own "
                "heating load, {rating:.0f} W at {design_point}, without a margin (emitter spec D2)"
            ),
            EmitterOrigin.KEPT: (
                "the package keeps the emitters of the house before any measure, so they are rated at its heating "
                "load, {rating:.0f} W at {design_point}, through the same building sizing as the package (emitter spec "
                "D2, D12)"
            ),
            EmitterOrigin.NEW_BY_MEASURE: (
                "the heat_distribution_system measure installs new emitters: the field stays AUTO and its rule sizes them "
                "at {margin:g} x the package's heating load in rooms at {room:g} °C, {rating:.0f} W at {rated_room:g} °C "
                "for {load:.0f} W, at {design_point} (EmitterDesign.EMITTER_SIZING_MARGIN, emitter spec D3 amended "
                "2026-11-07 and 2026-12-08)"
            ),
            EmitterOrigin.FIRST_WATER_CIRCUIT: (
                "the house before any measure has no water circuit, so the package's emitters are new though it has no "
                "heat_distribution_system measure: the field stays AUTO and its rule sizes them at {margin:g} x the "
                "package's heating load in rooms at {room:g} °C, {rating:.0f} W at {rated_room:g} °C for {load:.0f} W, "
                "at {design_point} (emitter spec D3 amended 2026-12-08, owner decision 2026-12-05)"
            ),
        }
    )

    @staticmethod
    def origin(*, own_base_case: bool, emitter_measure: bool, base_case_has_water_circuit: bool) -> EmitterOrigin:
        """Return where the emitters of a translated house come from.

        For example, a package of a heat pump without the emitter measure keeps the radiators of a gas-heated house
        (``KEPT``), but gives a directly electrically heated house new ones (``FIRST_WATER_CIRCUIT``).

        Args:
            own_base_case: Whether the request has no acted-on measures, so that its house is its own base case.
            emitter_measure: Whether the package carries the emitter measure.
            base_case_has_water_circuit: Whether the twin of the house before any measure has a heat distribution
                controller; not read for a request that is its own base case.

        Returns:
            The origin, which :meth:`in_watt` rates.
        """
        if own_base_case:
            return EmitterOrigin.OWN
        if emitter_measure:
            return EmitterOrigin.NEW_BY_MEASURE
        if not base_case_has_water_circuit:
            return EmitterOrigin.FIRST_WATER_CIRCUIT
        return EmitterOrigin.KEPT

    @staticmethod
    def in_watt(
        *,
        origin: EmitterOrigin,
        package_heating_load_in_watt: float,
        base_case_heating_load_in_watt: float,
        room_set_temperature_in_celsius: float,
        emitter_type: HeatDistributionSystemType,
        design_supply_class: DesignSupplyClass,
    ) -> float:
        """Return the emitters' rating at their design point and 20 °C, in W.

        New emitters are rated by ``HeatDistributionControllerConfig.emitter_design_load_for``, the function the
        sized field's rule calls in the run, with the package's load, the room set temperature, the emitter type and
        the design-supply class the run's controller resolves. For example, the mockup's house of 16,781 W in 21 °C
        rooms, insulated by the mockup's package down to 11,439 W, keeps radiators of 16,781 W without the emitter
        measure, and with the measure gets new 70/55 °C radiators of 12,987 W beside a boiler: 1.1 x 11,439 W in its
        21 °C rooms, stated at 20 °C. A rating in W is stated at the design point, so new 55/45 °C radiators beside a
        heat pump giving the same heat are larger at the same rating's room.

        Args:
            origin: Where the emitters come from (:meth:`origin`).
            package_heating_load_in_watt: The heating load of the house after the package, in W; the house's own
                load for a request that is its own base case.
            base_case_heating_load_in_watt: The heating load of the house before any measure, in W.
            room_set_temperature_in_celsius: The room temperature the house after the package is heated to, in °C.
            emitter_type: The emitter type written into the file.
            design_supply_class: The class the emitters are designed for (:class:`EmitterDesignPoint`); read for new
                emitters only, whose rating the rule computes at that design point.

        Returns:
            The rating: the house's own load for its own emitters, the base case's load for kept ones, the sized
            field's own rule for new ones.

        Raises:
            ValueError: For new emitters whose design return is not above the room set temperature, as the run's
                rule raises.
        """
        if origin.is_new():
            return HeatDistributionControllerConfig.emitter_design_load_for(
                heating_load_of_building_in_watt=package_heating_load_in_watt,
                set_heating_temperature_for_building_in_celsius=room_set_temperature_in_celsius,
                heating_system=emitter_type,
                emitter_design_supply_class=design_supply_class,
            )
        if origin is EmitterOrigin.KEPT:
            return base_case_heating_load_in_watt
        return package_heating_load_in_watt

    @classmethod
    def note(
        cls,
        origin: EmitterOrigin,
        rating_in_watt: float,
        package_heating_load_in_watt: float,
        room_set_temperature_in_celsius: float,
        design_point: str,
    ) -> str:
        """Return the mapping report's sentence for the rating, with the numbers it was computed from.

        Args:
            origin: Where the emitters come from.
            rating_in_watt: The rating :meth:`in_watt` returned, in W.
            package_heating_load_in_watt: The heating load of the house after the package, in W.
            room_set_temperature_in_celsius: The room temperature the house after the package is heated to, in °C.
            design_point: The emitters' design point and its source, :meth:`EmitterDesignPoint.describe`.

        Returns:
            The note of :attr:`NOTES` for the origin, filled in.
        """
        return cls.NOTES[origin].format(
            margin=EmitterDesign.EMITTER_SIZING_MARGIN,
            rating=rating_in_watt,
            load=package_heating_load_in_watt,
            room=room_set_temperature_in_celsius,
            rated_room=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
            design_point=design_point,
        )


@dataclass(frozen=True)
class EmitterDesignPoint:
    """The design-supply class a package's emitters are designed for, by their origin (emitter spec D11, D12, §4.8.4).

    The class picks the emitters' design point from the table of D11 (``EmitterDesign.for_type_and_class``):
    radiators are 70/55 °C designed for a boiler, 55/45 °C for a heat pump. Kept emitters keep the design point they
    were rated at, the base case's generator's class (D12): the rating in W is stated at the design point, so a gas
    house's 16,781 W of radiators read at 55/45 °C beside a planned heat pump would be 1.57 times larger radiators,
    and the number would not show it. The house's own emitters and new ones are designed for the generator beside
    them, the house's after the package, the class the run's controller would resolve from that generator's sizing
    fact. The translator writes the class of every origin explicitly as
    ``HeatDistributionController.config.emitter_design_supply_class`` (owner decision of 2026-12-12), so every
    translated file states its emitters' design point, and this field differs from the base case's file only where
    the class does. For example, a gas house renovated with a heat pump and no emitter measure keeps 70/55 °C
    radiators; with the measure, or as a house of its own on a heat pump, it has 55/45 °C ones.

    Args:
        origin: Where the emitters come from.
        design_supply_class: The class of the generator they are designed for.
        generator: That generator, the base case's for kept emitters, the house's after the package otherwise.
    """

    #: The configuration field of ``HeatDistributionController`` that carries the class.
    FIELD: ClassVar[str] = "emitter_design_supply_class"

    #: Where the class comes from, per origin of the emitters, for the report's rating note and the edit's source;
    #: ``{generator}`` is the generator's catalogue value. New emitters name the house's generator after the package:
    #: the one the package installs, or the house's own when it installs none.
    SOURCES: ClassVar[Mapping[EmitterOrigin, str]] = MappingProxyType(
        {
            EmitterOrigin.OWN: "designed for the house's own {generator}",
            EmitterOrigin.KEPT: "kept from the base case's {generator}",
            EmitterOrigin.NEW_BY_MEASURE: "designed for the house's {generator} after the package",
            EmitterOrigin.FIRST_WATER_CIRCUIT: "designed for the house's {generator} after the package",
        }
    )

    #: Why the class is written, per origin of the emitters, for the edit log's note.
    NOTES: ClassVar[Mapping[EmitterOrigin, str]] = MappingProxyType(
        {
            EmitterOrigin.OWN: "the house's own emitters, at the design point of its own generator (emitter spec D11)",
            EmitterOrigin.KEPT: "the emitters the house keeps, at the design point they were rated at (emitter spec D12)",
            EmitterOrigin.NEW_BY_MEASURE: "the new emitters, at the design point of the generator beside them (emitter spec D11)",
            EmitterOrigin.FIRST_WATER_CIRCUIT: "the new emitters, at the design point of the generator beside them (emitter spec D11)",
        }
    )

    origin: EmitterOrigin
    design_supply_class: DesignSupplyClass
    generator: HeatGenerator

    @classmethod
    def of(
        cls, origin: EmitterOrigin, *, house_generator: HeatGenerator, base_case_generator: Optional[HeatGenerator]
    ) -> "EmitterDesignPoint":
        """Return the class the emitters of one origin are designed for, and the generator it is taken from.

        For example, a gas house with a planned heat pump: ``of(KEPT, house_generator=AIR_SOURCE_HEAT_PUMP,
        base_case_generator=CONDENSING_GAS_HEATING)`` is ``CONVENTIONAL`` from the gas boiler, the same call with
        ``NEW_BY_MEASURE`` ``LOW_TEMPERATURE`` from the heat pump. A heat-pump house whose package installs a gas
        boiler and keeps its radiators keeps ``LOW_TEMPERATURE``: the radiators were built for the heat pump.

        Args:
            origin: Where the emitters come from (:meth:`EmitterRating.origin`).
            house_generator: The generator of the house after the package: the one the package installs, or the
                house's own when it installs none.
            base_case_generator: The generator of the house before any measure; ``None`` for a request that is its
                own base case.

        Returns:
            The design point's class with its origin and generator.

        Raises:
            ValueError: For kept emitters without a base case's generator, which a kept origin always has, or for a
                generator without a water circuit (``HeatGenerator.design_supply_class``).
        """
        if origin is EmitterOrigin.KEPT:
            if base_case_generator is None:
                raise ValueError("kept emitters need the generator of the house before any measure")
            generator = base_case_generator
        else:
            generator = house_generator
        return cls(origin=origin, design_supply_class=generator.design_supply_class(), generator=generator)

    def source(self) -> str:
        """Return where the class comes from, e.g. ``"kept from the base case's condensing_gas_heating"``."""
        return self.SOURCES[self.origin].format(generator=self.generator.value)

    def note(self) -> str:
        """Return why the class is written, for the edit log."""
        return self.NOTES[self.origin]

    def design(self, emitter_type: HeatDistributionSystemType) -> EmitterDesign:
        """Return the design point of emitters of a type under this class, ``EmitterDesign.for_type_and_class``."""
        return EmitterDesign.for_type_and_class(emitter_type, self.design_supply_class)

    def describe(self, emitter_type: HeatDistributionSystemType) -> str:
        """Return the design point and its source as the mapping report states it.

        For example, kept radiators of a gas house: ``"70/55 °C, the CONVENTIONAL column, kept from the base case's
        condensing_gas_heating"``.

        Args:
            emitter_type: The emitter type written into the file.

        Returns:
            One phrase: supply/return in °C, the class and where it comes from.
        """
        design = self.design(emitter_type)
        return (
            f"{design.maximal_supply_temperature_in_celsius:g}/{design.maximal_return_temperature_in_celsius:g} °C, "
            f"the {self.design_supply_class.name} column, {self.source()}"
        )


@dataclass(frozen=True)
class DesignDay:
    """The emitters of one translated house on the design day, as the translator writes them.

    Args:
        building_heating_load_in_watt: The heating load of the house after the package, in W.
        emitter_design_load_in_watt: The emitters' rating at their design point and 20 °C, Q_n, in W.
        room_set_temperature_in_celsius: The room temperature the house is heated to, in °C.
        emitter_type: The emitter type written into the file.
        design_supply_class: The class the emitters are designed for (:class:`EmitterDesignPoint`), which with their
            type gives their design point.
    """

    #: The mapping report's path for the design-day supply of the emitters: a derived value.
    REPORT_PATH: ClassVar[str] = "house.heating.design_day_supply_temperature_in_celsius"

    #: The lowest and highest flow temperature the heat pump assemblies declare for
    #: ``flow_temperature_in_celsius``, in °C. The lower end is the room set point's 12 °C bound (T_dd is strictly
    #: above the room temperature); the upper end is the stated design-flow bound of 90 °C. The capacity law is
    #: evidenced from 24 to 65 °C and extrapolates outside that band, refusing a non-positive capacity loudly.
    MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 12.0
    MAXIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 90.0

    #: The report's note; ``{emitter}``, ``{rating}``, ``{design_supply}``, ``{design_return}``, ``{design_class}``,
    #: ``{load}``, ``{room}``, ``{supply}``, ``{target}`` and ``{flow}`` are the emitters, their rating, their design
    #: supply and return, their design-supply class, the house's load, its room set temperature, T_dd, the heat pump's
    #: rating field and the value written there.
    NOTE: ClassVar[str] = (
        "the supply the {emitter} emitters of {rating:.0f} W at {design_supply:g}/{design_return:g} °C (the "
        "{design_class} column, emitter spec D11) need on the design day in a house of {load:.0f} W "
        "heated to {room:g} °C, {supply:.1f} °C, the heating curve at the heating reference temperature (emitter spec §4.3); {target} is "
        "written as T_dd = {flow:.1f} °C (emitter spec §4.6)"
    )

    #: The report's note when T_dd exceeds the heat pump assemblies' 90 °C upper bound: T_dd stays un-clamped for
    #: flag (a) (emitter spec D6), while the heat pump's rating field is clamped to 90 °C.
    CLAMPED_NOTE: ClassVar[str] = (
        "the supply the {emitter} emitters of {rating:.0f} W at {design_supply:g}/{design_return:g} °C (the "
        "{design_class} column, emitter spec D11) need on the design day in a house of {load:.0f} W "
        "heated to {room:g} °C, {supply:.1f} °C, the heating curve at the heating reference temperature (emitter spec §4.3); {target} is "
        "written as min(T_dd, {max_flow:g} °C) = {flow:.1f} °C (emitter spec §4.6)"
    )

    building_heating_load_in_watt: float
    emitter_design_load_in_watt: float
    room_set_temperature_in_celsius: float
    emitter_type: HeatDistributionSystemType
    design_supply_class: DesignSupplyClass

    def emitter_design(self) -> EmitterDesign:
        """Return the emitters' design point, their type's under their class (``EmitterDesign.for_type_and_class``)."""
        return EmitterDesign.for_type_and_class(self.emitter_type, self.design_supply_class)

    def supply_temperature_in_celsius(self) -> float:
        """Return the supply the heating curve sets on the design day for these emitters, T_dd, in °C.

        It is :meth:`HeatingCurveController.design_day_supply_temperature_in_celsius` with this house's load, the
        emitters' rating, the room set temperature and the emitter design the run's curve resolves, so the heat pump
        is rated at the supply the run's own curve asks for on the design day. For example, a building heat pump's own
        55/45 °C radiators rated at the house's 16,781 W need 58.9 °C in its 21 °C rooms, as 70/55 °C ones need
        75.0 °C.
        """
        return HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=self.building_heating_load_in_watt,
            emitter_design_load_in_watt=self.emitter_design_load_in_watt,
            room_set_temperature_in_celsius=self.room_set_temperature_in_celsius,
            emitter_design=self.emitter_design(),
        )

    def rating_flow_temperature_in_celsius(self) -> float:
        """Return the flow temperature a heat pump on these emitters is rated at, in °C: min(T_dd, 90 °C).

        The translator rates the machine so that it delivers the house's heating load at the supply the heating curve
        asks for on the design day. For example, kept 70/55 °C radiators needing 75.0 °C rate it at 75.0 °C; new floor
        heating needing 35 °C rates it at 35 °C. When an undersized emitter needs more than the heat pump assemblies'
        90 °C upper bound, the rating point is clamped to 90 °C while :meth:`supply_temperature_in_celsius` stays
        un-clamped so flag (a) still fires (emitter spec D6). A non-finite T_dd or one below 12 °C raises loudly.

        Returns:
            The rating point, in °C: ``min(T_dd, 90.0)``.

        Raises:
            TranslatorError: If the derived T_dd is not finite or below the heat pump assemblies' 12 °C lower bound.
        """
        supply = self.supply_temperature_in_celsius()
        if not math.isfinite(supply) or supply < self.MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS:
            raise TranslatorError(
                f"the derived design-day supply {supply!r} °C is outside the heat pump assemblies' "
                "flow_temperature_in_celsius range "
                f"[{self.MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS:g}, "
                f"{self.MAXIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS:g}] °C",
                "the translator rates the heat pump at the emitters' design-day supply, which must stay inside "
                "the assembly parameter range before it is written",
            )
        return min(supply, self.MAXIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS)

    def note(self, rating_target: str) -> str:
        """Return the mapping report's sentence for the design-day supply, with this house's numbers.

        The report's line carries un-clamped T_dd as its value and the heat pump's flow-temperature field as its
        target; the sentence names that field and the rating value written there (clamped to 90 °C if T_dd exceeds it).

        Args:
            rating_target: The heat pump's rating field, ``<component>.config.flow_temperature_in_celsius``.

        Returns:
            The note.
        """
        supply = self.supply_temperature_in_celsius()
        rating = self.rating_flow_temperature_in_celsius()
        design = self.emitter_design()
        template = self.CLAMPED_NOTE if supply > self.MAXIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS else self.NOTE
        return template.format(
            emitter=self.emitter_type.name,
            rating=self.emitter_design_load_in_watt,
            design_supply=design.maximal_supply_temperature_in_celsius,
            design_return=design.maximal_return_temperature_in_celsius,
            design_class=self.design_supply_class.name,
            load=self.building_heating_load_in_watt,
            room=self.room_set_temperature_in_celsius,
            supply=supply,
            target=rating_target,
            flow=rating,
            max_flow=self.MAXIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS,
        )


class GeneratorReach:
    """The hottest supply a generator delivers on the design day, flag (a)'s reachable supply.

    The heat pump: its compressor's maximal outlet, 75 °C, the highest flow temperature the residential propane
    (R290) units' datasheets state (``CarnotCopHeatPump.MAXIMAL_OUTLET_TEMPERATURE_IN_CELSIUS``). Above it the
    backup rod adds the lift at COP 1, so a heat pump above the limit still heats, with its rod; the flag marks that.
    The limit is the machine's own and does not move with the design temperature, so a Dutch house rated at -10 °C
    is rated like any other. The boiler: its configured
    ``maximal_flow_temperature_in_celsius``. A generator HiSim gives no maximal supply (a district-heating
    substation, electric heating) has none.
    """

    #: The class name of the heat pump the twins carry.
    HEAT_PUMP_CLASS: ClassVar[str] = "MoreAdvancedHeatPumpHPLib"

    #: The class name of every boiler the twins carry.
    BOILER_CLASS: ClassVar[str] = "GenericBoiler"

    #: The boiler's configured maximal flow temperature.
    BOILER_MAXIMAL_FLOW_FIELD: ClassVar[str] = "maximal_flow_temperature_in_celsius"

    #: What the reachable supply is, by generator class, for the payload's ``source``.
    DESCRIPTIONS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            HEAT_PUMP_CLASS: (
                "the compressor's maximal outlet (75 °C interim limit until hisim-heat-pump-outlet-limit-2vq7), "
                "above which the backup rod adds the lift"
            ),
            BOILER_CLASS: f"its {BOILER_MAXIMAL_FLOW_FIELD}",
        }
    )

    #: The description of a generator HiSim gives no maximal supply.
    NO_MAXIMAL_SUPPLY: ClassVar[str] = "no stated maximal supply"

    @staticmethod
    def heat_pump_maximal_supply_temperature_in_celsius(
        *,
        model: str,
        group_id: int,
        heating_reference_temperature_in_celsius: float,
        flow_temperature_in_celsius: float,
        thermal_power_in_watt: float,
    ) -> float:
        """Return the compressor's maximal outlet at the heating reference temperature, in °C.

        The machine is built as ``MoreAdvancedHeatPumpHPLib`` builds it, with its own capacity law rated at the
        reference temperature, flow temperature and power, and asked for its maximal outlet with the outdoor air
        at the reference temperature as source and ambient. The limit is 75 °C at every design temperature,
        independent of the machine's size and rating point.

        Args:
            model: The legacy model name, ``"Generic"`` for the pooled unit.
            group_id: The device group, 1 air/water.
            heating_reference_temperature_in_celsius: The outside design temperature, in °C.
            flow_temperature_in_celsius: The flow temperature the machine is rated at, in °C.
            thermal_power_in_watt: The machine's rated thermal power, in W.

        Returns:
            The maximal outlet, in °C.

        Raises:
            ValueError: When the configuration names a manufacturer's model, as the run itself refuses.
        """
        # Function-local: the machine's module imports the component model, which the translator half of this
        # module does not need.
        # pylint: disable=import-outside-toplevel
        from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib

        machine = MoreAdvancedHeatPumpHPLib.compressor_of(
            model=model,
            group_id=group_id,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            flow_temperature_in_celsius=flow_temperature_in_celsius,
            rated_thermal_power_in_watt=thermal_power_in_watt,
        )
        return machine.maximal_outlet_temperature_in_celsius(
            heating_reference_temperature_in_celsius, heating_reference_temperature_in_celsius
        )

    @classmethod
    def maximal_supply_temperature_in_celsius(
        cls, class_name: str, config: Mapping[str, Any]
    ) -> Optional[float]:
        """Return the hottest supply one realized generator delivers on the design day, or ``None`` when it has none.

        Args:
            class_name: The generator's class name, e.g. ``"GenericBoiler"``.
            config: Its realized configuration, every sized field resolved.

        Returns:
            The heat pump's compressor maximal outlet, the boiler's maximal flow temperature, or ``None`` for a
            generator with no stated maximal supply.
        """
        if class_name == cls.HEAT_PUMP_CLASS:
            return cls.heat_pump_maximal_supply_temperature_in_celsius(
                model=str(config["model"]),
                group_id=int(config["group_id"]),
                heating_reference_temperature_in_celsius=float(config["heating_reference_temperature_in_celsius"]),
                flow_temperature_in_celsius=float(config["flow_temperature_in_celsius"]),
                thermal_power_in_watt=float(config["set_thermal_output_power_in_watt"]),
            )
        if class_name == cls.BOILER_CLASS:
            return float(config[cls.BOILER_MAXIMAL_FLOW_FIELD])
        return None


class RealizedDesignDay:
    """The design-day supply the run's heating curve sets, read from the realized record.

    The realized ``HeatingCurveController`` carries every input of the curve on the design day, resolved: the
    building's heating load, the emitters' rating, their type, their design supply and return (which the
    heat-distribution controller resolved from its design-supply class), the room set temperature. Its supply there
    is ``T_dd``, the supply flag (a) compares with the generator's reach.
    """

    #: The component of every hydronic twin that carries the curve.
    COMPONENT: ClassVar[str] = "HeatingCurveController"

    @staticmethod
    def supply_temperature_in_celsius(curve_config: Mapping[str, Any]) -> float:
        """Return the supply the realized heating curve sets on the design day, in °C.

        Args:
            curve_config: The realized ``HeatingCurveController`` configuration: ``building_heating_load_in_watt``,
                ``emitter_design_load_in_watt``, ``set_heating_temperature_for_building_in_celsius``,
                ``heat_distribution_system_type`` (a member or its name),
                ``emitter_design_supply_temperature_in_celsius`` and ``emitter_design_return_temperature_in_celsius``.

        Returns:
            T_dd, in °C. For example, 70/55 °C radiators rated at exactly their house's own load, as the mockup's
            unrenovated house of 16,781 W keeps them, need 75.0 °C in its 21 °C rooms.
        """
        emitter_type = curve_config["heat_distribution_system_type"]
        if not isinstance(emitter_type, HeatDistributionSystemType):
            emitter_type = HeatDistributionSystemType[str(emitter_type)]
        return HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=float(curve_config["building_heating_load_in_watt"]),
            emitter_design_load_in_watt=float(curve_config["emitter_design_load_in_watt"]),
            room_set_temperature_in_celsius=float(curve_config["set_heating_temperature_for_building_in_celsius"]),
            emitter_design=EmitterDesign.at(
                emitter_type,
                float(curve_config["emitter_design_supply_temperature_in_celsius"]),
                float(curve_config["emitter_design_return_temperature_in_celsius"]),
            ),
        )


@dataclass(frozen=True)
class DesignDaySupply:
    """Flag (a) of one run: the supply its emitters need on the design day against the hottest its generator delivers.

    Read from the realized record after the run (:meth:`of_realized`), so it states what the run built: the curve's
    design-day supply from the realized ``HeatingCurveController`` (:class:`RealizedDesignDay`) and the generator's
    reach from its realized configuration (:class:`GeneratorReach`). A generator that cannot reach the supply has
    run anyway (D6); the flag says so.

    Args:
        required_supply_temperature_in_celsius: T_dd, the supply the emitters need on the design day, in °C.
        maximal_supply_temperature_in_celsius: The hottest supply the generator delivers on the design day, in °C;
            ``None`` for a generator with no stated maximal supply.
        generator: The generator's component name in the record.
        source: One sentence naming the inputs, for the payload's ``source``.
    """

    #: The component whose presence says the house has a water circuit; a house without one has no T_dd.
    HEAT_DISTRIBUTION_CONTROLLER: ClassVar[str] = "HeatDistributionController"

    required_supply_temperature_in_celsius: float
    maximal_supply_temperature_in_celsius: Optional[float]
    generator: str
    source: str

    def cannot_reach(self) -> Optional[bool]:
        """Return whether the emitters need a hotter supply than the generator delivers, ``None`` when it states none."""
        if self.maximal_supply_temperature_in_celsius is None:
            return None
        return self.required_supply_temperature_in_celsius > self.maximal_supply_temperature_in_celsius

    @classmethod
    def of_realized(cls, realized: Any, generator_component: str) -> Optional["DesignDaySupply"]:
        """Return flag (a) of a run from its realized record, or ``None`` for a house without a water circuit.

        For example, a heat pump on the 70/55 °C radiators of the mockup's unrenovated house at -3 °C needs 75.0 °C
        on the design day and its compressor reaches 63.8 °C, so it cannot reach the supply.

        Args:
            realized: The realized record's model (``realized.energy_system.yaml``), every sized value resolved.
            generator_component: The generator's component name, ``BaseFiles.generator_component`` of the twin.

        Returns:
            The design-day supply, the generator's reach and their inputs; ``None`` when the record has no heat
            distribution controller (direct electric heating) or no heating curve.

        Raises:
            KeyError: When the record has no component of that generator name, which the twin always carries.
        """
        components = realized.components
        curve = components.get(RealizedDesignDay.COMPONENT)
        if curve is None or components.get(cls.HEAT_DISTRIBUTION_CONTROLLER) is None:
            return None
        curve_config = curve.config
        generator = components[generator_component]
        class_name = generator.class_path.rsplit(".", 1)[-1]
        maximal = GeneratorReach.maximal_supply_temperature_in_celsius(class_name, generator.config)
        source = (
            f"realized.energy_system.yaml: the {RealizedDesignDay.COMPONENT}'s supply at "
            f"{float(curve_config['heating_reference_temperature_in_celsius']):g} °C outside for "
            f"{curve_config['heat_distribution_system_type']} emitters of "
            f"{float(curve_config['emitter_design_load_in_watt']):.0f} W at "
            f"{float(curve_config['emitter_design_supply_temperature_in_celsius']):g}/"
            f"{float(curve_config['emitter_design_return_temperature_in_celsius']):g} °C in a house of "
            f"{float(curve_config['building_heating_load_in_watt']):.0f} W; the {generator_component}"
            + ("" if generator_component == class_name else f" ({class_name})")
            + ": "
            + GeneratorReach.DESCRIPTIONS.get(class_name, GeneratorReach.NO_MAXIMAL_SUPPLY)
        )
        return cls(
            required_supply_temperature_in_celsius=RealizedDesignDay.supply_temperature_in_celsius(curve_config),
            maximal_supply_temperature_in_celsius=maximal,
            generator=generator_component,
            source=source,
        )
