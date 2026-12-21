"""Building thermal-model component.

Part of the ``hisim.components.building`` package split (see the package ``__init__``
for the layout and the physics references: EPISCOPE/TABULA, RC_BuildingSimulator,
EN ISO 13790). Holds the ``Building`` component together with its ``BuildingState``,
moved verbatim from the former single-module ``building.py``.
"""

import importlib
import math
from typing import Any, Callable, ClassVar, Dict, List, NamedTuple, Optional, Tuple, Union

import numpy as np
import pandas as pd
from scipy.optimize import brentq

from hisim import component as cp
from hisim import loadtypes as lt
from hisim import log, utils
from hisim.caching import CacheClient, CacheEntry, CacheKey
from hisim.components.building.config import BuildingConfig
from hisim.components.building.information import BuildingInformation
from hisim.components.building.rc_network import BuildingRcNetwork
# The module object itself is what the cache key is fingerprinted from: ``CacheKey.for_producer``
# walks its import closure and hashes the source of everything in it, the window optics included, so
# an edit to the calculation changes the key without anyone declaring anything.
from hisim.components.building import solar_gains
from hisim.components.building.solar_gains import SolarGainsInputs, WindowGeometry, produce_solar_gains
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.room_thermostat import RoomThermostat
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnector
from hisim.components.weather import Weather
from hisim.loadtypes import OutputPostprocessingRules
from hisim.simulationparameters import SimulationParameters
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiTagEnumClass, KpiHelperClass
from hisim.postprocessing.cost_and_emission_computation.capex_computation import prorate_to_simulated_period
from hisim.config import DisplayConfig
from hisim.config.channels import DispatchRule, DynamicConnectionChannel
from hisim.dynamic_component import (
    DynamicComponent,
    DynamicComponentConnection,
    DynamicConnectionInput,
    DynamicConnectionOutput,
)
from hisim.energy_port import EnergyPort
from hisim.economics.facts import CostRelevance


SECONDS_PER_HOUR = 3600


def degree_hours_below(
    temperatures_in_celsius: pd.Series, threshold_in_celsius: Union[float, np.ndarray], seconds_per_timestep: int
) -> float:
    """Return the degree-hours, in K*h, a temperature series spent below a threshold.

    Every time step below the threshold adds its distance to the threshold times the step's length
    in hours; a step on or above it adds nothing. A missing temperature is not skipped: it makes the
    sum NaN, so a gap in the series cannot pass for a comfortable hour.

    Args:
        temperatures_in_celsius: One temperature per time step.
        threshold_in_celsius: The temperature below which a step counts: one for the whole series, or one per
            step, in the order of the series.
        seconds_per_timestep: The length of one step.

    Returns:
        The degree-hours, never negative, or NaN when a temperature is missing.
    """
    shortfall = (threshold_in_celsius - temperatures_in_celsius).clip(lower=0.0)
    return float(shortfall.sum(skipna=False) * seconds_per_timestep / SECONDS_PER_HOUR)


def degree_hours_above(
    temperatures_in_celsius: pd.Series, threshold_in_celsius: float, seconds_per_timestep: int
) -> float:
    """Return the degree-hours, in K*h, a temperature series spent above a threshold.

    The mirror of :func:`degree_hours_below`, with the same treatment of a missing temperature.

    Args:
        temperatures_in_celsius: One temperature per time step.
        threshold_in_celsius: The temperature above which a step counts.
        seconds_per_timestep: The length of one step.

    Returns:
        The degree-hours, never negative, or NaN when a temperature is missing.
    """
    excess = (temperatures_in_celsius - threshold_in_celsius).clip(lower=0.0)
    return float(excess.sum(skipna=False) * seconds_per_timestep / SECONDS_PER_HOUR)


class HeatingSeasonComfort(NamedTuple):
    """How cold the room air got in the heating season: hours and degree-hours below a threshold, minimum, 5th percentile."""

    #: The hours in the heating season with the air below the threshold, in h.
    hours_below_threshold_in_hours: float
    #: The sum over those steps of the threshold less the air temperature, times the step, in K*h.
    degree_hours_below_threshold_in_kelvin_hours: float
    #: The lowest air temperature in the heating season, in °C; None for a run without a heating-season step.
    minimal_air_temperature_in_celsius: Optional[float]
    #: The 5th percentile of the air temperature over the heating-season steps, in °C; None without such a step.
    fifth_percentile_air_temperature_in_celsius: Optional[float]


class BuildingState:
    """BuildingState class."""

    def __init__(
        self,
        *,
        thermal_mass_temperature_in_celsius: float,
        thermal_capacitance_in_joule_per_kelvin: float,
        indoor_air_temperature_in_celsius: float,
    ) -> None:
        """Construct all the neccessary attributes for the BuildingState object.

        The two temperatures are the values the state carries from one step into the next. At the start of a step
        they are the values the previous step ended at (on the first step the configured initial temperature);
        ``Building.i_simulate`` replaces them with this step's values, which the next step then starts from.

        Args:
            thermal_mass_temperature_in_celsius: The thermal mass temperature the state carries into the next step,
                in °C.
            thermal_capacitance_in_joule_per_kelvin: The thermal mass's heat capacity, in J/K.
            indoor_air_temperature_in_celsius: The indoor air temperature the state carries into the next step, in °C.
        """
        # this is labeled as t_m in the paper [1] (** Check header)
        self.thermal_mass_temperature_in_celsius: float = thermal_mass_temperature_in_celsius
        self.indoor_air_temperature_in_celsius: float = indoor_air_temperature_in_celsius

        # this is labeled as c_m in the paper [1] (** Check header)
        self.thermal_capacitance_in_joule_per_kelvin: float = thermal_capacitance_in_joule_per_kelvin

    def calc_stored_thermal_power_in_watt(
        self,
    ) -> float:
        """Calculate the thermal power stored by the thermal mass per second."""
        return (self.thermal_mass_temperature_in_celsius * self.thermal_capacitance_in_joule_per_kelvin) / 3600

    def self_copy(
        self,
    ) -> "BuildingState":
        """Copy the Building State."""
        return BuildingState(
            thermal_mass_temperature_in_celsius=self.thermal_mass_temperature_in_celsius,
            thermal_capacitance_in_joule_per_kelvin=self.thermal_capacitance_in_joule_per_kelvin,
            indoor_air_temperature_in_celsius=self.indoor_air_temperature_in_celsius,
        )


class Building(DynamicComponent, cp.PhysicsComponent, BuildingRcNetwork):
    """Building class.

    This class calculates the thermal behaviour of the building based on the RC Simulator (** paper [1]) and the EN ISO 13790 norm (see header).
    The corresponding functions and variables are also described in the paper [2].
    Also it provides multiple typologies of residences based on the EPISCOPE/TABULA project database (* Check header).

    The building is a dynamic component: besides its named inputs it grows one input for every output of another
    component that releases heat into its heated zone, an output declaring ``EnergyPort(PRODUCTION, ROOM_HEAT)``, such
    as a tank's ``HeatToHeatedZoneInWatt`` (:meth:`default_connections_for`). A located device offers that output
    wherever it stands and fills it only in the heated zone, so the building reads it in every house and gets zeros
    from a device in an unheated cellar. Their sum enters the internal gains
    beside the occupancy's, and :attr:`HeatReleasedByDevicesInWatt` publishes it. It also publishes the temperature
    of an unheated cellar below it, which a device standing there computes its loss against
    (:meth:`unheated_cellar_temperature_in_celsius`).

    Parameters
    ----------
    building_code :str
        Code reference to a specific residence typology list in EPISCOPE/TABULA database
    building_heat_capacity_class: str
        Heat capacity of residence defined using one of the following terms:
            - very light
            - light
            - medium
            - heavy
            - very heavy
    initial_internal_temperature_in_celsius : float
        Initial internal temperature of residence in Celsius
    sim_params : Simulator
        Simulator object used to carry the simulation using this class

    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs -> heating device
    ThermalPowerDelivered = "ThermalPowerDelivered"
    ThermalPowerCHP = "ThermalPowerCHP"
    #: The space heating the building receives, in W, >= 0: an energy port that books the heating direction of the
    #: device feeding ThermalPowerDelivered.
    HeatReceivedInWatt = "HeatReceivedInWatt"
    #: The heat a cooling device takes out of the building, in W, >= 0: an energy port that books the cooling
    #: direction of the device feeding ThermalPowerDelivered.
    HeatRemovedByCoolingInWatt = "HeatRemovedByCoolingInWatt"

    # Inputs -> occupancy
    HeatingByResidents = "HeatingByResidents"
    HeatingByDevices = "HeatingByDevices"

    # Inputs -> weather
    Altitude = "Altitude"
    Azimuth = "Azimuth"
    ApparentZenith = "ApparentZenith"
    DirectNormalIrradiance = "DirectNormalIrradiance"
    DirectNormalIrradianceExtra = "DirectNormalIrradianceExtra"
    DiffuseHorizontalIrradiance = "DiffuseHorizontalIrradiance"
    GlobalHorizontalIrradiance = "GlobalHorizontalIrradiance"
    TemperatureOutside = "TemperatureOutside"

    # Inputs -> room thermostat. The building reads the room band of its RoomThermostat (L2); with the heating curve's
    # HeatingSeason below, one of the two L2 signals that reach a physics component, an exception listed in
    # system_docs/component_design_principles.md §A: the configured band for its window rule, report and comfort KPIs,
    # the effective band for its theoretical demand.
    SetHeatingTemperatureInCelsius = RoomThermostat.SetHeatingTemperatureInCelsius
    SetCoolingTemperatureInCelsius = RoomThermostat.SetCoolingTemperatureInCelsius
    EffectiveSetHeatingTemperatureInCelsius = RoomThermostat.EffectiveSetHeatingTemperatureInCelsius
    EffectiveSetCoolingTemperatureInCelsius = RoomThermostat.EffectiveSetCoolingTemperatureInCelsius

    # Inputs -> heating curve
    #: 1 on a day of the heating season, else 0: the heating curve's daily signal. The theoretical demand heats only in
    #: the heating season and cools only outside it, and the occupants open the windows only outside it, so every
    #: building reads it (mandatory). An L2 signal into physics, under the same listed exception as the room band.
    HeatingSeason = "HeatingSeason"

    # Outputs
    TemperatureMeanThermalMass = "TemperatureMeanThermalMass"
    TemperatureInternalSurface = "TemperatureInternalSurface"
    TemperatureIndoorAir = "TemperatureIndoorAir"

    #: How far above the cooling set temperature the room must be for the occupants to open the windows, in K. A room
    #: that a distribution system cools in the same step ends exactly at the cooling set temperature; without a margin
    #: float noise decides whether the windows open, and the step has no consistent state (the room flips between the
    #: set temperature and the aired temperature from pass to pass). The margin lies far above that noise and far
    #: above the simulator's convergence tolerance, and far below a temperature anyone would notice.
    WINDOW_OPENING_MARGIN_IN_KELVIN: ClassVar[float] = 0.01
    #: Air-change rate of the heated air volume while the occupants have the windows open, in 1/h.
    #: EXPERT_ESTIMATE, to be sourced: the range for fully opened windows is about 5 to 15 1/h (DIN 1946-6,
    #: VDI 2078, EN 16798-7); owner decision 2026-12-10 (hisim-airing-books-no-heat-uws3) allows 8 1/h marked
    #: EXPERT_ESTIMATE until a sourcing bead reads the standards. Not a standard table value.
    AIRING_AIR_CHANGE_RATE_PER_HOUR: ClassVar[float] = 8.0
    #: The indoor air temperature at the start of the step, the value the previous step converged to: a sensor
    #: value no pass of the step moves, for components that decide on the room temperature within the step.
    #: On the first step it is the configured initial indoor temperature.
    TemperatureIndoorAirAtStartOfStepInCelsius = "TemperatureIndoorAirAtStartOfStepInCelsius"
    #: The effective heating set temperature the thermostat publishes in this step, in °C. The underheating KPIs
    #: read it (:meth:`lowered_heating_set_temperatures_in_celsius`).
    SetHeatingTemperatureOfStepInCelsius = "SetHeatingTemperatureOfStepInCelsius"
    TotalThermalPowerToResidence = "TotalThermalPowerToResidence"
    SolarGainThroughWindows = "SolarGainThroughWindows"
    InternalHeatGainsFromOccupancy = "InternalHeatGainsFromOccupancy"
    TheoreticalThermalBuildingDemand = "TheoreticalThermalBuildingDemand"
    TheoreticalThermalEnergyBuildingDemand = "TheoreticalThermalEnergyBuildingDemand"
    TheoreticalHeatingDemand = "TheoreticalHeatingDemand"
    TheoreticalHeatingEnergyDemand = "TheoreticalHeatingEnergyDemand"
    TheoreticalCoolingDemand = "TheoreticalCoolingDemand"
    TheoreticalCoolingEnergyDemand = "TheoreticalCoolingEnergyDemand"
    HeatFluxToInternalSurface = "HeatFluxToInternalSurface"
    HeatFluxToThermalMass = "HeatFluxToThermalMass"
    TotalThermalMassHeatFlux = "TotalThermalMassHeatFlux"
    OpenWindow = "OpenWindow"
    #: The temperature of an unheated cellar below the heated zone, in °C (:meth:`unheated_cellar_temperature_in_celsius`).
    TemperatureUnheatedCellarInCelsius = "TemperatureUnheatedCellarInCelsius"
    #: The heat that devices standing in the heated zone release into it, in W: the sum of the dynamic inputs.
    HeatReleasedByDevicesInWatt = "HeatReleasedByDevicesInWatt"
    # Outputs -> the energy ports of the heated zone (its losses to the outside and the change of the heat its thermal
    # mass holds)
    VentilationLossInWatt = "VentilationLossInWatt"
    #: The heat open windows carry from the indoor air to the outside, in W: the airing part of the ventilation loss.
    AiringLossInWatt = "AiringLossInWatt"
    #: The share of the step the occupants have the windows open, dimensionless in [0, 1].
    WindowOpenShareOfStep = "WindowOpenShareOfStep"
    TransmissionLossWindowsAndDoorsInWatt = "TransmissionLossWindowsAndDoorsInWatt"
    TransmissionLossOpaqueInWatt = "TransmissionLossOpaqueInWatt"
    GainsLostThroughWindowsInWatt = "GainsLostThroughWindowsInWatt"
    ThermalMassStoredEnergyIncreaseInWattHour = "ThermalMassStoredEnergyIncreaseInWattHour"

    #: The indoor air temperature above which a summer hour counts as overheating: the limit of
    #: DIN 4108-2's summer climate region B, independent of any cooling setpoint.
    OVERHEATING_THRESHOLD_IN_CELSIUS = 26.0
    #: How far below its heating setpoint the room has to be before an hour counts as cold. It
    #: keeps the ripple of an on/off controller, a few tenths of a kelvin, out of the sum.
    UNDERHEATING_TOLERANCE_IN_KELVIN = 1.0
    #: KPI names that stay the same whatever the setpoints are, for readers outside HiSim (the
    #: RenoVisor comfort grades look them up). Each is spelled from its own constant, to one
    #: decimal like the setpoint-named KPIs below, so a changed limit renames its KPI with it.
    UNDERHEATING_DEGREE_HOURS_KPI = (
        "Degree-hours of building indoor air temperature more than "
        f"{UNDERHEATING_TOLERANCE_IN_KELVIN:.1f} K below its heating set temperature"
    )
    OVERHEATING_DEGREE_HOURS_KPI = (
        f"Degree-hours of building indoor air temperature above {OVERHEATING_THRESHOLD_IN_CELSIUS:.1f} Celsius"
    )
    #: The unit the Building publishes every degree-hour KPI in.
    DEGREE_HOURS_UNIT = "°C*h"
    #: How far below its heating set temperature the room air has to be before a heating-season step counts as
    #: underheated, in K: 0.5 K keeps a converged controller's ripple out and counts every step an emitter or a
    #: generator falls visibly short (owner decision 2026-11-03: 19.5 °C for the 20 °C set point, the energy manager's
    #: raise not counted; 2026-12-07: below a night setback's lowered set point, 15.5 °C under a 4 K setback).
    HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN: ClassVar[float] = 0.5
    #: The percentile of the heating-season air temperature reported as its cold tail, in %.
    HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE: ClassVar[float] = 5.0
    #: The names of the four heating-season comfort KPIs (:meth:`heating_season_comfort_kpi_entries`), spelled from
    #: their constants so a changed tolerance or percentile renames its KPI with it; RenoVisor's result reads them.
    HEATING_SEASON_UNDERHEATING_HOURS_KPI: ClassVar[str] = (
        "Hours of building indoor air temperature more than "
        f"{HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN:.1f} K below its heating set temperature in the heating season"
    )
    HEATING_SEASON_UNDERHEATING_DEGREE_HOURS_KPI: ClassVar[str] = (
        "Degree-hours of building indoor air temperature more than "
        f"{HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN:.1f} K below its heating set temperature in the heating season"
    )
    HEATING_SEASON_MINIMAL_AIR_TEMPERATURE_KPI: ClassVar[str] = (
        "Minimum building indoor air temperature in the heating season"
    )
    HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE_KPI: ClassVar[str] = (
        f"{HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE:.0f}th percentile of building indoor air temperature in the "
        "heating season"
    )

    #: Stable key of the channel of the heat devices release into the heated zone.
    DEVICE_HEAT_CHANNEL: ClassVar[str] = "device_heat"
    #: The one flow the building grows inputs for: heat a device releases into the heated zone, in W. The load type is
    #: the wildcard because the port, not the load type, says what the flow is: a battery publishes its losses as
    #: electricity. Each input carries the building's half of the transfer, ``EnergyPort(CONSUMPTION, ROOM_HEAT)``,
    #: so the device and the building book the same column. The building sends nothing back.
    CHANNELS: ClassVar[Tuple[DynamicConnectionChannel, ...]] = (
        DynamicConnectionChannel(
            key=DEVICE_HEAT_CHANNEL,
            tags=frozenset({lt.InandOutputType.HEAT_TO_BUILDING}),
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.WATT,
            dispatch=DispatchRule.FORBIDDEN, allow_empty=True,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT),
        ),
    )

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: BuildingConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct all the neccessary attributes."""
        self.buildingconfig = config

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        self.my_component_inputs: List[DynamicConnectionInput] = []
        self.my_component_outputs: List[DynamicConnectionOutput] = []
        component_name = self.get_component_name()
        super().__init__(
            self.my_component_inputs,
            self.my_component_outputs,
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        # =================================================================================================================================
        # Initialization of variables

        self.window_open: int = 0
        #: The room thermostat's configured heating and cooling set points, in °C, as the last pass read them from
        #: its outputs; NaN until the first pass. The report and the comfort KPIs read them after the run.
        self.set_heating_temperature_in_celsius: float = math.nan
        self.set_cooling_temperature_in_celsius: float = math.nan

        #: The produced solar-gain series, one value per timestep. ``None`` until the first
        #: simulated timestep fetches it; see :meth:`fetch_solar_heat_gains_through_windows`.
        self.solar_heat_gain_through_windows: Optional[List[float]] = None
        #: Whether the first simulated timestep has checked the internal-heat-gain inputs yet; see
        #: :meth:`warn_about_unconnected_internal_heat_gains`.
        self.internal_heat_gain_inputs_checked: bool = False

        self.my_building_information = BuildingInformation(
            config=self.buildingconfig,
        )
        #: The floor's transmission adjustment factor b, dimensionless, from which the cellar temperature follows.
        self.floor_adjustment_factor: float = self.my_building_information.element_values()["floor"].adjustment_factor
        # The cellar temperature refuses a factor outside [0, 1]; evaluating it once here refuses it when the building
        # is built rather than in its first step.
        self.unheated_cellar_temperature_in_celsius(
            indoor_air_temperature_in_celsius=config.initial_internal_temperature_in_celsius,
            outside_temperature_in_celsius=config.initial_internal_temperature_in_celsius,
            floor_adjustment_factor=self.floor_adjustment_factor,
        )
        #: The inputs of the heat devices release into the heated zone, gathered at the first simulated step, once
        #: the wiring has grown them; see :meth:`i_simulate`.
        self.device_heat_inputs: List[cp.ComponentInput] = []

        self.build()

        self.state: BuildingState = BuildingState(
            thermal_mass_temperature_in_celsius=config.initial_internal_temperature_in_celsius,
            thermal_capacitance_in_joule_per_kelvin=self.my_building_information.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin,
            indoor_air_temperature_in_celsius=config.initial_internal_temperature_in_celsius,
        )
        self.previous_state = self.state.self_copy()

        # =================================================================================================================================
        # Input channels

        self.thermal_power_delivered_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.ThermalPowerDelivered,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            False,
        )
        self.thermal_power_chp_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.ThermalPowerCHP,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            False,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )
        # The two directions of the signed ThermalPowerDelivered above, each >= 0, read from the device that feeds it,
        # since a port books one direction only. The building computes with ThermalPowerDelivered; these two
        # inputs only carry its energy ports, so that heating is booked as space heating received and cooling as
        # cooling the building gives to the device.
        self.heat_received_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HeatReceivedInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            False,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )
        self.heat_removed_by_cooling_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HeatRemovedByCoolingInWatt,
            lt.LoadTypes.COOLING,
            lt.Units.WATT,
            False,
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.COOLING),
        )
        self.altitude_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.Altitude,
            lt.LoadTypes.ANY,
            lt.Units.DEGREES,
            True,
        )
        self.azimuth_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.Azimuth,
            lt.LoadTypes.ANY,
            lt.Units.DEGREES,
            True,
        )
        self.apparent_zenith_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.ApparentZenith,
            lt.LoadTypes.ANY,
            lt.Units.DEGREES,
            True,
        )
        self.direct_normal_irradiance_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.DirectNormalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            True,
        )
        self.direct_normal_irradiance_extra_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.DirectNormalIrradianceExtra,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            True,
        )
        self.direct_horizontal_irradiance_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.DiffuseHorizontalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            True,
        )
        self.global_horizontal_irradiance_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.GlobalHorizontalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            True,
        )

        self.temperature_outside_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureOutside,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )

        self.occupancy_heat_gain_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HeatingByResidents,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            mandatory=False,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )

        self.device_heat_gain_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HeatingByDevices,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            mandatory=False,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )

        self.set_heating_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.SetHeatingTemperatureInCelsius, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True
        )
        self.set_cooling_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.SetCoolingTemperatureInCelsius, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True
        )
        self.effective_set_heating_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.EffectiveSetHeatingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )
        self.effective_set_cooling_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.EffectiveSetCoolingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )
        self.heating_season_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HeatingSeason,
            lt.LoadTypes.ANY,
            lt.Units.BINARY,
            mandatory=True,
        )

        # Output channels
        self.thermal_mass_temperature_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TemperatureMeanThermalMass,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.TemperatureMeanThermalMass} will follow.",
        )
        self.internal_surface_temperature_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TemperatureInternalSurface,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.TemperatureInternalSurface} will follow.",
        )
        self.indoor_air_temperature_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TemperatureIndoorAir,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The indoor air temperature of this step, computed from the heat delivered in the same pass, so it "
                "moves while the step iterates. A component that decides on the room temperature within the step "
                f"reads {self.TemperatureIndoorAirAtStartOfStepInCelsius} instead."
            ),
        )
        self.indoor_air_temperature_at_start_of_step_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TemperatureIndoorAirAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The indoor air temperature at the start of the step: the value the previous step converged to, "
                "the configured initial indoor temperature on the first step. The building publishes the same value "
                "in every pass of the step."
            ),
        )
        self.total_thermal_power_to_residence_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TotalThermalPowerToResidence,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.TotalThermalPowerToResidence} will follow.",
        )
        self.solar_gain_through_windows_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.SolarGainThroughWindows,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The solar heat gain through the windows, in W: the sun's heat entering the heated zone.",
            postprocessing_flag=[OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
            energy_port=EnergyPort(
                lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SOLAR, environment=lt.EnvironmentNode.SOLAR
            ),
        )
        self.internal_heat_gains_from_residents_and_devices_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.InternalHeatGainsFromOccupancy,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"The internal heat gains, in W: the residents' body heat ({self.HeatingByResidents}) plus the heat the "
                f"devices release ({self.HeatingByDevices}), both from the occupancy."
            ),
            postprocessing_flag=[OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.theoretical_thermal_building_demand_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TheoreticalThermalBuildingDemand,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="Theoretical thermal power demand of building.",
        )
        self.theoretical_thermal_energy_building_demand_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TheoreticalThermalEnergyBuildingDemand,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="Theoretical thermal energy demand of building (Heizwärme-/Kühlbedarf).",
        )
        self.theoretical_heating_demand_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TheoreticalHeatingDemand,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="Theoretical heating demand of the building.",
        )
        self.theoretical_heating_energy_demand_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TheoreticalHeatingEnergyDemand,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="Theoretical heating energy demand of the building (Heizwärmebedarf).",
        )
        self.theoretical_cooling_demand_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TheoreticalCoolingDemand,
            lt.LoadTypes.COOLING,
            lt.Units.WATT,
            output_description="Theoretical cooling demand of the building.",
        )
        self.theoretical_cooling_energy_demand_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TheoreticalCoolingEnergyDemand,
            lt.LoadTypes.COOLING,
            lt.Units.WATT_HOUR,
            output_description="Theoretical cooling demand of the building (Kühlbedarf).",
        )
        self.heat_flow_rate_to_thermal_mass_node_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatFluxToThermalMass,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.HeatFluxToThermalMass} will follow.",
        )
        self.heat_flow_rates_to_internal_surface_node_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatFluxToInternalSurface,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.HeatFluxToInternalSurface} will follow.",
        )
        self.total_heat_flow_rates_thermal_mass_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TotalThermalMassHeatFlux,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.TotalThermalMassHeatFlux} will follow.",
            postprocessing_flag=[OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
        )
        self.open_window_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.OpenWindow,
            lt.LoadTypes.ANY,
            lt.Units.TIMESTEPS,
            output_description=f"here a description for {self.OpenWindow} will follow.",
        )
        self.window_open_share_of_step_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.WindowOpenShareOfStep,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description=(
                "The share of the step the occupants have the windows open, dimensionless from 0 (shut) to 1 (open "
                "the whole step), solved so the airing-cooled air cools toward the window closing temperature, or 1 "
                "when even a fully open step cannot reach it."
            ),
        )
        self.unheated_cellar_temperature_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TemperatureUnheatedCellarInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The temperature of an unheated cellar below the heated zone, in °C: the indoor air temperature at the "
                "start of the step minus the floor's adjustment factor b times its difference to the outside "
                "temperature. The building publishes it whether or not it has such a cellar. b is a seasonal mean, so "
                "the cellar follows the outside air without the ground's and its own inertia."
            ),
        )
        self.heat_released_by_devices_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatReleasedByDevicesInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The heat that devices standing in the heated zone release into it, in W: the sum of the building's "
                "dynamic inputs, each reading an output with the port PRODUCTION of ROOM_HEAT, such as a tank's "
                "HeatToHeatedZoneInWatt. It enters the internal gains beside the occupancy's. The occupancy's appliances are not "
                f"part of it; they arrive on {self.HeatingByDevices}. The inputs carry the energy ports."
            ),
        )
        self.set_heating_temperature_of_step_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.SetHeatingTemperatureOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The effective heating set temperature the thermostat publishes in this step, in °C.",
        )
        self.add_energy_port_outputs()

        # =================================================================================================================================
        # Add and get default connections

        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_utsp_occupancy())
        self.add_default_connections(self.get_default_connections_from_hds())
        self.add_default_connections(self.get_default_connections_from_electric_heater())
        self.add_default_connections(self.get_default_connections_from_heating_curve())
        self.add_default_connections(self.get_default_connections_from_room_thermostat())

    def add_energy_port_outputs(self) -> None:
        """Add the outputs that state the heated zone's losses and stored heat, each with its energy port.

        The heated zone receives the space heating its heating system delivers and gives a cooling device the heat it
        removes, both on input ports (:attr:`HeatReceivedInWatt`, ``SPACE_HEATING_HEAT``, and
        :attr:`HeatRemovedByCoolingInWatt`, ``COOLING``), the heat of a CHP on its input :attr:`ThermalPowerCHP`, the
        internal gains on its inputs :attr:`HeatingByResidents` and :attr:`HeatingByDevices` (``ROOM_HEAT``, from the
        occupancy) and on its dynamic inputs of the heat devices release into the heated zone (``ROOM_HEAT``) and the
        sun's heat through the windows on its output :attr:`SolarGainThroughWindows` (``SOLAR``).
        The outputs added here are what it loses to the outside by ventilation, by transmission through windows and
        doors and through the opaque elements, and through the share of the gains on the window surfaces, and what its
        thermal mass stores (all ``ROOM_HEAT``). Every step of the 5R1C model closes over these ports to float
        precision, provided the two port inputs read the two directions of the heat :attr:`ThermalPowerDelivered`
        reads.
        """
        self.ventilation_loss_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.VentilationLossInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The heat the base ventilation carries from the indoor air to the outside, in W: H_ve times the indoor "
                "air temperature of the model's solve minus the outside temperature; negative while the outside is warmer."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )
        self.airing_loss_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.AiringLossInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The heat open windows carry from the indoor air to the outside, in W: the airing conductance times the "
                "indoor air temperature of the model's solve minus the outside temperature; zero while the windows are "
                "shut and negative while the outside is warmer."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )
        self.transmission_loss_windows_and_doors_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TransmissionLossWindowsAndDoorsInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The heat that leaves through windows and doors, in W: H_tr_w times the internal surface temperature "
                "minus the outside temperature; negative while the outside is warmer."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )
        self.transmission_loss_opaque_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.TransmissionLossOpaqueInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The heat that leaves through the opaque elements (walls, roof, floor), in W: H_tr_em times the step's "
                "mean thermal mass temperature minus the outside temperature; negative while the outside is warmer."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )
        self.gains_lost_through_windows_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.GainsLostThroughWindowsInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The share of the solar gains and of half the internal gains that ISO 13790's gain split gives to no "
                "node, in W: the gains on the window surfaces, which leave through the windows."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )
        self.thermal_mass_stored_energy_increase_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalMassStoredEnergyIncreaseInWattHour,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description=(
                "The increase of the heat the thermal mass holds over the step, in Wh: its heat capacity times its "
                "end-of-step temperature, which the next step starts from, minus its start-of-step temperature."
            ),
            energy_port=EnergyPort(lt.EnergyRole.STORED_CHANGE, lt.EnergyBalanceCarrier.ROOM_HEAT),
        )

    def get_default_connections_from_weather(
        self,
    ):
        """Get weather default connnections."""

        connections = []
        weather_classname = Weather.get_classname()
        connections.append(
            cp.ComponentConnection(
                Building.Altitude,
                weather_classname,
                Weather.Altitude,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.Azimuth,
                weather_classname,
                Weather.Azimuth,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.ApparentZenith,
                weather_classname,
                Weather.ApparentZenith,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.DirectNormalIrradiance,
                weather_classname,
                Weather.DirectNormalIrradiance,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.DirectNormalIrradianceExtra,
                weather_classname,
                Weather.DirectNormalIrradianceExtra,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.DiffuseHorizontalIrradiance,
                weather_classname,
                Weather.DiffuseHorizontalIrradiance,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.GlobalHorizontalIrradiance,
                weather_classname,
                Weather.GlobalHorizontalIrradiance,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.TemperatureOutside,
                weather_classname,
                Weather.TemperatureOutside,
            )
        )

        return connections

    def get_default_connections_from_utsp_occupancy(
        self,
    ):
        """Get the default connections from the LoadProfileGenerator occupancy."""

        connections = []
        utsp_classname = UtspLpgConnector.get_classname()
        connections.append(
            cp.ComponentConnection(
                Building.HeatingByResidents,
                utsp_classname,
                UtspLpgConnector.HeatingByResidents,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.HeatingByDevices,
                utsp_classname,
                UtspLpgConnector.HeatingByDevices,
            )
        )
        return connections

    def get_default_connections_from_hds(
        self,
    ):
        """Get heat distribution default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.heat_distribution_system"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "HeatDistribution")
        connections = []
        hds_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                Building.ThermalPowerDelivered,
                hds_classname,
                component_class.ThermalPowerDelivered,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.HeatReceivedInWatt,
                hds_classname,
                component_class.HeatDeliveredInWatt,
            )
        )
        connections.append(
            cp.ComponentConnection(
                Building.HeatRemovedByCoolingInWatt,
                hds_classname,
                component_class.HeatDrawnForCoolingInWatt,
            )
        )
        return connections

    def get_default_connections_from_electric_heater(
        self,
    ):
        """Get electric heating default connections."""

        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.generic_electric_heating"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "ElectricHeating")
        connections = []
        hds_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                Building.ThermalPowerDelivered,
                hds_classname,
                component_class.ThermalOutputShPower,
            )
        )
        # the heater only heats: its heat, >= 0, is also what the building books as space heating received
        connections.append(
            cp.ComponentConnection(
                Building.HeatReceivedInWatt,
                hds_classname,
                component_class.ThermalOutputShPower,
            )
        )
        return connections

    @staticmethod
    def get_default_connections_from_heating_curve() -> List[cp.ComponentConnection]:
        """Return the default connection from the heating curve: the heating season it publishes.

        Returns:
            The one connection of ``HeatingSeason``.
        """
        return [
            cp.ComponentConnection(
                Building.HeatingSeason,
                HeatingCurveController.get_classname(),
                HeatingCurveController.HeatingSeason,
            ),
        ]

    @staticmethod
    def get_default_connections_from_room_thermostat() -> List[cp.ComponentConnection]:
        """Return the default connections from the room thermostat: its configured and its effective band.

        Returns:
            One connection per set-point input, from the thermostat's output of the same name.
        """
        return [
            cp.ComponentConnection(name, RoomThermostat.get_classname(), name)
            for name in (
                Building.SetHeatingTemperatureInCelsius,
                Building.SetCoolingTemperatureInCelsius,
                Building.EffectiveSetHeatingTemperatureInCelsius,
                Building.EffectiveSetCoolingTemperatureInCelsius,
            )
        ]

    def declares_default_connections(self) -> bool:
        """Whether the building declares dynamic default connections: always, since it reads every room-heat port it finds."""
        return True

    def default_connections_for(self, source_component: cp.Component) -> List[DynamicComponentConnection]:
        """What the building reads of one component as heat released into its heated zone: every such port, by its role.

        An output of the source that declares ``EnergyPort(PRODUCTION, ROOM_HEAT)``
        (:attr:`EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE`) is read through one dynamic input of the channel
        :attr:`DEVICE_HEAT_CHANNEL`, at the monitored-only weight, and the input carries the channel's port. An output
        one of the building's named inputs reads by its static default connection is left out: the occupancy's
        ``HeatingByResidents`` and ``HeatingByDevices`` declare the same port, and reading them twice would count the
        occupants' heat twice. For example, a tank's ``HeatToHeatedZoneInWatt``, which declares the port wherever the
        tank stands, is read once, the occupancy not at all. Nothing depends on the source's class, so a new device in the heated zone
        needs no new input on the building. The building never reads itself.

        Args:
            source_component: A component of the run.

        Returns:
            The building's dynamic connections from it, in the order of its outputs.
        """
        if source_component is self:
            return []
        read_by_name = {
            connection.source_output_name for connection in self.default_connections.get(source_component.get_classname(), [])
        }
        channel = self.get_channel(self.DEVICE_HEAT_CHANNEL)
        return [
            DynamicComponentConnection(
                source_component_class=type(source_component),
                source_class_name=source_component.get_classname(),
                source_component_field_name=output.field_name,
                source_load_type=output.load_type,
                source_unit=output.unit,
                source_tags=sorted(channel.tags, key=lambda tag: tag.name),
                source_weight=DynamicConnectionChannel.MONITORED_ONLY_WEIGHT,
                energy_port=channel.energy_port,
            )
            for output in source_component.outputs
            if output.energy_port == EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE and output.field_name not in read_by_name
        ]

    # =================================================================================================================================
    # Simulation of the building class

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate the thermal behaviour of the building."""

        if self.solar_heat_gain_through_windows is None:
            self.solar_heat_gain_through_windows = self.fetch_solar_heat_gains_through_windows()
        if not self.internal_heat_gain_inputs_checked:
            self.warn_about_unconnected_internal_heat_gains()
            # The wiring has grown every dynamic input by now; their order is the summation order of the channel.
            self.device_heat_inputs = self.get_channel_inputs(self.DEVICE_HEAT_CHANNEL)
            self.internal_heat_gain_inputs_checked = True

        # Gets inputs
        internal_heat_gains_through_occupancy_in_watt = stsv.get_input_value(self.occupancy_heat_gain_channel)

        internal_heat_gains_through_devices_in_watt = stsv.get_input_value(self.device_heat_gain_channel)

        heat_released_by_devices_in_watt = 0.0
        for device_heat_input in self.device_heat_inputs:
            heat_released_by_devices_in_watt += stsv.get_input_value(device_heat_input)
        # Adding the devices' heat last keeps the occupancy's sum bit-identical where no device stands in the zone.
        internal_heat_gains_in_watt = (
            internal_heat_gains_through_occupancy_in_watt
            + internal_heat_gains_through_devices_in_watt
            + heat_released_by_devices_in_watt
        )

        temperature_outside_in_celsius = stsv.get_input_value(self.temperature_outside_channel)

        # The configured band is configuration of the thermostat, constant over the run; the building keeps the value
        # of the last pass for its report and comfort KPIs.
        self.set_heating_temperature_in_celsius = stsv.get_input_value(self.set_heating_temperature_channel)
        self.set_cooling_temperature_in_celsius = stsv.get_input_value(self.set_cooling_temperature_channel)

        thermal_power_delivered_in_watt = 0.0
        if self.thermal_power_delivered_channel.source_output is not None:
            thermal_power_delivered_in_watt = thermal_power_delivered_in_watt + stsv.get_input_value(
                self.thermal_power_delivered_channel
            )
        if self.thermal_power_chp_channel.source_output is not None:
            thermal_power_delivered_in_watt = thermal_power_delivered_in_watt + stsv.get_input_value(
                self.thermal_power_chp_channel
            )

        previous_thermal_mass_temperature_in_celsius = self.state.thermal_mass_temperature_in_celsius
        indoor_air_temperature_at_start_of_step_in_celsius = self.state.indoor_air_temperature_in_celsius

        # Performs calculations
        solar_heat_gain_through_windows_in_watt = self.solar_heat_gain_through_windows[timestep]

        # calc total thermal power to building from all heat sources

        total_thermal_power_to_residence_in_watt = (
            internal_heat_gains_in_watt + solar_heat_gain_through_windows_in_watt + thermal_power_delivered_in_watt
        )

        base_ventilation_conductance_in_watt_per_kelvin = self.thermal_conductance_by_ventilation_in_watt_per_kelvin
        airing_conductance_in_watt_per_kelvin = self.airing_conductance_in_watt_per_kelvin

        def calc_step_with_ventilation_conductance(
            ventilation_conductance_in_watt_per_kelvin: float,
        ) -> Tuple[float, float, float, float, float, float, float, float]:
            return self.calc_crank_nicolson(
                thermal_power_delivered_in_watt=thermal_power_delivered_in_watt,
                internal_heat_gains_in_watt=internal_heat_gains_in_watt,
                solar_heat_gains_in_watt=solar_heat_gain_through_windows_in_watt,
                outside_temperature_in_celsius=temperature_outside_in_celsius,
                thermal_mass_temperature_prev_in_celsius=previous_thermal_mass_temperature_in_celsius,
                ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
            )

        # calc temperatures and heat flow rates with crank nicolson method from ISO 13790
        step_result = calc_step_with_ventilation_conductance(base_ventilation_conductance_in_watt_per_kelvin)
        step_results_by_share: Dict[float, Tuple[float, float, float, float, float, float, float, float]] = {
            0.0: step_result
        }
        effective_ventilation_conductance_in_watt_per_kelvin = base_ventilation_conductance_in_watt_per_kelvin
        airing_used_conductance_in_watt_per_kelvin = 0.0
        window_open_share_of_step = 0.0

        # The heating season is a daily signal, so it cannot change between the passes of one step: it decides whether
        # the occupants may open the windows and, by default (``both_set_points_every_step=False``), which of the two
        # set temperatures the theoretical demand holds.
        is_heating_season = stsv.get_input_value(self.heating_season_channel) > 0.5

        def calc_step_for_share(
            share: float,
        ) -> Tuple[float, float, float, float, float, float, float, float]:
            cached = step_results_by_share.get(share)
            if cached is None:
                cached = calc_step_with_ventilation_conductance(
                    base_ventilation_conductance_in_watt_per_kelvin + share * airing_conductance_in_watt_per_kelvin
                )
                step_results_by_share[share] = cached
            return cached

        # Outside the heating season, a room too warm at the start of the step makes the occupants open the windows.
        # The decision reads the restored start-of-step air, not this pass's solved air, so it cannot flip between
        # passes. Airing raises the air node's ventilation conductance; the open share of the step is solved so the
        # air cools toward the closing temperature and saturates at 1 when even full opening cannot reach it (the
        # outdoor air may lie at or above the closing temperature). The last evaluated step result is reused, so the
        # solve adds only a few 5R1C evaluations to the pass.
        if self.buildingconfig.enable_opening_windows is True and self.occupants_open_the_windows(
            is_heating_season=is_heating_season,
            window_closing_temperature_in_celsius=self.buildingconfig.window_closing_temperature_in_celsius,
            set_cooling_temperature_in_celsius=self.set_cooling_temperature_in_celsius,
            indoor_air_temperature_in_celsius=indoor_air_temperature_at_start_of_step_in_celsius,
            outside_temperature_in_celsius=temperature_outside_in_celsius,
        ):
            window_open_share_of_step = self.solve_airing_open_share(
                lambda share: calc_step_for_share(share)[2],
                self.buildingconfig.window_closing_temperature_in_celsius,
            )
            airing_used_conductance_in_watt_per_kelvin = (
                window_open_share_of_step * airing_conductance_in_watt_per_kelvin
            )
            effective_ventilation_conductance_in_watt_per_kelvin = (
                base_ventilation_conductance_in_watt_per_kelvin + airing_used_conductance_in_watt_per_kelvin
            )
            step_result = calc_step_for_share(window_open_share_of_step)
            self.window_open = 1 if window_open_share_of_step > 0.0 else 0
        else:
            self.window_open = 0

        (
            thermal_mass_average_bulk_temperature_in_celsius,
            # heat_loss_in_watt,
            internal_surface_temperature_in_celsius,
            indoor_air_temperature_in_celsius,
            internal_heat_flux_to_thermal_mass_in_watt,
            internal_heat_flux_to_internal_room_surface_in_watt,
            next_thermal_mass_temperature_in_celsius,
            internal_heat_flux_to_indoor_air_in_watt,
            total_thermal_mass_heat_flux_in_watt,
        ) = step_result
        # The next step starts from the mass's end-of-step temperature T_m,t (ISO 13790 C.4). The step average
        # (T_m,t-1 + T_m,t) / 2 (C.9) is what this step's surface and air equations use and what the thermal mass
        # output publishes; carrying the average forward would let the mass keep only half its net heat per step.
        self.state.thermal_mass_temperature_in_celsius = next_thermal_mass_temperature_in_celsius
        # Both ventilation flows use the step's solved air temperature and the same effective conductance the node
        # equations used, split into the base ventilation part and the airing part so each leaves on its own port.
        heat_losses = self.heat_losses_to_outside_in_watt(
            indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
            internal_surface_temperature_in_celsius=internal_surface_temperature_in_celsius,
            thermal_mass_temperature_in_celsius=thermal_mass_average_bulk_temperature_in_celsius,
            outside_temperature_in_celsius=temperature_outside_in_celsius,
            internal_heat_gains_in_watt=internal_heat_gains_in_watt,
            solar_heat_gains_in_watt=solar_heat_gain_through_windows_in_watt,
            ventilation_conductance_in_watt_per_kelvin=effective_ventilation_conductance_in_watt_per_kelvin,
            airing_conductance_in_watt_per_kelvin=airing_used_conductance_in_watt_per_kelvin,
        )
        thermal_mass_stored_energy_increase_in_watt_hour = (
            self.my_building_information.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
            * (next_thermal_mass_temperature_in_celsius - previous_thermal_mass_temperature_in_celsius)
            / SECONDS_PER_HOUR
        )

        # The thermostat owns the room band and has already applied both L2 shifts to its effective set point.
        set_heating_temperature_modified_in_celsius = stsv.get_input_value(self.effective_set_heating_temperature_channel)

        try:
            theoretical_thermal_building_demand_in_watt = self.calc_theoretical_thermal_building_demand_for_building(
                is_heating_season=is_heating_season,
                set_heating_temperature_in_celsius=set_heating_temperature_modified_in_celsius,
                set_cooling_temperature_in_celsius=stsv.get_input_value(self.effective_set_cooling_temperature_channel),
                previous_thermal_mass_temperature_in_celsius=previous_thermal_mass_temperature_in_celsius,
                outside_temperature_in_celsius=temperature_outside_in_celsius,
                next_thermal_mass_temperature_in_celsius=next_thermal_mass_temperature_in_celsius,
                heat_flux_indoor_air_in_watt=internal_heat_flux_to_indoor_air_in_watt,
                heat_flux_internal_room_surface_in_watt=internal_heat_flux_to_internal_room_surface_in_watt,
                ventilation_conductance_in_watt_per_kelvin=effective_ventilation_conductance_in_watt_per_kelvin,
            )
        except ValueError as error:
            raise ValueError(f"Building {self.component_name!r} at timestep {timestep}: {error}") from error
        theoretical_thermal_energy_building_demand_in_watt_hour = (
            theoretical_thermal_building_demand_in_watt * self.my_simulation_parameters.seconds_per_timestep / 3.6e3
        )

        # Split into heating and cooling demand to avoid averaging out values when aggregating
        theoretical_heating_demand_in_watt = (
            theoretical_thermal_building_demand_in_watt if theoretical_thermal_building_demand_in_watt > 0 else 0
        )
        theoretical_heating_energy_demand_in_watt_hour = (
            theoretical_heating_demand_in_watt * self.my_simulation_parameters.seconds_per_timestep / 3.6e3
        )
        theoretical_cooling_demand_in_watt = (
            theoretical_thermal_building_demand_in_watt if theoretical_thermal_building_demand_in_watt < 0 else 0
        )
        theoretical_cooling_energy_demand_in_watt_hour = (
            theoretical_cooling_demand_in_watt * self.my_simulation_parameters.seconds_per_timestep / 3.6e3
        )

        # Returns outputs
        stsv.set_output_value(
            self.thermal_mass_temperature_channel,
            thermal_mass_average_bulk_temperature_in_celsius,
        )
        stsv.set_output_value(
            self.internal_surface_temperature_channel,
            internal_surface_temperature_in_celsius,
        )

        stsv.set_output_value(
            self.indoor_air_temperature_channel,
            indoor_air_temperature_in_celsius,
        )
        stsv.set_output_value(
            self.indoor_air_temperature_at_start_of_step_channel,
            indoor_air_temperature_at_start_of_step_in_celsius,
        )
        stsv.set_output_value(
            self.unheated_cellar_temperature_channel,
            self.unheated_cellar_temperature_in_celsius(
                indoor_air_temperature_in_celsius=indoor_air_temperature_at_start_of_step_in_celsius,
                outside_temperature_in_celsius=temperature_outside_in_celsius,
                floor_adjustment_factor=self.floor_adjustment_factor,
            ),
        )
        stsv.set_output_value(self.heat_released_by_devices_channel, heat_released_by_devices_in_watt)
        stsv.set_output_value(self.set_heating_temperature_of_step_channel, set_heating_temperature_modified_in_celsius)
        self.state.indoor_air_temperature_in_celsius = indoor_air_temperature_in_celsius

        stsv.set_output_value(self.total_thermal_power_to_residence_channel, total_thermal_power_to_residence_in_watt)

        stsv.set_output_value(self.solar_gain_through_windows_channel, solar_heat_gain_through_windows_in_watt)
        stsv.set_output_value(
            self.internal_heat_gains_from_residents_and_devices_channel,
            internal_heat_gains_through_occupancy_in_watt + internal_heat_gains_through_devices_in_watt,
        )

        stsv.set_output_value(
            self.theoretical_thermal_building_demand_channel,
            theoretical_thermal_building_demand_in_watt,
        )

        stsv.set_output_value(
            self.theoretical_heating_demand_channel,
            theoretical_heating_demand_in_watt,
        )

        stsv.set_output_value(
            self.theoretical_cooling_demand_channel,
            theoretical_cooling_demand_in_watt,
        )

        stsv.set_output_value(
            self.theoretical_thermal_energy_building_demand_channel,
            theoretical_thermal_energy_building_demand_in_watt_hour,
        )

        stsv.set_output_value(
            self.theoretical_heating_energy_demand_channel,
            theoretical_heating_energy_demand_in_watt_hour,
        )

        stsv.set_output_value(
            self.theoretical_cooling_energy_demand_channel,
            theoretical_cooling_energy_demand_in_watt_hour,
        )

        stsv.set_output_value(
            self.heat_flow_rate_to_thermal_mass_node_channel,
            internal_heat_flux_to_thermal_mass_in_watt,
        )

        stsv.set_output_value(
            self.heat_flow_rates_to_internal_surface_node_channel,
            internal_heat_flux_to_internal_room_surface_in_watt,
        )
        stsv.set_output_value(self.total_heat_flow_rates_thermal_mass_channel, total_thermal_mass_heat_flux_in_watt)
        stsv.set_output_value(
            self.open_window_channel,
            self.window_open,
        )
        stsv.set_output_value(self.window_open_share_of_step_channel, window_open_share_of_step)
        stsv.set_output_value(self.ventilation_loss_channel, heat_losses.ventilation_in_watt)
        stsv.set_output_value(self.airing_loss_channel, heat_losses.airing_in_watt)
        stsv.set_output_value(self.transmission_loss_windows_and_doors_channel, heat_losses.windows_and_doors_in_watt)
        stsv.set_output_value(self.transmission_loss_opaque_channel, heat_losses.opaque_in_watt)
        stsv.set_output_value(self.gains_lost_through_windows_channel, heat_losses.gains_lost_through_windows_in_watt)
        stsv.set_output_value(
            self.thermal_mass_stored_energy_increase_channel, thermal_mass_stored_energy_increase_in_watt_hour
        )

    # =================================================================================================================================

    @staticmethod
    def unheated_cellar_temperature_in_celsius(
        *, indoor_air_temperature_in_celsius: float, outside_temperature_in_celsius: float, floor_adjustment_factor: float
    ) -> float:
        """Return the temperature of an unheated cellar below the heated zone, in °C, from the floor's adjustment factor.

        The adjustment factor b of an unconditioned space (EN ISO 13789) is the fraction of the inside-to-outside
        temperature difference the surface toward that space sees, b = (T_in - T_cellar) / (T_in - T_out); solved for
        the cellar, T_cellar = T_in - b (T_in - T_out). For example, with b = 0.5 the cellar is at 6.5 °C with 20 °C
        inside and -7 °C outside, at 15 °C with 10 °C outside, and at 24.5 °C with 24 °C inside and 25 °C outside.
        b is the building's seasonal mean for its floor, so the cellar follows the outside air step by step, without
        the ground's and the cellar's own inertia; the model has no cellar node.

        Args:
            indoor_air_temperature_in_celsius: The heated zone's air temperature, T_in, in °C.
            outside_temperature_in_celsius: The outside air temperature, T_out, in °C.
            floor_adjustment_factor: The floor's adjustment factor b, dimensionless, from 0 (the cellar is as warm as
                the heated zone) to 1 (it is as cold as the outside).

        Returns:
            The cellar's temperature, in °C.

        Raises:
            ValueError: If the adjustment factor lies outside [0, 1], where it would put the cellar beyond the indoor
                or the outside temperature.
        """
        if not 0.0 <= floor_adjustment_factor <= 1.0:
            raise ValueError(
                f"The floor's adjustment factor b is {floor_adjustment_factor!r}, but it is a fraction of the inside-to-"
                "outside temperature difference and lies between 0 and 1; the cellar's temperature cannot follow from it."
            )
        return indoor_air_temperature_in_celsius - floor_adjustment_factor * (
            indoor_air_temperature_in_celsius - outside_temperature_in_celsius
        )

    @staticmethod
    def solve_airing_open_share(
        air_temperature_for_share: Callable[[float], float],
        closing_temperature_in_celsius: float,
        *,
        tolerance_in_kelvin: float = 1e-4,
        maximum_iterations: int = 60,
    ) -> float:
        """Return the share of the step the windows are open so the solved air cools toward the closing temperature.

        The air temperature is a continuous function of the window-open share f in [0, 1], falling as more
        ventilation to the cooler outdoors is applied. If the shut-window air already ends at or below the closing
        temperature, f is 0; if even a full step of airing stays at or above it, f is 1. Otherwise a bracketed Brent
        root search finds the share whose air is half a tolerance above the closing temperature, so the returned side
        is at or above the closing temperature and within ``tolerance_in_kelvin`` above it. Returning that side
        guarantees a strict thermostat at the closing temperature never sees an undershoot. For example, with
        T(f) = 25 - 6 f and a closing temperature of 22 °C, the solved share is about 0.5.

        Args:
            air_temperature_for_share: The step's solved indoor air temperature in °C for a candidate open share.
            closing_temperature_in_celsius: The temperature the aired air cools toward, in °C.
            tolerance_in_kelvin: Distance above the closing temperature at which the hotter bracket side is accepted,
                in K; the default matches the simulator's 1e-4 K convergence threshold.
            maximum_iterations: The root-search steps allowed before the search fails loudly.

        Returns:
            The open share in [0, 1], whose solved air is at or above the closing temperature when a root exists.

        Raises:
            ValueError: If the tolerance or iteration limit is invalid, or the search does not end within the tolerance
                above the closing temperature within the iteration limit. A non-finite evaluation fails here too: no
                share brings NaN into the band, and the hot path carries no finiteness check (AR-01). The closing
                temperature is checked finite once, by :class:`BuildingConfig`.
        """
        if tolerance_in_kelvin <= 0.0:
            raise ValueError(f"The airing root tolerance {tolerance_in_kelvin!r} K must be positive.")
        if maximum_iterations < 1:
            raise ValueError(f"The airing root search needs at least one iteration, got {maximum_iterations!r}.")

        def evaluate(share: float) -> float:
            return float(air_temperature_for_share(share))

        temperature_at_shut_in_celsius = evaluate(0.0)
        if temperature_at_shut_in_celsius <= closing_temperature_in_celsius + 0.5 * tolerance_in_kelvin:
            return 0.0
        temperature_at_open_in_celsius = evaluate(1.0)
        if temperature_at_open_in_celsius >= closing_temperature_in_celsius:
            return 1.0

        target_temperature_in_celsius = closing_temperature_in_celsius + 0.5 * tolerance_in_kelvin
        try:
            share = float(
                brentq(
                    lambda candidate_share: evaluate(candidate_share) - target_temperature_in_celsius,
                    0.0,
                    1.0,
                    xtol=1e-12,
                    rtol=1e-12,
                    maxiter=maximum_iterations,
                )
            )
        except (ValueError, RuntimeError) as error:
            raise ValueError(
                f"The airing share did not reach the closing temperature {closing_temperature_in_celsius!r} °C within "
                f"{maximum_iterations} iterations and {tolerance_in_kelvin!r} K tolerance: {error}"
            ) from error
        solved_temperature_in_celsius = evaluate(share)
        if not closing_temperature_in_celsius <= solved_temperature_in_celsius <= (
            closing_temperature_in_celsius + tolerance_in_kelvin
        ):
            raise ValueError(
                f"The airing share did not reach the closing temperature {closing_temperature_in_celsius!r} °C within "
                f"{tolerance_in_kelvin!r} K tolerance: share {share!r} gives {solved_temperature_in_celsius!r} °C."
            )
        return share

    @classmethod
    def occupants_open_the_windows(
        cls,
        *,
        is_heating_season: bool,
        window_closing_temperature_in_celsius: float,
        set_cooling_temperature_in_celsius: float,
        indoor_air_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
    ) -> bool:
        """Return whether the occupants air the room by opening the windows in this step.

        They do outside the heating season only, when the room is more than :attr:`WINDOW_OPENING_MARGIN_IN_KELVIN`
        above the cooling set temperature, the outside is cooler than the room, and the cooling set temperature lies
        above the window closing temperature the aired room cools toward. For example, with a 22 °C closing
        temperature and a 25 °C cooling set temperature, a room at 25.5 °C with 18 °C outside is aired outside the
        heating season, a room at exactly 25.0 °C (where a distribution system cooling it in the same step leaves it)
        is not, and no room is aired in the heating season. A building whose configuration does not enable opening
        windows never airs, and :meth:`i_simulate` checks that before it asks.

        The decision reads the air temperature at the start of the step, which no pass moves, so it cannot flip within
        a step (:meth:`i_simulate`). Airing itself is a ventilation heat flow that cools through the 5R1C solve toward
        :attr:`BuildingConfig.window_closing_temperature_in_celsius`, saturating at a fully open step when even that
        cannot reach it (for example when the outdoor air lies at or above the closing temperature), and booked on its
        own energy port. Why the heating season stays shut (owner decision of 2026-12-02, renovisorissues #126): the
        room is heated then, and the heating season is a daily signal that cannot change within a step.

        Args:
            is_heating_season: Whether this day belongs to the heating season, the heating curve's ``HeatingSeason``.
            window_closing_temperature_in_celsius: The temperature the aired room cools toward, in °C.
            set_cooling_temperature_in_celsius: The cooling set temperature, in °C.
            indoor_air_temperature_in_celsius: The indoor air temperature at the start of the step, in °C.
            outside_temperature_in_celsius: The outside temperature, in °C.

        Returns:
            True if the windows open, provided the configuration enables opening them.
        """
        return (
            not is_heating_season
            and window_closing_temperature_in_celsius
            < set_cooling_temperature_in_celsius
            < indoor_air_temperature_in_celsius - cls.WINDOW_OPENING_MARGIN_IN_KELVIN
            and outside_temperature_in_celsius < indoor_air_temperature_in_celsius
        )

    def i_save_state(
        self,
    ) -> None:
        """Save the current state."""
        self.previous_state = self.state.self_copy()

    def i_prepare_simulation(
        self,
    ) -> None:
        """Prepare the simulation."""

    def warn_about_unconnected_internal_heat_gains(self) -> None:
        """Warn about each internal-heat-gain input that the finished wiring left unconnected.

        These inputs are optional so that setups without an occupancy component (e.g. the simple
        air-conditioner household) can run, but silently defaulting the heat gains to 0 W changes
        the thermal balance. A warning makes the omission visible without failing the simulation.

        Called once, from the first simulated timestep, not from :meth:`i_prepare_simulation`: an
        input's ``source_output`` is resolved by ``Simulator.connect_all_components``, which
        ``run_all_timesteps`` calls only after every component has been prepared. At prepare time
        every input still reads as unconnected, so a check there warned on every run, wired or not.
        """
        if self.occupancy_heat_gain_channel.source_output is None:
            log.warning(
                f"Building '{self.component_name}': the 'HeatingByResidents' input is not "
                "connected. Internal heat gains from occupants default to 0 W."
            )
        if self.device_heat_gain_channel.source_output is None:
            log.warning(
                f"Building '{self.component_name}': the 'HeatingByDevices' input is not "
                "connected. Internal heat gains from devices default to 0 W."
            )

    def fetch_solar_heat_gains_through_windows(self) -> List[float]:
        """Fetch the whole solar-gain series -- from the cache when it is there, from the producer when it is not.

        Called once, from the first simulated timestep, rather than from
        :meth:`i_prepare_simulation`: sixteen of the eighteen system setups that build a Building add
        it to the Simulator *before* the Weather, and ``prepare_calculation`` walks the components in
        the order the setup added them, so at prepare time the weather series are not published yet.
        Reordering those setups would change the order the convergence loop evaluates the components
        in, and with it their results, which is not a thing this change is allowed to do. By the first
        timestep every component has been prepared, so the series and the key identifying them are
        there.

        It is still "compute, write, then simulate": the whole series is produced and filed before the
        first value of it is used, which is what retires the deferred write of spec §12 -- the legacy
        cache was filled during ``i_simulate`` and written only at the last timestep, so an
        interrupted run cached nothing.

        Returns:
            List[float]: the gains in watt, one value per timestep.
        """
        calculation_inputs = self.build_solar_gains_inputs()
        entry = self.cache_entry(calculation_inputs)
        if entry.exists:
            log.information(f"Building solar gains cache hit: {entry.path}")
            cached_series = pd.read_csv(entry.path, sep=",", decimal=".")
            cached_gains_in_watt: List[float] = cached_series[solar_gains.SERIES_COLUMN].tolist()
            return cached_gains_in_watt
        log.information(f"Building solar gains cache miss: computing them and filing them at {entry.path}")
        produced_series = produce_solar_gains(calculation_inputs)
        with entry.writing() as temporary_cache_filepath:
            produced_series.to_csv(
                temporary_cache_filepath,
                sep=",",
                decimal=".",
                index=False,
            )
        produced_gains_in_watt: List[float] = produced_series[solar_gains.SERIES_COLUMN].tolist()
        return produced_gains_in_watt

    def build_solar_gains_inputs(self) -> SolarGainsInputs:
        """Build the DTO the solar-gains producer is a pure function of.

        The windows enter as the plain numbers :meth:`get_windows` collected, the weather as the six
        series it publishes plus the artifact key that says which series they are: the key is the
        material, the series are the payload that travels with it (spec §3.1). Nothing the component
        keeps to itself -- its name, its setpoints, its costs, its display settings -- is part of the
        calculation and therefore part of its key.

        Returns:
            SolarGainsInputs: the producer's single argument.
        """
        return SolarGainsInputs(
            weather_artifact_key=self.weather_artifact_key(),
            year=self.my_simulation_parameters.year,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            timesteps=self.my_simulation_parameters.timesteps,
            window_start=self.my_simulation_parameters.start_date.isoformat(),
            windows=self.window_geometries,
            azimuth_in_degrees=self.published_weather_series(Weather.RUN_WINDOW_AZIMUTH),
            direct_normal_irradiance_in_watt_per_square_meter=self.published_weather_series(
                Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE
            ),
            diffuse_horizontal_irradiance_in_watt_per_square_meter=self.published_weather_series(
                Weather.RUN_WINDOW_DIFFUSE_HORIZONTAL_IRRADIANCE
            ),
            global_horizontal_irradiance_in_watt_per_square_meter=self.published_weather_series(
                Weather.RUN_WINDOW_GLOBAL_HORIZONTAL_IRRADIANCE
            ),
            direct_normal_irradiance_extra_in_watt_per_square_meter=self.published_weather_series(
                Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE_EXTRA
            ),
            apparent_zenith_in_degrees=self.published_weather_series(Weather.RUN_WINDOW_APPARENT_ZENITH),
        )

    def weather_artifact_key(self) -> str:
        """Return the digest identifying the weather series this building computes its gains from.

        Returns:
            str: the artifact key the Weather published.

        Raises:
            KeyError: if no weather component published one. The gains are a function of the weather,
                and a key that did not say which weather would be shared between buildings that do not
                have the same one -- so a missing key stops the run instead of guessing.
        """
        if not self.simulation_repository.entry_exists(Weather.SERIES_ARTIFACT_KEY):
            raise KeyError(
                f"Building '{self.component_name}': no weather series were published under "
                f"'{Weather.SERIES_ARTIFACT_KEY}'. The solar gains through the windows are computed from "
                "the weather series, so a weather component has to take part in the simulation and to "
                "publish them in its i_prepare_simulation."
            )
        return str(self.simulation_repository.get_entry(Weather.SERIES_ARTIFACT_KEY))

    def published_weather_series(self, key: str) -> Tuple[float, ...]:
        """Return one weather series the Weather published over the run's window, as an immutable tuple.

        Args:
            key: the repository key, one of the ``Weather.RUN_WINDOW_*`` names.

        Returns:
            Tuple[float, ...]: the series, one value per timestep of the run.

        Raises:
            KeyError: if the series is missing although the artifact key is there, which would mean a
                weather that publishes half of what this component reads.
        """
        if not self.simulation_repository.entry_exists(key):
            raise KeyError(
                f"Building '{self.component_name}': the weather series '{key}' was not published, "
                "although the weather artifact key was. The Building reads six series; a weather that "
                "publishes fewer of them cannot drive it."
            )
        return tuple(self.simulation_repository.get_entry(key))

    def cache_entry(self, calculation_inputs: SolarGainsInputs) -> CacheEntry:
        """Look the produced series up in the cache under the key of the producer that makes it.

        The key is ``sha256(artifact kind : code fingerprint : third-party fingerprint : DTO JSON)``
        (``roadmap/cache_service_spec.md`` §3), and the DTO JSON names the weather by its own key, so
        the two compose Merkle-style: a changed weather file, a changed station or an edit to the
        weather calculation moves this entry as well.

        Args:
            calculation_inputs: the DTO from :meth:`build_solar_gains_inputs`.

        Returns:
            CacheEntry: where the entry is or will be, and whether it is there.
        """
        key = CacheKey.for_producer(solar_gains.ARTIFACT_KIND, solar_gains, calculation_inputs)
        return CacheClient.from_environment().lookup_producer(key, self.my_simulation_parameters.cache_locations())

    def i_restore_state(
        self,
    ) -> None:
        """Restore the previous state."""
        self.state = self.previous_state.self_copy()

    def i_doublecheck(
        self,
        timestep: int,
        stsv: cp.SingleTimeStepValues,
    ) -> None:
        """Doublecheck."""
        pass

    def build(
        self,
    ):
        """Build function.

        The function sets important constants and parameters for the calculations.
        It imports the building dataset from TABULA and gets phys params and thermal conductances etc.
        """

        self.seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        self.timesteps = self.my_simulation_parameters.timesteps

        # Get building params
        (
            self.floor_area_in_m2,
            self.facade_area_in_m2,
            self.roof_area_in_m2,
            self.window_area_in_m2,
            self.door_area_in_m2,
            self.floor_u_value_in_watt_per_m2_per_kelvin,
            self.facade_u_value_in_watt_per_m2_per_kelvin,
            self.roof_u_value_in_watt_per_m2_per_kelvin,
            self.window_u_value_in_watt_per_m2_per_kelvin,
            self.door_u_value_in_watt_per_m2_per_kelvin,
        ) = self.get_building_params()

        # Gets conductances
        (
            self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin,
            self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            self.transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin,
            self.thermal_conductance_by_ventilation_in_watt_per_kelvin,
        ) = self.get_conductances()
        #: The extra ventilation conductance open windows add to the indoor air node, in W/K: the class air-change
        #: rate times the heated air volume's volumetric heat capacity.
        self.airing_conductance_in_watt_per_kelvin = BuildingInformation.airing_conductance_in_watt_per_kelvin(
            air_change_rate_per_hour=self.AIRING_AIR_CHANGE_RATE_PER_HOUR,
            air_volume_in_m3=self.my_building_information.air_volume_in_m3,
        )
        #: The share of the solar gains and of the internal gains' half not given to the air that ISO 13790's gain
        #: split (C.2, C.3) puts on no node, H_tr_w / (h_ms A_t), dimensionless: the gains on the window surfaces,
        #: which leave through the windows. About 0.8 % in the household twins.
        self.share_of_gains_lost_through_windows = self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin / (
            self.my_building_information.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
            * self.my_building_information.total_internal_surface_area_in_m2
        )

        # Get windows
        self.window_geometries, self.total_scaled_windows_area = self.get_windows()

    def get_windows(
        self,
    ) -> Tuple[Tuple[WindowGeometry, ...], float]:
        """Retrieve data about windows sizes.

        Returns the geometry of every window as plain numbers rather than as
        :class:`hisim.components.building.window.Window` objects: the optics live in the solar-gains
        producer now, and these seven numbers per window are exactly what travels in its calculation
        DTO and therefore in its cache key.

        Returns:
            Tuple[Tuple[WindowGeometry, ...], float]: the windows and their total scaled area in m².
        """

        windows = []
        total_windows_area = 0.0
        south_angle = 180

        windows_azimuth_angles = {
            "South": south_angle,
            "East": south_angle - 90,
            "North": south_angle - 180,
            "West": south_angle + 90,
            "Horizontal": None,
        }

        reduction_factor_for_non_perpedicular_radiation = (
            self.my_building_information.reduction_factor_for_non_perpedicular_radiation
        )
        reduction_factor_for_frame_area_fraction_of_window = (
            self.my_building_information.reduction_factor_for_frame_area_fraction_of_window
        )
        reduction_factor_for_external_vertical_shading = (
            self.my_building_information.reduction_factor_for_external_vertical_shading
        )
        total_solar_energy_transmittance_for_perpedicular_radiation = (
            self.my_building_information.total_solar_energy_transmittance_for_perpedicular_radiation
        )

        for index, windows_direction in enumerate(self.my_building_information.windows_directions):
            if windows_direction == "Horizontal":
                window_tilt_angle = 0.0
            else:
                window_tilt_angle = 90.0

            azimuth_angle = windows_azimuth_angles[windows_direction]
            azimuth_angle_in_degrees = None if azimuth_angle is None else float(azimuth_angle)
            windows.append(
                WindowGeometry(
                    tilt_angle_in_degrees=window_tilt_angle,
                    azimuth_angle_in_degrees=azimuth_angle_in_degrees,
                    area_in_m2=float(self.my_building_information.scaled_window_areas_in_m2[index]),
                    frame_area_fraction_reduction_factor=float(reduction_factor_for_frame_area_fraction_of_window),
                    glass_solar_transmittance=float(total_solar_energy_transmittance_for_perpedicular_radiation),
                    nonperpendicular_reduction_factor=float(reduction_factor_for_non_perpedicular_radiation),
                    external_shading_vertical_reduction_factor=float(reduction_factor_for_external_vertical_shading),
                )
            )

            total_windows_area += self.my_building_information.scaled_window_areas_in_m2[index]

        return tuple(windows), total_windows_area

    def __str__(
        self,
    ):
        """Return lines from report as string format."""
        entire = str()
        lines = self.write_to_report()
        for (
            index,
            line,
        ) in enumerate(lines):
            if index == 0:
                entire = line
            else:
                entire = f"{entire}\n{line}"
        return entire

    def write_to_report(
        self,
    ):
        """Write important variables to report."""
        lines = []

        lines.append(f"Max Thermal Demand [W]: {self.my_building_information.max_thermal_building_demand_in_watt}")
        lines.append("-------------------------------------------------------------------------------------------")
        lines.append("Building Thermal Conductances:")
        lines.append("--------------------------------------------")
        lines.append(
            f"Transmission for Windows and Doors, based on ISO 13790 (H_tr_w) [W/K]: "
            f"{self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin:.2f}"
        )
        lines.append(
            f"External Part of Transmission for Opaque Surfaces, based on ISO 13790 (H_tr_em) [W/K]: "
            f"{self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin:.2f}"
        )
        lines.append(
            f"Internal Part of Transmission for Opaque Surfaces, based on ISO 13790 (H_tr_ms) [W/K]: "
            f"{self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin:.2f}"
        )
        lines.append(
            f"Transmission between Indoor Air and Internal Surface, based on ISO 13790 (H_tr_is) [W/K]: "
            f"{self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin:.2f}"
        )

        lines.append("-------------------------------------------------------------------------------------------")
        lines.append("Building Construction:")
        lines.append("--------------------------------------------")
        lines.append(f"Number of Apartments: {self.my_building_information.number_of_apartments}")
        lines.append(
            f"Conditioned Floor Area (A_f) [m2]: {self.my_building_information.scaled_conditioned_floor_area_in_m2:.2f}"
        )
        lines.append(
            f"Effective Mass Area (A_m), based on ISO 13790 [m2]: {self.my_building_information.effective_mass_area_in_m2:.2f}"
        )
        lines.append(
            f"Total Internal Surface Area, based on ISO 13790 (A_t) [m2]: {self.my_building_information.total_internal_surface_area_in_m2:.2f}"
        )

        lines.append(f"Total Window Area [m2]: {self.total_scaled_windows_area:.2f}")
        lines.append(f"Set heating temperature in celsius: {self.set_heating_temperature_in_celsius}")
        lines.append(f"Set cooling temperature in celsius: {self.set_cooling_temperature_in_celsius}")
        lines.extend(self.my_building_information.door_report_lines)

        lines.append("-------------------------------------------------------------------------------------------")
        lines.append("Building Thermal Capacitances:")
        lines.append("--------------------------------------------")
        lines.append(
            f"Floor Related Thermal Capacitance of Thermal Mass, based on ISO 13790 [Wh/m2.K]: "
            f"{(self.my_building_information.thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin):.2f}"
        )
        return self.buildingconfig.get_string_dict() + lines

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> cp.OpexCostDataClass:
        """Calculate OPEX costs, consisting of electricity costs and revenues."""
        if (
                self.config.maintenance_costs_in_euro_per_year in [None, 0.0] or
                self.config.investment_costs_in_euro in [None, 0.0]
        ):
            opex_cost_data_class = cp.OpexCostDataClass.get_default_opex_cost_data_class()
        else:
            opex_cost_data_class = cp.OpexCostDataClass(
                opex_energy_cost_in_euro=0,
                opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
                co2_footprint_in_kg=0,
                total_consumption_in_kwh=0,
                loadtype=lt.LoadTypes.ANY,
                kpi_tag=KpiTagEnumClass.BUILDING,
            )
        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(
        config: BuildingConfig, simulation_parameters: SimulationParameters
    ) -> cp.CapexCostDataClass:  # pylint: disable=unused-argument
        """Returns investment cost, CO2 emissions and lifetime."""
        if (
                config.lifetime_in_years in [None, 0.0] or
                config.investment_costs_in_euro in [None, 0.0] or
                config.device_co2_footprint_in_kg in [None, 0.0]
        ):
            capex_cost_data_class = cp.CapexCostDataClass.get_default_capex_cost_data_class()
        else:
            assert config.lifetime_in_years is not None
            assert config.investment_costs_in_euro is not None
            assert config.device_co2_footprint_in_kg is not None
            # No maintenance rate is configured for this component -- the field is optional and
            # is None in every config today, and get_cost_opex books nothing for a building
            # without one -- so the proration receives zero rather than a None it could not
            # divide, and the maintenance fields keep their zero defaults.
            prorated = prorate_to_simulated_period(
                investment_in_euro=config.investment_costs_in_euro,
                co2_footprint_in_kg=config.device_co2_footprint_in_kg,
                maintenance_in_euro_per_year=0.0,
                lifetime_in_years=config.lifetime_in_years,
                simulation_parameters=simulation_parameters,
            )
            capex_cost_data_class = cp.CapexCostDataClass(
                capex_investment_cost_in_euro=config.investment_costs_in_euro,
                device_co2_footprint_in_kg=config.device_co2_footprint_in_kg,
                lifetime_in_years=config.lifetime_in_years,
                capex_investment_cost_for_simulated_period_in_euro=prorated.investment_for_simulated_period_in_euro,
                device_co2_footprint_for_simulated_period_in_kg=prorated.co2_footprint_for_simulated_period_in_kg,
            )
        return capex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list.

        The building-information entries describe the building itself, not any single output, so
        they are appended once outside the output loop; appending them per matching output emitted
        the same KPI name several times, which the KPI collection now refuses instead of silently
        collapsing. The two output-driven helpers only produce entries for the building's own
        outputs, and each field name they answer to occurs once among those, so every entry they
        contribute is emitted at most once.
        """

        list_of_kpi_entries: List[KpiEntry] = self.get_building_kpis_from_building_information(
            list_of_kpi_entries=[]
        )
        lowered_heating_set_temperatures_in_celsius = self.lowered_heating_set_temperatures_in_celsius(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )
        for index, output in enumerate(all_outputs):
            if output.component_name == self.component_name:
                list_of_kpi_entries = self.get_building_kpis_from_outputs(
                    output=output,
                    index=index,
                    postprocessing_results=postprocessing_results,
                    list_of_kpi_entries=list_of_kpi_entries,
                )
                list_of_kpi_entries = self.get_building_temperature_deviation_from_set_temperatures(
                    output=output,
                    index=index,
                    postprocessing_results=postprocessing_results,
                    list_of_kpi_entries=list_of_kpi_entries,
                    lowered_heating_set_temperatures_in_celsius=lowered_heating_set_temperatures_in_celsius,
                )
        list_of_kpi_entries.extend(
            self.heating_season_comfort_kpi_entries(
                all_outputs=all_outputs,
                postprocessing_results=postprocessing_results,
                lowered_heating_set_temperatures_in_celsius=lowered_heating_set_temperatures_in_celsius,
            )
        )

        return list_of_kpi_entries

    def lowered_heating_set_temperatures_in_celsius(
        self, *, all_outputs: List[cp.ComponentOutput], postprocessing_results: pd.DataFrame
    ) -> np.ndarray:
        """Return per step the heating set temperature the underheating KPIs measure against, in °C.

        That is the room thermostat's effective heating set point of the step (:attr:`SetHeatingTemperatureOfStepInCelsius`),
        capped at its configured one: ``min(effective, configured)``. A room held at a night setback's lowered set
        temperature is not cold, while the energy manager's raise stores surplus electricity as heat and a room that
        misses it is not cold either (spec ``roadmap/emitters_and_room_temperature_spec.md`` §4.5, amendment of
        2026-12-07). For example, a 20 °C set temperature with a -4 K setback gives 16 °C, with a +2 K raise 20 °C. The
        building sees only the sum of the two shifts, so in a step with both the raise counts: +2 K and -4 K give 18 °C.

        Args:
            all_outputs: Every output of the run, in the order of the result columns.
            postprocessing_results: The run's results, one column per output.

        Returns:
            One set temperature per step, in °C.
        """
        set_temperature_index = next(
            index
            for index, output in enumerate(all_outputs)
            if output.component_name == self.component_name and output.field_name == self.SetHeatingTemperatureOfStepInCelsius
        )
        set_temperatures_of_step_in_celsius = postprocessing_results.iloc[:, set_temperature_index].to_numpy(dtype=float)
        lowered: np.ndarray = np.minimum(set_temperatures_of_step_in_celsius, self.set_heating_temperature_in_celsius)
        return lowered

    def heating_season_comfort_kpi_entries(
        self,
        *,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
        lowered_heating_set_temperatures_in_celsius: np.ndarray,
    ) -> List[KpiEntry]:
        """Return the KPIs of how cold the room air got in the heating season, the days the heating curve heats.

        Four entries (:meth:`heating_season_comfort`): the hours and the degree-hours with the air more than
        :attr:`HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN` below the step's heating set temperature, lowered by a
        night setback but not raised by the energy manager (:meth:`lowered_heating_set_temperatures_in_celsius`), the
        lowest air temperature and its 5th percentile. The heating season is read from the building's heating curve
        (:meth:`HeatingCurveController.curve_column_of_building`); a building without one has no heating season, and
        the entries are left out.

        Args:
            all_outputs: Every output of the run, in the order of the result columns.
            postprocessing_results: The run's results, one column per output.
            lowered_heating_set_temperatures_in_celsius: The heating set temperature per step, in °C, lowered by a
                negative modifier and not raised by a positive one.

        Returns:
            The entries, or none for a building without a heating curve.
        """
        heating_season = HeatingCurveController.curve_column_of_building(
            all_outputs=all_outputs,
            postprocessing_results=postprocessing_results,
            field_name=HeatingCurveController.HeatingSeason,
            building_label=self.component_id.building_label,
        )
        if heating_season is None:
            return []
        air_index = next(
            index
            for index, output in enumerate(all_outputs)
            if output.component_name == self.component_name and output.field_name == self.TemperatureIndoorAir
        )
        comfort = self.heating_season_comfort(
            air_temperatures_in_celsius=postprocessing_results.iloc[:, air_index].to_numpy(dtype=float),
            is_heating_season=heating_season.to_numpy(dtype=float) > 0.5,
            thresholds_in_celsius=lowered_heating_set_temperatures_in_celsius - self.HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )
        return [
            KpiEntry(
                name=self.HEATING_SEASON_UNDERHEATING_HOURS_KPI,
                unit="h",
                value=comfort.hours_below_threshold_in_hours,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            ),
            KpiEntry(
                name=self.HEATING_SEASON_UNDERHEATING_DEGREE_HOURS_KPI,
                unit=self.DEGREE_HOURS_UNIT,
                value=comfort.degree_hours_below_threshold_in_kelvin_hours,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            ),
            KpiEntry(
                name=self.HEATING_SEASON_MINIMAL_AIR_TEMPERATURE_KPI,
                unit="°C",
                value=comfort.minimal_air_temperature_in_celsius,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            ),
            KpiEntry(
                name=self.HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE_KPI,
                unit="°C",
                value=comfort.fifth_percentile_air_temperature_in_celsius,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            ),
        ]

    @staticmethod
    def heating_season_comfort(
        *,
        air_temperatures_in_celsius: np.ndarray,
        is_heating_season: np.ndarray,
        thresholds_in_celsius: np.ndarray,
        seconds_per_timestep: int,
    ) -> HeatingSeasonComfort:
        """Return how cold the room air got in the heating season: hours and degree-hours below a threshold, in h and K*h.

        Only the heating-season steps count. A step with the air below its threshold adds its length to the hours and
        its distance to the threshold times its length to the degree-hours. The minimum and the 5th percentile
        (:attr:`Building.HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE`, linear interpolation) are taken over the
        heating-season steps; without such a step they are None. For example, four 900 s heating-season steps at
        20.0, 19.0, 19.5 and 18.5 °C against 19.5 °C each give 0.5 h and 0.375 K*h, a minimum of 18.5 °C and a 5th
        percentile of 18.575 °C; against 15.5 °C in the second and fourth step (a 4 K setback) they give 0 h.

        Args:
            air_temperatures_in_celsius: The room air temperature per step, in °C.
            is_heating_season: Whether each step lies in the heating season.
            thresholds_in_celsius: The air temperature below which each step counts, in °C.
            seconds_per_timestep: The length of one step, in s.

        Returns:
            The hours, degree-hours, minimum and 5th percentile.
        """
        season_temperatures_in_celsius = air_temperatures_in_celsius[is_heating_season]
        if season_temperatures_in_celsius.size == 0:
            return HeatingSeasonComfort(0.0, 0.0, None, None)
        shortfall_in_kelvin = np.clip(thresholds_in_celsius[is_heating_season] - season_temperatures_in_celsius, 0.0, None)
        hours_per_step = seconds_per_timestep / SECONDS_PER_HOUR
        return HeatingSeasonComfort(
            hours_below_threshold_in_hours=float(np.count_nonzero(shortfall_in_kelvin > 0.0) * hours_per_step),
            degree_hours_below_threshold_in_kelvin_hours=float(shortfall_in_kelvin.sum() * hours_per_step),
            minimal_air_temperature_in_celsius=float(season_temperatures_in_celsius.min()),
            fifth_percentile_air_temperature_in_celsius=float(
                np.percentile(season_temperatures_in_celsius, Building.HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE)
            ),
        )

    def get_building_kpis_from_building_information(self, list_of_kpi_entries: List[KpiEntry]) -> List[KpiEntry]:
        """Check building kpi values.

        Check for all timesteps and count the
        time when the temperature is outside of the building set temperatures
        in order to verify if energy system provides enough heating and cooling.
        """
        # get heating load and heating ref temperature
        heating_load_in_watt = self.my_building_information.max_thermal_building_demand_in_watt
        # get building area
        scaled_conditioned_floor_area_in_m2 = self.my_building_information.scaled_conditioned_floor_area_in_m2
        # get rooftop area
        scaled_rooftop_area_in_m2 = self.my_building_information.roof_area_in_m2
        # get specific heating load
        specific_heating_load_in_watt_per_m2 = heating_load_in_watt / scaled_conditioned_floor_area_in_m2
        # get tabula ref value for heating demand per year
        specific_heating_demand_per_year_tabula = self.my_building_information.tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year

        # make kpi entries and append to list
        heating_load_in_watt_entry = KpiEntry(
            name="Building heating load",
            unit="W",
            value=heating_load_in_watt,
            tag=KpiTagEnumClass.BUILDING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(heating_load_in_watt_entry)

        scaled_conditioned_floor_area_in_m2_entry = KpiEntry(
            name="Conditioned floor area",
            unit="m2",
            value=scaled_conditioned_floor_area_in_m2,
            tag=KpiTagEnumClass.BUILDING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(scaled_conditioned_floor_area_in_m2_entry)

        scaled_rooftop_area_in_m2_entry = KpiEntry(
            name="Rooftop area",
            unit="m2",
            value=scaled_rooftop_area_in_m2,
            tag=KpiTagEnumClass.BUILDING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(scaled_rooftop_area_in_m2_entry)

        specific_heating_load_in_watt_per_m2_entry = KpiEntry(
            name="Specific heating load",
            unit="W/m2",
            value=specific_heating_load_in_watt_per_m2,
            tag=KpiTagEnumClass.BUILDING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(specific_heating_load_in_watt_per_m2_entry)

        specific_heating_demand_ref_in_watt_per_m2_entry = KpiEntry(
            name="Tabula reference energy need for heating",
            unit="kWh/m2",
            value=specific_heating_demand_per_year_tabula,
            tag=KpiTagEnumClass.BUILDING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(specific_heating_demand_ref_in_watt_per_m2_entry)
        return list_of_kpi_entries

    def get_building_temperature_deviation_from_set_temperatures(
        self,
        output: Any,
        index: int,
        postprocessing_results: pd.DataFrame,
        list_of_kpi_entries: List[KpiEntry],
        *,
        lowered_heating_set_temperatures_in_celsius: np.ndarray,
    ) -> List[KpiEntry]:
        """Check building temperatures.

        Check for all timesteps and count the
        time when the temperature is outside of the building set temperatures
        in order to verify if energy system provides enough heating and cooling.
        The underheating degree-hours (:attr:`UNDERHEATING_DEGREE_HOURS_KPI`) count against the step's set temperature
        lowered by a night setback and not raised by the energy manager,
        ``lowered_heating_set_temperatures_in_celsius`` (:meth:`lowered_heating_set_temperatures_in_celsius`), like
        the heating-season comfort KPIs; the temperature deviations named after the set temperatures count against the
        configured ones.
        """

        temperature_difference_of_building_being_below_heating_set_temperature = 0
        temperature_difference_of_building_being_below_cooling_set_temperature = 0
        temperature_hours_of_building_being_below_heating_set_temperature = None
        temperature_hours_of_building_being_above_cooling_set_temperature = None
        min_temperature_reached_in_celsius = None
        max_temperature_reached_in_celsius = None
        if output.field_name == self.TemperatureIndoorAir:
            indoor_temperatures_in_celsius = postprocessing_results.iloc[:, index]
            for temperature in indoor_temperatures_in_celsius:
                if temperature < self.set_heating_temperature_in_celsius:
                    temperature_difference_heating = self.set_heating_temperature_in_celsius - temperature

                    temperature_difference_of_building_being_below_heating_set_temperature = (
                        temperature_difference_of_building_being_below_heating_set_temperature
                        + temperature_difference_heating
                    )
                elif temperature > self.set_cooling_temperature_in_celsius:
                    temperature_difference_cooling = temperature - self.set_cooling_temperature_in_celsius
                    temperature_difference_of_building_being_below_cooling_set_temperature = (
                        temperature_difference_of_building_being_below_cooling_set_temperature
                        + temperature_difference_cooling
                    )

            temperature_hours_of_building_being_below_heating_set_temperature = (
                temperature_difference_of_building_being_below_heating_set_temperature
                * self.seconds_per_timestep
                / 3600
            )

            temperature_hours_of_building_being_above_cooling_set_temperature = (
                temperature_difference_of_building_being_below_cooling_set_temperature
                * self.seconds_per_timestep
                / 3600
            )

            # get also max and min indoor air temperature
            min_temperature_reached_in_celsius = float(min(indoor_temperatures_in_celsius.values))
            max_temperature_reached_in_celsius = float(max(indoor_temperatures_in_celsius.values))

            # make kpi entries and append to list. The set temperature inside the name is a KPI
            # *identity*, compared verbatim against blessed golden references — and the same
            # config value arrives as int 20 from a Python setup literal but as float 20.0 from
            # the scenario-JSON path, whose from_dict coerces to the annotation. The spelling is
            # therefore pinned to one decimal instead of inherited from the value's runtime type,
            # so the python and JSON gates name one KPI.
            temperature_hours_of_building_below_heating_set_temperature_entry = KpiEntry(
                name=f"Temperature deviation of building indoor air temperature being below set temperature {self.set_heating_temperature_in_celsius:.1f} Celsius",
                unit="°C*h",
                value=temperature_hours_of_building_being_below_heating_set_temperature,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(temperature_hours_of_building_below_heating_set_temperature_entry)
            temperature_hours_of_building_above_cooling_set_temperature_entry = KpiEntry(
                name=f"Temperature deviation of building indoor air temperature being above set temperature {self.set_cooling_temperature_in_celsius:.1f} Celsius",
                unit="°C*h",
                value=temperature_hours_of_building_being_above_cooling_set_temperature,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(temperature_hours_of_building_above_cooling_set_temperature_entry)
            min_temperature_reached_in_celsius_entry = KpiEntry(
                name="Minimum building indoor air temperature reached",
                unit="°C",
                value=min_temperature_reached_in_celsius,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(min_temperature_reached_in_celsius_entry)
            max_temperature_reached_in_celsius_entry = KpiEntry(
                name="Maximum building indoor air temperature reached",
                unit="°C",
                value=max_temperature_reached_in_celsius,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(max_temperature_reached_in_celsius_entry)
            # Two sums under names that do not change with the configuration, which is what a
            # reader outside HiSim can look up (the RenoVisor comfort grades, hisim-sska): the
            # heating one beyond a 1 K tolerance, so controller ripple is not counted as cold, and
            # the summer one against the fixed DIN 4108-2 limit rather than the cooling setpoint
            # of an air conditioner the house may not have.
            underheating_degree_hours = degree_hours_below(
                indoor_temperatures_in_celsius,
                lowered_heating_set_temperatures_in_celsius - self.UNDERHEATING_TOLERANCE_IN_KELVIN,
                self.seconds_per_timestep,
            )
            overheating_degree_hours = degree_hours_above(
                indoor_temperatures_in_celsius, self.OVERHEATING_THRESHOLD_IN_CELSIUS, self.seconds_per_timestep
            )
            list_of_kpi_entries.append(
                KpiEntry(
                    name=self.UNDERHEATING_DEGREE_HOURS_KPI,
                    unit=self.DEGREE_HOURS_UNIT,
                    value=underheating_degree_hours,
                    tag=KpiTagEnumClass.BUILDING,
                    description=self.component_name,
                )
            )
            list_of_kpi_entries.append(
                KpiEntry(
                    name=self.OVERHEATING_DEGREE_HOURS_KPI,
                    unit=self.DEGREE_HOURS_UNIT,
                    value=overheating_degree_hours,
                    tag=KpiTagEnumClass.BUILDING,
                    description=self.component_name,
                )
            )
        return list_of_kpi_entries

    def get_building_kpis_from_outputs(
        self, output: Any, index: int, postprocessing_results: pd.DataFrame, list_of_kpi_entries: List[KpiEntry]
    ) -> List[KpiEntry]:
        """Get KPIs for building outputs."""
        energy_gains_from_solar_in_kilowatt_hour: Optional[float] = None
        energy_gains_from_internal_in_kilowatt_hour: Optional[float] = None
        heating_demand_in_kilowatt_hour: Optional[float] = None
        cooling_demand_in_kilowatt_hour: Optional[float] = None

        if output.field_name == self.TheoreticalThermalBuildingDemand:
            thermal_demand_values = postprocessing_results.iloc[:, index]
            heating_demand_in_kilowatt_hour = KpiHelperClass.compute_total_energy_from_power_timeseries(
                thermal_demand_values[thermal_demand_values > 0], time_resolution_in_seconds=self.seconds_per_timestep
            )
            cooling_demand_in_kilowatt_hour = KpiHelperClass.compute_total_energy_from_power_timeseries(
                thermal_demand_values[thermal_demand_values < 0], time_resolution_in_seconds=self.seconds_per_timestep
            )

            heating_demand_entry = KpiEntry(
                name="Theoretical heating demand",
                unit="kWh",
                value=heating_demand_in_kilowatt_hour,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(heating_demand_entry)

            cooling_demand_entry = KpiEntry(
                name="Theoretical cooling demand",
                unit="kWh",
                value=cooling_demand_in_kilowatt_hour,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(cooling_demand_entry)

        elif output.field_name == self.SolarGainThroughWindows:
            solar_gains_values_in_watt = postprocessing_results.iloc[:, index]
            # get energy from power
            energy_gains_from_solar_in_kilowatt_hour = KpiHelperClass.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=solar_gains_values_in_watt, time_resolution_in_seconds=self.seconds_per_timestep
            )
            energy_gains_from_solar_entry = KpiEntry(
                name="Solar energy gains",
                unit="kWh",
                value=energy_gains_from_solar_in_kilowatt_hour,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(energy_gains_from_solar_entry)

        elif output.field_name == self.InternalHeatGainsFromOccupancy:
            internal_gains_values_in_watt = postprocessing_results.iloc[:, index]
            # get energy from power
            energy_gains_from_internal_in_kilowatt_hour = KpiHelperClass.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=internal_gains_values_in_watt, time_resolution_in_seconds=self.seconds_per_timestep
            )
            energy_gains_from_internal_entry = KpiEntry(
                name="Internal energy gains",
                unit="kWh",
                value=energy_gains_from_internal_in_kilowatt_hour,
                tag=KpiTagEnumClass.BUILDING,
                description=self.component_name,
            )
            list_of_kpi_entries.append(energy_gains_from_internal_entry)

        return list_of_kpi_entries
