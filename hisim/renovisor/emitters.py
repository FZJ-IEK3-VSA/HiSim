"""The emitters of a translated house on the design day, and whether its generator can heat them.

The decisions are D2, D3, D5 and D6 of ``roadmap/emitters_and_room_temperature_spec.md`` (owner,
2026-11-03, amended 2026-11-07, and the decisions of 2026-11-30 on flag (a)):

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
* The heat pump is rated at the supply its emitters need on the design day, ``T_dd`` (§4.3 of the spec), but not
  below the twins' 52 °C until hisim-heat-pump-model-rework-fpqz.5 (owner decision 2026-12-01): the translator
  writes max(T_dd, 52 °C) as its ``flow_temperature_in_celsius`` (§4.6).
* After the run, ``result.json`` compares ``T_dd`` with the hottest supply the generator can deliver on the
  design day and flags a generator that cannot reach it; the run is never refused for it (D6).

The translator half (:class:`HouseDesignCondition`, :class:`EmitterRating`, :class:`DesignDay`) computes before
the run through the same ``BuildingInformation`` the building's sizing fact comes from, and rates new emitters and
derives ``T_dd`` by calling the functions the run itself calls (owner decision 2026-12-08); the result half
(:class:`GeneratorReach`, :class:`RealizedDesignDay`) reads the realized record, the run's own account of what it
built. A test holds the two to the same ``T_dd``.
"""

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, ClassVar, Mapping, NamedTuple, Optional

from hisim.components.heat_distribution_system import HeatDistributionControllerConfig, HeatDistributionSystemType
from hisim.components.heating_curve import EmitterDesign, HeatingCurveController
from hisim.loadtypes import DesignSupplyClass
from hisim.renovisor.layers import SimulatedEnvelope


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
        building_config: Mapping[str, Any], heating_reference_temperature_in_celsius: float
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

        Returns:
            The heating load and the room set temperature.

        Raises:
            ValueError: If the configuration names no TABULA archetype.
        """
        information = SimulatedEnvelope(building_config, heating_reference_temperature_in_celsius).information()
        return HouseDesignCondition(
            heating_load_in_watt=float(information.max_thermal_building_demand_in_watt),
            room_set_temperature_in_celsius=float(information.buildingconfig.set_heating_temperature_in_celsius),
        )


class EmitterOrigin(Enum):
    """Where the emitters of a translated house come from, which decides their rating Q_n (emitter spec D2, D3).

    ``OWN``: a request without measures is its own base case and keeps its own emitters. ``KEPT``: a package without
    the emitter measure keeps the emitters of the house before any measure. ``NEW_BY_MEASURE``: the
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

    #: The report's note per origin of the emitters; ``{rating}``, ``{margin}``, ``{load}``, ``{room}`` and
    #: ``{rated_room}`` are the resolved rating, the margin, the package's heating load, the room set temperature and
    #: the room of a rating (EN 442-2), the rating and the load in W, the rooms in °C.
    NOTES: ClassVar[Mapping[EmitterOrigin, str]] = MappingProxyType(
        {
            EmitterOrigin.OWN: (
                "the request has no measures, so the house is its own base case and its emitters are rated at its own "
                "heating load, {rating:.0f} W, without a margin (emitter spec D2)"
            ),
            EmitterOrigin.KEPT: (
                "the package keeps the emitters of the house before any measure, so they are rated at its heating "
                "load, {rating:.0f} W, through the same building sizing as the package (emitter spec D2)"
            ),
            EmitterOrigin.NEW_BY_MEASURE: (
                "the heat_distribution_system measure installs new emitters: the field stays AUTO and its rule sizes them "
                "at {margin:g} x the package's heating load in rooms at {room:g} °C, {rating:.0f} W at {rated_room:g} °C "
                "for {load:.0f} W (EmitterDesign.EMITTER_SIZING_MARGIN, emitter spec D3 amended 2026-11-07 and "
                "2026-12-08)"
            ),
            EmitterOrigin.FIRST_WATER_CIRCUIT: (
                "the house before any measure has no water circuit, so the package's emitters are new though it has no "
                "heat_distribution_system measure: the field stays AUTO and its rule sizes them at {margin:g} x the "
                "package's heating load in rooms at {room:g} °C, {rating:.0f} W at {rated_room:g} °C for {load:.0f} W "
                "(emitter spec D3 amended 2026-12-08, owner decision 2026-12-05)"
            ),
        }
    )

    @staticmethod
    def origin(*, own_base_case: bool, emitter_measure: bool, base_case_has_water_circuit: bool) -> EmitterOrigin:
        """Return where the emitters of a translated house come from.

        For example, a package of a heat pump without the emitter measure keeps the radiators of a gas-heated house
        (``KEPT``), but gives a directly electrically heated house new ones (``FIRST_WATER_CIRCUIT``).

        Args:
            own_base_case: Whether the request has no measures, so that its house is its own base case.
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
    ) -> float:
        """Return the emitters' rating at their design point and 20 °C, in W.

        New emitters are rated by ``HeatDistributionControllerConfig.emitter_design_load_for``, the function the
        sized field's rule calls in the run, with the package's load, the room set temperature and the emitter type
        the run's controller resolves. For example, the mockup's house of 16,781 W in 21 °C rooms, insulated by the
        mockup's package down to 11,439 W, keeps radiators of 16,781 W without the emitter measure, and with the
        measure for 70/55 °C radiators gets new ones of 12,987 W: 1.1 x 11,439 W in its 21 °C rooms, stated at 20 °C.

        Args:
            origin: Where the emitters come from (:meth:`origin`).
            package_heating_load_in_watt: The heating load of the house after the package, in W; the house's own
                load for a request that is its own base case.
            base_case_heating_load_in_watt: The heating load of the house before any measure, in W.
            room_set_temperature_in_celsius: The room temperature the house after the package is heated to, in °C.
            emitter_type: The emitter type written into the file.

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
                emitter_design_supply_class=DesignSupplyClass.CONVENTIONAL,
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
    ) -> str:
        """Return the mapping report's sentence for the rating, with the numbers it was computed from.

        Args:
            origin: Where the emitters come from.
            rating_in_watt: The rating :meth:`in_watt` returned, in W.
            package_heating_load_in_watt: The heating load of the house after the package, in W.
            room_set_temperature_in_celsius: The room temperature the house after the package is heated to, in °C.

        Returns:
            The note of :attr:`NOTES` for the origin, filled in.
        """
        return cls.NOTES[origin].format(
            margin=EmitterDesign.EMITTER_SIZING_MARGIN,
            rating=rating_in_watt,
            load=package_heating_load_in_watt,
            room=room_set_temperature_in_celsius,
            rated_room=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
        )


@dataclass(frozen=True)
class DesignDay:
    """The emitters of one translated house on the design day, as the translator writes them.

    Args:
        building_heating_load_in_watt: The heating load of the house after the package, in W.
        emitter_design_load_in_watt: The emitters' rating at their design point and 20 °C, Q_n, in W.
        room_set_temperature_in_celsius: The room temperature the house is heated to, in °C.
        emitter_type: The emitter type written into the file.
    """

    #: The mapping report's path for the design-day supply of the emitters: a derived value.
    REPORT_PATH: ClassVar[str] = "house.heating.design_day_supply_temperature_in_celsius"

    #: The lowest flow temperature a heat pump is rated at, in °C: the rating point every recorded heat-pump twin
    #: carries (``MoreAdvancedHeatPumpHPLibConfig.flow_temperature_in_celsius``, hplib's A-7/W52 point). Source: owner
    #: decision 2026-12-01, an interim rule until hisim-heat-pump-model-rework-fpqz.5 replaces hplib's thermal
    #: surface: rated at a lower design-day supply (W35 for floor heating) hplib's generic machine is 23.5 % smaller at
    #: every operating point than rated at W52 for the same house at -3 °C (P_th_h_ref W35/W52 = 0.765; the W52 machine
    #: is 31 % larger), and its capacity falling with the outdoor temperature left the mockup's floor-heating house
    #: 160 h below its set temperature (emitter-pr2 measurement of 2026-12-01). Until then no heat pump is rated
    #: smaller than today's twins.
    HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 52.0

    #: The report's note; ``{emitter}``, ``{rating}``, ``{load}``, ``{room}``, ``{supply}``, ``{target}`` and
    #: ``{flow}`` are the emitters, their rating, the house's load, its room set temperature, T_dd, the heat pump's
    #: rating field and the value written there.
    NOTE: ClassVar[str] = (
        "the supply the {emitter} emitters of {rating:.0f} W need on the design day in a house of {load:.0f} W "
        "heated to {room:g} °C, {supply:.1f} °C, the heating curve at the heating reference temperature (emitter spec §4.3); {target} is "
        "written as max(T_dd, 52 °C) = {flow:.1f} °C until hisim-heat-pump-model-rework-fpqz.5 (owner decision "
        "2026-12-01)"
    )

    building_heating_load_in_watt: float
    emitter_design_load_in_watt: float
    room_set_temperature_in_celsius: float
    emitter_type: HeatDistributionSystemType

    def supply_temperature_in_celsius(self) -> float:
        """Return the supply the heating curve sets on the design day for these emitters, T_dd, in °C.

        It is :meth:`HeatingCurveController.design_day_supply_temperature_in_celsius` with this house's load, the
        emitters' rating, the room set temperature and the emitter design the run's curve resolves, so the heat pump
        is rated at the supply the run's own curve asks for on the design day.
        """
        return HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=self.building_heating_load_in_watt,
            emitter_design_load_in_watt=self.emitter_design_load_in_watt,
            room_set_temperature_in_celsius=self.room_set_temperature_in_celsius,
            emitter_design=EmitterDesign.for_type_and_class(self.emitter_type, DesignSupplyClass.CONVENTIONAL),
        )

    @classmethod
    def heat_pump_rating_flow_temperature_in_celsius(cls, design_day_supply_temperature_in_celsius: float) -> float:
        """Return the flow temperature a heat pump on these emitters is rated at, in °C: max(T_dd, 52 °C).

        hplib rates the machine so that it delivers the house's heating load at this outlet and the design
        temperature. Emitters that need more than 52 °C on the design day rate it there; emitters that need less keep
        the twins' 52 °C (:attr:`HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS`, until fpqz.5). For example,
        kept 70/55 °C radiators needing 75.0 °C rate it at 75.0 °C; new floor heating needing 35 °C at 52 °C.

        Args:
            design_day_supply_temperature_in_celsius: T_dd of the emitters, in °C.

        Returns:
            The rating point, in °C.
        """
        return max(design_day_supply_temperature_in_celsius, cls.HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS)

    def note(self, rating_target: str) -> str:
        """Return the mapping report's sentence for the design-day supply, with this house's numbers.

        The report's line carries T_dd as its value and no target, because the heat pump's field holds the rating
        point, max(T_dd, 52 °C), not T_dd; the sentence names that field and the value written there.

        Args:
            rating_target: The heat pump's rating field, ``<component>.config.flow_temperature_in_celsius``.

        Returns:
            The note.
        """
        supply = self.supply_temperature_in_celsius()
        return self.NOTE.format(
            emitter=self.emitter_type.name,
            rating=self.emitter_design_load_in_watt,
            load=self.building_heating_load_in_watt,
            room=self.room_set_temperature_in_celsius,
            supply=supply,
            target=rating_target,
            flow=self.heat_pump_rating_flow_temperature_in_celsius(supply),
        )


class GeneratorReach:
    """The hottest supply a generator delivers on the design day, flag (a)'s reachable supply.

    The heat pump: its compressor's maximal outlet from the machine's own law at the heating reference temperature
    (``CarnotCopHeatPump.maximal_outlet_temperature_in_celsius``, hplib's COP-1 line; 56.72 °C at -7 °C for the
    generic air/water machine, owner decision 2026-11-30). Above it the backup rod adds the lift at COP 1, so a
    heat pump above the line still heats, with its rod; the flag marks that. The boiler: its configured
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
                "the compressor's maximal outlet from its own law at that temperature, above which the backup rod "
                "adds the lift"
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

        The machine is built as ``MoreAdvancedHeatPumpHPLib`` builds it -- hplib's parameters at the whole-degree
        reference temperature, flow temperature and power -- and asked for its maximal outlet with the outdoor air
        at the reference temperature as source and ambient. For the generic air/water machine (group 1) it is
        ``69.04 + 1.759 * T_ref``: 56.72 °C at -7 °C, 63.76 °C at -3 °C, independent of the size and the rating
        point.

        Args:
            model: hplib's model name, ``"Generic"`` for the fleet's fit.
            group_id: hplib's group, 1 air/water.
            heating_reference_temperature_in_celsius: The outside design temperature, in °C.
            flow_temperature_in_celsius: The flow temperature the machine is rated at, in °C.
            thermal_power_in_watt: The machine's rated thermal power, in W.

        Returns:
            The maximal outlet, in °C; infinite for a machine whose COP plane does not fall with the outlet.

        Raises:
            ValueError: From hplib, when the machine cannot be rated at that point, as the run itself raises.
        """
        # Function-local: hplib reads its database when imported, and the translator half of this module needs
        # none of it.
        # pylint: disable=import-outside-toplevel
        import hplib.hplib as hpl

        from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump

        parameters = hpl.get_parameters(
            model,
            group_id,
            int(heating_reference_temperature_in_celsius),
            int(flow_temperature_in_celsius),
            int(thermal_power_in_watt),
        )
        machine = CarnotCopHeatPump(hpl.HeatPump(parameters))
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
    building's heating load, the emitters' rating, their type and design point, the room set temperature. Its supply
    there is ``T_dd``, the supply flag (a) compares with the generator's reach.
    """

    #: The component of every hydronic twin that carries the curve.
    COMPONENT: ClassVar[str] = "HeatingCurveController"

    @staticmethod
    def supply_temperature_in_celsius(curve_config: Mapping[str, Any]) -> float:
        """Return the supply the realized heating curve sets on the design day, in °C.

        Args:
            curve_config: The realized ``HeatingCurveController`` configuration: ``building_heating_load_in_watt``,
                ``emitter_design_load_in_watt``, ``set_heating_temperature_for_building_in_celsius``,
                ``heat_distribution_system_type`` (a member or its name) and the design point the run resolved,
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
            f"{float(curve_config['emitter_design_load_in_watt']):.0f} W in a house of "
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
