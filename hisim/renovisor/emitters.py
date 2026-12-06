"""The emitters of a translated house on the design day, and whether its generator can heat them.

The decisions are D2, D3, D5 and D6 of ``roadmap/emitters_and_room_temperature_spec.md`` (owner,
2026-11-03, amended 2026-11-07, and the decisions of 2026-11-30 on flag (a)):

* A package without the emitter measure (``heat_distribution_system.type_of_system``) keeps the emitters of the
  base case, the request's house before any measure: the translator writes the base case's heating load as
  their rating, ``HeatDistributionController.config.emitter_design_load_in_watt`` (D2). An envelope
  renovation then leaves them oversized, and the heating curve derived from them runs cooler.
* A package with the measure gets new emitters: the field stays ``AUTO`` and its rule sizes them at
  ``EmitterDesign.EMITTER_SIZING_MARGIN`` (1.1) times the package's own heating load (D3 amended).
* A design flow temperature the request states for the emitters (``heat_distribution_system.
  design_flow_temperature_in_celsius``, on the building for the emitters it has, in a plan for the new ones) takes
  the place of their type's design supply: the translator writes the rating at the type's design point that gives
  the heating curve the stated supply instead (:class:`StatedDesignFlow`).
* The heat pump is rated at the supply its emitters need on the design day, ``T_dd`` (§4.3 of the spec), but not
  below the twins' 52 °C until hisim-heat-pump-model-rework-fpqz.5 (owner decision 2026-12-01): the translator
  writes max(T_dd, 52 °C) as its ``flow_temperature_in_celsius`` (§4.6).
* After the run, ``result.json`` compares ``T_dd`` with the hottest supply the generator can deliver on the
  design day and flags a generator that cannot reach it; the run is never refused for it (D6).

The translator half (:class:`HouseDesignCondition`, :class:`EmitterRating`, :class:`DesignDay`) computes before
the run through the same ``BuildingInformation`` the building's sizing fact comes from; the result half
(:class:`GeneratorReach`, :class:`RealizedDesignDay`) reads the realized record, the run's own account of what it
built. A test holds the two to the same ``T_dd``.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, ClassVar, Mapping, NamedTuple, Optional

from hisim.components.heat_distribution_system import HeatDistributionSystemType
from hisim.components.heating_curve import EmitterDesign, HeatingCurveController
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
        21 °C, has a heating load of about 9.6 kW.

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


class EmitterRating:
    """The rating the emitters of a package get, Q_n: the base case's load when kept, 1.1 times the package's when new.

    The rule is the owner's (D2, D3 amended 2026-11-07). Kept emitters were sized for the house before any measure
    and are not resized by an envelope renovation, so the translator writes the base case's heating load as their
    rating, without a margin, as the spec's examples take it. New emitters are left to the sized field's own rule,
    ``EmitterDesign.EMITTER_SIZING_MARGIN`` times the package's heating load; :meth:`in_watt` states the value that
    rule resolves to so the translator can derive the design-day supply before the run.
    """

    #: The configuration field of ``HeatDistributionController`` that carries the rating.
    FIELD: ClassVar[str] = "emitter_design_load_in_watt"

    #: The mapping report's path for the rating: a derived value, not a request leaf.
    REPORT_PATH: ClassVar[str] = "house.heat_distribution.emitter_design_load_in_watt"

    #: The report's note for kept emitters; ``{load}`` is the base case's heating load in W.
    KEPT_NOTE: ClassVar[str] = (
        "the package keeps the emitters of the house before any measure, so they are rated at its heating load, "
        "{load:.0f} W, through the same building sizing as the package (emitter spec D2)"
    )

    #: The report's note for new emitters; ``{rating}``, ``{margin}`` and ``{load}`` are the resolved rating, the
    #: margin and the package's heating load.
    NEW_NOTE: ClassVar[str] = (
        "the heat_distribution_system measure installs new emitters: the field stays AUTO and its rule sizes them at "
        "{margin:g} x the package's heating load, {rating:.0f} W for {load:.0f} W (EmitterDesign."
        "EMITTER_SIZING_MARGIN, emitter spec D3 amended 2026-11-07)"
    )

    #: The report's note for kept emitters with a stated design flow temperature; ``{load}``, ``{flow}``,
    #: ``{rating}``, ``{supply}`` and ``{ret}`` are the base case's heating load, the stated supply, the rating
    #: written and the type's design point.
    KEPT_STATED_NOTE: ClassVar[str] = (
        "the package keeps the emitters of the house before any measure, rated at its heating load, {load:.0f} W, "
        "at their stated {flow:g} °C design supply (emitter spec D2), which is {rating:.0f} W at the {supply:g}/{ret:g} "
        "°C design point of their type"
    )

    #: The report's note for new emitters with a stated design flow temperature; ``{margin}``, ``{sized}``,
    #: ``{load}``, ``{flow}``, ``{rating}``, ``{supply}`` and ``{ret}`` are the margin, the margin times the
    #: package's load, that load, the stated supply, the rating written and the type's design point.
    NEW_STATED_NOTE: ClassVar[str] = (
        "the heat_distribution_system measure installs new emitters, sized at {margin:g} x the package's heating "
        "load, {sized:.0f} W for {load:.0f} W, at their stated {flow:g} °C design supply (emitter spec D3 amended "
        "2026-11-07), which is {rating:.0f} W at the {supply:g}/{ret:g} °C design point of their type"
    )

    @staticmethod
    def in_watt(
        *,
        package_heating_load_in_watt: float,
        base_case_heating_load_in_watt: float,
        emitters_replaced: bool,
        design_flow: Optional["StatedDesignFlow"] = None,
    ) -> float:
        """Return the emitters' rating at the design point of their type, in W.

        For example, the mockup's house of 9.6 kW insulated down to 6.0 kW keeps radiators of 9.6 kW without the
        emitter measure, and gets new emitters of 6.6 kW with it. Emitters with a stated design flow temperature are
        rated so at that supply, and :meth:`StatedDesignFlow.rating_at_type_design_point_in_watt` restates the
        rating at their type's design point, which is the one the components read.

        Args:
            package_heating_load_in_watt: The heating load of the house after the package, in W.
            base_case_heating_load_in_watt: The heating load of the house before any measure, in W.
            emitters_replaced: Whether the package carries the emitter measure.
            design_flow: The design flow temperature the request states for these emitters, or ``None``.

        Returns:
            The rating: the base case's load for kept emitters, the margin times the package's load for new ones,
            each restated at the type's design point when the emitters have a stated design flow temperature.
        """
        if emitters_replaced:
            rating = EmitterDesign.EMITTER_SIZING_MARGIN * package_heating_load_in_watt
        else:
            rating = base_case_heating_load_in_watt
        if design_flow is None:
            return rating
        return design_flow.rating_at_type_design_point_in_watt(rating)


@dataclass(frozen=True)
class StatedDesignFlow:
    """A design flow temperature the request states for the emitters, as HiSim's emitter rating takes it.

    The stated temperature is the supply the emitters were designed for on the design day
    (``heat_distribution_system.design_flow_temperature_in_celsius``). It takes the place of the type's design
    supply, T_sup,d, wherever the emitter rule of D2 and D3 and the heating curve of D5 read it (emitter spec §4.1,
    §4.3): kept emitters are rated at the base case's load at that supply, new ones at 1.1 times the package's load,
    and the curve is drawn from it: on the design day it sets ``T_room + (L / Q_n * 1.1) ** (1 / n) * (T_s - T_room)``,
    with L the package's heating load and Q_n the rating at T_s. New emitters reach T_s exactly; kept ones reach more
    while the house keeps the base case's load and less after an envelope measure. For example, radiators stated at
    55 °C in a 21 °C house: 57.6 °C unrenovated, 48.5 °C after an insulation that takes the load from 16,781 W to
    11,587 W.

    The components rate every emitter at its type's design point (``EmitterDesign.for_type``) and have no field for
    another, so the translator restates the rating there (:meth:`rating_at_type_design_point_in_watt`): the rating
    for which the curve, drawn from the type's design point, sets the same supply on every day. The type's
    exponent stays the emitter's. The request states no return temperature and the components read none; the
    circuit's design flow is the rating over the type's design spread, and the return on any day follows from the
    EN 442 law at that flow (§4.2).

    Args:
        design_flow_temperature_in_celsius: The stated design flow temperature, T_s, in °C.
        room_set_temperature_in_celsius: The room temperature the heating curve heats to, in °C.
        emitter_type: The emitter type written into the file.
    """

    design_flow_temperature_in_celsius: float
    room_set_temperature_in_celsius: float
    emitter_type: HeatDistributionSystemType

    def rating_at_type_design_point_in_watt(self, rating_at_design_flow_temperature_in_watt: float) -> float:
        """Return the rating at the type's design point of emitters rated so at the stated design flow temperature, in W.

        The heating curve scales its load fraction by L / Q_n and draws the supply over the excess of the design
        supply above the room (§4.3), so a rating Q at the stated supply T_s and a rating
        ``Q * ((T_sup,d - T_room) / (T_s - T_room)) ** n`` at the type's design supply T_sup,d give the same curve.
        For example, radiators rated at 9,600 W at a stated 55 °C in a 21 °C house are rated at
        ``9600 * (49 / 34) ** 1.3 = 15,438 W`` at 70/55 °C; a stated 70 °C leaves the rating as it is.

        Args:
            rating_at_design_flow_temperature_in_watt: The emitters' rating at the stated design flow temperature,
                in W.

        Returns:
            The rating at the type's design point, in W.

        Raises:
            ValueError: If the stated temperature or the type's design supply is not above the room temperature;
                the request's checks keep every stated temperature at least
                ``SemanticChecks.MINIMAL_DESIGN_FLOW_GAP_IN_KELVIN`` above the run's heating setpoint.
        """
        design = EmitterDesign.for_type(self.emitter_type)
        stated_excess_in_kelvin = self.design_flow_temperature_in_celsius - self.room_set_temperature_in_celsius
        type_excess_in_kelvin = design.maximal_supply_temperature_in_celsius - self.room_set_temperature_in_celsius
        if stated_excess_in_kelvin <= 0.0 or type_excess_in_kelvin <= 0.0:
            raise ValueError(
                f"the design flow temperature {self.design_flow_temperature_in_celsius:g} °C and the "
                f"{self.emitter_type.name} design supply {design.maximal_supply_temperature_in_celsius:g} °C must both "
                f"lie above the room temperature {self.room_set_temperature_in_celsius:g} °C"
            )
        return float(rating_at_design_flow_temperature_in_watt * (type_excess_in_kelvin / stated_excess_in_kelvin) ** design.exponent)

    def note(self, template: str, **numbers: float) -> str:
        """Return a rating note of :class:`EmitterRating` with the stated supply and the type's design point filled in.

        Args:
            template: :attr:`EmitterRating.KEPT_STATED_NOTE` or :attr:`EmitterRating.NEW_STATED_NOTE`.
            **numbers: The template's other fields.

        Returns:
            The sentence.
        """
        design = EmitterDesign.for_type(self.emitter_type)
        return template.format(
            flow=self.design_flow_temperature_in_celsius,
            supply=design.maximal_supply_temperature_in_celsius,
            ret=design.maximal_return_temperature_in_celsius,
            **numbers,
        )


@dataclass(frozen=True)
class DesignDay:
    """The emitters of one translated house on the design day, as the translator writes them.

    Args:
        building_heating_load_in_watt: The heating load of the house after the package, in W.
        emitter_design_load_in_watt: The emitters' rating at their design point, Q_n, in W.
        room_set_temperature_in_celsius: The room temperature the house is heated to, in °C.
        emitter_type: The emitter type written into the file.
        emitters_kept: Whether the emitters are the base case's (no emitter measure).
    """

    #: The mapping report's path for the design-day supply of the emitters: a derived value.
    REPORT_PATH: ClassVar[str] = "house.heating.design_day_supply_temperature_in_celsius"

    #: The lowest flow temperature a heat pump is rated at, in °C: the rating point every recorded heat-pump twin
    #: carries (``MoreAdvancedHeatPumpHPLibConfig.flow_temperature_in_celsius``, hplib's A-7/W52 point). Source: owner
    #: decision 2026-12-01, an interim rule until hisim-heat-pump-model-rework-fpqz.5 replaces hplib's thermal
    #: surface: rated at a lower design-day supply (W35 for floor heating) hplib's generic machine is 31 % smaller at
    #: every operating point, and its capacity falling with the outdoor temperature left the mockup's floor-heating
    #: house 160 h below its set temperature (emitter-pr2 measurement of 2026-12-01). Until then no heat pump is
    #: rated smaller than today's twins.
    HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 52.0

    #: The report's note; ``{emitter}``, ``{rating}``, ``{load}``, ``{supply}`` and ``{flow}`` are the emitters, the
    #: house, T_dd and the heat pump's rating point.
    NOTE: ClassVar[str] = (
        "the supply the {emitter} emitters of {rating:.0f} W need on the design day in a house of {load:.0f} W, the "
        "heating curve at the heating reference temperature (emitter spec §4.3); a heat pump is rated at "
        "max(T_dd, 52 °C) = {flow:.1f} °C until hisim-heat-pump-model-rework-fpqz.5 (owner decision 2026-12-01)"
    )

    building_heating_load_in_watt: float
    emitter_design_load_in_watt: float
    room_set_temperature_in_celsius: float
    emitter_type: HeatDistributionSystemType
    emitters_kept: bool

    def supply_temperature_in_celsius(self) -> float:
        """Return the supply the heating curve sets on the design day for these emitters, T_dd, in °C.

        It is :meth:`HeatingCurveController.design_day_supply_temperature_in_celsius` with this house's numbers,
        so the heat pump is rated at the supply the run's own curve asks for on the design day.
        """
        return HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=self.building_heating_load_in_watt,
            emitter_design_load_in_watt=self.emitter_design_load_in_watt,
            room_set_temperature_in_celsius=self.room_set_temperature_in_celsius,
            emitter_design=EmitterDesign.for_type(self.emitter_type),
        )

    @classmethod
    def heat_pump_rating_flow_temperature_in_celsius(cls, design_day_supply_temperature_in_celsius: float) -> float:
        """Return the flow temperature a heat pump on these emitters is rated at, in °C: max(T_dd, 52 °C).

        hplib rates the machine so that it delivers the house's heating load at this outlet and the design
        temperature. Emitters that need more than 52 °C on the design day rate it there; emitters that need less keep
        the twins' 52 °C (:attr:`HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS`, until fpqz.5). For example,
        kept 70/55 °C radiators needing 73.7 °C rate it at 73.7 °C; new floor heating needing 35 °C at 52 °C.

        Args:
            design_day_supply_temperature_in_celsius: T_dd of the emitters, in °C.

        Returns:
            The rating point, in °C.
        """
        return max(design_day_supply_temperature_in_celsius, cls.HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS)

    def note(self) -> str:
        """Return the mapping report's sentence for the design-day supply, with this house's numbers."""
        supply = self.supply_temperature_in_celsius()
        return self.NOTE.format(
            emitter=self.emitter_type.name,
            rating=self.emitter_design_load_in_watt,
            load=self.building_heating_load_in_watt,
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
    building's heating load, the emitters' rating, their type, the room set temperature. Its supply there is
    ``T_dd``, the supply flag (a) compares with the generator's reach.
    """

    #: The component of every hydronic twin that carries the curve.
    COMPONENT: ClassVar[str] = "HeatingCurveController"

    @staticmethod
    def supply_temperature_in_celsius(curve_config: Mapping[str, Any]) -> float:
        """Return the supply the realized heating curve sets on the design day, in °C.

        Args:
            curve_config: The realized ``HeatingCurveController`` configuration: ``building_heating_load_in_watt``,
                ``emitter_design_load_in_watt``, ``set_heating_temperature_for_building_in_celsius`` and
                ``heat_distribution_system_type`` (a member or its name).

        Returns:
            T_dd, in °C. For example, 70/55 °C radiators rated at a house's own 9.6 kW need 73.8 °C.
        """
        emitter_type = curve_config["heat_distribution_system_type"]
        if not isinstance(emitter_type, HeatDistributionSystemType):
            emitter_type = HeatDistributionSystemType[str(emitter_type)]
        return HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=float(curve_config["building_heating_load_in_watt"]),
            emitter_design_load_in_watt=float(curve_config["emitter_design_load_in_watt"]),
            room_set_temperature_in_celsius=float(curve_config["set_heating_temperature_for_building_in_celsius"]),
            emitter_design=EmitterDesign.for_type(emitter_type),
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

        For example, a heat pump on the 70/55 °C radiators of the mockup's unrenovated house at -3 °C needs 73.7 °C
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
