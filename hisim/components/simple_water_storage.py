"""Simple Water Storage Module for dhw storage and hot water storage for heating."""

# Owned
import importlib
import dataclasses
import math
from dataclasses import dataclass
from typing import Callable, ClassVar, Dict, Iterable, List, Any, Mapping, Sequence, Tuple, Optional, TypeVar
from enum import Enum, unique
from types import MappingProxyType
import numpy as np
import pandas as pd
from dataclasses_json import dataclass_json

import hisim.component as cp
from hisim import loadtypes as lt
from hisim import utils
from hisim import hydronics
from hisim.energy_port import EnergyPort, FluidLoop, LoopFluid
from hisim.component import (
    SingleTimeStepValues,
    ComponentInput,
    ComponentOutput,
    OpexCostDataClass,
    CapexCostDataClass,
)
from hisim.config import (
    ComponentID,
    ConfigBase,
    ConfigSizingError,
    DisplayConfig,
    FactContribution,
    OwnFields,
    Sizable,
    Size,
    SizingContext,
    SizingLaw,
    concrete,
    law,
    preset,
    sized_field,
)
from hisim.components.building.building import Building
from hisim.components.configuration import PhysicsConfig
from hisim.components.weather import Weather
from hisim.components.shared import HouseholdWarmWaterDemandConfig
from hisim.simulationparameters import SimulationParameters
from hisim.postprocessing.kpi_computation.kpi_structure import KpiTagEnumClass, KpiEntry, KpiHelperClass
from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions
from hisim.economics.facts import CostRelevance


#: The result type of a bracketed fixed-point solve (:meth:`SimpleDHWStorage.solve_bracketed_fixed_point`).
SolveResultT = TypeVar("SolveResultT")


class MixedNodeStepTooLongError(ValueError):
    """A run that would iterate the space-heating buffer as a mixed node over steps longer than it can take.

    Raised by :class:`SimpleHotWaterStorage` when it is built, so a step length above
    :attr:`SimpleHotWaterStorage.LONGEST_MIXED_NODE_STEP_IN_SECONDS` together with a part-load threshold at or above
    that step is refused before anything runs (:meth:`SimpleHotWaterStorage.check_mixed_node_step_is_safe`). For
    example, 900 s steps with ``part_load_above_seconds = 900`` would iterate the buffer over 900 s steps, where it
    contracts by about 0.7 per pass and overcharges; they are refused.
    """


class CoilWiredByHalfError(ValueError):
    """A storage whose secondary charging circuit has only one of its two inputs wired: its flow or its supply temperature.

    A charging circuit (a coil) brings heat into a storage as its mass flow times water's specific heat times the
    difference between its supply temperature and the storage's return. With the supply temperature wired and the
    flow not, the unwired flow reads 0 kg/s: the generator books heat that the storage never receives. With the flow
    wired and the temperature not, the storage mixes in water at 0 °C. Raised by :class:`SimpleHotWaterStorage` and
    :class:`SimpleDHWStorage` when they are prepared, before the first step
    (:meth:`SimpleWaterStorage.refuse_a_coil_wired_by_half`).
    """


class ValveTemperatureOrderError(hydronics.HydronicsError):
    """A mixing valve's warm temperature is not above its cold one.

    The valve blends tank water with mains water to reach the warm temperature, which is only possible when the
    warm temperature lies above the mains temperature.
    """


class NegativeDemandError(hydronics.HydronicsError):
    """A hot-water demand is negative.

    A demand is the warm water the household asks for, which is never negative.
    """


class FixedPointNotFoundError(hydronics.HydronicsError):
    """A bracketed fixed-point solve did not converge within its evaluation budget.

    The solve stops with this error rather than returning a guess, so a tank never books heat from an
    unconverged step mean.
    """


@unique
class HotWaterStorageSizingEnum(str, Enum):
    """Set Simple Hot Water Storage sizing options.

    Selects which heat generator the storage volume is scaled against. Every
    member carries its own name as its value so that the choice reads as text
    wherever it is written out; only member identity matters at runtime.
    """

    SIZE_ACCORDING_TO_HEAT_PUMP = "SIZE_ACCORDING_TO_HEAT_PUMP"
    SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM = "SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM"
    SIZE_ACCORDING_TO_GAS_HEATER = "SIZE_ACCORDING_TO_GAS_HEATER"
    SIZE_ACCORDING_TO_PELLET_HEATING = "SIZE_ACCORDING_TO_PELLET_HEATING"
    SIZE_ACCORDING_TO_WOOD_CHIP_HEATING = "SIZE_ACCORDING_TO_WOOD_CHIP_HEATING"


@unique
class PositionHotWaterStorageInSystemSetup(str, Enum):
    """Set Simple Hot Water Storage Position options.

    Decides whether the storage sits parallel to or in series with the heat
    source, which changes the component's input wiring. Every member carries its
    own name as its value so that a serialized configuration spells the position
    out instead of encoding it as an integer.
    """

    PARALLEL_TO_HEAT_SOURCE = "PARALLEL_TO_HEAT_SOURCE"
    SERIES_TO_HEAT_SOURCE = "SERIES_TO_HEAT_SOURCE"


def _buffer_volume_in_liter(ctx: SizingContext, own: OwnFields) -> float:
    """Computes a buffer vessel's volume from the generator it buffers and the kind that generator is.

    The law behind the ``volume_heating_water_storage_in_liter`` field of
    :class:`SimpleHotWaterStorageConfig`: the generator's maximal thermal power in kilowatt
    times the litres-per-kilowatt figure its kind is buffered at, rounded to two decimals. The
    figures themselves live in
    :attr:`SimpleHotWaterStorageConfig.LITRES_PER_KILOWATT_BY_SIZING_OPTION` with their sources,
    so they are written down once.

    The power read is the *generator's*, never the building's heating load: a vessel buffers the
    machine that fills it, not the house it stands in.

    Args:
        ctx: The sizing facts of the surrounding system; ``maximal_thermal_power_in_watt`` is
            read from it, contributed by the heat generator this vessel buffers.
        own: The sibling fields of the configuration being resolved, for the ``sizing_option``
            that selects the litres-per-kilowatt figure.

    Returns:
        float: The vessel's volume in litres, rounded to two decimals.

    Raises:
        ConfigSizingError: If the context carries no maximal thermal power, so the law has
            nothing to size from.
        ValueError: If ``sizing_option`` is not one of the five kinds the table covers.
    """
    maximal_thermal_power_in_watt: Optional[float] = ctx.one("maximal_thermal_power_in_watt")
    if maximal_thermal_power_in_watt is None:
        raise ConfigSizingError(
            "a buffer vessel is sized from 'maximal_thermal_power_in_watt', which this context "
            "does not carry. Resolve the storage configuration against a context the heat "
            "generator contributed to, or pin 'volume_heating_water_storage_in_liter' to the "
            "vessel's volume."
        )
    sizing_option = own.value_of("sizing_option")
    litres_per_kilowatt = SimpleHotWaterStorageConfig.LITRES_PER_KILOWATT_BY_SIZING_OPTION.get(sizing_option)
    if litres_per_kilowatt is None:
        known = ", ".join(option.name for option in SimpleHotWaterStorageConfig.LITRES_PER_KILOWATT_BY_SIZING_OPTION)
        raise ValueError(
            f"No litres-per-kilowatt figure is known for the sizing option {sizing_option}, so a "
            f"buffer vessel for it cannot be sized. The kinds of generator this table covers "
            f"are: {known}."
        )
    return round(maximal_thermal_power_in_watt / 1e3 * litres_per_kilowatt, 2)


@dataclass_json
@dataclass
class SimpleHotWaterStorageConfig(ConfigBase):
    """Configuration of the SimpleHotWaterStorage class.

    The space-heating buffer vessel. The named default is :meth:`preset_buffer`, and
    ``volume_heating_water_storage_in_liter`` is sizable: the preset leaves it ``AUTO`` and
    ``.resolve(ctx)`` computes it from the maximal thermal power of the generator the vessel
    buffers. An author who knows the vessel pins the field instead.

    ``sizing_option`` says which kind of generator the vessel buffers, and so which
    litres-per-kilowatt figure the volume law applies. It is a field rather than an argument of
    the law so that a finished configuration records the figure its volume came from.
    """

    MAIN_CLASS = "hisim.components.simple_water_storage.SimpleHotWaterStorage"

    #: Litres of buffer volume per kilowatt of installed generator power, by the kind of
    #: generator the vessel buffers. Heat pumps and wood chip boilers get the largest vessel
    #: (50 l/kW): a heat pump wants a long, flat run, and a wood chip boiler must not cycle.
    #: Pellet boilers are next (40 l/kW) for the same on-off reason, and gas heaters and the
    #: general case are the smallest (20 l/kW), a gas heater carrying more inertia of its own.
    #: The information for scaling the buffer storage is taken from the heating system
    #: guidelines from Buderus:
    #: https://www.baunetzwissen.de/heizung/fachwissen/speicher/dimensionierung-von-pufferspeichern-161296
    #: Or from here:
    #: https://www.flexiheatuk.com/buffer-vessel-sizing-for-hydronic-heating-systems/#:~:text=20%2D25%20litres%20per%20kW,kW%20for%20heat%20pump%20systems
    LITRES_PER_KILOWATT_BY_SIZING_OPTION: ClassVar[Dict[HotWaterStorageSizingEnum, float]] = {
        HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_HEAT_PUMP: 50.0,
        HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM: 20.0,
        HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_PELLET_HEATING: 40.0,
        HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_WOOD_CHIP_HEATING: 50.0,
        HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER: 20.0,
    }

    #: Sizing law of the vessel's volume: :func:`_buffer_volume_in_liter`, the generator's power
    #: times the litres-per-kilowatt figure of the sibling ``sizing_option``. Named as a ClassVar
    #: so that the field declaration reads as one line.
    VOLUME_LAW: ClassVar[SizingLaw] = law(
        _buffer_volume_in_liter,
        reads=(Size.MAXIMAL_THERMAL_POWER_IN_WATT,),
        fields=("sizing_option",),
        description=(
            "Size.MAXIMAL_THERMAL_POWER_IN_WATT in kilowatt, times the litres per kilowatt of"
            ' Self("sizing_option"), rounded to 2 decimals'
        ),
    )

    component_id: ComponentID
    #: Heat the vessel loses to its surroundings, per square metre of surface and kelvin of
    #: difference. It should be checked how much energy the storage lost over the simulated
    #: period; the accepted loss in kWh/day is on p. 2 of
    #: https://www.bdh-industrie.de/fileadmin/user_upload/ISH2019/Infoblaetter/Infoblatt_Nr_74_Energetische_Bewertung_Warmwasserspeicher.pdf
    heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = dataclasses.field(
        default=2.0, metadata={"unit": lt.Units.WATT_PER_SQUARE_METER_PER_KELVIN}
    )
    #: With the exchanger the outlet temperature is the vessel's mean; without it the vessel
    #: stratifies and a mixing factor is computed instead. The stratified mode still causes
    #: problems, which is why the exchanger is the default.
    heat_exchanger_is_present: bool = True
    #: Where the vessel sits, which decides its wiring: only ``PARALLEL_TO_HEAT_SOURCE`` gives
    #: the component its four heat-generator inputs.
    position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup = (
        PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE
    )
    #: Which kind of generator this vessel buffers, and so which litres-per-kilowatt figure of
    #: :attr:`LITRES_PER_KILOWATT_BY_SIZING_OPTION` the volume law applies. A plain field, not a
    #: sizable one: nothing in the system contributes it, the author states it beside the
    #: generator they installed.
    sizing_option: HotWaterStorageSizingEnum = HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM
    #: CO2 footprint of investment in kg. Unset throughout the repository, which is what makes
    #: postprocessing look the vessel up in the cost database instead.
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years
    lifetime_in_years: Optional[float] = None
    # maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: Optional[float] = None
    # subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: Optional[float] = None
    #: Volume of the vessel. Sizable: left ``AUTO`` it is computed by :data:`VOLUME_LAW` from the
    #: generator's maximal thermal power.
    volume_heating_water_storage_in_liter: Sizable[float] = sized_field(
        rule=VOLUME_LAW,
        unit=lt.Units.LITER,
        note="the generator's power in kW times the litres per kW of the sibling sizing_option",
    )
    #: Where the vessel stands: in the heated zone, in an unheated space or outdoors. Sizable: left ``AUTO`` it follows
    #: the building's technical room, the fact ``technical_room_location``; a file pins it for a vessel that stands
    #: elsewhere. It decides the temperature the standby loss is computed against and where that heat goes.
    installation_location: Sizable[lt.InstallationLocation] = sized_field(
        rule=Size.TECHNICAL_ROOM_LOCATION, value_type=lt.InstallationLocation
    )

    @staticmethod
    def heat_capacity_in_joule_per_kelvin_of(volume_in_liter: float) -> float:
        """Return the heat a fully mixed vessel of water takes per kelvin it warms, in J/K.

        The heat capacity is the vessel's water mass, its volume times water's density at 40 °C, times water's specific
        heat (:class:`hisim.hydronics.Water`). For example, 389.04 l hold 385.93 kg of water and take 1.613 MJ/K;
        155.6 l take 0.645 MJ/K.

        Args:
            volume_in_liter: The vessel's volume, in l.

        Returns:
            The heat capacity, in J/K.

        Raises:
            ValueError: If the volume is not a finite volume above 0 l.
        """
        if not (math.isfinite(volume_in_liter) and volume_in_liter > 0.0):
            raise ValueError(f"A water vessel's volume is a finite volume above 0 l, got {volume_in_liter!r} l.")
        return hydronics.Water.DENSITY_KG_PER_LITER * volume_in_liter * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K

    @staticmethod
    def sizing_facts(config: "SimpleHotWaterStorageConfig", ctx: SizingContext) -> dict:
        """Contribute the buffer's heat capacity for the components around it, in J/K.

        Runs after the buffer itself resolved, so the volume is the final number, whether the volume law computed it
        from the generator's power or the author stated it. The heat pump's space-heating controller reads it to
        estimate how often the machine cycles on the buffer's hysteresis band where a step is longer than a cycle
        (:meth:`heat_capacity_in_joule_per_kelvin_of`).

        Args:
            config: This buffer configuration, fully resolved.
            ctx: The sizing context; unused, the value is this config's own.

        Returns:
            The one fact named in :attr:`SIZING_CONTRIBUTIONS`.
        """
        del ctx
        return {
            "storage_heat_capacity_in_joule_per_kelvin": SimpleHotWaterStorageConfig.heat_capacity_in_joule_per_kelvin_of(
                float(concrete(config.volume_heating_water_storage_in_liter))
            )
        }

    #: Sizing facts this config contributes: the buffer's heat capacity, its water mass times water's specific heat.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(facts=("storage_heat_capacity_in_joule_per_kelvin",), compute=sizing_facts),
    )

    @preset
    @classmethod
    def preset_buffer(cls, name: str) -> "SimpleHotWaterStorageConfig":
        """The fleet's space-heating buffer vessel, scaled to the generator it buffers.

        The field defaults are this vessel: a tank losing 2.0 watt per square metre and kelvin,
        standing parallel to the heat source and fitted with a heat exchanger, buffering a
        generator of no particular kind (``SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM``, 20 l/kW).
        What the preset does not fix is how large the tank is:
        ``volume_heating_water_storage_in_liter`` stays ``AUTO`` so that :data:`VOLUME_LAW`
        derives it from the generator's maximal thermal power, and an author who knows the vessel
        pins the field instead. Nor does it fix where the tank stands: ``installation_location``
        stays ``AUTO`` and follows the building's technical room.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            SimpleHotWaterStorageConfig: The preset configuration, with the volume and the location unsized.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass_json
@dataclass
class SimpleDHWStorageConfig(ConfigBase):
    """Configuration of the SimpleDHWStorage class.

    The domestic-hot-water vessel of a household. The named default is
    :meth:`preset_standard`, and ``volume_heating_water_storage_in_liter`` is sizable: the
    preset leaves it ``AUTO`` and ``.resolve(ctx)`` computes it from the number of apartments
    the building contributes. An author who knows the vessel pins the field instead.
    """

    MAIN_CLASS = "hisim.components.simple_water_storage.SimpleDHWStorage"

    #: Litres of domestic hot water storage per apartment. The number is the fleet's convention
    #: rather than a cited standard: every household in the repository uses it.
    VOLUME_PER_APARTMENT_IN_LITER: ClassVar[float] = 250.0

    #: Sizing law of the vessel's volume: :data:`VOLUME_PER_APARTMENT_IN_LITER` for every
    #: apartment the building has, and for at least one apartment -- the clamp the factory
    #: wrote as ``max(number_of_apartments, 1)``, so a context reporting zero apartments still
    #: sizes one household's vessel instead of a storage of no volume. Named as a ClassVar so
    #: that the field declaration reads as one line.
    VOLUME_LAW: ClassVar[SizingLaw] = Size.NUMBER_OF_APARTMENTS.at_least(1) * VOLUME_PER_APARTMENT_IN_LITER

    component_id: ComponentID
    #: Heat the vessel loses to its surroundings, per square metre of surface and kelvin of
    #: difference.
    heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = dataclasses.field(
        default=0.36, metadata={"unit": lt.Units.WATT_PER_SQUARE_METER_PER_KELVIN}
    )
    #: CO2 footprint of investment in kg. Unset throughout the repository, which is what makes
    #: postprocessing look the vessel up in the cost database instead.
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years
    lifetime_in_years: Optional[float] = None
    # maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: Optional[float] = None
    # subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: Optional[float] = None
    #: Volume of the vessel. Sizable: left ``AUTO`` it is computed by :data:`VOLUME_LAW` from
    #: the apartment count the building contributes.
    volume_heating_water_storage_in_liter: Sizable[float] = sized_field(rule=VOLUME_LAW, unit=lt.Units.LITER)
    #: Where the vessel stands: in the heated zone, in an unheated space or outdoors. Sizable: left ``AUTO`` it follows
    #: the building's technical room, the fact ``technical_room_location``; a file pins it for a vessel that stands
    #: elsewhere. It decides the temperature the standby loss is computed against and where that heat goes.
    installation_location: Sizable[lt.InstallationLocation] = sized_field(
        rule=Size.TECHNICAL_ROOM_LOCATION, value_type=lt.InstallationLocation
    )

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "SimpleDHWStorageConfig":
        """The fleet's domestic-hot-water vessel, scaled to the building it stands in.

        The field defaults are this vessel: a tank losing 0.36 watt per square metre and kelvin
        to its surroundings. What the preset does not fix is how large the tank is:
        ``volume_heating_water_storage_in_liter`` stays ``AUTO`` so that :data:`VOLUME_LAW`
        derives it from the building's apartment count, and an author who knows the vessel pins
        the field instead. Nor does it fix where the tank stands: ``installation_location`` stays
        ``AUTO`` and follows the building's technical room.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            SimpleDHWStorageConfig: The preset configuration, with the volume and the location unsized.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass
class SimpleWaterStorageState:
    """The space-heating buffer's state between steps: its mean water temperature and its last standby loss.

    The mean water temperature has no default: the buffer states its start value once, as
    :attr:`SimpleHotWaterStorage.INITIAL_TEMPERATURE_IN_CELSIUS`, and builds its first state from it.
    """

    mean_water_temperature_in_celsius: float
    temperature_loss_in_celsius_per_timestep: float = 0.0
    heat_loss_in_watt: float = 0.0

    def self_copy(self):
        """Copy the Simple Hot Water Storage State."""
        return SimpleWaterStorageState(
            self.mean_water_temperature_in_celsius,
            self.temperature_loss_in_celsius_per_timestep,
            self.heat_loss_in_watt,
        )


class SimpleWaterStorage(cp.PhysicsComponent):
    """SimpleWaterStorage class with generic functions."""

    cost_relevance = CostRelevance.PRICED

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        name: str,
        my_config: ConfigBase,
        my_display_config: DisplayConfig,
    ) -> None:
        """Construct all the neccessary attributes."""
        super().__init__(name, my_simulation_parameters, my_config, my_display_config)
        self.my_simulation_parameters = my_simulation_parameters
        self.seconds_per_timestep = my_simulation_parameters.seconds_per_timestep

    #: Plausible range of a storage's converged mean water temperature. Outside it the run fails.
    PLAUSIBLE_MEAN_WATER_TEMPERATURE_RANGE_IN_CELSIUS: ClassVar[Tuple[float, float]] = (0.0, 90.0)

    #: The input of the building's indoor air temperature at the start of the step, in °C: the surroundings of a tank in
    #: the heated zone. The start-of-step value is fixed for the step, so the tank's own heat, which the building takes
    #: in, does not feed back into the temperature the tank reads while the step iterates.
    IndoorAirTemperatureInCelsius = "IndoorAirTemperatureInCelsius"
    #: The input of the temperature of the building's unheated cellar, in °C: the surroundings of a tank in an unheated
    #: space.
    UnheatedCellarTemperatureInCelsius = "UnheatedCellarTemperatureInCelsius"
    #: The input of the outside air temperature, in °C: the surroundings of a tank outdoors.
    OutsideAirTemperatureInCelsius = "OutsideAirTemperatureInCelsius"
    #: The output of the temperature the tank loses its standby heat to, in °C: the one of the three temperature inputs
    #: its installation location picks.
    SurroundingTemperatureInCelsius = "SurroundingTemperatureInCelsius"
    #: The output of the standby heat the tank releases into the building's heated zone, in W: its standby loss in the
    #: heated zone, 0 elsewhere.
    HeatToHeatedZoneInWatt = "HeatToHeatedZoneInWatt"
    #: The output of the standby heat the tank loses out of the house, in W: its standby loss in an unheated space or
    #: outdoors, 0 in the heated zone.
    HeatLossInWatt = "HeatLossInWatt"

    #: The temperature input a tank computes its standby loss against, by its installation location (owner decision
    #: D-h of the device-location spec): the building's start-of-step air temperature in the heated zone, its unheated
    #: cellar in an unheated space, the weather's outside temperature outdoors.
    SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION: ClassVar[Mapping[lt.InstallationLocation, str]] = MappingProxyType(
        {
            lt.InstallationLocation.HEATED_ZONE: IndoorAirTemperatureInCelsius,
            lt.InstallationLocation.UNHEATED_SPACE: UnheatedCellarTemperatureInCelsius,
            lt.InstallationLocation.OUTDOORS: OutsideAirTemperatureInCelsius,
        }
    )

    def add_surrounding_temperature_inputs(self, installation_location: lt.InstallationLocation) -> ComponentInput:
        """Add the three temperature inputs a tank may lose its standby heat to, and return the one its location picks.

        The inputs :attr:`IndoorAirTemperatureInCelsius`, :attr:`UnheatedCellarTemperatureInCelsius` and
        :attr:`OutsideAirTemperatureInCelsius` are mandatory, each with one static default connection, the same for
        every location: ``Building.TemperatureIndoorAirAtStartOfStepInCelsius``,
        ``Building.TemperatureUnheatedCellarInCelsius`` and ``Weather.TemperatureOutside``. So a file recorded for a
        house with an unheated cellar is wired right for a house whose tank stands in the heated zone; the location
        decides only which input the tank reads (:attr:`SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION`). For example, a
        tank in an unheated space returns the input of the cellar's temperature. Both tanks call it while they are
        built, once their configuration has settled the location.

        Args:
            installation_location: Where the tank stands.

        Returns:
            The input of the location's temperature, in °C.
        """
        inputs = {
            field_name: self.add_input(
                self.component_name, field_name, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True
            )
            for field_name in (
                self.IndoorAirTemperatureInCelsius,
                self.UnheatedCellarTemperatureInCelsius,
                self.OutsideAirTemperatureInCelsius,
            )
        }
        self.add_default_connections(
            [
                cp.ComponentConnection(
                    self.IndoorAirTemperatureInCelsius,
                    Building.get_classname(),
                    Building.TemperatureIndoorAirAtStartOfStepInCelsius,
                ),
                cp.ComponentConnection(
                    self.UnheatedCellarTemperatureInCelsius,
                    Building.get_classname(),
                    Building.TemperatureUnheatedCellarInCelsius,
                ),
            ]
        )
        self.add_default_connections(
            [cp.ComponentConnection(self.OutsideAirTemperatureInCelsius, Weather.get_classname(), Weather.TemperatureOutside)]
        )
        return inputs[self.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION[installation_location]]

    #: The output of the picked surrounding temperature (:meth:`add_surroundings_outputs`).
    surrounding_temperature_output_channel: ComponentOutput
    #: The output of the standby heat released into the heated zone (:meth:`add_surroundings_outputs`).
    heat_to_heated_zone_channel: ComponentOutput
    #: The output of the standby heat lost out of the house (:meth:`add_surroundings_outputs`).
    heat_loss_channel: ComponentOutput

    def add_surroundings_outputs(
        self, carrier: lt.EnergyBalanceCarrier, tank_label: str
    ) -> Tuple[ComponentOutput, ComponentOutput, ComponentOutput]:
        """Add the picked surrounding temperature and the two fixed outputs of the standby heat the tank releases.

        Owner decision D-h of the device-location spec: the tank states its standby heat on one output per
        destination, whatever its location. :attr:`HeatToHeatedZoneInWatt` declares
        :attr:`hisim.energy_port.EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE` and is read by the building;
        :attr:`HeatLossInWatt` is a ``LOSS`` of the tank's own carrier, which leaves the house. The location fills one
        of them (:meth:`publish_surroundings`); the other is 0 in every step and books nothing. For example, a buffer
        in an unheated cellar publishes its loss on ``HeatLossInWatt`` as a loss of ``SPACE_HEATING_HEAT``.

        Args:
            carrier: The carrier the tank stores and loses outside the heated zone.
            tank_label: How the descriptions name the tank, for example ``"buffer"``.

        Returns:
            The outputs :attr:`SurroundingTemperatureInCelsius`, :attr:`HeatToHeatedZoneInWatt` and
            :attr:`HeatLossInWatt`, in this order.
        """
        surrounding_temperature_output = self.add_output(
            self.component_name,
            self.SurroundingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                f"The temperature the {tank_label} loses its standby heat to, in °C: the one of its inputs "
                f"{self.IndoorAirTemperatureInCelsius}, {self.UnheatedCellarTemperatureInCelsius} and "
                f"{self.OutsideAirTemperatureInCelsius} that its installation location (the heated zone, an unheated "
                "space or outdoors) picks."
            ),
        )
        standby_loss = (
            f"The standby heat the {tank_label} loses to its surroundings, in W, the mean over the step: its loss "
            f"coefficient UA times its temperature less {self.SurroundingTemperatureInCelsius}; negative in a step in "
            "which the surroundings are warmer than the water."
        )
        heat_to_heated_zone_output = self.add_output(
            self.component_name,
            self.HeatToHeatedZoneInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"{standby_loss} It carries the number when the {tank_label} stands in the heated zone, where the heat "
                "enters the building as an internal gain (PRODUCTION of ROOM_HEAT, read by the building), and is 0 "
                f"in every step elsewhere."
            ),
            energy_port=EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE,
        )
        heat_loss_output = self.add_output(
            self.component_name,
            self.HeatLossInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"{standby_loss} It carries the number when the {tank_label} stands in an unheated space or outdoors, "
                "where the heat leaves the house (a LOSS of the tank's carrier: the building counts an unheated space "
                "as outside its envelope, and nothing brings the heat back), and is 0 in every step in the heated zone."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, carrier),
        )
        return surrounding_temperature_output, heat_to_heated_zone_output, heat_loss_output

    def publish_surroundings(
        self,
        stsv: SingleTimeStepValues,
        installation_location: lt.InstallationLocation,
        surrounding_temperature_in_celsius: float,
        standby_heat_loss_in_watt: float,
    ) -> None:
        """Publish the picked surrounding temperature and the standby loss on the output of the tank's location.

        The loss goes to :attr:`HeatToHeatedZoneInWatt` in the heated zone and to :attr:`HeatLossInWatt` elsewhere
        (:attr:`hisim.loadtypes.InstallationLocation.releases_into_heated_zone`); the other output gets 0.

        Args:
            stsv: The step's values.
            installation_location: Where the tank stands.
            surrounding_temperature_in_celsius: The temperature the loss was computed against, in °C.
            standby_heat_loss_in_watt: The standby loss of the step, in W.
        """
        stsv.set_output_value(self.surrounding_temperature_output_channel, surrounding_temperature_in_celsius)
        if installation_location.releases_into_heated_zone:
            stsv.set_output_value(self.heat_to_heated_zone_channel, standby_heat_loss_in_watt)
            stsv.set_output_value(self.heat_loss_channel, 0.0)
        else:
            stsv.set_output_value(self.heat_to_heated_zone_channel, 0.0)
            stsv.set_output_value(self.heat_loss_channel, standby_heat_loss_in_watt)

    @staticmethod
    def standby_heat_loss_in_kilowatt_hour(
        heat_to_heated_zone_in_watt: pd.Series, heat_loss_in_watt: pd.Series, seconds_per_timestep: int
    ) -> float:
        """Return a tank's standby heat loss over the run, in kWh to one decimal, from its two released-heat outputs.

        The two outputs are summed step by step (one of them is 0 in every step), and the steps in which the tank
        lost heat are added up; a step in which warmer surroundings heated the tank counts nothing. For example, a
        tank losing 100 W in four 900 s steps, two on each output, and gaining 50 W in a fifth loses 0.1 kWh. The
        KPIs "Standby heat loss of Hot water storage" and "Standby heat loss of DHW storage" are this number.

        Args:
            heat_to_heated_zone_in_watt: The output :attr:`HeatToHeatedZoneInWatt` over the run, in W.
            heat_loss_in_watt: The output :attr:`HeatLossInWatt` over the run, in W.
            seconds_per_timestep: The step length, in s.

        Returns:
            The standby heat loss, in kWh, rounded to one decimal.
        """
        released_in_watt = heat_to_heated_zone_in_watt + heat_loss_in_watt
        return round(
            KpiHelperClass.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=released_in_watt.loc[released_in_watt > 0.0],
                time_resolution_in_seconds=seconds_per_timestep,
            ),
            1,
        )

    def standby_heat_loss_kpi_value_in_kilowatt_hour(
        self, all_outputs: List, postprocessing_results: pd.DataFrame
    ) -> Optional[float]:
        """Return the tank's standby heat loss over the run, in kWh, from its two columns; None without them.

        Args:
            all_outputs: Every output of the run, in the order of the result columns.
            postprocessing_results: The run's results, one column per output.

        Returns:
            :meth:`standby_heat_loss_in_kilowatt_hour` of the tank's two released-heat columns.
        """
        columns = {
            output.field_name: index
            for index, output in enumerate(all_outputs)
            if output.component_name == self.component_name
            and output.field_name in (self.HeatToHeatedZoneInWatt, self.HeatLossInWatt)
            and output.unit == lt.Units.WATT
        }
        if len(columns) != 2:
            return None
        return self.standby_heat_loss_in_kilowatt_hour(
            heat_to_heated_zone_in_watt=postprocessing_results.iloc[:, columns[self.HeatToHeatedZoneInWatt]],
            heat_loss_in_watt=postprocessing_results.iloc[:, columns[self.HeatLossInWatt]],
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )

    def check_converged_mean_water_temperature(
        self, mean_water_temperature_in_celsius: float, storage_label: str
    ) -> None:
        """Fail the run when the converged mean water temperature leaves the plausible range.

        Called from ``i_doublecheck``, that is once per timestep on the value the timestep converged
        to. The check used to run at the top of ``i_simulate`` on whatever the previous call had
        computed, which inside a timestep is an intermediate iterate of the convergence loop: at
        timestep 0 of a 3600 s run the boiler controller first answers the zero-initialised storage
        input with a 70 K lift, the boiler adds it to the storage's real 60 degC, and one hour of
        that 130 degC flow mixes the vessel to above 90 degC in an iterate the next iteration
        discards (hisim-component-physics-4g9.11). A converged value outside the range still fails, one timestep
        earlier than before and with the same message.
        """
        lowest, highest = self.PLAUSIBLE_MEAN_WATER_TEMPERATURE_RANGE_IN_CELSIUS
        if mean_water_temperature_in_celsius > highest or mean_water_temperature_in_celsius < lowest:
            raise ValueError(
                f"The water temperature in the {storage_label} is with {mean_water_temperature_in_celsius}°C"
                " way too high or too low."
            )

    @staticmethod
    def refuse_a_coil_wired_by_half(
        *, component_name: str, mass_flow_input: ComponentInput, temperature_input: ComponentInput
    ) -> None:
        """Refuse a charging circuit of which only the mass flow or only the supply temperature is wired.

        A storage books a charging circuit from two inputs, its mass flow in kg/s and its supply temperature in °C,
        and an input that is not wired reads 0. Both wired is a circuit, neither wired is no circuit; one of the two
        is a wiring error that would silently lose or invent heat. For example, a hot-water tank whose
        ``WaterTemperatureFromSecondaryHeatGenerator`` is wired to a solar collector's supply while
        ``WaterMassFlowRateFromSecondaryHeatGenerator`` is not wired never receives the heat the collector books.

        Called from ``i_prepare_simulation``, which the simulator runs after this component's explicit and default
        wires are made, so the check runs once before the first step and not in the step loop. It reads the source
        an input was wired to (``src_object_name``); the source output itself is resolved only after every component
        has been prepared.

        Args:
            component_name: The storage's name, for the message.
            mass_flow_input: The circuit's mass-flow input, in kg/s.
            temperature_input: The circuit's supply-temperature input, in °C.

        Raises:
            CoilWiredByHalfError: If exactly one of the two inputs is wired.
        """
        mass_flow_is_wired = mass_flow_input.src_object_name is not None
        temperature_is_wired = temperature_input.src_object_name is not None
        if mass_flow_is_wired == temperature_is_wired:
            return
        wired, unwired = (mass_flow_input, temperature_input) if mass_flow_is_wired else (temperature_input, mass_flow_input)
        raise CoilWiredByHalfError(
            f"The storage '{component_name}' has its input '{wired.field_name}' wired to "
            f"'{wired.src_object_name}.{wired.src_field_name}' but its input '{unwired.field_name}' not wired. A "
            f"charging circuit needs both '{mass_flow_input.field_name}' and '{temperature_input.field_name}': wire "
            f"'{unwired.field_name}' to the same generator's matching output, or wire neither."
        )

    def calculate_masses_of_water_flows(
        self,
        water_mass_flow_rate_from_heat_generator_in_kg_per_second: float,
        water_mass_flow_rate_of_secondary_side_in_kg_per_second: float,
        seconds_per_timestep: float,
    ) -> Any:
        """ "Calculate masses of the water flows in kg."""

        mass_of_input_water_flows_from_heat_generator_in_kg = (
            water_mass_flow_rate_from_heat_generator_in_kg_per_second * seconds_per_timestep
        )
        mass_of_input_water_flows_from_secondary_side_in_kg = (
            water_mass_flow_rate_of_secondary_side_in_kg_per_second * seconds_per_timestep
        )

        return (
            mass_of_input_water_flows_from_heat_generator_in_kg,
            mass_of_input_water_flows_from_secondary_side_in_kg,
        )

    def calculate_mean_water_temperature_in_water_storage(
        self,
        water_temperature_input_of_secondary_side_in_celsius: float,
        water_temperature_from_heat_generator_in_celsius: float,
        mass_of_input_water_flows_from_heat_generator_in_kg: float,
        mass_of_input_water_flows_of_secondary_side_in_kg: float,
        water_mass_in_storage_in_kg: float,
        previous_mean_water_temperature_in_water_storage_in_celsius: float,
        water_temperature_from_secondary_heat_generator_in_celsius: float = 0,
        mass_of_input_water_flows_from_secondary_heat_generator_in_kg: float = 0,
    ) -> float:
        """Calculate the mean temperature of the water in the water boiler."""

        mean_water_temperature_in_water_storage_in_celsius = (
            water_mass_in_storage_in_kg * previous_mean_water_temperature_in_water_storage_in_celsius
            + mass_of_input_water_flows_from_heat_generator_in_kg * water_temperature_from_heat_generator_in_celsius
            + mass_of_input_water_flows_from_secondary_heat_generator_in_kg * water_temperature_from_secondary_heat_generator_in_celsius
            + mass_of_input_water_flows_of_secondary_side_in_kg * water_temperature_input_of_secondary_side_in_celsius
        ) / (
            water_mass_in_storage_in_kg
            + mass_of_input_water_flows_from_heat_generator_in_kg
            + mass_of_input_water_flows_from_secondary_heat_generator_in_kg
            + mass_of_input_water_flows_of_secondary_side_in_kg
        )

        return mean_water_temperature_in_water_storage_in_celsius

    def calculate_mixing_factor_for_water_temperature_outputs(self) -> Any:
        """Calculate mixing factor for water outputs."""

        # mixing factor depends on seconds per timestep
        # if one timestep = 1h (3600s) or more, the factor for the water storage portion is one

        if 0 <= self.seconds_per_timestep <= 3600:
            factor_for_water_storage_portion = self.seconds_per_timestep / 3600
            factor_for_water_input_portion = 1 - factor_for_water_storage_portion

        elif self.seconds_per_timestep > 3600:
            factor_for_water_storage_portion = 1
            factor_for_water_input_portion = 0

        else:
            raise ValueError("unknown value for seconds per timestep")

        return factor_for_water_storage_portion, factor_for_water_input_portion

    def calculate_water_output_temperature(
        self,
        mean_water_temperature_in_water_storage_in_celsius: float,
        mixing_factor_water_storage_portion: float,
        mixing_factor_water_input_portion: float,
        water_input_temperature_in_celsius: float,
    ) -> float:
        """Calculate the water output temperature of the water storage."""

        water_temperature_output_in_celsius = (
            mixing_factor_water_input_portion * water_input_temperature_in_celsius
            + mixing_factor_water_storage_portion * mean_water_temperature_in_water_storage_in_celsius
        )

        return water_temperature_output_in_celsius

    def calculate_heat_loss_and_temperature_loss(
        self,
        storage_surface_in_m2: float,
        mean_water_temperature_in_water_storage_in_celsius: float,
        heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float,
        ambient_temperature_in_celsius: float,
        mass_in_storage_in_kg: float,
    ) -> Tuple[float, float]:
        """Calculate heat energy loss in W and temperature loss in K/s.

        Calculate the heat energy loss in W and the temperature loss in K/s of the water storage
        based on surface area, heat transfer coefficient, inner and outer temperature and water
        mass in storage.
        """
        heat_loss_in_watt = self.calculate_heat_loss_in_watt(
            mean_temperature_in_storage_in_celsius=mean_water_temperature_in_water_storage_in_celsius,
            storage_surface_in_m2=storage_surface_in_m2,
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin=heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
            ambient_temperature_in_celsius=ambient_temperature_in_celsius,
        )

        # basis here: Q = m * cw * delta temperature, temperature loss is another term for delta temperature here
        temperature_loss_of_water_in_kelvin_per_s = heat_loss_in_watt / (
            PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=lt.LoadTypes.WATER
            ).specific_heat_capacity_in_joule_per_kg_per_kelvin
            * mass_in_storage_in_kg
        )

        return heat_loss_in_watt, temperature_loss_of_water_in_kelvin_per_s

    def calculate_heat_loss_in_watt(
        self,
        storage_surface_in_m2: float,
        mean_temperature_in_storage_in_celsius: float,
        heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float,
        ambient_temperature_in_celsius: float,
    ) -> float:
        """Calculate the current heat loss.

        It is dependent on storage surface area and current water temperature as well as heat transfer coefficient and ambient temperature.
        """

        # loss = heat coeff * surface * delta temperature
        heat_loss_in_watt = (
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin
            * storage_surface_in_m2
            * (mean_temperature_in_storage_in_celsius - ambient_temperature_in_celsius)
        )
        return heat_loss_in_watt

    def calculate_surface_area_of_storage(self, storage_volume_in_liter: float) -> float:
        """Calculate the surface area of the storage which is assumed to be a cylinder."""

        storage_volume_in_m3 = storage_volume_in_liter * 1e-3
        # volume = r^2 * pi * h = r^2 * pi * 4r = 4 * r^3 * pi
        radius_of_storage_in_m = (storage_volume_in_m3 / (4 * np.pi)) ** (1 / 3)

        # lateral surface = 2 * pi * r * h (h=4*r here)
        lateral_surface_in_m2 = 2 * radius_of_storage_in_m * np.pi * (4 * radius_of_storage_in_m)
        # circle surface
        circle_surface_in_m2 = np.pi * radius_of_storage_in_m**2

        # total storage surface
        # cylinder surface area = lateral surface +  2 * circle surface
        storage_surface_in_m2 = lateral_surface_in_m2 + 2 * circle_surface_in_m2

        return float(storage_surface_in_m2)

    #########################################################################################################################################################

    def calculate_thermal_energy_in_storage(
        self,
        mean_water_temperature_in_storage_in_celsius: float,
        mass_in_storage_in_kg: float,
    ) -> float:
        """Calculate thermal energy with respect to 0°C temperature."""
        # Q = c * m * (Tout - Tin)

        thermal_energy_in_storage_in_joule = (
            PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=lt.LoadTypes.WATER
            ).specific_heat_capacity_in_joule_per_kg_per_kelvin
            * mass_in_storage_in_kg
            * (mean_water_temperature_in_storage_in_celsius)
        )  # T_mean - 0°C
        # 1Wh = J / 3600
        thermal_energy_in_storage_in_watt_hour = thermal_energy_in_storage_in_joule / 3600

        return thermal_energy_in_storage_in_watt_hour

    def calculate_thermal_energy_of_water_flow(
        self, water_mass_in_kg: float, water_temperature_difference_in_kelvin: float
    ) -> float:
        """Calculate thermal energy of the water flow with respect to 0°C temperature."""
        # Q = c * m * (Tout - Tin)
        thermal_energy_of_input_water_flow_in_watt_hour = (
            (1 / 3600)
            * PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=lt.LoadTypes.WATER
            ).specific_heat_capacity_in_joule_per_kg_per_kelvin
            * water_mass_in_kg
            * water_temperature_difference_in_kelvin
        )

        return thermal_energy_of_input_water_flow_in_watt_hour

    def calculate_thermal_energy_increase_or_decrease_in_storage(
        self,
        current_thermal_energy_in_storage_in_watt_hour: float,
        previous_thermal_energy_in_storage_in_watt_hour: float,
    ) -> float:
        """Calculate thermal energy difference of current and previous state."""
        thermal_energy_difference_in_watt_hour = (
            current_thermal_energy_in_storage_in_watt_hour - previous_thermal_energy_in_storage_in_watt_hour
        )

        return thermal_energy_difference_in_watt_hour

    def calculate_thermal_power_of_water_flow(
        self,
        water_mass_flow_in_kg_per_s: float,
        water_temperature_cold_in_celsius: float,
        water_temperature_hot_in_celsius: float,
    ) -> float:
        """Calculate thermal energy of the water flow with respect to 0°C temperature."""

        thermal_power_of_input_water_flow_in_watt = (
            PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=lt.LoadTypes.WATER
            ).specific_heat_capacity_in_joule_per_kg_per_kelvin
            * water_mass_flow_in_kg_per_s
            * (water_temperature_hot_in_celsius - water_temperature_cold_in_celsius)
        )

        return thermal_power_of_input_water_flow_in_watt


@dataclass(frozen=True)
class StartOfStepNodeStep:

    """The result of one step of a start-of-step node (:meth:`SimpleHotWaterStorage.start_of_step_node_step`).

    ``heat_in_j_per_inflow[i]`` is ``m_i c (T_i - T0) dt``, in the order of the inflows; ``loss_j`` is
    ``UA (T0 - T_amb) dt``; ``heat_drawn_j`` is the heat taken out directly; and
    ``sum(heat_in_j_per_inflow) - loss_j - heat_drawn_j`` equals ``C (t_end_c - T0)`` to float precision.
    """

    #: The node's temperature at the end of the step, its start temperature for the next step, in °C.
    t_end_c: float
    #: The heat each inflow brought over the step, in J, in the order of the inflows.
    heat_in_j_per_inflow: Tuple[float, ...]
    #: The heat the node lost to its surroundings over the step, in J.
    loss_j: float
    #: The heat taken out of the node directly over the step, in J; negative when heat was put in.
    heat_drawn_j: float


class SimpleHotWaterStorage(SimpleWaterStorage):
    """The space-heating buffer: a node between its heat generators and the heat distribution system.

    With its heat exchanger (the default) the buffer is a two-mode buffer (``roadmap/two_mode_buffer_spec.md``). It
    chooses its model once, when it is built, from the run's step length against the part-load threshold
    (``SimulationParameters.part_load_above_seconds``, 600 s by default; :meth:`SimulationParameters.runs_part_load`):

    * At and below the threshold it is an iterated mixed node (:class:`hisim.hydronics.MixedNode`,
      :meth:`simulate_mixed_node`). From its start temperature ``T0`` and the streams entering it, it computes its step
      mean ``T_mean`` and its end temperature ``T_end`` in closed form, and publishes ``T_mean`` as the return to its
      generators (``WaterTemperatureToHeatGenerator``, ``WaterTemperatureToSecondaryHeatGenerator``) and as the supply
      to the heat distribution system (``WaterTemperatureToHeatDistribution``). The circuits and the buffer iterate
      within the step until they agree on ``T_mean``, so the buffer sees its own temperature change within the step.
      Every circuit runs whole steps.
    * Above the threshold it is a start-of-step node (:meth:`start_of_step_node_step`,
      :meth:`simulate_start_of_step_node`): it publishes ``T0`` on the same three ports, every circuit's heat is
      ``m c`` times the difference between the stream that enters and ``T0``, and the buffer ends the step at ``T0``
      plus the net heat over its heat capacity. Nothing it publishes moves while the step iterates, and it does not
      see its own temperature change within the step: its generators and its distribution system run the fraction of
      the step that keeps it on their targets (:mod:`hisim.part_load`), from its end temperature and its end
      temperature without each circuit.

    In both modes it publishes ``T0`` as ``WaterMeanTemperatureInStorage`` and as
    ``WaterTemperatureAtStartOfStepInCelsius``, the sensor its generators' controllers decide on, since no pass moves
    it. Its heat and energy outputs, its standby loss and its end temperature come from the same node step, so the
    heat a generator books is the heat the buffer receives, the heat the distribution system delivers is the heat the
    buffer gives (with the iterated node once the step has converged), and the balance closes on every step. For
    example, 170 kg at 40 °C charged by 5.6 kW while the distribution takes 5.6 kW stay at 40 °C, less the loss.
    Generators, controllers and the distribution system never ask which model runs: they read the same ports.

    Without the heat exchanger the buffer keeps the earlier mass-mixing law (:meth:`simulate_stratification_path`);
    it too publishes ``T0`` on ``WaterTemperatureAtStartOfStepInCelsius``.

    In the energy balance (complete Sankey spec §5.1, hydronic stage E) the buffer tags its circuits as fluid loops
    (:class:`~hisim.energy_port.FluidLoop`): the heat each generator's loop brings, which the generator supplies, and
    the heat the distribution system's loop takes, which the buffer supplies; its standby loss and the change of the
    heat it holds (``STORED_CHANGE``). The standby loss is ``UA`` times the buffer's temperature less the temperature
    of its surroundings, which it publishes as :attr:`SurroundingTemperatureInCelsius`: of its three temperature
    inputs, the one its installation location picks, the building's start-of-step air temperature in the heated zone,
    the building's unheated cellar in an unheated space, the weather's outside temperature outdoors. The loss goes on
    one of two fixed outputs: :attr:`HeatToHeatedZoneInWatt`, room heat the building takes in (``PRODUCTION`` of
    ``ROOM_HEAT``), in the heated zone, and :attr:`HeatLossInWatt`, a ``LOSS`` that leaves the house, elsewhere; the
    other is 0. The balance derives
    each circuit's heat from the flow and the two temperatures both ends read, so it checks that the buffer's node
    step books what its circuits carry. The mass-mixing path declares the same ports; it is not energy-consistent
    (hydronic coupling spec §4.5), so a run with it fails the balance and names the buffer.
    """

    cost_relevance = CostRelevance.PRICED

    #: The buffer's mean water temperature before its first step, in °C: 35 °C, the value the buffer always started
    #: at and the design supply temperature of a floor heating, kept by the owner's decision of 2026-10-15. The
    #: space-heating buffer has no operating range of its own: it runs between the return and the supply temperature
    #: of the emitter it feeds (floor heating 28 to 35 °C, low-temperature radiator 45 to 55 °C, radiator 55 to
    #: 70 °C), which the buffer does not know, so no single "half charged" value exists for it.
    INITIAL_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 35.0

    #: The longest step, s, over which the buffer may iterate as a mixed node with whole steps of every circuit. Its
    #: contraction per pass is ``theta = 1 - (1 - exp(-a)) / a`` with ``a = (sum of m_i c + UA) dt / C``: the step's
    #: total conductance (every circuit's mass flow times water's specific heat, plus the standby loss coefficient
    #: ``UA``) times the step over the heat capacity. At 600 s ``theta`` is up to about 0.6, measured at most 35
    #: passes per step (gas, heat-pump twins, 2021); above it the passes grow fast and whole steps overcharge the
    #: buffer (heat-pump twin: +3.2 % space-heating electricity at 900 s, +17.5 % at 3600 s against 60 s,
    #: ``roadmap/two_mode_buffer_spec.md`` §2). Above it the buffer must therefore run as a start-of-step node, whose
    #: circuits run fractions of the step.
    LONGEST_MIXED_NODE_STEP_IN_SECONDS: ClassVar[float] = 600.0

    # Input
    # A hot water storage can be used also with more than one heat generator. In this case you need to add a new input and output.
    WaterTemperatureToHeatDistribution = "WaterTemperatureToHeatDistribution"
    WaterTemperatureFromHeatDistribution = "WaterTemperatureFromHeatDistribution"
    WaterTemperatureFromHeatGenerator = "WaterTemperatureFromHeatGenerator"
    WaterTemperatureFromSecondaryHeatGenerator = "WaterTemperatureFromSecondaryHeatGenerator"
    WaterMassFlowRateFromSecondaryHeatGenerator = "WaterMassFlowRateFromSecondaryHeatGenerator"
    WaterMassFlowRateFromHeatGenerator = "WaterMassFlowRateFromHeatGenerator"
    WaterMassFlowRateFromHeatDistributionSystem = "WaterMassFlowRateFromHeatDistributionSystem"
    State = "State"

    # Output

    WaterTemperatureToHeatGenerator = "WaterTemperatureToHeatGenerator"
    WaterTemperatureToSecondaryHeatGenerator = "WaterTemperatureToSecondaryHeatGenerator"
    #: The flow of each loop, in kg/s, passed back to the member that pumps it, unchanged: a buffer moves no water.
    WaterMassFlowRateToHeatGenerator = "WaterMassFlowRateToHeatGenerator"
    WaterMassFlowRateToSecondaryHeatGenerator = "WaterMassFlowRateToSecondaryHeatGenerator"
    WaterMassFlowRateToHeatDistributionSystem = "WaterMassFlowRateToHeatDistributionSystem"
    WaterMeanTemperatureInStorage = "WaterMeanTemperatureInStorage"
    #: The buffer's temperature at the start of the step, the sensor value its generators' controllers decide on. It
    #: is the start temperature in every path, the stratification path included (owner decision 2026-10-19).
    WaterTemperatureAtStartOfStepInCelsius = "WaterTemperatureAtStartOfStepInCelsius"
    #: The buffer's temperature at the end of the step, the next step's start temperature.
    WaterTemperatureAtEndOfStepInCelsius = "WaterTemperatureAtEndOfStepInCelsius"
    #: The buffer's end temperature had the primary generator's circuit brought nothing in this step. This and the
    #: next two outputs are meaningful only above the part-load threshold, where the part-load controls read them; at
    #: and below it the iterated buffer publishes its end temperature on all three (owner decision Q2, 2026-10-18).
    WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius"
    )
    #: The buffer's end temperature had the secondary generator's circuit brought nothing in this step.
    WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius"
    )
    #: The buffer's end temperature had the heat distribution system's circuit taken nothing in this step.
    WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius"
    )

    # make some more outputs for testing simple storage

    ThermalEnergyInStorage = "ThermalEnergyInStorage"
    ThermalEnergyFromHeatGenerator = "ThermalEnergyFromHeatGenerator"
    ThermalEnergyFromSecondaryHeatGenerator = "ThermalEnergyFromSecondaryHeatGenerator"
    ThermalEnergyFromHeatDistribution = "ThermalEnergyFromHeatDistribution"
    ThermalEnergyIncreaseInStorage = "ThermalEnergyIncreaseInStorage"

    ThermalPowerConsumptionHeatDistribution = "ThermalPowerConsumptionHeatDistribution"
    ThermalPowerFromHeatGenerator = "ThermalPowerFromHeatGenerator"
    ThermalPowerFromSecondaryHeatGenerator = "ThermalPowerFromSecondaryHeatGenerator"

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: SimpleHotWaterStorageConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct all the neccessary attributes."""
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        # =================================================================================================================================
        # Initialization of variables
        self.seconds_per_timestep = my_simulation_parameters.seconds_per_timestep
        self.waterstorageconfig = config

        self.mean_water_temperature_in_water_storage_in_celsius: float = self.INITIAL_TEMPERATURE_IN_CELSIUS

        self.position_hot_water_storage_in_system = self.waterstorageconfig.position_hot_water_storage_in_system
        self.build(heat_exchanger_is_present=self.waterstorageconfig.heat_exchanger_is_present)
        #: Whether the buffer runs as a start-of-step node (steps above the part-load threshold) instead of an
        #: iterated mixed node; chosen once per run, as the part-load controls choose for themselves.
        self.runs_start_of_step_node: bool = my_simulation_parameters.runs_part_load()
        if self.heat_exchanger_is_present:
            self.check_mixed_node_step_is_safe(
                buffer_name=self.component_name,
                seconds_per_timestep=my_simulation_parameters.seconds_per_timestep,
                part_load_above_seconds=my_simulation_parameters.part_load_above_seconds,
            )
            hydronics.MixedNode.check_constants(
                ua_w_per_k=self.heat_loss_coefficient_in_watt_per_kelvin,
                dt_s=self.seconds_per_timestep,
                heat_capacity_j_per_k=self.heat_capacity_in_joule_per_kelvin,
            )

        self.state: SimpleWaterStorageState = SimpleWaterStorageState(
            mean_water_temperature_in_celsius=self.mean_water_temperature_in_water_storage_in_celsius,
            temperature_loss_in_celsius_per_timestep=0,
        )
        self.previous_state = self.state.self_copy()

        # =================================================================================================================================
        # The buffer's water loops (complete Sankey spec §5.1, hydronic stage E): each generator's loop brings the
        # heat its generator supplies, the distribution loop takes the heat the buffer supplies. A buffer moves no
        # water, and it takes water of any temperature: whether a loop cools is for its generator and its emitter to
        # say. A buffer in series with its generator has no generator loops of its own; one whose secondary flow input
        # is not connected (no second generator) moves no water on that loop, and the balance leaves it out.
        parallel = self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE
        self.generator_loop, self.secondary_generator_loop, self.distribution_loop = (
            FluidLoop(
                name,
                carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT,
                fluid=LoopFluid.WATER,
                supplies=supplies,
                may_cool=True,
                pumps=False,
            )
            for name, supplies in (("generator", False), ("secondary_generator", False), ("distribution", True))
        )

        # Input channels

        self.water_temperature_heat_distribution_system_input_channel: ComponentInput = self.add_input(
            self.component_name,
            self.WaterTemperatureFromHeatDistribution,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
            fluid_loop=self.distribution_loop.temperature_in,
        )
        self.water_mass_flow_rate_heat_distribution_system_input_channel: ComponentInput = self.add_input(
            self.component_name,
            self.WaterMassFlowRateFromHeatDistributionSystem,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            True,
            fluid_loop=self.distribution_loop.flow_in,
        )

        if parallel:
            self.water_temperature_heat_generator_input_channel: ComponentInput = self.add_input(
                self.component_name,
                self.WaterTemperatureFromHeatGenerator,
                lt.LoadTypes.TEMPERATURE,
                lt.Units.CELSIUS,
                True,
                fluid_loop=self.generator_loop.temperature_in,
            )

            self.water_mass_flow_rate_heat_generator_input_channel: ComponentInput = self.add_input(
                self.component_name,
                self.WaterMassFlowRateFromHeatGenerator,
                lt.LoadTypes.WARM_WATER,
                lt.Units.KG_PER_SEC,
                True,
                fluid_loop=self.generator_loop.flow_in,
            )
            self.water_temperature_secondary_heat_generator_input_channel: ComponentInput = self.add_input(
                self.component_name,
                self.WaterTemperatureFromSecondaryHeatGenerator,
                lt.LoadTypes.TEMPERATURE,
                lt.Units.CELSIUS,
                False,
                fluid_loop=self.secondary_generator_loop.temperature_in,
            )
            self.water_mass_flow_rate_secondary_heat_generator_input_channel: ComponentInput = self.add_input(
                self.component_name,
                self.WaterMassFlowRateFromSecondaryHeatGenerator,
                lt.LoadTypes.WARM_WATER,
                lt.Units.KG_PER_SEC,
                False,
                fluid_loop=self.secondary_generator_loop.flow_in,
            )

        self.state_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.State, lt.LoadTypes.ANY, lt.Units.ANY, False
        )
        #: Where the buffer stands, which decides the temperature it loses its standby heat to and where that heat goes.
        self.installation_location: lt.InstallationLocation = concrete(self.waterstorageconfig.installation_location)
        self.surrounding_temperature_channel: ComponentInput = self.add_surrounding_temperature_inputs(
            self.installation_location
        )

        # Output channels

        self.water_temperature_heat_distribution_system_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureToHeatDistribution,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.WaterTemperatureToHeatDistribution} will follow.",
            fluid_loop=self.distribution_loop.temperature_out,
        )

        self.water_temperature_heat_generator_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureToHeatGenerator,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.WaterTemperatureToHeatGenerator} will follow.",
            fluid_loop=self.generator_loop.temperature_out if parallel else None,
        )

        self.water_temperature_secondary_heat_generator_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureToSecondaryHeatGenerator,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.WaterTemperatureToSecondaryHeatGenerator} will follow.",
            fluid_loop=self.secondary_generator_loop.temperature_out if parallel else None,
        )
        # The fourth channel of each loop: the flow passed back unchanged. In series with its heat source the buffer
        # has no generator loops of its own and publishes no generator flow (0 kg/s).
        self.water_mass_flow_rate_to_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The generator loop's flow, kg/s, passed back to the generator unchanged: the buffer pumps nothing."
            ),
            fluid_loop=self.generator_loop.flow_out if parallel else None,
        )
        self.water_mass_flow_rate_to_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToSecondaryHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The secondary generator loop's flow, kg/s, passed back to that generator unchanged: the buffer pumps "
                "nothing."
            ),
            fluid_loop=self.secondary_generator_loop.flow_out if parallel else None,
        )
        self.water_mass_flow_rate_to_heat_distribution_system_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToHeatDistributionSystem,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The distribution loop's flow, kg/s, passed on to the heat distribution system unchanged: the buffer "
                "pumps nothing."
            ),
            fluid_loop=self.distribution_loop.flow_out,
        )

        self.water_temperature_mean_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMeanTemperatureInStorage,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.WaterMeanTemperatureInStorage} will follow.",
        )

        self.water_temperature_at_start_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The buffer's temperature at the start of the step, the end temperature of the step before. The "
                "generators' controllers decide on it, since it does not change while the step iterates, in every "
                "model of the buffer."
            ),
        )
        self.water_temperature_at_end_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtEndOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The buffer's temperature at the end of the step, its start temperature of the next step."
            ),
        )
        self.water_temperature_at_end_of_step_without_circuit_channels: Tuple[ComponentOutput, ...] = tuple(
            self.add_output(
                self.component_name,
                field_name,
                lt.LoadTypes.TEMPERATURE,
                lt.Units.CELSIUS,
                output_description=(
                    f"The buffer's end temperature had {circuit} exchanged nothing in this step: the end temperature "
                    "less that circuit's own change. The circuit's controller sets the fraction of a coarse step it "
                    "runs from it; a hypothetical value, which may lie outside the range of liquid water. Meaningful "
                    "only above the part-load threshold, the only steps at which it is read; at and below it the "
                    "iterated buffer publishes its end temperature here."
                ),
            )
            for field_name, circuit in (
                (self.WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius, "the primary generator's circuit"),
                (
                    self.WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius,
                    "the secondary generator's circuit",
                ),
                (self.WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius, "the heat distribution circuit"),
            )
        )

        self.thermal_energy_in_storage_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyInStorage,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=f"here a description for {self.ThermalEnergyInStorage} will follow.",
            aggregation=lt.OutputAggregation.MEAN,
        )
        self.thermal_energy_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=f"here a description for {self.ThermalEnergyFromHeatGenerator} will follow.",
            postprocessing_flag=[lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.thermal_energy_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=f"here a description for {self.ThermalEnergyFromSecondaryHeatGenerator} will follow.",
            postprocessing_flag=[lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.thermal_energy_input_heat_distribution_system_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromHeatDistribution,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=f"here a description for {self.ThermalEnergyFromHeatDistribution} will follow.",
            postprocessing_flag=[lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.thermal_energy_increase_in_storage_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyIncreaseInStorage,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=(
                "Change of the heat the buffer holds over the step, in Wh: its heat capacity times its end "
                "temperature less its start temperature, the end temperature being the state it carries into the "
                "next step. Negative while the buffer cools."
            ),
            energy_port=EnergyPort(lt.EnergyRole.STORED_CHANGE, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )
        (
            self.surrounding_temperature_output_channel,
            self.heat_to_heated_zone_channel,
            self.heat_loss_channel,
        ) = self.add_surroundings_outputs(lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT, "buffer")
        self.thermal_power_heat_distribution_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerConsumptionHeatDistribution,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.ThermalPowerConsumptionHeatDistribution} will follow.",
        )

        self.thermal_power_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerFromHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.ThermalPowerFromHeatGenerator} will follow.",
        )

        self.thermal_power_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.ThermalPowerFromSecondaryHeatGenerator} will follow.",
        )

        self.add_default_connections(self.get_default_connections_from_heat_distribution_system())
        self.add_default_connections(self.get_default_connections_from_more_advanced_heat_pump())
        self.add_default_connections(self.get_default_connections_from_generic_boiler())

    def get_default_connections_from_heat_distribution_system(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get heat distribution default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.heat_distribution_system"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "HeatDistribution")
        connections = []
        hds_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleHotWaterStorage.WaterTemperatureFromHeatDistribution,
                hds_classname,
                component_class.WaterTemperatureOutput,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleHotWaterStorage.WaterMassFlowRateFromHeatDistributionSystem,
                hds_classname,
                component_class.WaterMassFlowHDS,
            )
        )
        return connections

    def get_default_connections_from_more_advanced_heat_pump(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get advanced het pump default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.more_advanced_heat_pump.heat_pump"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "MoreAdvancedHeatPumpHPLib")
        connections = []
        hp_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleHotWaterStorage.WaterTemperatureFromHeatGenerator,
                hp_classname,
                component_class.TemperatureOutputSH,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleHotWaterStorage.WaterMassFlowRateFromHeatGenerator,
                hp_classname,
                component_class.MassFlowOutputSH,
            )
        )
        return connections

    def get_default_connections_from_generic_boiler(self) -> List[cp.ComponentConnection]:
        """Get gasheater default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.generic_boiler"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "GenericBoiler")
        connections = []
        gasheater_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleHotWaterStorage.WaterTemperatureFromHeatGenerator,
                gasheater_classname,
                component_class.WaterOutputTemperatureSh,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleHotWaterStorage.WaterMassFlowRateFromHeatGenerator,
                gasheater_classname,
                component_class.WaterOutputMassFlowSh,
            )
        )
        return connections

    @classmethod
    def check_mixed_node_step_is_safe(
        cls, *, buffer_name: str, seconds_per_timestep: float, part_load_above_seconds: float
    ) -> None:
        """Refuse a run that would iterate this buffer as a mixed node over steps above 600 s.

        At and below the run's part-load threshold (``SimulationParameters.part_load_above_seconds``) the buffer is an
        iterated mixed node whose circuits all run whole steps; above it, a start-of-step node whose circuits run
        fractions of the step. Above :attr:`LONGEST_MIXED_NODE_STEP_IN_SECONDS` the mixed node contracts by up to
        about 0.7 per pass at 900 s and 0.9 at 3600 s, so a step needs many passes, and whole steps overcharge it: the
        heat pump's space-heating electricity was +3.2 % at 900 s and +17.5 % at 3600 s against 60 s. A step above
        600 s with a threshold at or above that step would give exactly that, so it is refused. The refusal is about
        the wrong result, not the cost.

        Example: 900 s steps with a threshold of 900 s are refused; 900 s with the default 600 s, and 600 s with any
        threshold, are accepted.

        Args:
            buffer_name: The buffer's component name, for the message.
            seconds_per_timestep: The run's step length, s.
            part_load_above_seconds: The run's part-load threshold, s.

        Raises:
            MixedNodeStepTooLongError: If the step is longer than :attr:`LONGEST_MIXED_NODE_STEP_IN_SECONDS` and
                not longer than the threshold.
        """
        longest_in_seconds = cls.LONGEST_MIXED_NODE_STEP_IN_SECONDS
        if seconds_per_timestep <= longest_in_seconds or seconds_per_timestep > part_load_above_seconds:
            return
        raise MixedNodeStepTooLongError(
            f"The space-heating buffer {buffer_name!r} cannot run {seconds_per_timestep:g} s steps with "
            f"part_load_above_seconds = {part_load_above_seconds:g} s. At and below the threshold the buffer iterates "
            f"as a mixed node and every circuit runs whole steps; above {longest_in_seconds:g} s the mixed node "
            f"contracts by up to about 0.7 per pass at 900 s and 0.9 at 3600 s, and whole steps overcharge it "
            f"(measured +3.2 % space-heating electricity at 900 s and +17.5 % at 3600 s against 60 s). Above the "
            f"threshold it is a start-of-step node "
            f"whose generators and heat distribution system run a fraction of the step. Lower part_load_above_seconds "
            f"below {seconds_per_timestep:g} s (the default is "
            f"{SimulationParameters.PART_LOAD_ABOVE_SECONDS_DEFAULT:g} s), or run with steps of at most "
            f"{longest_in_seconds:g} s."
        )

    def i_prepare_simulation(self) -> None:
        """Refuse a secondary generator circuit that is wired by half, before the first step.

        A buffer parallel to its heat source books its secondary generator's circuit from two optional inputs, the
        circuit's mass flow and its supply temperature. A buffer without a secondary generator wires neither; one
        wired without the other loses or invents heat, so it is refused here
        (:meth:`SimpleWaterStorage.refuse_a_coil_wired_by_half`). For example, a gas boiler's supply temperature
        wired to ``WaterTemperatureFromSecondaryHeatGenerator`` without its mass flow is refused. A buffer in series
        with its heat source has no generator inputs and nothing to check.

        Raises:
            CoilWiredByHalfError: If only one of the secondary circuit's two inputs is wired.
        """
        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE:
            self.refuse_a_coil_wired_by_half(
                component_name=self.component_name,
                mass_flow_input=self.water_mass_flow_rate_secondary_heat_generator_input_channel,
                temperature_input=self.water_temperature_secondary_heat_generator_input_channel,
            )

    def write_to_report(self) -> List[str]:
        """Write a report."""
        return self.waterstorageconfig.get_string_dict()

    def i_save_state(self) -> None:
        """Save the current state."""
        self.previous_state = self.state.self_copy()

    def i_restore_state(self) -> None:
        """Restore the previous state."""
        self.state = self.previous_state.self_copy()

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Check the converged mean water temperature of the timestep."""
        self.check_converged_mean_water_temperature(
            self.mean_water_temperature_in_water_storage_in_celsius, "water storage"
        )

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate the buffer in the model chosen when it was built.

        With the heat exchanger the buffer is an iterated mixed node at and below the part-load threshold
        (:meth:`simulate_mixed_node`) and a start-of-step node above it (:meth:`simulate_start_of_step_node`); its
        balance closes on every step in both. Without it the buffer keeps its earlier mass-mixing law and its
        mixing-factor outlets (:meth:`simulate_stratification_path`), which is not energy-consistent and which no
        recorded energy system uses.

        In every model the buffer first passes each loop's flow on unchanged (:meth:`pass_the_flows_on`).
        """
        self.pass_the_flows_on(stsv)
        if not self.heat_exchanger_is_present:
            self.simulate_stratification_path(timestep, stsv, force_convergence)
        elif self.runs_start_of_step_node:
            self.simulate_start_of_step_node(stsv)
        else:
            self.simulate_mixed_node(stsv)

    def pass_the_flows_on(self, stsv: SingleTimeStepValues) -> None:
        """Publish each loop's flow as it arrived: the buffer moves no water, so what flows in flows out.

        For example, a boiler's 0.36 kg/s arriving at ``WaterMassFlowRateFromHeatGenerator`` leaves at
        ``WaterMassFlowRateToHeatGenerator``, back to the boiler. A buffer in series with its heat source has no
        generator flows and publishes 0 kg/s there.

        Args:
            stsv: The step's values.
        """
        parallel = self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE
        stsv.set_output_value(
            self.water_mass_flow_rate_to_heat_generator_channel,
            stsv.get_input_value(self.water_mass_flow_rate_heat_generator_input_channel) if parallel else 0.0,
        )
        stsv.set_output_value(
            self.water_mass_flow_rate_to_secondary_heat_generator_channel,
            stsv.get_input_value(self.water_mass_flow_rate_secondary_heat_generator_input_channel) if parallel else 0.0,
        )
        stsv.set_output_value(
            self.water_mass_flow_rate_to_heat_distribution_system_channel,
            stsv.get_input_value(self.water_mass_flow_rate_heat_distribution_system_input_channel),
        )

    def circuit_inflows(self, stsv: SingleTimeStepValues) -> List[hydronics.Inflow]:
        """Return the three streams entering the buffer: both generators' supplies and the distribution's return.

        In the order primary generator, secondary generator, heat distribution. A buffer in series with its heat
        source has no generator inputs; its generator streams are then without flow.

        Args:
            stsv: The step's values.

        Returns:
            The three inflows.
        """
        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE:
            primary = hydronics.Inflow(
                stsv.get_input_value(self.water_mass_flow_rate_heat_generator_input_channel),
                stsv.get_input_value(self.water_temperature_heat_generator_input_channel),
            )
            secondary = hydronics.Inflow(
                stsv.get_input_value(self.water_mass_flow_rate_secondary_heat_generator_input_channel),
                stsv.get_input_value(self.water_temperature_secondary_heat_generator_input_channel),
            )
        else:
            primary = secondary = hydronics.Inflow(0.0, 0.0)
        distribution = hydronics.Inflow(
            stsv.get_input_value(self.water_mass_flow_rate_heat_distribution_system_input_channel),
            stsv.get_input_value(self.water_temperature_heat_distribution_system_input_channel),
        )
        return [primary, secondary, distribution]

    def simulate_mixed_node(self, stsv: SingleTimeStepValues) -> None:
        """Integrate the fully mixed buffer over the step and publish its step mean to every circuit.

        The buffer is one :class:`hisim.hydronics.MixedNode`: from its start temperature ``T0`` and the three streams
        entering it (the primary and secondary generators' supplies and the distribution system's return), it computes
        its step mean ``T_mean`` and its end temperature ``T_end`` in closed form. ``T_mean`` is published as the
        return to both generators and as the supply to the distribution system, so each circuit's heat,
        ``m c (T_in - T_mean) dt``, is the same number at both ends once the step's passes have converged; ``T0`` is
        published for the controllers. The heats and the loss ``UA (T_mean - T_amb) dt``, with ``T_amb`` the surrounding
        temperature the buffer reads (:attr:`SurroundingTemperatureInCelsius`), close the balance
        ``sum of circuits - loss = C (T_end - T0)`` on every pass. The three end temperatures without a circuit carry
        ``T_end``: only the part-load controls read them, and only above the threshold, where this path does not run
        (owner decision Q2 of ``roadmap/two_mode_buffer_spec.md``).

        For example, 200 kg at 35 °C, a heat pump bringing 0.3 kg/s at 10 K above the step mean and a floor heating
        returning 0.5 kg/s at 4 K below it, with 2 W/K to 20 °C surroundings, converge in five passes of a 60 s step to
        ``T_mean`` = 35.155 °C and ``T_end`` = 35.298 °C; the heat pump brings 752.4 kJ and the floor heating takes
        501.6 kJ.

        Args:
            stsv: The step's values, read for the inflows and written with every output.
        """
        start_temperature_in_celsius = self.state.mean_water_temperature_in_celsius
        node = hydronics.MixedNode.step(
            t0_c=start_temperature_in_celsius,
            inflows=self.circuit_inflows(stsv),
            ua_w_per_k=self.heat_loss_coefficient_in_watt_per_kelvin,
            t_amb_c=stsv.get_input_value(self.surrounding_temperature_channel),
            dt_s=self.seconds_per_timestep,
            heat_capacity_j_per_k=self.heat_capacity_in_joule_per_kelvin,
        )
        self.publish_node_step(
            stsv,
            start_temperature_in_celsius=start_temperature_in_celsius,
            circuit_temperature_in_celsius=node.t_mean_c,
            end_temperature_in_celsius=node.t_end_c,
            end_temperatures_without_circuit_in_celsius=(node.t_end_c, node.t_end_c, node.t_end_c),
            heats_in_joule=node.heat_in_j_per_inflow,
            loss_in_joule=node.loss_j,
        )

    @staticmethod
    def start_of_step_node_step(
        *,
        t0_c: float,
        inflows: Iterable[hydronics.Inflow],
        ua_w_per_k: float,
        t_amb_c: float,
        dt_s: float,
        heat_capacity_j_per_k: float,
        heat_drawn_w: float = 0.0,
    ) -> StartOfStepNodeStep:
        """Return the end temperature, the inflow heats, the loss and the heat drawn of one start-of-step node step.

        A start-of-step node is a fully mixed water node whose every circuit is booked on the node's temperature at
        the start of the step, ``T0``, instead of on its step mean. The node publishes ``T0`` as the return of the
        circuits that charge it and as the supply of the circuits it feeds, so a stream entering at ``T_i`` with flow
        ``m_i`` brings ``m_i c (T_i - T0) dt`` (:func:`hisim.hydronics.circuit_power_w` with ``T0`` as the return,
        times ``dt``), the node loses ``UA (T0 - T_amb) dt``, and a heat ``Q_drawn`` taken out directly, not by a
        stream, is subtracted. The node ends the step at
        ``T_end = T0 + (sum_i m_i c (T_i - T0) dt - UA (T0 - T_amb) dt - Q_drawn) / C``. Nothing the node publishes
        changes while a step iterates, so the circuits need no fixed-point solve, and the balance closes on every step
        whatever the step length.

        The price is that the node does not see its own temperature change inside the step: a circuit holding a lift
        keeps bringing the same heat however far the node has risen, so a long step can carry the node past a target
        or, with a large draw, below the temperature of every stream entering it and of its surroundings. Unlike the
        mixed node (:class:`hisim.hydronics.MixedNode`), its end temperature can therefore leave the range of ``T0``,
        the inflow temperatures and ``T_amb``. The node neither clips nor refuses such an end temperature: whoever runs
        a circuit limits it to the fraction of the step that keeps the node within its own aim.

        Example: 170 kg of water at 40 °C, charged for 900 s with 0.3 kg/s at 45 °C and losing 3.6 W/K to a 20 °C
        room, gains 5.643 MJ and loses 64.8 kJ, and ends at 47.85 °C.

        The loss coefficient, the step duration and the heat capacity are constant over a run; the buffer checks them
        once with :meth:`hisim.hydronics.MixedNode.check_constants`, as for a mixed node. Nor are the values checked
        to be finite; a NaN passes through into the result, where the check of the results after the run names it.

        Args:
            t0_c: The node's temperature at the start of the step, in °C.
            inflows: Every stream entering the node; read once, so any iterable will do.
            ua_w_per_k: The loss coefficient to ``t_amb_c``, in W/K, at least 0.
            t_amb_c: The temperature the node loses heat to, in °C.
            dt_s: The step duration, in s, above 0.
            heat_capacity_j_per_k: The node's heat capacity ``C = M c``, in J/K, above 0.
            heat_drawn_w: Heat taken out of the node directly, not by a stream, in W; for example what the emitters
                of a distribution system without a buffer hand to the rooms from the pipe water. It is signed like a
                circuit's heat and the loss: a negative value puts heat into the node, such as the room heat that the
                emitters of a cooling distribution system hand to the pipe water.

        Returns:
            The end temperature, the heat of each inflow, the loss and the heat drawn.

        Raises:
            NegativeMassFlowError: If an inflow's mass flow is negative.
        """
        heat_in = tuple(
            hydronics.circuit_power_w(
                mass_flow_kg_per_s=inflow.mass_flow_kg_per_s, t_supply_c=inflow.temperature_c, t_return_c=t0_c
            )
            * dt_s
            for inflow in inflows
        )
        loss = ua_w_per_k * (t0_c - t_amb_c) * dt_s
        drawn = heat_drawn_w * dt_s
        t_end = t0_c + math.fsum(heat_in + (-loss, -drawn)) / heat_capacity_j_per_k
        return StartOfStepNodeStep(t_end_c=t_end, heat_in_j_per_inflow=heat_in, loss_j=loss, heat_drawn_j=drawn)

    def simulate_start_of_step_node(self, stsv: SingleTimeStepValues) -> None:
        """Book every circuit on the buffer's start temperature and end the step at the start plus the net heat.

        The buffer publishes its start temperature ``T0`` as the return to both generators, as the supply to the
        heat distribution system and as the sensor its generators' controllers read, so a generator's heat is
        ``m c (T_sup - T0)``, the distribution's ``m c (T0 - T_ret)``, and the buffer, a start-of-step node
        (:meth:`start_of_step_node_step`), ends at ``T0 + (heats - loss) / C`` with the standby loss
        ``UA (T0 - T_amb)`` against the surrounding temperature it reads (:attr:`SurroundingTemperatureInCelsius`).
        Every output is computed from the same node step, so the buffer's balance closes on every step, and none of
        the temperatures it publishes changes while the step iterates. It also publishes its end temperature, and per
        circuit its end temperature without that circuit, ``T_end`` less the circuit's heat over ``C``: a generator's
        or the distribution system's controller sets the fraction of a coarse step its device runs from these
        (:class:`hisim.part_load.StartOfStepPartLoadRule`). For example, a 170 kg buffer at 40 °C in 20 °C
        surroundings that a boiler charges with 0.3 kg/s at 45 °C while the distribution returns 0.27 kg/s at 35 °C
        over 900 s, losing 3.58 W/K, ends at 40.70 °C.

        Args:
            stsv: The step's values.
        """
        start_temperature_in_celsius = self.state.mean_water_temperature_in_celsius
        node = self.start_of_step_node_step(
            t0_c=start_temperature_in_celsius,
            inflows=self.circuit_inflows(stsv),
            ua_w_per_k=self.heat_loss_coefficient_in_watt_per_kelvin,
            t_amb_c=stsv.get_input_value(self.surrounding_temperature_channel),
            dt_s=self.seconds_per_timestep,
            heat_capacity_j_per_k=self.heat_capacity_in_joule_per_kelvin,
        )
        self.publish_node_step(
            stsv,
            start_temperature_in_celsius=start_temperature_in_celsius,
            circuit_temperature_in_celsius=start_temperature_in_celsius,
            end_temperature_in_celsius=node.t_end_c,
            end_temperatures_without_circuit_in_celsius=tuple(
                node.t_end_c - heat_in_joule / self.heat_capacity_in_joule_per_kelvin
                for heat_in_joule in node.heat_in_j_per_inflow
            ),
            heats_in_joule=node.heat_in_j_per_inflow,
            loss_in_joule=node.loss_j,
        )

    def publish_node_step(
        self,
        stsv: SingleTimeStepValues,
        *,
        start_temperature_in_celsius: float,
        circuit_temperature_in_celsius: float,
        end_temperature_in_celsius: float,
        end_temperatures_without_circuit_in_celsius: Tuple[float, ...],
        heats_in_joule: Tuple[float, ...],
        loss_in_joule: float,
    ) -> None:
        """Publish one node step of the buffer, in either model, and end the buffer's step at its end temperature.

        Both models publish the same ports; only the temperature on the circuit ports differs: the step mean with the
        iterated mixed node, the start temperature with the start-of-step node. The start temperature goes to
        ``WaterMeanTemperatureInStorage`` and to the controllers' sensor, the heats become the per-circuit energies
        (Wh) and powers (W), the stored heat and its increase follow from the end temperature, and the loss becomes
        the standby power. For example, 752.4 kJ from the generator over a 60 s step are 209.0 Wh and 12 540 W.

        Args:
            stsv: The step's values, written.
            start_temperature_in_celsius: ``T0``, the buffer's temperature at the start of the step, in °C.
            circuit_temperature_in_celsius: The temperature published as the generators' return and the distribution
                system's supply, in °C.
            end_temperature_in_celsius: ``T_end``, the buffer's temperature at the end of the step, in °C.
            end_temperatures_without_circuit_in_celsius: The end temperature had each circuit exchanged nothing, in
                °C, in the order primary generator, secondary generator, heat distribution.
            heats_in_joule: The heat each circuit brought over the step, in J, in the same order; the distribution's
                is negative while it heats.
            loss_in_joule: The standby loss over the step, in J.
        """
        heat_primary_in_joule, heat_secondary_in_joule, heat_distribution_in_joule = heats_in_joule
        joules_per_watt_hour = hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        dt_in_seconds = self.seconds_per_timestep
        set_output_value = stsv.set_output_value
        for channel in (
            self.water_temperature_heat_distribution_system_output_channel,
            self.water_temperature_heat_generator_output_channel,
            self.water_temperature_secondary_heat_generator_output_channel,
        ):
            set_output_value(channel, circuit_temperature_in_celsius)
        set_output_value(self.water_temperature_mean_channel, start_temperature_in_celsius)
        set_output_value(self.water_temperature_at_start_of_step_channel, start_temperature_in_celsius)
        set_output_value(self.water_temperature_at_end_of_step_channel, end_temperature_in_celsius)
        for channel, end_without_in_celsius in zip(
            self.water_temperature_at_end_of_step_without_circuit_channels, end_temperatures_without_circuit_in_celsius
        ):
            set_output_value(channel, end_without_in_celsius)
        set_output_value(
            self.thermal_energy_in_storage_channel,
            self.heat_capacity_in_joule_per_kelvin * end_temperature_in_celsius / joules_per_watt_hour,
        )
        set_output_value(
            self.thermal_energy_from_heat_generator_channel, heat_primary_in_joule / joules_per_watt_hour
        )
        set_output_value(
            self.thermal_energy_from_secondary_heat_generator_channel, heat_secondary_in_joule / joules_per_watt_hour
        )
        set_output_value(
            self.thermal_energy_input_heat_distribution_system_channel,
            heat_distribution_in_joule / joules_per_watt_hour,
        )
        set_output_value(
            self.thermal_energy_increase_in_storage_channel,
            self.heat_capacity_in_joule_per_kelvin
            * (end_temperature_in_celsius - start_temperature_in_celsius)
            / joules_per_watt_hour,
        )
        self.publish_surroundings(
            stsv,
            self.installation_location,
            stsv.get_input_value(self.surrounding_temperature_channel),
            loss_in_joule / dt_in_seconds,
        )
        set_output_value(self.thermal_power_heat_distribution_channel, -heat_distribution_in_joule / dt_in_seconds)
        set_output_value(self.thermal_power_from_heat_generator_channel, heat_primary_in_joule / dt_in_seconds)
        set_output_value(
            self.thermal_power_from_secondary_heat_generator_channel, heat_secondary_in_joule / dt_in_seconds
        )
        self.mean_water_temperature_in_water_storage_in_celsius = end_temperature_in_celsius
        self.state.mean_water_temperature_in_celsius = end_temperature_in_celsius
        self.state.heat_loss_in_watt = loss_in_joule / dt_in_seconds
        self.state.temperature_loss_in_celsius_per_timestep = loss_in_joule / self.heat_capacity_in_joule_per_kelvin

    def simulate_stratification_path(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate a buffer without a heat exchanger: the earlier mass-mixing law with mixing-factor outlets.

        The inflows are mixed into the buffer's water by mass, the outlets follow from a mixing factor of the step
        length, and the standby loss is subtracted afterwards. This path does not conserve the heat its circuits
        book; it is kept unchanged until a stratified tank replaces it, and no recorded energy system uses it.
        """
        del timestep, force_convergence
        # the start temperature, which the controllers' sensor carries; the mixing law below moves the state
        start_temperature_in_celsius = self.state.mean_water_temperature_in_celsius
        # Get inputs --------------------------------------------------------------------------------------------------------

        state_controller = stsv.get_input_value(self.state_channel)

        water_temperature_from_heat_distribution_system_in_celsius = stsv.get_input_value(
            self.water_temperature_heat_distribution_system_input_channel
        )

        water_mass_flow_rate_from_hds_in_kg_per_second = stsv.get_input_value(
            self.water_mass_flow_rate_heat_distribution_system_input_channel
        )

        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE:
            water_temperature_from_heat_generator_in_celsius = stsv.get_input_value(
                self.water_temperature_heat_generator_input_channel
            )
            water_temperature_from_secondary_heat_generator_in_celsius = stsv.get_input_value(
                self.water_temperature_secondary_heat_generator_input_channel
            )

            water_mass_flow_rate_from_heat_generator_in_kg_per_second = stsv.get_input_value(
                self.water_mass_flow_rate_heat_generator_input_channel
            )
            water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second = stsv.get_input_value(
                self.water_mass_flow_rate_secondary_heat_generator_input_channel
            )
        else:
            water_temperature_from_heat_generator_in_celsius = 0
            water_mass_flow_rate_from_heat_generator_in_kg_per_second = 0
            water_temperature_from_secondary_heat_generator_in_celsius = 0
            water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second = 0

        # Calculations ------------------------------------------------------------------------------------------------------

        # calc water masses
        # ------------------------------
        (
            water_mass_from_heat_generator_in_kg,
            water_mass_from_heat_distribution_system_in_kg,
        ) = self.calculate_masses_of_water_flows(
            water_mass_flow_rate_from_heat_generator_in_kg_per_second=water_mass_flow_rate_from_heat_generator_in_kg_per_second,
            water_mass_flow_rate_of_secondary_side_in_kg_per_second=water_mass_flow_rate_from_hds_in_kg_per_second,
            seconds_per_timestep=self.seconds_per_timestep,
        )

        # Secondary
        (
            water_mass_from_secondary_heat_generator_in_kg,
            _,
        ) = self.calculate_masses_of_water_flows(
            water_mass_flow_rate_from_heat_generator_in_kg_per_second=water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second,
            water_mass_flow_rate_of_secondary_side_in_kg_per_second=water_mass_flow_rate_from_hds_in_kg_per_second,
            seconds_per_timestep=self.seconds_per_timestep,
        )

        # calc water temperatures
        # ------------------------------
        # mean temperature in storage when all water flows are mixed with previous mean water storage temp
        self.mean_water_temperature_in_water_storage_in_celsius = self.calculate_mean_water_temperature_in_water_storage(
            water_temperature_input_of_secondary_side_in_celsius=water_temperature_from_heat_distribution_system_in_celsius,
            water_temperature_from_heat_generator_in_celsius=water_temperature_from_heat_generator_in_celsius,
            water_mass_in_storage_in_kg=self.water_mass_in_storage_in_kg,
            mass_of_input_water_flows_from_heat_generator_in_kg=water_mass_from_heat_generator_in_kg,
            water_temperature_from_secondary_heat_generator_in_celsius=water_temperature_from_secondary_heat_generator_in_celsius,
            mass_of_input_water_flows_from_secondary_heat_generator_in_kg=water_mass_from_secondary_heat_generator_in_kg,
            mass_of_input_water_flows_of_secondary_side_in_kg=water_mass_from_heat_distribution_system_in_kg,
            previous_mean_water_temperature_in_water_storage_in_celsius=self.state.mean_water_temperature_in_celsius,
        )

        # calc thermal energies
        # ------------------------------

        previous_thermal_energy_in_storage_in_watt_hour = self.calculate_thermal_energy_in_storage(
            mean_water_temperature_in_storage_in_celsius=self.state.mean_water_temperature_in_celsius,
            mass_in_storage_in_kg=self.water_mass_in_storage_in_kg,
        )
        current_thermal_energy_in_storage_in_watt_hour = self.calculate_thermal_energy_in_storage(
            mean_water_temperature_in_storage_in_celsius=self.mean_water_temperature_in_water_storage_in_celsius,
            mass_in_storage_in_kg=self.water_mass_in_storage_in_kg,
        )
        thermal_energy_increase_current_vs_previous_mean_temperature_in_watt_hour = (
            self.calculate_thermal_energy_increase_or_decrease_in_storage(
                current_thermal_energy_in_storage_in_watt_hour=current_thermal_energy_in_storage_in_watt_hour,
                previous_thermal_energy_in_storage_in_watt_hour=previous_thermal_energy_in_storage_in_watt_hour,
            )
        )

        thermal_energy_input_from_heat_generator_in_watt_hour = self.calculate_thermal_energy_of_water_flow(
            water_mass_in_kg=water_mass_from_heat_generator_in_kg,
            water_temperature_difference_in_kelvin=water_temperature_from_heat_generator_in_celsius
            - self.state.mean_water_temperature_in_celsius,
        )
        thermal_energy_input_from_heat_distribution_system_in_watt_hour = self.calculate_thermal_energy_of_water_flow(
            water_mass_in_kg=water_mass_from_heat_distribution_system_in_kg,
            water_temperature_difference_in_kelvin=water_temperature_from_heat_distribution_system_in_celsius
            - self.state.mean_water_temperature_in_celsius,
        )
        # Secondary heat generator
        thermal_energy_input_from_secondary_heat_generator_in_watt_hour = self.calculate_thermal_energy_of_water_flow(
            water_mass_in_kg=water_mass_from_secondary_heat_generator_in_kg,
            water_temperature_difference_in_kelvin=water_temperature_from_secondary_heat_generator_in_celsius
            - self.state.mean_water_temperature_in_celsius,
        )

        # with heat exchanger in water storage perfect heat exchange is possible
        if self.heat_exchanger_is_present is True:
            water_temperature_to_heat_distribution_system_in_celsius = self.state.mean_water_temperature_in_celsius
            water_temperature_to_heat_generator_in_celsius = self.state.mean_water_temperature_in_celsius
            water_temperature_to_secondary_heat_generator_in_celsius = self.state.mean_water_temperature_in_celsius

        # otherwise the water in the water storage is more stratified, which demands some more calculations
        else:
            # state controller is 1 if the heat generator delivers a mass flow rate input
            if state_controller == 1:
                # hds gets water from heat generator (if heat generator is not off, mass flow is not zero)
                water_temperature_to_heat_distribution_system_in_celsius = self.calculate_water_output_temperature(
                    mean_water_temperature_in_water_storage_in_celsius=self.state.mean_water_temperature_in_celsius,
                    mixing_factor_water_input_portion=self.factor_for_water_input_portion,
                    mixing_factor_water_storage_portion=self.factor_for_water_storage_portion,
                    water_input_temperature_in_celsius=water_temperature_from_heat_generator_in_celsius,
                )
                # heat generator gets water from hds (if heat generator is not off, mass flow is not zero)
                water_temperature_to_heat_generator_in_celsius = self.calculate_water_output_temperature(
                    mean_water_temperature_in_water_storage_in_celsius=self.state.mean_water_temperature_in_celsius,
                    mixing_factor_water_input_portion=self.factor_for_water_input_portion,
                    mixing_factor_water_storage_portion=self.factor_for_water_storage_portion,
                    water_input_temperature_in_celsius=water_temperature_from_heat_distribution_system_in_celsius,
                )
                water_temperature_to_secondary_heat_generator_in_celsius = self.calculate_water_output_temperature(
                    mean_water_temperature_in_water_storage_in_celsius=self.state.mean_water_temperature_in_celsius,
                    mixing_factor_water_input_portion=self.factor_for_water_input_portion,
                    mixing_factor_water_storage_portion=self.factor_for_water_storage_portion,
                    water_input_temperature_in_celsius=water_temperature_from_heat_distribution_system_in_celsius,
                )

            # no water coming from heat generator, hds gets mean water and heat generator gets still water from hds
            elif state_controller == 0:
                water_temperature_to_heat_distribution_system_in_celsius = self.state.mean_water_temperature_in_celsius

                water_temperature_to_heat_generator_in_celsius = self.calculate_water_output_temperature(
                    mean_water_temperature_in_water_storage_in_celsius=self.state.mean_water_temperature_in_celsius,
                    mixing_factor_water_input_portion=self.factor_for_water_input_portion,
                    mixing_factor_water_storage_portion=self.factor_for_water_storage_portion,
                    water_input_temperature_in_celsius=water_temperature_from_heat_distribution_system_in_celsius,
                )

                water_temperature_to_secondary_heat_generator_in_celsius = self.calculate_water_output_temperature(
                    mean_water_temperature_in_water_storage_in_celsius=self.state.mean_water_temperature_in_celsius,
                    mixing_factor_water_input_portion=self.factor_for_water_input_portion,
                    mixing_factor_water_storage_portion=self.factor_for_water_storage_portion,
                    water_input_temperature_in_celsius=water_temperature_from_heat_distribution_system_in_celsius,
                )

            else:
                raise ValueError("unknown storage controller state.")

        # calc thermal power
        # ------------------------------
        thermal_power_from_heat_generator_in_watt = self.calculate_thermal_power_of_water_flow(
            water_mass_flow_in_kg_per_s=water_mass_flow_rate_from_heat_generator_in_kg_per_second,
            water_temperature_cold_in_celsius=self.state.mean_water_temperature_in_celsius,
            water_temperature_hot_in_celsius=water_temperature_from_heat_generator_in_celsius,
        )
        thermal_power_heat_distribution_in_watt = self.calculate_thermal_power_of_water_flow(
            water_mass_flow_in_kg_per_s=water_mass_flow_rate_from_hds_in_kg_per_second,
            water_temperature_cold_in_celsius=water_temperature_from_heat_distribution_system_in_celsius,
            water_temperature_hot_in_celsius=self.state.mean_water_temperature_in_celsius,
        )
        # secondary
        thermal_power_from_secondary_heat_generator_in_watt = self.calculate_thermal_power_of_water_flow(
            water_mass_flow_in_kg_per_s=water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second,
            water_temperature_cold_in_celsius=self.state.mean_water_temperature_in_celsius,
            water_temperature_hot_in_celsius=water_temperature_from_secondary_heat_generator_in_celsius,
        )

        # Set outputs -------------------------------------------------------------------------------------------------------
        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE:

            stsv.set_output_value(
                self.water_temperature_heat_distribution_system_output_channel,
                water_temperature_to_heat_distribution_system_in_celsius,
            )

        stsv.set_output_value(
            self.water_temperature_heat_generator_output_channel,
            water_temperature_to_heat_generator_in_celsius,
        )

        stsv.set_output_value(
            self.water_temperature_secondary_heat_generator_output_channel,
            water_temperature_to_secondary_heat_generator_in_celsius,
        )

        stsv.set_output_value(
            self.water_temperature_mean_channel,
            self.state.mean_water_temperature_in_celsius,
        )

        stsv.set_output_value(
            self.thermal_energy_in_storage_channel,
            current_thermal_energy_in_storage_in_watt_hour,
        )

        stsv.set_output_value(
            self.thermal_energy_from_heat_generator_channel,
            thermal_energy_input_from_heat_generator_in_watt_hour,
        )
        stsv.set_output_value(
            self.thermal_energy_from_secondary_heat_generator_channel,
            thermal_energy_input_from_secondary_heat_generator_in_watt_hour,
        )
        stsv.set_output_value(
            self.thermal_energy_input_heat_distribution_system_channel,
            thermal_energy_input_from_heat_distribution_system_in_watt_hour,
        )

        stsv.set_output_value(
            self.thermal_energy_increase_in_storage_channel,
            thermal_energy_increase_current_vs_previous_mean_temperature_in_watt_hour,
        )

        self.publish_surroundings(
            stsv,
            self.installation_location,
            stsv.get_input_value(self.surrounding_temperature_channel),
            self.state.heat_loss_in_watt,
        )

        stsv.set_output_value(
            self.thermal_power_heat_distribution_channel,
            thermal_power_heat_distribution_in_watt,
        )

        stsv.set_output_value(
            self.thermal_power_from_heat_generator_channel,
            thermal_power_from_heat_generator_in_watt,
        )

        stsv.set_output_value(
            self.thermal_power_from_secondary_heat_generator_channel,
            thermal_power_from_secondary_heat_generator_in_watt,
        )
        # Set state -------------------------------------------------------------------------------------------------------

        # calc heat loss in W and the temperature loss
        self.state.heat_loss_in_watt, t_loss = self.calculate_heat_loss_and_temperature_loss(
            storage_surface_in_m2=self.storage_surface_in_m2,
            mean_water_temperature_in_water_storage_in_celsius=self.mean_water_temperature_in_water_storage_in_celsius,
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin=self.heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
            mass_in_storage_in_kg=self.water_mass_in_storage_in_kg,
            ambient_temperature_in_celsius=stsv.get_input_value(self.surrounding_temperature_channel),
        )

        self.state.temperature_loss_in_celsius_per_timestep = t_loss * self.seconds_per_timestep

        self.state.mean_water_temperature_in_celsius = (
            self.mean_water_temperature_in_water_storage_in_celsius
            - self.state.temperature_loss_in_celsius_per_timestep
        )
        # the sensor carries the start temperature, as in the other two models, so the controllers decide on a value
        # no pass moves (owner decision 2026-10-19); the mixing law has no circuit-wise end temperatures, so it
        # publishes its end temperature for each of them
        stsv.set_output_value(self.water_temperature_at_start_of_step_channel, start_temperature_in_celsius)
        for channel in (self.water_temperature_at_end_of_step_channel,) + (
            self.water_temperature_at_end_of_step_without_circuit_channels
        ):
            stsv.set_output_value(channel, self.state.mean_water_temperature_in_celsius)

    def build(self, heat_exchanger_is_present: bool) -> None:
        """Build function.

        The function sets important constants an parameters for the calculations.
        """
        self.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius = (
            PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=lt.LoadTypes.WATER
            ).specific_heat_capacity_in_joule_per_kg_per_kelvin
        )
        self.specific_heat_capacity_of_water_in_watthour_per_kilogram_per_celsius = (
            PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=lt.LoadTypes.WATER
            ).specific_heat_capacity_in_watthour_per_kg_per_kelvin
        )
        self.density_water_at_40_degree_celsius_in_kg_per_liter = hydronics.Water.DENSITY_KG_PER_LITER

        # physical parameters of storage
        self.water_mass_in_storage_in_kg = (
            self.density_water_at_40_degree_celsius_in_kg_per_liter
            * concrete(self.waterstorageconfig.volume_heating_water_storage_in_liter)
        )
        self.heat_transfer_coefficient_in_watt_per_m2_per_kelvin = (
            self.config.heat_transfer_coefficient_in_watt_per_m2_per_kelvin
        )
        self.storage_surface_in_m2 = self.calculate_surface_area_of_storage(
            storage_volume_in_liter=concrete(self.waterstorageconfig.volume_heating_water_storage_in_liter),
        )
        #: The buffer's heat capacity ``C = M c``, in J/K: 170 kg of water hold 0.71 MJ/K.
        self.heat_capacity_in_joule_per_kelvin = SimpleHotWaterStorageConfig.heat_capacity_in_joule_per_kelvin_of(
            float(concrete(self.waterstorageconfig.volume_heating_water_storage_in_liter))
        )
        #: The buffer's standby loss coefficient ``UA`` to its surroundings, in W/K: 2 W/(m² K) over the 3.66 m² of a
        #: 500 l cylinder are 7.3 W/K.
        self.heat_loss_coefficient_in_watt_per_kelvin = (
            self.heat_transfer_coefficient_in_watt_per_m2_per_kelvin * self.storage_surface_in_m2
        )

        self.heat_exchanger_is_present = heat_exchanger_is_present
        # if heat exchanger is present, the heat is perfectly exchanged so the water output temperature corresponds to the mean temperature
        if self.heat_exchanger_is_present is True:
            (
                self.factor_for_water_storage_portion,
                self.factor_for_water_input_portion,
            ) = (1, 0)
        # if heat exchanger is not present, the water temperatures in the storage are more stratified
        # here a mixing factor is calcualted
        else:
            (
                self.factor_for_water_storage_portion,
                self.factor_for_water_input_portion,
            ) = self.calculate_mixing_factor_for_water_temperature_outputs()

    @staticmethod
    def get_cost_capex(
        config: SimpleHotWaterStorageConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:
        """Returns investment cost, CO2 emissions and lifetime.

        This legacy capex path prices the buffer as ``THERMAL_ENERGY_STORAGE``, while the
        lifecycle cost engine's adapter (``hisim/economics/adapter.py``) declares it
        ``SPACE_HEATING_STORAGE``, a class of its own so the existing-asset register can tell the
        buffer from the hot-water cylinder (renovisorissues #48). The two classes are priced alike;
        this path and the report goldens keep the old class so that no golden moves.
        """
        kpi_tag = KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING
        component_type = lt.ComponentType.THERMAL_ENERGY_STORAGE
        unit = lt.Units.LITER
        size_of_energy_system = concrete(config.volume_heating_water_storage_in_liter)

        capex_cost_data_class = CapexComputationHelperFunctions.compute_capex_costs_and_emissions(
        simulation_parameters=simulation_parameters,
        component_type=component_type,
        unit=unit,
        size_of_energy_system=size_of_energy_system,
        config=config,
        kpi_tag=kpi_tag
        )
        config = CapexComputationHelperFunctions.overwrite_config_values_with_new_capex_values(config=config, capex_cost_data_class=capex_cost_data_class)

        return capex_cost_data_class

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        # pylint: disable=unused-argument
        """Calculate OPEX costs, consisting of maintenance costs for hot water storage."""
        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=0,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=0,
            total_consumption_in_kwh=0,
            loadtype=lt.LoadTypes.ANY,
            kpi_tag=KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING,
        )

        return opex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        list_of_kpi_entries: List[KpiEntry] = []
        heat_loss_in_kilowatt_hour = self.standby_heat_loss_kpi_value_in_kilowatt_hour(all_outputs, postprocessing_results)
        if heat_loss_in_kilowatt_hour is not None:
            list_of_kpi_entries.append(
                KpiEntry(
                    name="Standby heat loss of Hot water storage",
                    unit="kWh",
                    value=heat_loss_in_kilowatt_hour,
                    tag=KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING,
                    description=self.component_name,
                )
            )
        return list_of_kpi_entries


@dataclass(frozen=True)
class ValveDraw:

    """What a thermostatic tap valve lets out of a tank for one hot-water demand.

    ``hot_water_kg_per_s`` is the tank water the valve lets out, which the same mass of mains water refills;
    ``unmet_fraction`` is the share of the demand's heat the valve cannot deliver because the tank is too cold. A
    value object, so the flow and the fraction cannot be swapped by position.
    """

    #: The tank water the valve lets out, in kg/s, between 0 and the demand.
    hot_water_kg_per_s: float
    #: The share of the demand's heat left unmet, dimensionless, between 0 and 1.
    unmet_fraction: float


@dataclass(frozen=True)
class TemperatureRange:

    """The range of the temperatures a node mixes over one step, in °C.

    A fully mixed node relaxes towards a weighted mean of its inflow and ambient temperatures, so its step mean and
    its end temperature never leave the range of those and its start temperature. The range brackets the hot-water
    tank's tap solve (:meth:`SimpleDHWStorage.solve_tank_step`). For example, a tank at 50 °C charged at 70 °C,
    refilled at 10 °C and losing heat to 20 °C surroundings mixes temperatures from 10 to 70 °C.
    """

    #: The lowest temperature the node mixes, in °C.
    low_c: float
    #: The highest temperature the node mixes, in °C.
    high_c: float

    @staticmethod
    def of_node(
        *, t0_c: float, inflows: Iterable[hydronics.Inflow], fixed_temperatures_c: Iterable[float]
    ) -> "TemperatureRange":
        """Return the range of a node's start temperature, its flowing inflows and fixed temperatures, in °C.

        An inflow without flow brings no water, so its temperature is left out. The fixed temperatures are those
        the node mixes whatever the flows are, such as its ambient temperature and a tap's mains refill.

        Args:
            t0_c: The node's start temperature, in °C.
            inflows: The streams entering the node.
            fixed_temperatures_c: Further temperatures the node mixes, in °C.

        Returns:
            The range from the lowest to the highest of these temperatures.
        """
        temperatures_c = [t0_c, *fixed_temperatures_c] + [
            inflow.temperature_c for inflow in inflows if inflow.mass_flow_kg_per_s > 0.0
        ]
        return TemperatureRange(low_c=min(temperatures_c), high_c=max(temperatures_c))


@unique
class IllinoisSide(Enum):
    """Which end of the bracket the Illinois method moved last, or none yet.

    The Illinois variant of regula falsi halves the residual kept at one end of the bracket when the other end
    moved twice in a row, which keeps a convex residual from stalling the method at one end
    (:meth:`SimpleDHWStorage.solve_bracketed_fixed_point`).
    """

    #: No end has moved yet.
    NONE = "none"
    #: The low end moved last.
    LOW = "low"
    #: The high end moved last.
    HIGH = "high"


@dataclass(frozen=True)
class DhwTankStep:

    """One step of the hot-water tank: the node step, the hot water its tap valve let out, and the unmet share.

    ``node`` is the :class:`hisim.hydronics.NodeStep` of the tank with every inflow it had over the step: the supply
    of each charging circuit, in the order the tank lists them, and last the mains water that refilled the tank for
    the hot water the tap valve let out. ``hot_water_mass_flow_in_kg_per_second`` is that hot water, ``m_hot``, and
    ``unmet_fraction`` the share of the household's hot-water heat demand the tank could not cover, ``0`` while the
    step mean is above the tap temperature (:meth:`SimpleDHWStorage.mixing_valve_draw`).
    """

    #: The tank's node step, the mains refill as its last inflow.
    node: hydronics.NodeStep
    #: The tank water the tap valve let out, in kg/s.
    hot_water_mass_flow_in_kg_per_second: float
    #: The share of the hot-water heat demand left unmet, dimensionless, from 0 to 1.
    unmet_fraction: float


@dataclass(frozen=True)
class DhwTankProperties:

    """The constants of a hot-water tank that one tank step computes with.

    A value object built once from the configuration, so the tank step is a pure function of its start temperature,
    its inflows, the demand, the temperature of its surroundings and these properties. For example, the 250 l preset
    tank holds 248 kg, has a heat capacity of 1.04 MJ/K and loses 0.83 W/K to its surroundings. The temperature of the
    surroundings is not one of them: it is an input of the step, which follows the tank's installation location.
    """

    #: The tank's heat capacity ``C = M c``, in J/K.
    heat_capacity_in_joule_per_kelvin: float
    #: The tank's loss coefficient ``UA`` to its surroundings, in W/K.
    loss_coefficient_in_watt_per_kelvin: float
    #: The temperature the household asks its warm water at, in °C.
    tap_temperature_in_celsius: float
    #: The temperature of the mains water that refills the tank, in °C.
    mains_water_temperature_in_celsius: float
    #: The step length, in s.
    seconds_per_timestep: float

    def __post_init__(self) -> None:
        """Refuse a heat capacity, loss coefficient or step length that the tank's node step cannot integrate with.

        The node step (:meth:`hisim.hydronics.MixedNode.step`) runs on every pass and does not check these values,
        which are constant over the run, so they are checked here, once, when the tank is built.

        Raises:
            NegativeHeatLossCoefficientError: If the loss coefficient is negative.
            NonPositiveTimestepError: If the step length is not positive.
            NonPositiveHeatCapacityError: If the heat capacity is not positive.
        """
        hydronics.MixedNode.check_constants(
            ua_w_per_k=self.loss_coefficient_in_watt_per_kelvin,
            dt_s=self.seconds_per_timestep,
            heat_capacity_j_per_k=self.heat_capacity_in_joule_per_kelvin,
        )


@dataclass(frozen=True)
class DhwTankState:

    """The state of the hot-water tank between steps: its temperature at the start of the step.

    A fully mixed tank has one temperature; the step's end temperature becomes the next step's start temperature.
    Frozen, so saving and restoring copy it whole.
    """

    #: The tank's temperature at the start of the step, ``T0``, in °C.
    temperature_at_start_of_step_in_celsius: float


class SimpleDHWStorage(SimpleWaterStorage):

    """The domestic-hot-water tank: a fully mixed node with one or two charging circuits and a tap.

    A node is a component that holds water and integrates its temperature over the step
    (:class:`hisim.hydronics.MixedNode`): with its start temperature ``T0``, the supply temperature and mass flow of
    each charging circuit, the cold mains water that refills what the tap takes and the standby loss to its
    surroundings, it computes in closed form the step mean ``T̄`` and the end temperature ``T_end``. Example: a 248 kg tank at
    ``T0 = 50 °C`` charged for 900 s by a boiler at 0.2 kg/s and 70 °C ends at 60.3 °C, with ``T̄ = 55.8 °C``.

    The tank publishes ``T̄`` as the return temperature of every charging circuit
    (``StepMeanWaterTemperatureToHeatGeneratorInCelsius`` and
    ``StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius``), so the heat each circuit brings,
    ``m c (T_sup - T̄) dt``, is the same number for the generator and for the tank, and the tank's balance
    ``sum of circuits - tap - loss = C (T_end - T0)`` closes on every step. ``T0`` is published as
    ``WaterTemperatureAtStartOfStepInCelsius``: generator controllers decide on it, a value that stays constant while
    the step iterates. ``T_end`` is ``WaterTemperatureAtEndOfStepInCelsius``, the next step's ``T0``.

    The step mean depends on the supplies the generators send back in answer to it, so it is a fixed point the
    simulator iterates to; the tank computes it from its inputs and its saved state only.

    The tap is a thermostatic mixing valve (:meth:`SimpleDHWStorage.mixing_valve_draw`): the household asks for
    ``m_d`` of warm water at ``T_warm`` (40 °C); above it the valve lets out only ``m_hot = m_d (T_warm - T_cold) /
    (T̄ - T_cold)`` of tank water, and the same mass of mains water at ``T_cold`` (10 °C) refills the tank. Because
    ``m_hot`` depends on ``T̄``, the tank solves the valve on its own step mean inside one call
    (:meth:`solve_tank_step`), so the heat drawn equals the demand exactly while ``T̄ > T_warm``. Below ``T_warm`` all
    of ``m_d`` leaves unmixed and the shortfall is ``ThermalEnergyUnmetDHWInWattHour``.

    In the energy balance (complete Sankey spec §5.1, hydronic stage E) the tank tags each charging coil's circuit as
    a fluid loop (:class:`~hisim.energy_port.FluidLoop`) its generator supplies, the heat drawn at the taps (``PRODUCTION``, to the boundary node
    "hot water drawn at the taps": the occupancy reads nothing, so it cannot take it in), its standby loss and the
    change of the heat it holds (``STORED_CHANGE``). The unmet hot water is no flow, since it was never delivered, and
    has no port.

    The standby loss is ``UA (T̄ - T_amb)``, with ``T_amb`` the temperature of the tank's surroundings, which it
    publishes as :attr:`SurroundingTemperatureInCelsius`: of its three temperature inputs, the one its installation
    location picks, the building's start-of-step air temperature in the heated zone, the building's unheated cellar in
    an unheated space, the weather's outside temperature outdoors. The loss goes on one of two fixed outputs:
    :attr:`HeatToHeatedZoneInWatt`, room heat the building takes in (``PRODUCTION`` of ``ROOM_HEAT``), in the heated
    zone, and :attr:`HeatLossInWatt`, a ``LOSS`` that leaves the house, elsewhere; the other is 0 in every step.
    """

    cost_relevance = CostRelevance.PRICED

    #: The tank's temperature before its first step, in °C: a tank at half its usable charge. Below the 40 °C the
    #: household draws its warm water at (``HouseholdWarmWaterDemandConfig.ww_temperature_demand`` minus
    #: ``temperature_difference_hot``) the tank's water is no longer usable, and at the 60 °C warm-water aim the
    #: boiler's, the district heating's, the electric heating's and the heat pump's controllers charge it to it is
    #: full; 50 °C lies halfway between, so a run starts neither on a full tank nor on one that cannot serve the first
    #: draw. A solar collector may heat the tank further, up to its 80 °C maximum; that charge is not counted here.
    INITIAL_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 50.0

    #: The tap valve's local solve stops when the step mean it assumed and the one it got differ by at most this.
    TAP_SOLVE_TOLERANCE_IN_KELVIN: ClassVar[float] = 1e-10

    #: The most evaluations the tap valve's local solve may take before it fails the run.
    TAP_SOLVE_MAXIMUM_ITERATIONS: ClassVar[int] = 200

    # Input
    # A hot water storage can be used also with more than one heat generator. In this case you need to add a new input and output.
    WaterTemperatureFromHeatGenerator = "WaterTemperatureFromHeatGenerator"
    WaterMassFlowRateFromHeatGenerator = "WaterMassFlowRateFromHeatGenerator"
    WaterTemperatureFromSecondaryHeatGenerator = "WaterTemperatureFromSecondaryHeatGenerator"
    WaterMassFlowRateFromSecondaryHeatGenerator = "WaterMassFlowRateFromSecondaryHeatGenerator"
    WaterConsumption = "WaterConsumption"

    # Output
    #: The tank's step mean, the return temperature of the primary charging circuit.
    StepMeanWaterTemperatureToHeatGeneratorInCelsius = "StepMeanWaterTemperatureToHeatGeneratorInCelsius"
    #: The tank's step mean, the return temperature of the secondary charging circuit.
    StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius = (
        "StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius"
    )
    WaterTemperatureFromHeatGeneratorOutput = "WaterTemperatureFromHeatGenerator"
    WaterTemperatureFromSecondaryHeatGeneratorOutput = "WaterTemperatureFromSecondaryHeatGenerator"
    #: The tank's temperature at the start of the step, the sensor value its generators' controllers decide on.
    WaterTemperatureAtStartOfStepInCelsius = "WaterTemperatureAtStartOfStepInCelsius"
    WaterTemperatureAtEndOfStepInCelsius = "WaterTemperatureAtEndOfStepInCelsius"
    StandbyTemperatureLoss = "StandbyTemperatureLoss"
    ThermalEnergyInStorage = "ThermalEnergyInStorage"
    ThermalEnergyFromHeatGenerator = "ThermalEnergyFromHeatGenerator"
    ThermalEnergyFromSecondaryHeatGenerator = "ThermalEnergyFromSecondaryHeatGenerator"
    ThermalEnergyConsumptionDHW = "ThermalEnergyConsumptionDHW"
    ThermalEnergyUnmetDHWInWattHour = "ThermalEnergyUnmetDHWInWattHour"
    ThermalEnergyIncreaseInStorage = "ThermalEnergyIncreaseInStorage"
    ThermalPowerConsumptionDHW = "ThermalPowerConsumptionDHW"
    ThermalPowerFromHeatGenerator = "ThermalPowerFromHeatGenerator"
    ThermalPowerFromSecondaryHeatGenerator = "ThermalPowerFromSecondaryHeatGenerator"
    WaterMassFlowRateOfDHW = "WaterMassFlowRateOfDHW"
    HotWaterMassFlowRateFromStorageInKgPerSecond = "HotWaterMassFlowRateFromStorageInKgPerSecond"
    #: The flow of each charging coil, in kg/s, passed back to the generator that pumps it, unchanged.
    WaterMassFlowRateToHeatGenerator = "WaterMassFlowRateToHeatGenerator"
    WaterMassFlowRateToSecondaryHeatGenerator = "WaterMassFlowRateToSecondaryHeatGenerator"

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: SimpleDHWStorageConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct all the neccessary attributes."""
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        # =================================================================================================================================
        # Initialization of variables
        self.seconds_per_timestep = my_simulation_parameters.seconds_per_timestep
        self.waterstorageconfig = config

        self.build()

        self.state = DhwTankState(temperature_at_start_of_step_in_celsius=self.INITIAL_TEMPERATURE_IN_CELSIUS)
        self.previous_state = DhwTankState(temperature_at_start_of_step_in_celsius=self.INITIAL_TEMPERATURE_IN_CELSIUS)

        # =================================================================================================================================
        # Input channels

        self.water_consumption_channel: ComponentInput = self.add_input(
            self.component_name,
            self.WaterConsumption,
            lt.LoadTypes.WARM_WATER,
            lt.Units.LITER,
            True,
        )
        #: Where the tank stands, which decides the temperature it loses its standby heat to and where that heat goes.
        self.installation_location: lt.InstallationLocation = concrete(self.waterstorageconfig.installation_location)
        self.surrounding_temperature_channel: ComponentInput = self.add_surrounding_temperature_inputs(
            self.installation_location
        )
        # Each charging coil is a water loop with its own return (owner decision of 2026-10-21 on
        # hisim-dhw-tank-one-return-7kq2): the primary generator reads the first of the two step-mean outputs, the
        # secondary one (the solar coil) the second. The two are equal while the tank is fully mixed; a stratified
        # tank may give the lower coil a colder return. Each coil's generator supplies and pumps its loop, and no
        # loop cools the tank. A coil whose flow input is not connected moves no water, and the balance leaves it out.
        self.generator_loop, self.secondary_generator_loop = (
            FluidLoop(
                name,
                carrier=lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT,
                fluid=LoopFluid.WATER,
                supplies=False,
                may_cool=False,
                pumps=False,
            )
            for name in ("generator", "secondary_generator")
        )
        self.water_temperature_heat_generator_input_channel: ComponentInput = self.add_input(
            self.component_name,
            self.WaterTemperatureFromHeatGenerator,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
            fluid_loop=self.generator_loop.temperature_in,
        )
        self.water_mass_flow_rate_heat_generator_input_channel: ComponentInput = self.add_input(
            self.component_name,
            self.WaterMassFlowRateFromHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            True,
            fluid_loop=self.generator_loop.flow_in,
        )
        # A cylinder charged only through its solar coil, the secondary one, leaves its primary coil open: the
        # circuit then moves no water and the balance leaves it out (hisim-dhw-tank-one-return-7kq2).
        for primary_coil_input in (
            self.water_temperature_heat_generator_input_channel,
            self.water_mass_flow_rate_heat_generator_input_channel,
        ):
            primary_coil_input.allow_unconnected_mandatory = True

        self.water_temperature_secondary_heat_generator_input_channel: ComponentInput = self.add_input(
            self.component_name,
            self.WaterTemperatureFromSecondaryHeatGenerator,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
            fluid_loop=self.secondary_generator_loop.temperature_in,
        )
        self.water_mass_flow_rate_secondary_heat_generator_input_channel: ComponentInput = self.add_input(
            self.component_name,
            self.WaterMassFlowRateFromSecondaryHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            False,
            fluid_loop=self.secondary_generator_loop.flow_in,
        )

        # Output channels

        self.water_temperature_to_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.StepMeanWaterTemperatureToHeatGeneratorInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The tank's step mean temperature T̄, the return temperature of the primary charging circuit: the "
                "mean of the tank temperature over the step, which makes m c (T_sup - T̄) the heat the circuit brings."
            ),
            fluid_loop=self.generator_loop.temperature_out,
        )

        self.water_temperature_secondary_heat_generator_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The tank's step mean temperature T̄, the return temperature of the secondary charging circuit."
            ),
            fluid_loop=self.secondary_generator_loop.temperature_out,
        )
        # The fourth channel of each coil's loop: the flow passed back to its generator unchanged.
        self.water_mass_flow_rate_to_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The primary charging circuit's flow, kg/s, passed back to its generator unchanged: the tank pumps "
                "nothing."
            ),
            fluid_loop=self.generator_loop.flow_out,
        )
        self.water_mass_flow_rate_to_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToSecondaryHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The secondary charging circuit's flow, kg/s, passed back to its generator unchanged: the tank pumps "
                "nothing."
            ),
            fluid_loop=self.secondary_generator_loop.flow_out,
        )

        self.water_temperature_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureFromHeatGeneratorOutput,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="Supply temperature [°C] of the primary charging circuit, as the tank received it.",
        )

        self.water_temperature_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureFromSecondaryHeatGeneratorOutput,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="Water temperature [°C] from secondary DHW heat generator",
        )

        self.water_temperature_at_start_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The tank's temperature at the start of the step, T0, the end temperature of the step before. "
                "Generator controllers decide on it, since it does not change while the step iterates."
            ),
        )

        self.water_temperature_at_end_of_step_in_celsius_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtEndOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The tank's temperature at the end of the step, T_end: the next step's T0.",
        )

        self.temperature_loss_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.StandbyTemperatureLoss,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The standby heat loss of the step divided by the tank's heat capacity, in kelvin.",
        )

        self.thermal_energy_in_storage_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyInStorage,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The heat the tank holds at the end of the step, counted from 0 °C: C T_end.",
            aggregation=lt.OutputAggregation.MEAN,
        )
        self.thermal_energy_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The heat the primary charging circuit brought over the step, m c (T_sup - T̄) dt.",
            postprocessing_flag=[lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.thermal_energy_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The heat the secondary charging circuit brought over the step, m c (T_sup - T̄) dt.",
            postprocessing_flag=[lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.thermal_energy_dhw_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyConsumptionDHW,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=(
                "The heat the tap drew over the step, positive: m_hot c (T̄ - T_cold) dt. It equals the household's "
                "hot-water demand while T̄ is above the tap temperature, and falls short of it below."
            ),
            postprocessing_flag=[lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.thermal_energy_unmet_dhw_in_watt_hour_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyUnmetDHWInWattHour,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=(
                "The hot-water heat demand of the step the tank could not cover: with T̄ at or below the tap "
                "temperature the mixing valve passes tank water only, m_d c (T_warm - T̄) dt; zero above it."
            ),
        )

        self.thermal_energy_increase_in_storage_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyIncreaseInStorage,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The change of the heat the tank holds over the step, C (T_end - T0).",
            energy_port=EnergyPort(lt.EnergyRole.STORED_CHANGE, lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT),
        )

        (
            self.surrounding_temperature_output_channel,
            self.heat_to_heated_zone_channel,
            self.heat_loss_channel,
        ) = self.add_surroundings_outputs(lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT, "hot-water tank")

        self.thermal_power_dhw_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerConsumptionDHW,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The heat flow the tap drew over the step, m_hot c (T̄ - T_cold), positive.",
            energy_port=EnergyPort(
                lt.EnergyRole.PRODUCTION,
                lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT,
                environment=lt.EnvironmentNode.HOT_WATER_USE,
            ),
        )

        self.thermal_power_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerFromHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The heat flow of the primary charging circuit, m c (T_sup - T̄).",
        )
        self.thermal_power_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The heat flow of the secondary charging circuit, m c (T_sup - T̄).",
        )
        self.water_mass_flow_rate_dhw_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateOfDHW,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description="The warm water the household asks for at the tap temperature, m_d.",
        )
        self.hot_water_mass_flow_rate_from_storage_in_kg_per_second_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.HotWaterMassFlowRateFromStorageInKgPerSecond,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The tank water the tap valve lets out, m_hot, refilled by the same mass of mains water: m_d "
                "(T_warm - T_cold) / (T̄ - T_cold) above the tap temperature, all of m_d at or below it."
            ),
        )

        self.add_default_connections(self.get_default_connections_from_more_advanced_heat_pump())
        self.add_default_connections(self.get_default_connections_from_generic_dhw_boiler())
        self.add_default_connections(self.get_default_connections_from_district_heating())
        self.add_default_connections(self.get_default_connections_from_utsp())
        self.add_default_connections(self.get_default_connections_from_solar_thermal_system())
        self.add_default_connections(self.get_default_connections_from_electric_heating())

    def get_default_connections_from_more_advanced_heat_pump(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get advanced het pump default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.more_advanced_heat_pump.heat_pump"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "MoreAdvancedHeatPumpHPLib")
        connections = []
        hp_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterTemperatureFromHeatGenerator,
                hp_classname,
                component_class.TemperatureOutputDHW,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator,
                hp_classname,
                component_class.MassFlowOutputDHW,
            )
        )
        return connections

    def get_default_connections_from_utsp(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get advanced het pump default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.loadprofilegenerator_utsp_connector"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "UtspLpgConnector")
        connections = []
        utsp_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterConsumption,
                utsp_classname,
                component_class.WaterConsumption,
            )
        )
        return connections

    def get_default_connections_from_generic_dhw_boiler(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get generic dhw boiler default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.generic_boiler"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "GenericBoiler")
        connections = []
        dhw_boiler_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterTemperatureFromHeatGenerator,
                dhw_boiler_classname,
                component_class.WaterOutputTemperatureDhw,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator,
                dhw_boiler_classname,
                component_class.WaterOutputMassFlowDhw,
            )
        )
        return connections

    def get_default_connections_from_solar_thermal_system(
        self,
    ) -> List[cp.ComponentConnection]:
        """Return the default connections from the solar thermal collector: its supply and flow into the secondary coil.

        The collector is the tank's secondary generator, the lower solar coil of a bivalent cylinder, and reads the
        secondary coil's return (:class:`hisim.components.solar_thermal_system.SolarThermalSystem`'s defaults); the
        primary coil is left to the space-heating generator, whose defaults wire it.

        Returns:
            The connection list.
        """

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.solar_thermal_system"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "SolarThermalSystem")
        connections = []
        solar_thermal_system_classname = component_class.get_classname()
        # the collector charges the tank's secondary coil, the lower solar coil of a bivalent cylinder; the primary
        # coil is the space-heating generator's (owner decision of 2026-10-21, hisim-dhw-tank-one-return-7kq2)
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterTemperatureFromSecondaryHeatGenerator,
                solar_thermal_system_classname,
                component_class.WaterTemperatureOutput,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterMassFlowRateFromSecondaryHeatGenerator,
                solar_thermal_system_classname,
                component_class.WaterMassFlowOutput,
            )
        )
        return connections

    def get_default_connections_from_district_heating(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get dhw district heating default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.generic_district_heating"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "DistrictHeating")
        connections = []
        component_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterTemperatureFromHeatGenerator,
                component_classname,
                component_class.WaterOutputDhwTemperature,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator,
                component_classname,
                component_class.WaterOutputDhwMassFlowRate,
            )
        )
        return connections

    def get_default_connections_from_electric_heating(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get dhw electric heating default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.generic_electric_heating"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "ElectricHeating")
        connections = []
        component_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterTemperatureFromHeatGenerator,
                component_classname,
                component_class.WaterOutputDhwTemperature,
            )
        )
        connections.append(
            cp.ComponentConnection(
                SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator,
                component_classname,
                component_class.WaterOutputDhwMassFlowRate,
            )
        )
        return connections

    def build(
        self,
    ) -> None:
        """Set the tank's constants: tap temperatures, water mass, heat capacity and loss coefficient.

        The heat capacity is ``C = M c`` with ``M`` the volume times 0.992 kg/l and ``c`` the hydronics library's
        4180 J/(kg K); the loss coefficient is ``UA``, the configured heat transfer coefficient times the surface of a
        cylinder four radii high. For example, the 250 l preset tank holds 248 kg, ``C = 1.04 MJ/K``, and loses
        ``UA = 0.83 W/K`` to its surroundings.

        Raises:
            ValueError: If the tank holds no water (a volume of zero or less).
        """
        volume_in_liter = concrete(self.waterstorageconfig.volume_heating_water_storage_in_liter)
        self.water_mass_in_storage_in_kg = hydronics.Water.DENSITY_KG_PER_LITER * volume_in_liter
        self.refuse_a_tank_without_water(
            water_mass_in_kg=self.water_mass_in_storage_in_kg, component_name=self.component_name
        )
        storage_surface_in_m2 = self.calculate_surface_area_of_storage(storage_volume_in_liter=volume_in_liter)
        warm_water_demand = HouseholdWarmWaterDemandConfig
        self.tank = DhwTankProperties(
            heat_capacity_in_joule_per_kelvin=self.water_mass_in_storage_in_kg * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K,
            loss_coefficient_in_watt_per_kelvin=(
                self.waterstorageconfig.heat_transfer_coefficient_in_watt_per_m2_per_kelvin * storage_surface_in_m2
            ),
            tap_temperature_in_celsius=(
                warm_water_demand.ww_temperature_demand - warm_water_demand.temperature_difference_hot
            ),
            mains_water_temperature_in_celsius=warm_water_demand.freshwater_temperature,
            seconds_per_timestep=self.seconds_per_timestep,
        )

    @staticmethod
    def refuse_a_tank_without_water(*, water_mass_in_kg: float, component_name: str) -> None:
        """Refuse a hot-water tank that holds no water, naming the configuration field to correct.

        A fully mixed tank divides by its heat capacity ``M c`` on every step, so a tank of zero or negative volume
        is refused when it is built rather than on its first step. For example,
        ``volume_heating_water_storage_in_liter = 0`` fails here.

        Args:
            water_mass_in_kg: The water the tank holds, in kg.
            component_name: The tank's name, for the message.

        Raises:
            ValueError: If ``water_mass_in_kg`` is zero or negative.
        """
        if water_mass_in_kg <= 0:
            raise ValueError(
                f"The DHW water storage {component_name} holds {water_mass_in_kg} kg of water; "
                "a water storage needs a positive volume_heating_water_storage_in_liter."
            )

    def i_prepare_simulation(self) -> None:
        """Refuse a secondary charging coil that is wired by half, before the first step.

        The tank books its secondary coil, such as a solar collector's circuit, from two optional inputs, the coil's
        mass flow and its supply temperature. A tank without a secondary coil wires neither; one wired without the
        other loses or invents heat, so it is refused here (:meth:`SimpleWaterStorage.refuse_a_coil_wired_by_half`).
        For example, a solar collector's supply temperature wired to ``WaterTemperatureFromSecondaryHeatGenerator``
        without its mass flow is refused.

        Raises:
            CoilWiredByHalfError: If only one of the secondary coil's two inputs is wired.
        """
        self.refuse_a_coil_wired_by_half(
            component_name=self.component_name,
            mass_flow_input=self.water_mass_flow_rate_secondary_heat_generator_input_channel,
            temperature_input=self.water_temperature_secondary_heat_generator_input_channel,
        )

    def write_to_report(self) -> List[str]:
        """Write a report."""
        return self.waterstorageconfig.get_string_dict()

    def i_save_state(self) -> None:
        """Save the tank's state at the start of a step, a whole copy."""
        self.previous_state = DhwTankState(
            temperature_at_start_of_step_in_celsius=self.state.temperature_at_start_of_step_in_celsius
        )

    def i_restore_state(self) -> None:
        """Restore the tank's state at the start of the step, a whole copy."""
        self.state = DhwTankState(
            temperature_at_start_of_step_in_celsius=self.previous_state.temperature_at_start_of_step_in_celsius
        )

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Check the converged end temperature of the step, the next step's start temperature."""
        self.check_converged_mean_water_temperature(
            self.state.temperature_at_start_of_step_in_celsius, "DHW water storage"
        )

    @staticmethod
    def mixing_valve_draw(*, t_tank_c: float, t_warm_c: float, t_cold_c: float, demand_kg_per_s: float) -> ValveDraw:
        """Return the hot water a thermostatic tap valve draws from a tank, and the share of the demand left unmet.

        The household asks for ``demand_kg_per_s`` of warm water at ``t_warm_c``; the valve blends tank water with
        mains water at ``t_cold_c``, which also refills the tank with the mass drawn.

        * ``T > T_warm``: ``m_hot = m_d (T_warm - T_cold) / (T - T_cold)``, nothing unmet; the heat drawn
          ``m_hot c (T - T_cold)`` equals the demand's ``m_d c (T_warm - T_cold)``.
        * ``T_cold < T <= T_warm``: all of ``m_d`` passes unmixed; the unmet fraction is
          ``(T_warm - T) / (T_warm - T_cold)``, so the two branches meet at ``T = T_warm``.
        * ``T <= T_cold``: nothing is drawn and the unmet fraction is 1.

        For example, 0.05 kg/s at 40 °C from a 55 °C tank refilled at 10 °C lets out 0.0333 kg/s of tank water. The
        unmet fraction is a property of the temperatures; with no demand it multiplies a zero heat. Because the hot
        water the valve lets out depends on the tank's step mean, the tank solves the valve on its own step mean
        (:meth:`solve_tank_step`).

        Args:
            t_tank_c: The tank temperature the valve sees, in °C.
            t_warm_c: The temperature the household asks for, in °C.
            t_cold_c: The mains water temperature, in °C, below ``t_warm_c``.
            demand_kg_per_s: The warm water the household asks for, in kg/s, at least 0.

        Returns:
            The hot water let out and the unmet fraction.

        Raises:
            ValveTemperatureOrderError: If ``t_warm_c <= t_cold_c``.
            NegativeDemandError: If ``demand_kg_per_s`` is negative.
        """
        if t_warm_c <= t_cold_c:
            raise ValveTemperatureOrderError(
                f"A mixing valve's warm temperature must be above its cold one, got t_warm_c={t_warm_c!r}, "
                f"t_cold_c={t_cold_c!r}."
            )
        if demand_kg_per_s < 0.0:
            raise NegativeDemandError(f"demand_kg_per_s must be >= 0, got {demand_kg_per_s!r}.")
        span = t_warm_c - t_cold_c
        if t_tank_c > t_warm_c:
            return ValveDraw(hot_water_kg_per_s=demand_kg_per_s * span / (t_tank_c - t_cold_c), unmet_fraction=0.0)
        if t_tank_c > t_cold_c:
            return ValveDraw(hot_water_kg_per_s=demand_kg_per_s, unmet_fraction=(t_warm_c - t_tank_c) / span)
        return ValveDraw(hot_water_kg_per_s=0.0, unmet_fraction=1.0)

    @staticmethod
    def solve_bracketed_fixed_point(
        *,
        evaluate: Callable[[float], SolveResultT],
        image_c: Callable[[SolveResultT], float],
        low_c: float,
        high_c: float,
        tolerance_k: float,
        maximum_evaluations: int,
    ) -> SolveResultT:
        """Return the evaluation at the fixed point ``x = g(x)`` of a temperature map inside a bracket.

        ``evaluate(x)`` computes a result for an assumed temperature ``x``, and ``image_c(result)`` is ``g(x)``, the
        temperature that result implies. The bracket must hold the fixed point: ``g`` maps it into itself, so
        ``g(low) - low >= 0 >= g(high) - high``. The method is the Illinois variant of regula falsi on the residual
        ``g(x) - x``; it needs no start value from an earlier iteration and returns the evaluation whose residual is at
        most ``tolerance_k``, or whose bracket has shrunk below it. For example, the tank's step mean depends on the hot
        water its tap valve lets out, which depends on that step mean; :meth:`solve_tank_step` solves it this way within
        a few evaluations.

        Args:
            evaluate: The computation at an assumed temperature in °C.
            image_c: The temperature an evaluation implies, in °C.
            low_c: The low end of the bracket, in °C.
            high_c: The high end of the bracket, in °C, at least ``low_c``.
            tolerance_k: The largest residual accepted, in K.
            maximum_evaluations: The most evaluations inside the bracket before the solve fails.

        Returns:
            The evaluation at the fixed point.

        Raises:
            FixedPointNotFoundError: If the solve has not converged within ``maximum_evaluations`` evaluations.
        """
        low_result, high_result = evaluate(low_c), evaluate(high_c)
        low_residual_k = image_c(low_result) - low_c
        high_residual_k = image_c(high_result) - high_c
        if low_residual_k <= tolerance_k:
            return low_result
        if high_residual_k >= -tolerance_k:
            return high_result
        moved_last = IllinoisSide.NONE
        for _ in range(maximum_evaluations):
            assumed_c = (low_c * high_residual_k - high_c * low_residual_k) / (high_residual_k - low_residual_k)
            candidate = evaluate(assumed_c)
            residual_k = image_c(candidate) - assumed_c
            if abs(residual_k) <= tolerance_k or high_c - low_c <= tolerance_k:
                return candidate
            if residual_k > 0.0:
                low_c, low_residual_k = assumed_c, residual_k
                if moved_last == IllinoisSide.LOW:
                    high_residual_k /= 2.0
                moved_last = IllinoisSide.LOW
            else:
                high_c, high_residual_k = assumed_c, residual_k
                if moved_last == IllinoisSide.HIGH:
                    low_residual_k /= 2.0
                moved_last = IllinoisSide.HIGH
        raise FixedPointNotFoundError(
            f"The fixed point did not converge within {maximum_evaluations} evaluations (bracket {low_c} to {high_c} °C)."
        )

    @staticmethod
    def solve_tank_step(
        *,
        start_temperature_in_celsius: float,
        generator_inflows: Sequence[hydronics.Inflow],
        demand_in_kg_per_second: float,
        surrounding_temperature_in_celsius: float,
        tank: DhwTankProperties,
    ) -> DhwTankStep:
        """Return the tank's step with its charging circuits and its tap valve, solved on its own step mean.

        The tap valve lets out ``m_hot`` of tank water, which depends on the tank's step mean ``T̄``
        (:meth:`SimpleDHWStorage.mixing_valve_draw`), and ``T̄`` depends on ``m_hot`` through the node step
        (:meth:`hisim.hydronics.MixedNode.step`, with the mains refill as one more inflow at ``T_cold``). The fixed
        point is solved within the range of every temperature the tank mixes (:class:`TemperatureRange`),
        which brackets it (:meth:`solve_bracketed_fixed_point`), to
        :attr:`TAP_SOLVE_TOLERANCE_IN_KELVIN`. Without a demand the node step is evaluated once.

        Example: a 248 kg tank at 55 °C in 20 °C surroundings asked for 0.05 kg/s of 40 °C water over 900 s cools to
        a step mean of 52.2 °C and lets out 0.0355 kg/s, about 30 % less than the demand; the heat drawn,
        ``m_hot c (T̄ - 10) dt``, equals the demand ``0.05 c (40 - 10) dt`` to the tolerance.

        Args:
            start_temperature_in_celsius: The tank's temperature at the start of the step, in °C.
            generator_inflows: The supply of each charging circuit, in the order the tank books them.
            demand_in_kg_per_second: The warm water the household asks for at the tap temperature, in kg/s.
            surrounding_temperature_in_celsius: The temperature the tank loses its standby heat to, in °C.
            tank: The tank's constants.

        Returns:
            The node step with the refill as its last inflow, ``m_hot`` and the unmet share of the demand.

        Raises:
            FixedPointNotFoundError: If the solve has not converged after :attr:`TAP_SOLVE_MAXIMUM_ITERATIONS`
                evaluations.
        """

        fixed_inflows = generator_inflows if isinstance(generator_inflows, tuple) else tuple(generator_inflows)
        if demand_in_kg_per_second <= 0.0:
            node = hydronics.MixedNode.step(
                t0_c=start_temperature_in_celsius,
                inflows=fixed_inflows + (hydronics.Inflow(0.0, tank.mains_water_temperature_in_celsius),),
                ua_w_per_k=tank.loss_coefficient_in_watt_per_kelvin,
                t_amb_c=surrounding_temperature_in_celsius,
                dt_s=tank.seconds_per_timestep,
                heat_capacity_j_per_k=tank.heat_capacity_in_joule_per_kelvin,
            )
            return DhwTankStep(node, 0.0, 0.0)

        def tank_step_for(hot_water_in_kg_per_second: float, unmet_fraction: float) -> DhwTankStep:
            """Return the tank step with this hot water let out and refilled from the mains."""
            node = hydronics.MixedNode.step(
                t0_c=start_temperature_in_celsius,
                inflows=fixed_inflows
                + (hydronics.Inflow(hot_water_in_kg_per_second, tank.mains_water_temperature_in_celsius),),
                ua_w_per_k=tank.loss_coefficient_in_watt_per_kelvin,
                t_amb_c=surrounding_temperature_in_celsius,
                dt_s=tank.seconds_per_timestep,
                heat_capacity_j_per_k=tank.heat_capacity_in_joule_per_kelvin,
            )
            return DhwTankStep(node, hot_water_in_kg_per_second, unmet_fraction)

        def tank_step_at(assumed_mean_in_celsius: float) -> DhwTankStep:
            """Return the tank step when the tap valve answers an assumed step mean."""
            draw = SimpleDHWStorage.mixing_valve_draw(
                t_tank_c=assumed_mean_in_celsius,
                t_warm_c=tank.tap_temperature_in_celsius,
                t_cold_c=tank.mains_water_temperature_in_celsius,
                demand_kg_per_s=demand_in_kg_per_second,
            )
            return tank_step_for(draw.hot_water_kg_per_s, draw.unmet_fraction)

        mixed_range = TemperatureRange.of_node(
            t0_c=start_temperature_in_celsius,
            inflows=fixed_inflows,
            fixed_temperatures_c=(tank.mains_water_temperature_in_celsius, surrounding_temperature_in_celsius),
        )
        solved_step: DhwTankStep = SimpleDHWStorage.solve_bracketed_fixed_point(
            evaluate=tank_step_at,
            image_c=lambda step: step.node.t_mean_c,
            low_c=mixed_range.low_c,
            high_c=mixed_range.high_c,
            tolerance_k=SimpleDHWStorage.TAP_SOLVE_TOLERANCE_IN_KELVIN,
            maximum_evaluations=SimpleDHWStorage.TAP_SOLVE_MAXIMUM_ITERATIONS,
        )
        return solved_step

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Integrate the tank over the step, publish its step mean to its charging circuits and book every heat.

        Reads the supply temperature and mass flow of both charging circuits, the household's warm-water demand and
        the temperature of the tank's surroundings, solves the step with the tap valve (:meth:`solve_tank_step`) from the saved start temperature, and publishes
        the step mean ``T̄`` as both circuits' return temperature and every heat flow from the same node step, so
        the balance closes (:meth:`publish_tank_step`). The end temperature becomes the state the next step starts
        from. Each coil's flow leaves as it arrived, back to its generator: the tank moves no water.
        """
        primary_mass_flow_in_kg_per_second = stsv.get_input_value(
            self.water_mass_flow_rate_heat_generator_input_channel
        )
        secondary_mass_flow_in_kg_per_second = stsv.get_input_value(
            self.water_mass_flow_rate_secondary_heat_generator_input_channel
        )
        stsv.set_output_value(
            self.water_mass_flow_rate_to_heat_generator_channel,
            primary_mass_flow_in_kg_per_second,
        )
        stsv.set_output_value(
            self.water_mass_flow_rate_to_secondary_heat_generator_channel,
            secondary_mass_flow_in_kg_per_second,
        )
        demand_in_kg_per_second = (
            stsv.get_input_value(self.water_consumption_channel)
            * hydronics.Water.DENSITY_KG_PER_LITER
            / self.seconds_per_timestep
        )
        generator_inflows = (
            hydronics.Inflow(
                primary_mass_flow_in_kg_per_second,
                stsv.get_input_value(self.water_temperature_heat_generator_input_channel),
            ),
            hydronics.Inflow(
                secondary_mass_flow_in_kg_per_second,
                stsv.get_input_value(self.water_temperature_secondary_heat_generator_input_channel),
            ),
        )
        start_temperature_in_celsius = self.state.temperature_at_start_of_step_in_celsius
        tank_step = self.solve_tank_step(
            start_temperature_in_celsius=start_temperature_in_celsius,
            generator_inflows=generator_inflows,
            demand_in_kg_per_second=demand_in_kg_per_second,
            surrounding_temperature_in_celsius=stsv.get_input_value(self.surrounding_temperature_channel),
            tank=self.tank,
        )
        self.publish_tank_step(stsv, start_temperature_in_celsius, generator_inflows, demand_in_kg_per_second, tank_step)
        self.state = DhwTankState(temperature_at_start_of_step_in_celsius=tank_step.node.t_end_c)

    def publish_tank_step(
        self,
        stsv: SingleTimeStepValues,
        start_temperature_in_celsius: float,
        generator_inflows: Sequence[hydronics.Inflow],
        demand_in_kg_per_second: float,
        tank_step: DhwTankStep,
    ) -> None:
        """Publish the tank's temperatures and every heat of one step, all from the same node step.

        The circuits' heats are the node's inflow heats, the tap's the refill's heat with its sign turned, so that a
        heat the tap draws is positive; the unmet heat is the unmet share of the demand's heat. The demand's heat is
        ``m_d c (T_tap - T_mains) dt``, the heat that warms the demanded water from the mains to the tap temperature,
        computed as a circuit with the tap temperature as its supply and the mains temperature as its return.
        """
        node = tank_step.node
        heat_primary_in_joule, heat_secondary_in_joule, heat_refill_in_joule = node.heat_in_j_per_inflow
        heat_tap_in_joule = -heat_refill_in_joule
        dt_in_seconds = self.seconds_per_timestep
        joules_per_watt_hour = hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        heat_capacity_in_joule_per_kelvin = self.tank.heat_capacity_in_joule_per_kelvin
        demand_heat_in_joule = (
            hydronics.circuit_power_w(
                mass_flow_kg_per_s=demand_in_kg_per_second,
                t_supply_c=self.tank.tap_temperature_in_celsius,
                t_return_c=self.tank.mains_water_temperature_in_celsius,
            )
            * dt_in_seconds
        )
        primary, secondary = generator_inflows

        set_output_value = stsv.set_output_value
        set_output_value(self.water_temperature_to_heat_generator_channel, node.t_mean_c)
        set_output_value(self.water_temperature_secondary_heat_generator_output_channel, node.t_mean_c)
        set_output_value(self.water_temperature_from_heat_generator_channel, primary.temperature_c)
        set_output_value(self.water_temperature_from_secondary_heat_generator_channel, secondary.temperature_c)
        set_output_value(self.water_temperature_at_start_of_step_channel, start_temperature_in_celsius)
        set_output_value(self.water_temperature_at_end_of_step_in_celsius_channel, node.t_end_c)
        set_output_value(self.temperature_loss_channel, node.loss_j / heat_capacity_in_joule_per_kelvin)
        set_output_value(
            self.thermal_energy_in_storage_channel, heat_capacity_in_joule_per_kelvin * node.t_end_c / joules_per_watt_hour
        )
        set_output_value(self.thermal_energy_from_heat_generator_channel, heat_primary_in_joule / joules_per_watt_hour)
        set_output_value(
            self.thermal_energy_from_secondary_heat_generator_channel, heat_secondary_in_joule / joules_per_watt_hour
        )
        set_output_value(self.thermal_energy_dhw_channel, heat_tap_in_joule / joules_per_watt_hour)
        set_output_value(
            self.thermal_energy_unmet_dhw_in_watt_hour_channel,
            tank_step.unmet_fraction * demand_heat_in_joule / joules_per_watt_hour,
        )
        set_output_value(
            self.thermal_energy_increase_in_storage_channel,
            heat_capacity_in_joule_per_kelvin * (node.t_end_c - start_temperature_in_celsius) / joules_per_watt_hour,
        )
        self.publish_surroundings(
            stsv,
            self.installation_location,
            stsv.get_input_value(self.surrounding_temperature_channel),
            node.loss_j / dt_in_seconds,
        )
        set_output_value(self.thermal_power_dhw_channel, heat_tap_in_joule / dt_in_seconds)
        set_output_value(self.thermal_power_from_heat_generator_channel, heat_primary_in_joule / dt_in_seconds)
        set_output_value(
            self.thermal_power_from_secondary_heat_generator_channel, heat_secondary_in_joule / dt_in_seconds
        )
        set_output_value(self.water_mass_flow_rate_dhw_output_channel, demand_in_kg_per_second)
        set_output_value(
            self.hot_water_mass_flow_rate_from_storage_in_kg_per_second_channel,
            tank_step.hot_water_mass_flow_in_kg_per_second,
        )

    @staticmethod
    def get_cost_capex(
        config: SimpleDHWStorageConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:
        """Returns investment cost, CO2 emissions and lifetime.

        This legacy capex path prices the cylinder as ``THERMAL_ENERGY_STORAGE``, while the
        lifecycle cost engine's adapter (``hisim/economics/adapter.py``) declares it
        ``DOMESTIC_HOT_WATER_STORAGE``, a class of its own so the existing-asset register can tell
        the cylinder from the space-heating buffer (renovisorissues #48). The two classes are priced
        alike; this path and the report goldens keep the old class so that no golden moves.
        """
        kpi_tag = KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER
        component_type = lt.ComponentType.THERMAL_ENERGY_STORAGE
        unit = lt.Units.LITER
        size_of_energy_system = concrete(config.volume_heating_water_storage_in_liter)

        capex_cost_data_class = CapexComputationHelperFunctions.compute_capex_costs_and_emissions(
        simulation_parameters=simulation_parameters,
        component_type=component_type,
        unit=unit,
        size_of_energy_system=size_of_energy_system,
        config=config,
        kpi_tag=kpi_tag
        )

        return capex_cost_data_class

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        # pylint: disable=unused-argument
        """Calculate OPEX costs, consisting of maintenance costs for hot water storage."""
        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=0,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=0,
            total_consumption_in_kwh=0,
            loadtype=lt.LoadTypes.ANY,
            kpi_tag=KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING,
        )

        return opex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        list_of_kpi_entries: List[KpiEntry] = []
        for index, output in enumerate(all_outputs):
            if output.component_name == self.component_name:
                if output.field_name == self.ThermalEnergyUnmetDHWInWattHour and output.unit == lt.Units.WATT_HOUR:
                    # the hot-water heat the tank could not cover, summed over the run
                    unmet_in_kilowatt_hour = round(
                        float(postprocessing_results.iloc[:, index].sum())
                        / hydronics.UnitConversion.WATT_HOURS_PER_KILOWATT_HOUR,
                        1,
                    )
                    list_of_kpi_entries.append(
                        KpiEntry(
                            name="Unmet DHW heat demand",
                            unit="kWh",
                            value=unmet_in_kilowatt_hour,
                            tag=KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER,
                            description=self.component_name,
                        )
                    )
        heat_loss_in_kilowatt_hour = self.standby_heat_loss_kpi_value_in_kilowatt_hour(all_outputs, postprocessing_results)
        if heat_loss_in_kilowatt_hour is not None:
            list_of_kpi_entries.append(
                KpiEntry(
                    name="Standby heat loss of DHW storage",
                    unit="kWh",
                    value=heat_loss_in_kilowatt_hour,
                    tag=KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER,
                    description=self.component_name,
                )
            )
        return list_of_kpi_entries
