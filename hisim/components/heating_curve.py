"""The heating curve: the L2 controller that sets the space-heating supply temperature and the heating season.

A heating curve gives the water temperature a space-heating circuit needs as a function of the day's mean outside
temperature: the colder the day, the hotter the supply. The same curve decides the heating season, the days on which
space heating runs at all, from the mean outside temperature of the three whole days before the day being decided.
Using finished days only keeps the season from reading hours that have not happened yet when a day starts, and the
three-day window damps a single cool day as a building's thermal inertia and a controller's damped outside
temperature do.

Several L1 controllers share these two signals -- the heat pump's, the boiler's and the district-heating substation's
controllers aim at the supply temperature, and they, the heat-distribution controller and the direct electric heater's
controller heat only in the heating season. A set point several L1 controllers share comes from an L2 controller, so
the curve is a component of its own, :class:`HeatingCurveController`, and every L1 controller reads the signals from
its outputs instead of keeping a copy.
"""

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, List, NamedTuple, Optional, Sequence, Tuple, assert_never

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import (
    CapexCostDataClass,
    ComponentConnection,
    ComponentInput,
    ComponentOutput,
    L2ControllerComponent,
    OpexCostDataClass,
    SingleTimeStepValues,
)
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.weather import Weather
from hisim.config import (
    ComponentID,
    ConfigBase,
    DisplayConfig,
    Sizable,
    Size,
    concrete,
    preset,
    sized_field,
)
from hisim.explicit_state_controller import ExplicitStateController
from hisim.economics.facts import CostRelevance
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.base import Subcomponent


@unique
class HeatDistributionSystemType(str, Enum):
    """Set Heating System Types.

    Every member carries its own name as its value so that a serialized
    configuration names the heating system explicitly instead of encoding it as
    an integer. Only member identity is meaningful; no ordinal is used anywhere.
    """

    RADIATOR = "RADIATOR"
    FLOORHEATING = "FLOORHEATING"
    LOW_TEMPERATURE_RADIATOR = "LOW_TEMPERATURE_RADIATOR"


@dataclass(frozen=True)
class EmitterDesign(Subcomponent):
    """The design point of an emitter: its supply and return temperatures on the coldest day, and its exponent.

    The emitter is what hands the circuit's heat to the room: a floor heating or a radiator. At the heating reference
    temperature (the design day) it runs at its maximal supply and return temperatures; on milder days the heating
    curve lowers the supply along the emitter's exponent. The temperatures follow the emitter type and the generator's
    design-supply class (:meth:`for_type_and_class`), the exponent the type alone. For example, a floor heating is
    designed for 35 °C supply and 28 °C return with the exponent 1.1, a radiator under a boiler for 70 °C and 55 °C
    and under a heat pump for 55 °C and 45 °C, both with 1.3.

    Args:
        maximal_supply_temperature_in_celsius: The supply temperature on the design day, in °C.
        maximal_return_temperature_in_celsius: The return temperature on the design day, in °C.
        exponent: The emitter exponent of its heat output over the temperature difference to the room, dimensionless.
    """

    #: The installer's margin on an emitter's size and on the heating curve, dimensionless. An emitter sized to its
    #: house gives this factor times the building's heating load in the house's own room at its design supply
    #: and return, and the heating curve scales its load fraction by the building's heating load over that heat
    #: (:meth:`rating_for_room_in_watt`) times this factor. For a new emitter the two cancel on the design day, so the
    #: curve reaches exactly its design supply with 10 % emitter heat in reserve at any room set temperature;
    #: an emitter with a written rating, such as radiators kept from before a renovation, keeps the margin on the curve
    #: alone. Source: owner decisions D3 and D5 of 2026-11-03, amended 2026-11-07 (the margin on the emitter size as
    #: well as on the curve, as installers size new emitters) and 2026-12-08 (sized and scaled for the room's set
    #: temperature).
    EMITTER_SIZING_MARGIN: ClassVar[float] = 1.1
    #: The room temperature of an emitter's rating, in °C: the standard rating conditions of EN 442-2 (air at 20 °C).
    #: A rating ``Q_n`` is the heat at the emitters' design supply and return in a room at this temperature.
    DESIGN_ROOM_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 20.0

    maximal_supply_temperature_in_celsius: float
    maximal_return_temperature_in_celsius: float
    exponent: float

    @staticmethod
    def exponent_of(heat_distribution_system_type: HeatDistributionSystemType) -> float:
        """Return the exponent of an emitter type's heat output over its temperature difference to the room.

        The exponent is the type's, whatever generator feeds the emitter (owner decision D11 of 2026-12-10): floor
        heating 1.1, low-temperature radiators 1.2, radiators 1.3, the values of the hplib heating-system table.

        Args:
            heat_distribution_system_type: The emitter type.

        Returns:
            The exponent, dimensionless.
        """
        match heat_distribution_system_type:
            case HeatDistributionSystemType.FLOORHEATING:
                return 1.1
            case HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR:
                return 1.2
            case HeatDistributionSystemType.RADIATOR:
                return 1.3
            case _:
                assert_never(heat_distribution_system_type)

    @staticmethod
    def at(
        heat_distribution_system_type: HeatDistributionSystemType,
        maximal_supply_temperature_in_celsius: float,
        maximal_return_temperature_in_celsius: float,
    ) -> "EmitterDesign":
        """Return the design point of an emitter type at a stated supply and return, with the type's exponent.

        The heating curve and the distribution system build their design point this way from the two temperatures the
        heat-distribution controller contributes, so neither learns why the design point is what it is. For example,
        ``EmitterDesign.at(RADIATOR, 55.0, 45.0)`` is radiators at 55/45 °C with the exponent 1.3.

        Args:
            heat_distribution_system_type: The emitter type, which gives the exponent (:meth:`exponent_of`).
            maximal_supply_temperature_in_celsius: The supply temperature on the design day, in °C.
            maximal_return_temperature_in_celsius: The return temperature on the design day, in °C.

        Returns:
            The design point.
        """
        return EmitterDesign(
            maximal_supply_temperature_in_celsius=float(maximal_supply_temperature_in_celsius),
            maximal_return_temperature_in_celsius=float(maximal_return_temperature_in_celsius),
            exponent=EmitterDesign.exponent_of(heat_distribution_system_type),
        )

    @staticmethod
    def for_type_and_class(
        heat_distribution_system_type: HeatDistributionSystemType, design_supply_class: lt.DesignSupplyClass
    ) -> "EmitterDesign":
        """Return the design point of an emitter type under a generator of a design-supply class.

        The table of owner decision D11 of 2026-12-10, supply/return on the design day in a 20 °C room (EN 442-2):

        ========================== ============== ===============
        emitter                    CONVENTIONAL   LOW_TEMPERATURE
        ========================== ============== ===============
        radiators                  70/55 °C       55/45 °C
        low-temperature radiators  55/45 °C       45/35 °C
        floor heating              35/28 °C       35/28 °C
        ========================== ============== ===============

        A boiler or district heating is ``CONVENTIONAL``, a heat pump ``LOW_TEMPERATURE``
        (:class:`hisim.loadtypes.DesignSupplyClass`). For example, radiators under a heat pump are 55/45 °C with the
        exponent 1.3. The exponent is the type's (:meth:`exponent_of`). Sources: SEAI DEAP heat-pump defaults
        (radiators 55 °C, underfloor 35 °C); German practice (70/55 °C for condensing boilers, 35/28 °C floor heating).

        Args:
            heat_distribution_system_type: The emitter type.
            design_supply_class: The design-supply class of the generator the emitters are designed for.

        Returns:
            Its design point.
        """
        match heat_distribution_system_type, design_supply_class:
            case HeatDistributionSystemType.FLOORHEATING, _:
                supply_and_return_in_celsius = (35.0, 28.0)
            case HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.CONVENTIONAL:
                supply_and_return_in_celsius = (55.0, 45.0)
            case HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE:
                supply_and_return_in_celsius = (45.0, 35.0)
            case HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL:
                supply_and_return_in_celsius = (70.0, 55.0)
            case HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE:
                supply_and_return_in_celsius = (55.0, 45.0)
            case _:
                raise ValueError(
                    f"No design point for the emitter {heat_distribution_system_type!r} under the design-supply class "
                    f"{design_supply_class!r}."
                )
        return EmitterDesign.at(heat_distribution_system_type, *supply_and_return_in_celsius)

    def log_mean_excess_in_kelvin(self, room_temperature_in_celsius: float) -> float:
        """Return the log-mean excess of the design supply and return over a room, ``ΔT_lm,n``, in K.

        The excess is the water's temperature above the room's; the log-mean excess of a supply excess ``θ_sup`` and a
        return excess ``θ_ret`` is ``(θ_sup - θ_ret) / ln(θ_sup / θ_ret)`` (EN 442-2). For example, 70/55 °C radiators
        in a 20 °C room have 42.06 K, in a 22 °C room 40.03 K.

        Args:
            room_temperature_in_celsius: The room temperature, in °C.

        Returns:
            The log-mean excess, in K, above 0.

        Raises:
            ValueError: If the design return is not above the room or not below the design supply, where the
                log-mean excess is undefined: a floor heating returning at 28 °C cannot heat a room at 28 °C.
        """
        supply_excess_in_kelvin = self.maximal_supply_temperature_in_celsius - room_temperature_in_celsius
        return_excess_in_kelvin = self.maximal_return_temperature_in_celsius - room_temperature_in_celsius
        if not 0.0 < return_excess_in_kelvin < supply_excess_in_kelvin:
            raise ValueError(
                f"An emitter's design return must lie above the room of {room_temperature_in_celsius} °C and below "
                f"its design supply, got {self.maximal_supply_temperature_in_celsius} / "
                f"{self.maximal_return_temperature_in_celsius} °C."
            )
        return (supply_excess_in_kelvin - return_excess_in_kelvin) / math.log(
            supply_excess_in_kelvin / return_excess_in_kelvin
        )

    def rating_for_room_in_watt(
        self, *, rating_in_watt: float, rated_room_temperature_in_celsius: float, room_temperature_in_celsius: float
    ) -> float:
        """Return the heat an emitter gives at its design supply and return in one room, from its heat in another, in W.

        By the characteristic equation of EN 442-2 the heat at the same supply and return follows the log-mean excess
        to the power of the exponent: ``Q = Q_rated * (ΔT_lm,n(T_room) / ΔT_lm,n(T_rated)) ** n``. From a catalogue
        rating at :attr:`DESIGN_ROOM_TEMPERATURE_IN_CELSIUS` it gives the emitter's heat in the house's own room, and
        back. For example, floor heating 35/28 °C rated 7,000 W at 20 °C gives 5,574 W in a 22 °C room, and 7,000 W
        in a 22 °C room needs a rating of 8,790 W. Between equal rooms it returns the heat unchanged, so nothing moves
        at 20 °C.

        Args:
            rating_in_watt: The heat at the design supply and return in the rated room, in W.
            rated_room_temperature_in_celsius: The room temperature of that heat, in °C.
            room_temperature_in_celsius: The room temperature to convert to, in °C.

        Returns:
            The heat at the design supply and return in the room, in W.

        Raises:
            ValueError: If either room is not below the design return (:meth:`log_mean_excess_in_kelvin`).
        """
        return float(
            rating_in_watt
            * (
                self.log_mean_excess_in_kelvin(room_temperature_in_celsius)
                / self.log_mean_excess_in_kelvin(rated_room_temperature_in_celsius)
            )
            ** self.exponent
        )


@dataclass_json
@dataclass
class HeatingCurveControllerConfig(ConfigBase):
    """Configuration of the heating curve: the emitter it is drawn for, the design day, the room and the threshold.

    The heating limit is a plain default; every sized field is a property of the building or of its emitter circuit,
    so :meth:`preset_building_derived` pins nothing and those fields resolve from the facts the building, the weather
    and the heat-distribution controller contribute::

        HeatingCurveControllerConfig.preset_building_derived("HeatingCurveController").resolve(
            SizingContext(
                heating_load_in_watt=8000.0,
                conditioned_floor_area_in_m2=120.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
                heating_reference_temperature_in_celsius=-7.0,
                set_heating_temperature_in_celsius=20.0,
                emitter_design_load_in_watt=8800.0,
                emitter_design_supply_temperature_in_celsius=35.0,
                emitter_design_return_temperature_in_celsius=28.0,
            )
        )

    gives a floor-heating curve for a house of 66.7 W/m², whose heating limit is 15 °C, drawn for floor heating
    rated at 8,800 W at 35/28 °C, 1.1 times the heating load: emitters sized to the house, so the curve's emitter
    scale is 1.
    """

    MAIN_CLASS = "hisim.components.heating_curve.HeatingCurveController"

    #: The heating limit of the German degree-day convention for the existing building stock, in °C: one limit for
    #: every building, independent of its heating load. Source: VDI 3807 / VDI 2067, the 15 °C heating limit
    #: temperature (Heizgrenztemperatur) used for degree days; to be checked against the document, which this
    #: repository does not ship.
    HEATING_LIMIT_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 15.0

    component_id: ComponentID
    #: The mean outside temperature of the three previous days above which space heating stops, in °C. The 15 °C
    #: default is the heating limit of VDI 3807 / VDI 2067 for the existing stock (to be checked against the
    #: document); a file may state another limit.
    set_heating_threshold_outside_temperature_in_celsius: float = HEATING_LIMIT_TEMPERATURE_IN_CELSIUS
    #: The emitter the curve is drawn for, the heat-distribution controller's emitter type. A house without a
    #: heat-distribution controller, heated directly in its rooms, has no such fact: its curve uses
    #: :meth:`preset_direct_room_heating`, which pins the type.
    heat_distribution_system_type: Sizable[HeatDistributionSystemType] = sized_field(
        rule=Size.HEAT_DISTRIBUTION_SYSTEM_TYPE,
        value_type=HeatDistributionSystemType,
        note="a house without a heat-distribution controller uses the preset direct_room_heating, which pins it",
    )
    #: The outside temperature of the design day, on which the emitter runs at its design point, in °C.
    heating_reference_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS
    )
    #: The room temperature the building is heated to, in °C; the lowest supply temperature of the curve.
    set_heating_temperature_for_building_in_celsius: Sizable[float] = sized_field(
        rule=Size.SET_HEATING_TEMPERATURE_IN_CELSIUS
    )
    #: The building's heating load on the design day, in W; the curve scales its load fraction by it over the
    #: emitters' heat in the house's room (:meth:`HeatingCurveController.emitter_load_scale`).
    building_heating_load_in_watt: Sizable[float] = sized_field(rule=Size.HEATING_LOAD_IN_WATT)
    #: The emitters' rating at their design point, in W, the heat-distribution controller's emitter design load. A
    #: house without a heat-distribution controller uses :meth:`preset_direct_room_heating`, which sizes it as an
    #: emitter sized to the house.
    emitter_design_load_in_watt: Sizable[float] = sized_field(
        rule=Size.EMITTER_DESIGN_LOAD_IN_WATT,
        note="a house without a heat-distribution controller uses the preset direct_room_heating, which sizes it",
    )
    #: The supply temperature of the emitters' design point, in °C, the heat-distribution controller's: the curve
    #: reaches it on the design day for emitters sized to the house. A house without a heat-distribution controller
    #: uses :meth:`preset_direct_room_heating`, which pins it.
    emitter_design_supply_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.EMITTER_DESIGN_SUPPLY_TEMPERATURE_IN_CELSIUS,
        note="a house without a heat-distribution controller uses the preset direct_room_heating, which pins it",
    )
    #: The return temperature of the emitters' design point, in °C, the heat-distribution controller's. A house without
    #: a heat-distribution controller uses :meth:`preset_direct_room_heating`, which pins it.
    emitter_design_return_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.EMITTER_DESIGN_RETURN_TEMPERATURE_IN_CELSIUS,
        note="a house without a heat-distribution controller uses the preset direct_room_heating, which pins it",
    )

    @preset
    @classmethod
    def preset_building_derived(cls, name: str) -> "HeatingCurveControllerConfig":
        """The one heating curve, derived entirely from the building and the emitter circuit it serves.

        The heating limit is a sourced constant, and everything else the curve needs is a property of the building --
        its heating load and room set temperature -- of the place, the design-day temperature, or of the emitter
        circuit, the emitter type and the emitters' rating. The preset therefore pins nothing.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            The configuration, with every sizable field still ``AUTO``.
        """
        return cls(component_id=ComponentID(name=name))

    @preset
    @classmethod
    def preset_direct_room_heating(cls, name: str) -> "HeatingCurveControllerConfig":
        """The heating curve of a house heated directly in its rooms, without a water circuit, as by electric heaters.

        Such a house has no heat-distribution controller to state the emitter type, its design point and the emitters'
        rating, so the preset pins the type to ``RADIATOR`` at its ``CONVENTIONAL`` design point, 70/55 °C (an
        electric room heater has no generator with a design-supply class), and sizes the rating as an emitter sized to
        the house,
        :attr:`EmitterDesign.EMITTER_SIZING_MARGIN` times the building's heating load: an electric room heater hands
        its heat to the room air the way a radiator does, and it is the emitter of the curve's table that a reader
        expects for heating that is not a floor heating. Nothing reads the supply temperature in such a house; its
        controllers read only the heating season, which neither the emitter type nor its rating changes. So the rating
        is not converted to the room's set temperature, as the heat-distribution controller's law converts it: in a
        room warmer than 20 °C the curve's design-day supply then lies above the radiator's design supply, which
        nothing reads and which has no water circuit to be wrong about. The heating limit is a constant; the design
        day and the room temperature still come from the building and the place.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            The configuration, with the emitter type and its design point pinned, the rating's law set and every other
            field still ``AUTO``.
        """
        radiator = EmitterDesign.for_type_and_class(HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL)
        return cls(
            component_id=ComponentID(name=name),
            heat_distribution_system_type=HeatDistributionSystemType.RADIATOR,
            emitter_design_load_in_watt=EmitterDesign.EMITTER_SIZING_MARGIN * Size.HEATING_LOAD_IN_WATT,
            emitter_design_supply_temperature_in_celsius=radiator.maximal_supply_temperature_in_celsius,
            emitter_design_return_temperature_in_celsius=radiator.maximal_return_temperature_in_celsius,
        )


class HeatingCurveControllerState(NamedTuple):
    """The whole memory of the heating curve: its published signals and the daily means of the last three finished days.

    The supply set point belongs to the state because a forced pass republishes the last free pass rather than reading
    its inputs again. The daily means are in °C, oldest first, and never hold a day that has not finished yet. A run
    that starts mid-year starts with an empty history, so its first three days use only the run's own past days.
    """

    supply_temperature_set_in_celsius: float
    is_heating_season: bool
    previous_daily_average_outside_temperatures_in_celsius: Tuple[float, ...]


class HeatingCurveController(ExplicitStateController[HeatingCurveControllerState], L2ControllerComponent):
    """L2 controller of space heating: the supply temperature set point of the heating curve, and the heating season.

    Every step it reads the day's mean outside temperature and the energy manager's raise of the room set
    temperature, and publishes:

    - ``SpaceHeatingSupplyTemperatureSetInCelsius``, the supply temperature the space-heating circuit needs
      (:meth:`supply_temperature_set_in_celsius`), which the generators' L1 controllers aim at. The curve is drawn for
      the emitters the house has: its load fraction is scaled by the building's heating load over the emitters'
      heat in the house's room, times the sizing margin (:meth:`emitter_load_scale`), so oversized emitters get a
      cooler supply;
    - ``HeatingSeason``, 1 on a day whose mean outside temperature over the three days before it is at or below the
      heating limit and 0 otherwise (:meth:`is_heating_season`), which every L1 controller of space heating obeys.

    The season is decided once at the start of a day and held for all of its steps. The first day of a run has no
    finished day behind it, so it uses the first daily mean the weather publishes; the next two days use the days the
    run has seen. The energy manager's raise reaches the supply set point only on a heating-season day. A forced pass
    republishes the state of the last free pass, so neither signal moves while the physics settles.
    """

    cost_relevance = CostRelevance.FREE_OF_COST
    MODELS_NO_DEVICE: ClassVar[bool] = True

    #: How many finished whole days (72 h) decide the season, dimensionless. The window damps a single cool day as a
    #: building's thermal inertia and a controller's damped outside temperature do; it also keeps the decision free of
    #: hours that have not happened yet. Source: owner decision of 2026-12-10; no controller standard was found in the
    #: repository that fixes the window's length.
    SEASON_LOOKBACK_IN_DAYS: ClassVar[int] = 3

    #: The lowest supply temperature in the cooling case, in °C: colder water would let the room air condense on a
    #: floor heating (suissetec, "Kühlung mit Fussbodenheizung", 2021).
    MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 19.0

    # Inputs
    DailyAverageOutsideTemperature = "DailyAverageOutsideTemperature"
    BuildingTemperatureModifierInKelvin = "BuildingTemperatureModifierInKelvin"

    # Outputs
    SpaceHeatingSupplyTemperatureSetInCelsius = "SpaceHeatingSupplyTemperatureSetInCelsius"
    HeatingSeason = "HeatingSeason"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: HeatingCurveControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Build the heating curve from its resolved configuration and declare its ports.

        Args:
            my_simulation_parameters: The simulation parameters.
            config: The resolved configuration.
            my_display_config: How the component appears in reports.

        Raises:
            ValueError: If the heating threshold, the design day or the room set temperature is not finite: a NaN
                threshold would make every day silently fall outside the heating season, an infinite one inside it.
                If the design day is not colder than the room set temperature, which would make the curve divide by
                zero or rise without bound. If the building's heating load or the emitters' rating is not above 0 W,
                or the room set temperature not below the emitter's design return (:meth:`emitter_load_scale`).
        """
        self.config = config
        self.my_simulation_parameters = my_simulation_parameters
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        #: The emitters' design point: the type's exponent at the supply and return the heat-distribution controller
        #: resolved from the type and its generator's design-supply class.
        self.emitter_design = EmitterDesign.at(
            concrete(config.heat_distribution_system_type),
            float(concrete(config.emitter_design_supply_temperature_in_celsius)),
            float(concrete(config.emitter_design_return_temperature_in_celsius)),
        )
        self.heating_reference_temperature_in_celsius = float(concrete(config.heating_reference_temperature_in_celsius))
        self.room_set_temperature_in_celsius = float(concrete(config.set_heating_temperature_for_building_in_celsius))
        self.heating_threshold_in_celsius = float(config.set_heating_threshold_outside_temperature_in_celsius)
        for field_name, temperature_in_celsius in (
            ("set_heating_threshold_outside_temperature_in_celsius", self.heating_threshold_in_celsius),
            ("heating_reference_temperature_in_celsius", self.heating_reference_temperature_in_celsius),
            ("set_heating_temperature_for_building_in_celsius", self.room_set_temperature_in_celsius),
        ):
            if not math.isfinite(temperature_in_celsius):
                raise ValueError(
                    f"The heating curve's {field_name} must be a finite temperature in °C, got "
                    f"{temperature_in_celsius!r}."
                )
        if self.heating_reference_temperature_in_celsius >= self.room_set_temperature_in_celsius:
            raise ValueError(
                "The heating curve's design day must be colder than the room it heats: the heating reference "
                f"temperature is {self.heating_reference_temperature_in_celsius} °C and the room set temperature "
                f"{self.room_set_temperature_in_celsius} °C."
            )
        #: The factor the curve scales its load fraction by, for the emitters the house has in its own room,
        #: dimensionless.
        self.load_fraction_scale = self.emitter_load_scale(
            building_heating_load_in_watt=float(concrete(config.building_heating_load_in_watt)),
            emitter_design_load_in_watt=float(concrete(config.emitter_design_load_in_watt)),
            room_set_temperature_in_celsius=self.room_set_temperature_in_celsius,
            emitter_design=self.emitter_design,
        )

        self.daily_average_outside_temperature_channel: ComponentInput = self.add_input(
            self.component_name, self.DailyAverageOutsideTemperature, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True
        )
        self.building_temperature_modifier_channel: ComponentInput = self.add_input(
            self.component_name,
            self.BuildingTemperatureModifierInKelvin,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.KELVIN,
            mandatory=False,
        )
        self.supply_temperature_set_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.SpaceHeatingSupplyTemperatureSetInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The supply temperature the space-heating circuit needs by the heating curve, in °C.",
        )
        self.heating_season_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.HeatingSeason,
            lt.LoadTypes.ANY,
            lt.Units.BINARY,
            output_description=(
                "1 while the mean outside temperature of the three previous days is at or below the heating limit, "
                "else 0."
            ),
            aggregation=lt.OutputAggregation.MEAN,
        )
        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_energy_management_system())

    @staticmethod
    def get_default_connections_from_weather() -> List[ComponentConnection]:
        """Return the connection of the day's mean outside temperature from the weather.

        Returns:
            The one connection.
        """
        return [
            ComponentConnection(
                HeatingCurveController.DailyAverageOutsideTemperature,
                Weather.get_classname(),
                Weather.DailyAverageOutsideTemperatures,
            )
        ]

    @staticmethod
    def get_default_connections_from_energy_management_system() -> List[ComponentConnection]:
        """Return the connection of the energy manager's raise of the room set temperature.

        Returns:
            The one connection.
        """
        return [
            ComponentConnection(
                HeatingCurveController.BuildingTemperatureModifierInKelvin,
                L2GenericEnergyManagementSystem.get_classname(),
                L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin,
            )
        ]

    @staticmethod
    def is_heating_season(
        *, daily_average_outside_temperature_in_celsius: float, heating_threshold_in_celsius: float
    ) -> bool:
        """Return whether space heating runs on a day, from the mean outside temperature of its three previous days.

        Space heating runs when that mean is at or below the heating limit. For example, with a 15 °C limit, a
        three-day mean of 14.9 °C or 15 °C is in the heating season and one of 15.1 °C is not.

        Args:
            daily_average_outside_temperature_in_celsius: The mean outside temperature of the three previous days,
                in °C; the first day of a run uses the first daily mean the weather published.
            heating_threshold_in_celsius: The heating limit, in °C.

        Returns:
            Whether the day is in the heating season.
        """
        return daily_average_outside_temperature_in_celsius <= heating_threshold_in_celsius

    @staticmethod
    def season_decision_temperature_in_celsius(
        *,
        previous_daily_average_outside_temperatures_in_celsius: Sequence[float],
        first_daily_average_outside_temperature_in_celsius: float,
    ) -> float:
        """Return the outside temperature that decides a day's heating season, in °C.

        The decision temperature is the mean of at most three finished days before the day. A new run has no finished
        day for its first day, so that one uses the first daily mean the weather published. For example, finished days
        at 20 °C, 20 °C and 10 °C give 16.67 °C, and a first day at 5 °C gives 5 °C.

        Args:
            previous_daily_average_outside_temperatures_in_celsius: The daily means of the finished days, in °C,
                oldest first, at most :attr:`SEASON_LOOKBACK_IN_DAYS`.
            first_daily_average_outside_temperature_in_celsius: The first daily mean of the run, in °C.

        Returns:
            The decision temperature, in °C.

        Raises:
            ValueError: If more than three previous days are named.
        """
        if len(previous_daily_average_outside_temperatures_in_celsius) > HeatingCurveController.SEASON_LOOKBACK_IN_DAYS:
            raise ValueError(
                f"The season reads at most {HeatingCurveController.SEASON_LOOKBACK_IN_DAYS} finished days, got "
                f"{len(previous_daily_average_outside_temperatures_in_celsius)}."
            )
        if not previous_daily_average_outside_temperatures_in_celsius:
            return first_daily_average_outside_temperature_in_celsius
        return sum(previous_daily_average_outside_temperatures_in_celsius) / len(
            previous_daily_average_outside_temperatures_in_celsius
        )

    @staticmethod
    def heating_seasons_of_days(
        *, daily_average_outside_temperatures_in_celsius: Sequence[float], heating_threshold_in_celsius: float
    ) -> Tuple[bool, ...]:
        """Return the heating-season decision of every day of a run from the daily means of the run's own days.

        Day d uses days d-3, d-2 and d-1, or the shorter history available in the first three days. Day 0 uses the
        first daily mean because no earlier day exists. For example, daily means of 20 °C, 20 °C, 20 °C and 0 °C at a
        15 °C limit give off, off, off and off: the cold day cannot open its own season, but it can open a later one.

        Args:
            daily_average_outside_temperatures_in_celsius: One mean outside temperature per day, in °C.
            heating_threshold_in_celsius: The heating limit, in °C.

        Returns:
            One heating-season decision per day.

        Raises:
            ValueError: If the run has no day.
        """
        if not daily_average_outside_temperatures_in_celsius:
            raise ValueError("A run needs at least one daily mean outside temperature to decide its heating season.")
        first_daily_average_outside_temperature_in_celsius = daily_average_outside_temperatures_in_celsius[0]
        seasons: List[bool] = []
        for day_index in range(len(daily_average_outside_temperatures_in_celsius)):
            first_previous_day_index = max(0, day_index - HeatingCurveController.SEASON_LOOKBACK_IN_DAYS)
            decision_temperature_in_celsius = HeatingCurveController.season_decision_temperature_in_celsius(
                previous_daily_average_outside_temperatures_in_celsius=(
                    daily_average_outside_temperatures_in_celsius[first_previous_day_index:day_index]
                ),
                first_daily_average_outside_temperature_in_celsius=first_daily_average_outside_temperature_in_celsius,
            )
            seasons.append(
                HeatingCurveController.is_heating_season(
                    daily_average_outside_temperature_in_celsius=decision_temperature_in_celsius,
                    heating_threshold_in_celsius=heating_threshold_in_celsius,
                )
            )
        return tuple(seasons)

    @staticmethod
    def emitter_load_scale(
        *,
        building_heating_load_in_watt: float,
        emitter_design_load_in_watt: float,
        room_set_temperature_in_celsius: float,
        emitter_design: EmitterDesign,
    ) -> float:
        """Return the factor the heating curve scales its load fraction by for the emitters a house has, dimensionless.

        The factor is the building's heating load over the emitters' heat at their design supply and return in the
        house's own room (:meth:`EmitterDesign.rating_for_room_in_watt` of the rating at 20 °C), times
        :attr:`EmitterDesign.EMITTER_SIZING_MARGIN`. An emitter larger than the house needs runs cooler: 16,270 W
        radiators in a 20 °C house of 6,030 W give 6030 / 16270 x 1.1 = 0.408. An emitter sized to its house gives the
        margin times the load in its room, so its factor is exactly 1 and the curve reaches the emitters' design
        supply on the design day. A rating at 20 °C gives less heat in a warmer room, so a written rating there gets a
        larger factor and a hotter supply (owner decision of 2026-12-08).

        Args:
            building_heating_load_in_watt: The building's heating load on the design day, in W.
            emitter_design_load_in_watt: The emitters' rating at their design point, in W, at 20 °C (EN 442-2).
            room_set_temperature_in_celsius: The room temperature the building is heated to, in °C.
            emitter_design: The design point of the emitter.

        Returns:
            The factor, dimensionless.

        Raises:
            ValueError: If the heating load or the rating is not above 0 W, which would give a curve without heat or
                a division by zero, or if the room is not below the emitter's design return.
        """
        if not (building_heating_load_in_watt > 0.0 and emitter_design_load_in_watt > 0.0):
            raise ValueError(
                "The heating curve needs a building heating load and an emitter rating above 0 W, got "
                f"{building_heating_load_in_watt} W and {emitter_design_load_in_watt} W."
            )
        emitter_heat_in_the_room_in_watt = emitter_design.rating_for_room_in_watt(
            rating_in_watt=emitter_design_load_in_watt,
            rated_room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
            room_temperature_in_celsius=room_set_temperature_in_celsius,
        )
        return building_heating_load_in_watt / emitter_heat_in_the_room_in_watt * EmitterDesign.EMITTER_SIZING_MARGIN

    @staticmethod
    def supply_temperature_for_load_fraction_in_celsius(
        *, scaled_load_fraction: float, room_temperature_in_celsius: float, emitter_design: EmitterDesign
    ) -> float:
        """Return the supply temperature an emitter needs to give a share of its design-day heat to a room, in °C.

        The scaled load fraction is the day's share of the design day's heat, scaled for the emitters' size
        (:meth:`emitter_load_scale`). By the emitter's characteristic the supply is ``T_room + x_e ** (1 / n) *
        (T_max - T_room)`` (DIN/TS 18599-12:2021-04, p. 170, eq. 127), ``n`` being the emitter exponent and ``T_max``
        its design supply. For example, a floor heating (35 °C, n = 1.1) at a fraction of 15 / 27 in a 20 °C room
        needs 28.8 °C; a fraction above 1 asks for more than the design supply.

        Args:
            scaled_load_fraction: The load fraction times the emitters' scale, dimensionless, at least 0.
            room_temperature_in_celsius: The room temperature, in °C; the supply at no load.
            emitter_design: The design point of the emitter.

        Returns:
            The supply temperature, in °C.
        """
        return float(
            room_temperature_in_celsius
            + scaled_load_fraction ** (1 / emitter_design.exponent)
            * (emitter_design.maximal_supply_temperature_in_celsius - room_temperature_in_celsius)
        )

    @staticmethod
    def design_day_supply_temperature_in_celsius(
        *,
        building_heating_load_in_watt: float,
        emitter_design_load_in_watt: float,
        room_set_temperature_in_celsius: float,
        emitter_design: EmitterDesign,
    ) -> float:
        """Return the supply temperature the heating curve sets on the design day for the emitters a house has, in °C.

        This is the curve at a day mean equal to the heating reference temperature, where the load fraction is 1:
        ``T_room + s ** (1 / n) * (T_max - T_room)`` with ``s`` the emitters' scale (:meth:`emitter_load_scale`). It
        is the hottest supply the curve asks for on the days it is designed for, which a generator has to reach. For
        example, 70/55 °C radiators of 16,270 W in a 20 °C house of 6,030 W need 45.1 °C; 55/45 °C radiators sized to
        their house, which give 1.1 times its load in its room, need exactly 55 °C at any room set temperature.

        Args:
            building_heating_load_in_watt: The building's heating load on the design day, in W.
            emitter_design_load_in_watt: The emitters' rating at their design point, in W, at 20 °C (EN 442-2).
            room_set_temperature_in_celsius: The room temperature the building is heated to, in °C.
            emitter_design: The design point of the emitter.

        Returns:
            The design-day supply temperature, in °C.

        Raises:
            ValueError: If the heating load or the rating is not above 0 W, or the room is not below the emitter's
                design return.
        """
        return HeatingCurveController.supply_temperature_for_load_fraction_in_celsius(
            scaled_load_fraction=HeatingCurveController.emitter_load_scale(
                building_heating_load_in_watt=building_heating_load_in_watt,
                emitter_design_load_in_watt=emitter_design_load_in_watt,
                room_set_temperature_in_celsius=room_set_temperature_in_celsius,
                emitter_design=emitter_design,
            ),
            room_temperature_in_celsius=room_set_temperature_in_celsius,
            emitter_design=emitter_design,
        )

    @staticmethod
    def supply_temperature_set_in_celsius(
        *,
        daily_average_outside_temperature_in_celsius: float,
        room_set_temperature_in_celsius: float,
        room_set_temperature_raise_in_kelvin: float,
        heating_reference_temperature_in_celsius: float,
        emitter_design: EmitterDesign,
        emitter_load_scale: float,
    ) -> float:
        """Return the supply temperature of the heating curve for a day, in °C.

        On a heating day the load fraction is ``x = (T_room - T_out) / (T_room - T_ref)``, 0 at the room set
        temperature and 1 on the design day. It is scaled by the emitters' scale, ``x_e = x * s``
        (:meth:`emitter_load_scale`), and the supply is the one the emitter needs for that share of its design heat
        (:meth:`supply_temperature_for_load_fraction_in_celsius`). The scaled fraction is not clamped at 1. The energy
        manager's raise lifts the room set temperature of this heating branch. On a day warmer than the unraised room
        set temperature (cooling) the supply is the unraised room set temperature, but not below
        :attr:`MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS`; neither the raise nor the scale applies there. For
        example, a floor heating (35 °C, n = 1.1) sized to its house (scale 1) for a 20 °C room and a -7 °C design day
        asks for 28.8 °C on a 5 °C day; 70/55 °C radiators with the scale 0.408 ask for 36.0 °C on that day.

        Args:
            daily_average_outside_temperature_in_celsius: The day's mean outside temperature, in °C.
            room_set_temperature_in_celsius: The room temperature the building is heated to, in °C.
            room_set_temperature_raise_in_kelvin: The energy manager's raise of the room set temperature, in K.
            heating_reference_temperature_in_celsius: The outside temperature of the design day, in °C.
            emitter_design: The design point of the emitter.
            emitter_load_scale: The factor the load fraction is scaled by for the emitters' size, dimensionless.

        Returns:
            The supply temperature, in °C.

        Raises:
            ValueError: If the raised room set temperature is not warmer than the design day, or if the load fraction
                is negative or NaN, as a negative raise that puts the raised room below the day mean or a NaN raise
                would make it.
        """
        if room_set_temperature_in_celsius < daily_average_outside_temperature_in_celsius:
            return max(
                room_set_temperature_in_celsius, HeatingCurveController.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS
            )
        raised_room_set_temperature_in_celsius = room_set_temperature_in_celsius + room_set_temperature_raise_in_kelvin
        if not raised_room_set_temperature_in_celsius > heating_reference_temperature_in_celsius:
            raise ValueError(
                f"The heating curve's raised room set temperature, {raised_room_set_temperature_in_celsius} °C, must "
                f"be warmer than its design day, {heating_reference_temperature_in_celsius} °C."
            )
        load_fraction = (raised_room_set_temperature_in_celsius - daily_average_outside_temperature_in_celsius) / (
            raised_room_set_temperature_in_celsius - heating_reference_temperature_in_celsius
        )
        if not load_fraction >= 0.0:
            raise ValueError(
                f"The heating curve's load fraction must be at least 0, got {load_fraction} from a day mean of "
                f"{daily_average_outside_temperature_in_celsius} °C, a room set temperature of "
                f"{room_set_temperature_in_celsius} °C raised by {room_set_temperature_raise_in_kelvin} K and a design "
                f"day of {heating_reference_temperature_in_celsius} °C."
            )
        return HeatingCurveController.supply_temperature_for_load_fraction_in_celsius(
            scaled_load_fraction=load_fraction * emitter_load_scale,
            room_temperature_in_celsius=raised_room_set_temperature_in_celsius,
            emitter_design=emitter_design,
        )

    def initial_state(self) -> HeatingCurveControllerState:
        """Return the state before the first step: no finished day, no heating season and a cooling supply."""
        return HeatingCurveControllerState(
            supply_temperature_set_in_celsius=self.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS,
            is_heating_season=False,
            previous_daily_average_outside_temperatures_in_celsius=(),
        )

    def decide(
        self, *, timestep: int, stsv: SingleTimeStepValues, state: HeatingCurveControllerState
    ) -> HeatingCurveControllerState:
        """Return the next supply set point, heating season and history of finished daily means from one free pass.

        The season changes only on the first step of a day, from the daily means already in the state; every other
        step holds it. The last step of a day adds that day's mean to the state, so the next day decides on finished
        days only. The energy manager's building raise is applied to the supply set point on a heating-season day.

        Args:
            timestep: The step of the run; day boundaries are counted from the run's own first step.
            stsv: The step values, to read the daily mean and the raise from.
            state: The state at the start of the step.

        Returns:
            The state of this free pass.

        Raises:
            ValueError: If a day after the run's first has no finished day to decide from.
        """
        daily_average_outside_temperature_in_celsius = stsv.get_input_value(
            self.daily_average_outside_temperature_channel
        )
        building_temperature_modifier_in_kelvin = stsv.get_input_value(self.building_temperature_modifier_channel)
        steps_per_day = self.my_simulation_parameters.timesteps_per_day
        day_index, step_in_day = divmod(timestep, steps_per_day)
        is_day_start = step_in_day == 0
        if is_day_start:
            previous_daily_average_outside_temperatures_in_celsius = state.previous_daily_average_outside_temperatures_in_celsius
            if day_index > 0 and not previous_daily_average_outside_temperatures_in_celsius:
                raise ValueError(f"Day {day_index} of the heating curve has no finished day to decide its season from.")
            decision_temperature_in_celsius = self.season_decision_temperature_in_celsius(
                previous_daily_average_outside_temperatures_in_celsius=previous_daily_average_outside_temperatures_in_celsius,
                first_daily_average_outside_temperature_in_celsius=daily_average_outside_temperature_in_celsius,
            )
            is_heating_season = self.is_heating_season(
                daily_average_outside_temperature_in_celsius=decision_temperature_in_celsius,
                heating_threshold_in_celsius=self.heating_threshold_in_celsius,
            )
        else:
            previous_daily_average_outside_temperatures_in_celsius = state.previous_daily_average_outside_temperatures_in_celsius
            is_heating_season = state.is_heating_season
        effective_building_temperature_modifier_in_kelvin = (
            building_temperature_modifier_in_kelvin if is_heating_season else 0.0
        )
        supply_temperature_set_in_celsius = self.supply_temperature_set_in_celsius(
            daily_average_outside_temperature_in_celsius=daily_average_outside_temperature_in_celsius,
            room_set_temperature_in_celsius=self.room_set_temperature_in_celsius,
            room_set_temperature_raise_in_kelvin=effective_building_temperature_modifier_in_kelvin,
            heating_reference_temperature_in_celsius=self.heating_reference_temperature_in_celsius,
            emitter_design=self.emitter_design,
            emitter_load_scale=self.load_fraction_scale,
        )
        if step_in_day == steps_per_day - 1:
            previous_daily_average_outside_temperatures_in_celsius = (
                previous_daily_average_outside_temperatures_in_celsius
                + (daily_average_outside_temperature_in_celsius,)
            )[-self.SEASON_LOOKBACK_IN_DAYS :]
        return HeatingCurveControllerState(
            supply_temperature_set_in_celsius=supply_temperature_set_in_celsius,
            is_heating_season=is_heating_season,
            previous_daily_average_outside_temperatures_in_celsius=previous_daily_average_outside_temperatures_in_celsius,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: HeatingCurveControllerState) -> None:
        """Write the supply set point and the heating season that belong to the state."""
        stsv.set_output_value(self.supply_temperature_set_channel, state.supply_temperature_set_in_celsius)
        stsv.set_output_value(self.heating_season_channel, float(state.is_heating_season))

    def i_prepare_simulation(self) -> None:
        """Prepare nothing: the curve needs no calculation before its first step."""

    def write_to_report(self) -> List[str]:
        """Return the report lines of the heating curve: its configuration.

        Returns:
            One line per configuration field.
        """
        return self.config.get_string_dict()

    def get_cost_opex(self, all_outputs: List, postprocessing_results: pd.DataFrame) -> OpexCostDataClass:
        """Return no operating costs: the heating curve is control logic, not a device.

        Returns:
            The zero operating costs.
        """
        return OpexCostDataClass.get_default_opex_cost_data_class()

    @staticmethod
    def get_cost_capex(
        config: HeatingCurveControllerConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Return no investment: the heating curve is control logic, not a device.

        Returns:
            The zero investment.
        """
        return CapexCostDataClass.get_default_capex_cost_data_class()

    @staticmethod
    def curve_column_of_building(
        *,
        all_outputs: Sequence[ComponentOutput],
        postprocessing_results: pd.DataFrame,
        field_name: str,
        building_label: str,
    ) -> Optional[pd.Series]:
        """Return one output column of the heating curve that serves a building, from a run's results; None without one.

        The KPIs of the components that follow the curve judge their own outputs against its signals, the heating
        season and the supply set point, and read them here. The curve is the component of the building that publishes
        :attr:`HeatingSeason`. For example, the building's KPIs read ``HeatingSeason`` to count its cold hours in the
        heating season only; a run without a heating curve, such as a house with an air conditioner alone, gives None.

        Args:
            all_outputs: Every output of the run, in the order of the result columns.
            postprocessing_results: The run's results, one column per output.
            field_name: The curve's output to read, :attr:`HeatingSeason` or
                :attr:`SpaceHeatingSupplyTemperatureSetInCelsius`.
            building_label: The building whose curve is read (:attr:`ComponentOutput.building_label`).

        Returns:
            The column, one value per step, or None if the building has no heating curve.

        Raises:
            ValueError: If the building has more than one heating curve, which leaves open whose signals apply, or if
                its curve has no output of that name.
        """
        curve_names = sorted(
            {
                output.component_name
                for output in all_outputs
                if output.field_name == HeatingCurveController.HeatingSeason and output.building_label == building_label
            }
        )
        if not curve_names:
            return None
        if len(curve_names) > 1:
            raise ValueError(
                f"The building {building_label!r} has {len(curve_names)} heating curves, {curve_names}; its KPIs can "
                "follow only one."
            )
        for index, output in enumerate(all_outputs):
            if output.component_name == curve_names[0] and output.field_name == field_name:
                return postprocessing_results.iloc[:, index]
        raise ValueError(f"The heating curve {curve_names[0]!r} has no output {field_name!r}.")

    def get_component_kpi_entries(self, all_outputs: List, postprocessing_results: pd.DataFrame) -> List[KpiEntry]:
        """Return no KPIs: the curve's signals are judged by the devices that follow them.

        Returns:
            An empty list.
        """
        return []
