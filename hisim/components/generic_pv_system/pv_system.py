"""The PV system component: the array around the cached series.

Part of the ``hisim.components.generic_pv_system`` package (see the package ``__init__`` for the
layout): this module holds the component, which simulates the electricity generation of a photovoltaic
installation from weather data and the array's peak power. Its configuration is in
:mod:`hisim.components.generic_pv_system.config`, and the calculation itself in
:mod:`hisim.components.generic_pv_system.calculation` -- a static producer whose cache key carries a
fingerprint of its own source and of the weather series it consumes, so a change to either can no longer
be served from a cache written before it (``roadmap/cache_service_spec.md`` §3).

What is left here is the component around that series: its inputs and outputs, the cache lookup, the
cost and KPI declarations and the predictive forecast.
"""

# Generic/Built-in
import datetime
import math
from typing import Any, List, Optional, Tuple

import pandas as pd

# Owned
from hisim import component as cp
from hisim import loadtypes as lt
from hisim import log
from hisim import utils
from hisim.caching import CacheClient, CacheEntry, CacheKey
from hisim.component import OpexCostDataClass, CapexCostDataClass
from hisim.config import DisplayConfig, concrete
from hisim.energy_port import EnergyPort
# The module object itself is what the cache key is fingerprinted from: ``CacheKey.for_producer`` walks
# its import closure and hashes the source of everything in it, so an edit to the calculation changes
# the key without anyone declaring anything.
from hisim.components.generic_pv_system import calculation
from hisim.components.generic_pv_system.calculation import (
    ARTIFACT_KIND,
    PVLibModuleAndInverterEnum,
    PvWattsInverter,
    PvSeriesColumn,
    PvSeriesInputs,
    PvWeatherSeries,
)
from hisim.components.generic_pv_system.config import PVSystemConfig
from hisim.components.weather import Weather
from hisim.economics.facts import ComponentCostFacts, CostRelevance
from hisim.simulationparameters import SimulationParameters
from hisim.postprocessing.kpi_computation.kpi_structure import (
    KpiTagEnumClass,
    KpiEntry,
)
from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions


__authors__ = "Vitor Hugo Bellotto Zago, Kristina Dabrock"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt", "Kristina Dabrock"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Kristina Dabrock"
__email__ = "k.dabrock@fz-juelich.de"
__status__ = "development"

"""
The functions cited in this module are to some degree based on the
tsib project:

[tsib-kotzur]:
Kotzur, Leander, Detlef Stolten, and Hermann-Josef Wagner.
Future grid load of the residential building sector. No. RWTH-2018-231872.
Lehrstuhl für Brennstoffzellen (FZ Jülich), 2019.
ID: http://hdl.handle.net/2128/21115
    http://nbn-resolving.org/resolver?verb=redirect&identifier=urn:nbn:de:0001-2019020614

The implementation of the tsib project can be found under the following
repository: https://github.com/FZJ-IEK3-VSA/tsib

The CEC module and inverter database was downloaded from:
https://github.com/NREL/SAM/tree/patch/deploy/libraries
"""


def write_pv_series(pv_series: pd.DataFrame, cache_filepath: str) -> None:
    """Write the three PV ratio series to a cache entry as one structured NumPy array.

    A structured ``.npy`` array keeps every float64 bit, the column names, their order and each
    column's dtype, with no dependency beyond NumPy. Validation runs before opening the file so an
    invalid frame never creates or truncates the target path.

    Args:
        pv_series: The produced frame, one row per timestep and the columns of :class:`PvSeriesColumn`.
        cache_filepath: The temporary file to write into.

    Raises:
        ValueError: If columns do not match :class:`PvSeriesColumn` or any column is not numeric.
    """
    calculation.validate_pv_series_frame(pv_series, context=cache_filepath)
    with open(cache_filepath, "wb") as cache_file:
        calculation.serialize_pv_series(pv_series, cache_file, context=cache_filepath)


def read_pv_series(cache_filepath: str) -> pd.DataFrame:
    """Read the three PV ratio series from a binary cache entry.

    ``np.load`` with ``allow_pickle=False`` restores the structured array exactly as it was written,
    including the bits of NaNs; :meth:`pandas.DataFrame.from_records` gives each field back as a
    column with its stored dtype. An entry of the retired CSV format or a corrupt file fails loud
    with a :class:`ValueError` naming ``cache_filepath``.

    Args:
        cache_filepath: The path of a validated cache entry.

    Returns:
        The frame with the producer's column names, order and dtypes, one row per timestep.

    Raises:
        ValueError: If the entry is corrupt or does not hold a numeric structured array with
            exactly the :class:`PvSeriesColumn` columns.
    """
    with open(cache_filepath, "rb") as cache_file:
        return calculation.deserialize_pv_series(cache_file, source=cache_filepath)


class PVSystem(cp.PhysicsComponent):
    """Simulates PV Output based on weather data and peak power.

    Parameters
    ----------
    time : int, optional
        Simulation timeline. The default is 2019.
    location : str, optional
        Object Location with temperature and solar data.
        The default is "Aachen".
    power : float, optional
        Power in kWp to be provided by the PV System.
        The default is 10E3.
    load_module_data : bool
        Access the PV data base (True) or not (False).
        The default is False
    module_name : str, optional
        The default is "Trina Solar TSM-435NE09RC.05"
    integrate_inverter, bool, optional
        Consider inverter efficiency in the calculation (True) or not (False).
        The default is True.
    inverter_name : str, optional
        The default generic PVWatts V5 inverter, which takes the array's whole DC power and is sized from
        its peak power at a DC/AC ratio of 1.1, or the row of a microinverter in the database
        ``inverter_database`` names (CEC or Sandia), one per module.
    azimuth : float, optional
        Panel azimuth from north in °. The default is 180°.
    tilt : float, optional
        Panel tilt from horizontal. The default is 90°.
    source_weight : int, optional
        Weight of component, relevant if there is more than one PV System,
        defines hierachy in control. The default is 1.
    name : str, optional
        Name of pv panel within simulation. The default is 'PVSystem'

    The array's energy balance closes over three ports and a released-heat pair (bead
    hisim-device-location-820d.5): the sun on the modules (:attr:`SolarPowerOnModulesInWatt`) equals the AC
    electricity (:attr:`ElectricityOutput`) plus what the modules do not convert (:attr:`ModuleLossInWatt`,
    unconverted sunlight) plus what the inverter does not convert. The inverter's loss goes where the inverter
    stands (owner decision D-h of ``roadmap/device_location_spec.md``): the array publishes it on one of two fixed
    outputs, :attr:`HeatToHeatedZoneInWatt`, room heat the building takes in as an internal gain, when the inverter
    stands in the heated zone, and :attr:`HeatLossInWatt`, a ``LOSS`` of electricity that leaves the house, when it
    stands in an unheated space or outdoors; the other is 0 in every step, so the inverter's loss is the sum of the
    two. :attr:`DcPowerInWatt` tells the split and carries no port. For example, at noon of a clear June day in Aachen
    a 10 kWp array of the default modules receives 44.0 kW of sunlight, gives 8.99 kW DC and 8.71 kW AC through its
    9.09 kW generic PVWatts inverter, and so loses 35.0 kW in its modules and 0.28 kW in its inverter.
    """

    # Lifecycle cost engine declaration (roadmap/cost_spec.md §9.2).
    cost_relevance = CostRelevance.PRICED

    # Inputs
    TemperatureOutside = "TemperatureOutside"
    DirectNormalIrradiance = "DirectNormalIrradiance"
    DirectNormalIrradianceExtra = "DirectNormalIrradianceExtra"
    DiffuseHorizontalIrradiance = "DiffuseHorizontalIrradiance"
    GlobalHorizontalIrradiance = "GlobalHorizontalIrradiance"
    Azimuth = "Azimuth"
    ApparentZenith = "ApparentZenith"
    WindSpeed = "WindSpeed"

    # Outputs
    ElectricityOutput = "ElectricityOutput"
    # Additional output channels must not contain 'ElectricityOutput' or
    # dynamic components will fail.
    ElectricityEnergyOutput = "ElectricityEnergyOutput"
    #: The solar power on the modules, the plane-of-array irradiance times the array's module area, in W.
    SolarPowerOnModulesInWatt = "SolarPowerOnModulesInWatt"
    #: The modules' DC power at their maximum power point, the power the inverter receives, in W.
    DcPowerInWatt = "DcPowerInWatt"
    #: What the modules do not convert: the solar power on the modules minus the DC power, in W.
    ModuleLossInWatt = "ModuleLossInWatt"
    #: The heat the inverter releases into the building's heated zone, in W: its loss when it stands in the heated
    #: zone, 0 elsewhere.
    HeatToHeatedZoneInWatt = "HeatToHeatedZoneInWatt"
    #: The heat the inverter loses out of the house, in W: its loss when it stands in an unheated space or outdoors,
    #: 0 in the heated zone.
    HeatLossInWatt = "HeatLossInWatt"

    # Similar components to connect to:
    # 1. Weather
    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: PVSystemConfig,
        my_display_config: DisplayConfig = DisplayConfig(display_in_webtool=True),
    ) -> None:
        """Initialize the class."""
        self.my_simulation_parameters = my_simulation_parameters
        self.pvconfig = config
        self.ac_power_ratios_for_all_timesteps_output: List = []
        self.dc_power_ratios_for_all_timesteps: List[float] = []
        self.solar_power_ratios_for_all_timesteps: List[float] = []
        #: Where the inverter stands, which decides where its loss goes.
        self.installation_location: lt.InstallationLocation = concrete(config.installation_location)
        #: The array's peak power in W, the configured ``power_in_watt``, resolved once in
        #: ``i_prepare_simulation`` so that ``i_simulate`` only multiplies.
        self.peak_power_in_watt: float
        self.coordinates: Any
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.t_out_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureOutside,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )

        self.dni_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.DirectNormalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            True,
        )

        self.dni_extra_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.DirectNormalIrradianceExtra,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            True,
        )

        self.dhi_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.DiffuseHorizontalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            True,
        )

        self.ghi_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.GlobalHorizontalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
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

        self.wind_speed_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WindSpeed,
            lt.LoadTypes.SPEED,
            lt.Units.METER_PER_SECOND,
            True,
        )

        self.electricity_output_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricityOutput,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT,
            postprocessing_flag=[
                lt.InandOutputType.ELECTRICITY_PRODUCTION,
                lt.ComponentType.PV,
            ],
            output_description="Electricity output of the PV system.",
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )

        self.electricity_energy_output_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricityEnergyOutput,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT_HOUR,
            postprocessing_flag=[
                lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL,
            ],
            output_description=f"Here a description for PV {self.ElectricityEnergyOutput} will follow.",
        )

        # The sun's input and the two conversion losses close the array's energy balance (complete Sankey spec,
        # Q-D; bead hisim-device-location-820d.5): the solar power on the modules enters from the sun, the AC power
        # leaves to the electricity meter that reads it (through the energy manager in the household twins), what
        # the modules do not convert leaves as unconverted sunlight, and the inverter's loss goes where the inverter
        # stands: into the building's heated zone or out of the house (owner decision D-h of
        # roadmap/device_location_spec.md). The DC power tells the split and carries no port.
        self.solar_power_on_modules_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.SolarPowerOnModulesInWatt,
            load_type=lt.LoadTypes.IRRADIANCE,
            unit=lt.Units.WATT,
            output_description=(
                "The solar power on the modules, in W: the global irradiance on the plane of the array times the "
                "area of its modules (peak power over module peak power, times module area). Zero at night."
            ),
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SOLAR),
        )
        self.dc_power_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DcPowerInWatt,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT,
            output_description=(
                "The modules' DC power at their maximum power point, in W: the power the inverter receives. It equals "
                "the electricity output when the array is simulated without an inverter. It stays inside the array "
                "and carries no energy port."
            ),
        )
        self.module_loss_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ModuleLossInWatt,
            load_type=lt.LoadTypes.HEATING,
            unit=lt.Units.WATT,
            output_description=(
                "What the modules do not convert to DC power, in W: the solar power on the modules minus the DC power. "
                "It stays on the roof as unconverted sunlight."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.SOLAR),
        )
        inverter_loss = (
            f"The inverter's loss, in W: the modules' {self.DcPowerInWatt} minus the {self.ElectricityOutput}, which ends "
            "as heat where the inverter stands (including any night standby draw for a named microinverter row with "
            f"non-zero Pnt). The inverter's loss is the sum of {self.HeatToHeatedZoneInWatt} and {self.HeatLossInWatt}."
        )
        self.heat_to_heated_zone_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HeatToHeatedZoneInWatt,
            load_type=lt.LoadTypes.HEATING,
            unit=lt.Units.WATT,
            output_description=(
                f"{inverter_loss} It carries the number when the inverter stands in the heated zone, where the heat "
                "enters the building as an internal gain (PRODUCTION of ROOM_HEAT, read by the building), and is 0 in "
                "every step elsewhere."
            ),
            energy_port=EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE,
        )
        self.heat_loss_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HeatLossInWatt,
            load_type=lt.LoadTypes.HEATING,
            unit=lt.Units.WATT,
            output_description=(
                f"{inverter_loss} It carries the number when the inverter stands in an unheated space or outdoors, "
                "where the heat leaves the house (a LOSS of electricity: the building counts an unheated space as "
                "outside its envelope, and nothing brings the heat back), and is 0 in every step in the heated zone."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
        )

        self.add_default_connections(self.get_default_connections_from_weather())

    @staticmethod
    def get_cost_capex(config: PVSystemConfig, simulation_parameters: SimulationParameters) -> CapexCostDataClass:
        """Returns investment cost, CO2 emissions and lifetime."""
        component_type = lt.ComponentType.PV
        kpi_tag = KpiTagEnumClass.ROOFTOP_PV
        unit = lt.Units.KILOWATT
        size_of_energy_system = concrete(config.power_in_watt) * 1e-3

        capex_cost_data_class = CapexComputationHelperFunctions.compute_capex_costs_and_emissions(
            simulation_parameters=simulation_parameters,
            component_type=component_type,
            unit=unit,
            size_of_energy_system=size_of_energy_system,
            config=config,
            kpi_tag=kpi_tag,
        )
        config = CapexComputationHelperFunctions.overwrite_config_values_with_new_capex_values(
            config=config, capex_cost_data_class=capex_cost_data_class
        )

        return capex_cost_data_class

    def get_cost_facts(self) -> ComponentCostFacts:
        """Cost facts for the lifecycle cost engine (roadmap/cost_spec.md §3.3, §9.1).

        Declares the PV array as one priced subject: a `PV` entry of the cost database, sized by
        its **installed module power in kW**. The config holds that power in *watts*, so the
        `1e-3` is the conversion into the kilowatts the database prices in (EUR/kW); without it a
        10 kW array would be costed as if it were 10 MW. Note this is the module power, not an
        area — PV is never sized in m² here, even though the sizing helper starts from roof area.

        Investment, lifetime and embodied CO2 are looked up from the versioned database unless the
        config carries explicit values (building sizer / RenoVisor request), which are then passed
        through as per-field overrides with a mandatory `override_source`.

        Returns:
            The facts for this PV system; never None, since the class declares `PRICED`.
        """
        config = self.config
        return ComponentCostFacts(
            asset_class=lt.ComponentType.PV,
            size=concrete(config.power_in_watt) * 1e-3,
            size_unit=lt.Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.ROOFTOP_PV,
            investment_cost_override_in_euro=config.investment_costs_in_euro,
            lifetime_override_in_years=config.lifetime_in_years,
            embodied_co2_override_in_kg=config.device_co2_footprint_in_kg,
            # Any of the three overrides makes the facts overridden, so any of them needs the
            # provenance §3.10 requires: keying only on the investment left a config-declared
            # lifetime or embodied-CO2 override sourceless, which strict mode rejects and the
            # provenance ledger records as unattributed.
            override_source=(
                "component config (e.g. building_sizer / RenoVisor request)"
                if (
                    config.investment_costs_in_euro is not None
                    or config.lifetime_in_years is not None
                    or config.device_co2_footprint_in_kg is not None
                )
                else None
            ),
        )

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        # pylint: disable=unused-argument
        """Calculate OPEX costs, consisting of maintenance costs for PV."""
        production_in_kwh: float = 0.0
        for index, output in enumerate(all_outputs):
            if (
                output.component_name == self.component_name
                and output.load_type == lt.LoadTypes.ELECTRICITY
                and output.field_name == self.ElectricityEnergyOutput
                and output.unit == lt.Units.WATT_HOUR
            ):
                production_in_kwh = sum(postprocessing_results.iloc[:, index]) * 1e-3

        # for production use negative value (co2 and revenue is handled by electricity meter)
        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=0,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=0,
            total_consumption_in_kwh=(-1) * production_in_kwh,
            loadtype=lt.LoadTypes.ELECTRICITY,
            kpi_tag=KpiTagEnumClass.ROOFTOP_PV,
        )

        return opex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """PV System KPIs.

        Calculates KPIs for the respective component and return
        all KPI entries as list.
        """
        return []

    def get_default_connections_from_weather(self):
        """Get default connections from weather."""

        connections = []
        weather_classname = Weather.get_classname()
        connections.append(
            cp.ComponentConnection(
                PVSystem.TemperatureOutside,
                weather_classname,
                Weather.TemperatureOutside,
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.DirectNormalIrradiance,
                weather_classname,
                Weather.DirectNormalIrradiance,
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.DirectNormalIrradianceExtra,
                weather_classname,
                Weather.DirectNormalIrradianceExtra,
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.DiffuseHorizontalIrradiance,
                weather_classname,
                Weather.DiffuseHorizontalIrradiance,
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.GlobalHorizontalIrradiance,
                weather_classname,
                Weather.GlobalHorizontalIrradiance,
            )
        )
        connections.append(cp.ComponentConnection(PVSystem.Azimuth, weather_classname, Weather.Azimuth))
        connections.append(
            cp.ComponentConnection(
                PVSystem.ApparentZenith,
                weather_classname,
                Weather.ApparentZenith,
            )
        )
        connections.append(cp.ComponentConnection(PVSystem.WindSpeed, weather_classname, Weather.WindSpeed))
        return connections

    def i_simulate(
        self,
        timestep: int,
        stsv: cp.SingleTimeStepValues,
        force_convergence: bool,
    ) -> None:
        """Simulate the component by looking up the precomputed power ratio.

        The AC power ratios for the whole simulation period are computed in one
        vectorized pvlib run (or loaded from the cache file) during
        ``i_prepare_simulation``, so simulating a timestep reduces to indexing
        into that array and scaling by the configured peak power. The weather
        input channels declared in ``__init__`` are therefore not read here;
        they remain wired to document and enforce the dependency on the weather
        component. When predictive control is active, the rolling forecast over
        the prediction horizon is additionally published to the dynamic
        simulation repository for the controller to consume.
        """
        ac_power_in_watt = self.ac_power_ratios_for_all_timesteps_output[timestep] * self.peak_power_in_watt
        dc_power_in_watt = self.dc_power_ratios_for_all_timesteps[timestep] * self.peak_power_in_watt
        solar_power_in_watt = self.solar_power_ratios_for_all_timesteps[timestep] * self.peak_power_in_watt
        inverter_loss_in_watt = dc_power_in_watt - ac_power_in_watt
        heat_to_heated_zone_in_watt, heat_loss_in_watt = self.released_heat_in_watt(
            self.installation_location, inverter_loss_in_watt
        )

        stsv.set_output_value(self.electricity_output_channel, ac_power_in_watt)
        stsv.set_output_value(self.solar_power_on_modules_channel, solar_power_in_watt)
        stsv.set_output_value(self.dc_power_channel, dc_power_in_watt)
        stsv.set_output_value(self.module_loss_channel, solar_power_in_watt - dc_power_in_watt)
        stsv.set_output_value(self.heat_to_heated_zone_channel, heat_to_heated_zone_in_watt)
        stsv.set_output_value(self.heat_loss_channel, heat_loss_in_watt)
        stsv.set_output_value(
            self.electricity_energy_output_channel,
            ac_power_in_watt * self.my_simulation_parameters.seconds_per_timestep / 3600,
        )

        if self.pvconfig.predictive_control and self.pvconfig.prediction_horizon is not None:
            last_forecast_timestep = int(
                timestep + self.pvconfig.prediction_horizon / self.my_simulation_parameters.seconds_per_timestep
            )
            last_forecast_timestep = min(
                last_forecast_timestep, len(self.ac_power_ratios_for_all_timesteps_output)
            )
            pvforecast = [
                self.ac_power_ratios_for_all_timesteps_output[t] * self.peak_power_in_watt
                for t in range(timestep, last_forecast_timestep)
            ]
            self.simulation_repository.set_dynamic_entry(
                component_type=lt.ComponentType.PV,
                source_weight=self.pvconfig.source_weight,
                entry=pvforecast,
            )

    @staticmethod
    def released_heat_in_watt(
        installation_location: lt.InstallationLocation, inverter_loss_in_watt: float
    ) -> Tuple[float, float]:
        """Return the inverter's two released-heat outputs of one step: into the heated zone, and out of the house, in W.

        The location fills one of them with the inverter's loss and leaves the other 0
        (:attr:`hisim.loadtypes.InstallationLocation.releases_into_heated_zone`). For example, 120 W of inverter loss
        give ``(120.0, 0.0)`` in the heated zone and ``(0.0, 120.0)`` in an unheated space or outdoors. Two fixed
        outputs, rather than one whose port follows the location, keep the array's wiring the same in every house
        (owner decision D-h of ``roadmap/device_location_spec.md``).

        Args:
            installation_location: Where the inverter stands.
            inverter_loss_in_watt: The inverter's loss of the step, the DC minus the AC power, in W.

        Returns:
            The values of :attr:`HeatToHeatedZoneInWatt` and :attr:`HeatLossInWatt`, in W.
        """
        if installation_location.releases_into_heated_zone:
            return inverter_loss_in_watt, 0.0
        return 0.0, inverter_loss_in_watt

    def i_save_state(self) -> None:
        """Saves the state."""
        pass

    def i_restore_state(self) -> None:
        """Restores the state."""
        pass

    def write_to_report(self):
        """Write to the report."""
        return self.pvconfig.get_string_dict()

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Doublechecks."""
        pass

    def i_prepare_simulation(self) -> None:
        """Prepare the component by computing or loading the whole simulation period's PV output.

        On a cache hit, the AC, DC and solar power ratios for every timestep are read from the
        binary cache entry. On a cache miss, the producer computes them from the weather
        series over the run's window the weather component published, in one vectorized pvlib
        run, and the result is written to the cache file immediately, so even
        simulations that are interrupted later still populate the cache. After
        that, ``i_simulate`` only performs array lookups.

        What the entry is filed under changed with the producer
        (``roadmap/cache_service_spec.md`` §3): the key is built from the
        calculation's own code and inputs rather than from this component's
        configuration JSON, and it carries the weather's key by reference, so an
        edit to either calculation -- or to a weather file, or to a module
        database -- files the series somewhere else by itself.

        The configured peak power is resolved and checked here once, as ``peak_power_in_watt``, which
        every step multiplies the three ratios with. The generic inverter's size is logged before the
        cache is consulted, so a run records it whether its series was cached or computed.
        """
        self.peak_power_in_watt = self.require_valid_peak_power_in_watt()
        self.log_generic_inverter_size()
        calculation_inputs = self.build_calculation_inputs()
        entry = self.cache_entry(calculation_inputs)

        if entry.exists:
            log.information(f"Get PV results from cache: {entry.path}")
            cached_frame = read_pv_series(entry.path)
            self.ac_power_ratios_for_all_timesteps_output = cached_frame[PvSeriesColumn.AC_POWER_RATIO.value].tolist()
            self.dc_power_ratios_for_all_timesteps = cached_frame[PvSeriesColumn.DC_POWER_RATIO.value].tolist()
            self.solar_power_ratios_for_all_timesteps = cached_frame[
                PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value
            ].tolist()

            if len(self.ac_power_ratios_for_all_timesteps_output) != self.my_simulation_parameters.timesteps:
                raise ValueError(
                    f"Reading the cached PV values seems to have failed. "
                    f"Expected {self.my_simulation_parameters.timesteps} values, "
                    f"but got {len(self.ac_power_ratios_for_all_timesteps_output)}"
                )
        else:
            log.information(f"PV series cache miss: computing it and filing it at {entry.path}")
            produced_frame = calculation.produce_pv_series(calculation_inputs)
            self.ac_power_ratios_for_all_timesteps_output = produced_frame[PvSeriesColumn.AC_POWER_RATIO.value].tolist()
            self.dc_power_ratios_for_all_timesteps = produced_frame[PvSeriesColumn.DC_POWER_RATIO.value].tolist()
            self.solar_power_ratios_for_all_timesteps = produced_frame[
                PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value
            ].tolist()

            if len(self.ac_power_ratios_for_all_timesteps_output) != self.my_simulation_parameters.timesteps:
                raise ValueError(
                    f"The computed PV values have the wrong length. "
                    f"Expected {self.my_simulation_parameters.timesteps} values, "
                    f"but got {len(self.ac_power_ratios_for_all_timesteps_output)}. "
                    f"The weather series in this simulation's sim repository "
                    f"do not match the simulation parameters."
                )

            # write the cache right away so that even interrupted simulations
            # profit from the computation on the next run
            with entry.writing() as temporary_cache_filepath:
                write_pv_series(produced_frame, temporary_cache_filepath)

    def require_valid_peak_power_in_watt(self) -> float:
        """Return the configured peak power after refusing a value no array can have.

        The ratios the producer returns are multiplied by this number in every step, so a NaN typed into a
        configuration would otherwise turn every output into NaN and fail only after the run, without naming
        the field. For example, ``power_in_watt: .nan`` is refused here with the component's name.

        Returns:
            float: the array's peak power, in W; finite and not negative.

        Raises:
            ValueError: if the peak power is not finite or is negative.
        """
        peak_power_in_watt = float(concrete(self.pvconfig.power_in_watt))
        if not math.isfinite(peak_power_in_watt) or peak_power_in_watt < 0.0:
            raise ValueError(
                f"{self.component_name}: power_in_watt must be a finite number of watts of at least 0, not {peak_power_in_watt}."
            )
        return peak_power_in_watt

    def log_generic_inverter_size(self) -> None:
        """Log the AC rating the generic PVWatts inverter gets for this array; a named row or no inverter logs nothing.

        For example: "PVSystem: generic PVWatts V5 inverter of 9090.91 W AC for 10000.00 W of modules (DC/AC ratio
        1.1)."
        """
        if not self.pvconfig.integrate_inverter or not calculation.is_generic_inverter(self.pvconfig.inverter_name):
            return
        rated_ac_power_in_watt = PvWattsInverter.rated_ac_power_in_watt(self.peak_power_in_watt)
        log.information(
            f"{self.component_name}: generic PVWatts V5 inverter of {rated_ac_power_in_watt:.2f} W AC for "
            f"{self.peak_power_in_watt:.2f} W of modules (DC/AC ratio {PvWattsInverter.DC_AC_RATIO:g})."
        )

    def build_calculation_inputs(self) -> PvSeriesInputs:
        """Build the DTO the PV producer is a pure function of.

        Everything the calculation depends on is extracted here from the configuration, the
        simulation parameters and the weather component's publications, and nothing else: the
        module and inverter databases enter as the hashes of their contents rather than as their
        paths, and the weather enters as the key of the series it published plus the series
        themselves as payload, which is how the two keys chain (spec §3.1). What the component
        keeps to itself -- its name, the array's peak power and the share it was sized with, the
        predictive-control flag, cost, CO2 and display settings -- is not part of the calculation
        and therefore not part of its key.

        Returns:
            PvSeriesInputs: the producer's single argument.
        """
        module_database_path = self.database_path(self.pvconfig.module_database)
        uses_inverter_database = self.pvconfig.integrate_inverter and not calculation.is_generic_inverter(
            self.pvconfig.inverter_name
        )
        inverter_database_path = (
            self.database_path(self.pvconfig.inverter_database) if uses_inverter_database else None
        )
        inverter_database_content_hash = (
            calculation.content_hash(inverter_database_path) if uses_inverter_database else None
        )
        return PvSeriesInputs(
            weather_artifact_key=self.weather_artifact_key(),
            module_database=self.pvconfig.module_database,
            module_name=self.pvconfig.module_name,
            inverter_database=self.pvconfig.inverter_database,
            inverter_name=self.pvconfig.inverter_name,
            integrate_inverter=self.pvconfig.integrate_inverter,
            load_module_data=self.pvconfig.load_module_data,
            module_database_content_hash=calculation.content_hash(module_database_path),
            inverter_database_content_hash=inverter_database_content_hash,
            # float() rather than the field as it stands: the geometry is declared as a float, but a
            # Python setup writing ``tilt=30`` hands over an int, while the same system read from a
            # YAML file arrives as 30.0. Canonical JSON renders the two differently, so without this
            # the identical array would be computed twice and filed under two keys.
            tilt_in_degrees=float(self.pvconfig.tilt),
            azimuth_in_degrees=float(self.pvconfig.azimuth),
            number_of_timesteps=self.my_simulation_parameters.timesteps,
            window_start=self.my_simulation_parameters.start_date.isoformat(),
            module_database_path=module_database_path,
            inverter_database_path=inverter_database_path,
            weather_series=self.read_weather_series(),
        )

    def database_path(self, database: PVLibModuleAndInverterEnum) -> Optional[str]:
        """Return the bundled file a module or inverter database is read from on this machine.

        The mapping from a database to its file is the producer's (it decides what the calculation
        reads); resolving that file to a path under ``hisim/inputs`` is this component's, because
        ``HISIMPATH`` is component-layer knowledge a producer may not import.

        Args:
            database: the module or inverter database the configuration names.

        Returns:
            Optional[str]: the path, or ``None`` when the parameters are fetched from pvlib online
                (``load_module_data``) or the database has no bundled file at all -- in which case the
                producer refuses it, as it always has.
        """
        if self.pvconfig.load_module_data:
            return None
        file_key = calculation.DATABASE_FILE_KEYS.get(database)
        if file_key is None:
            return None
        return str(utils.HISIMPATH["photovoltaic"][file_key])

    def weather_artifact_key(self) -> str:
        """Return the identity of the weather series this run computes from.

        The weather component publishes the digest of its series' cache key when it prepares; it is
        key material here, and it is what makes the PV key change when anything about the weather
        changes (spec §3.1). Its absence means the same thing the missing weather series mean, and is
        reported the same way.

        Returns:
            str: the weather's artifact key.

        Raises:
            KeyError: if the weather component has not prepared before this one.
        """
        if not self.simulation_repository.entry_exists(Weather.SERIES_ARTIFACT_KEY):
            raise KeyError(
                "The weather series' artifact key was not found in the sim "
                "repository. Please check in your system setup that the "
                "weather component is added to the simulator before the pv "
                "system; its i_prepare_simulation publishes this key."
            )
        return str(self.simulation_repository.get_entry(Weather.SERIES_ARTIFACT_KEY))

    def read_weather_series(self) -> PvWeatherSeries:
        """Take the weather series the producer computes from out of the per-simulation repository.

        The weather component publishes each of its series over the run's window: one value per
        timestep of the simulated period, in the order the simulation steps through it. This is
        exactly what the producer computes the PV output from, so the series are handed on unchanged.
        A run that starts on 1 July reads July: the weather looks the run's start up in its series
        (:meth:`hisim.components.weather.Weather.run_window_of`).

        Returns:
            PvWeatherSeries: the eight series over the run's window.

        Raises:
            KeyError: if the weather component has not prepared before this one.
            ValueError: if a published series does not have one value per timestep of the run.
        """
        # The Weather publishes its series into this simulation's repository in its own
        # i_prepare_simulation. prepare_calculation walks the components in the order the setup
        # added them, so a Weather added after this component has not published yet and the lookup
        # below would fail with a bare key name. Say what to do instead.
        if not self.simulation_repository.entry_exists(Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE):
            raise KeyError(
                "The weather series over the run's window were not found in this simulation's "
                "sim repository. Please check in your system setup that the "
                "weather component is added to the simulator before the pv "
                "system; its i_prepare_simulation publishes these series."
            )

        series = {
            "dni_extra": Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE_EXTRA,
            "dni": Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE,
            "dhi": Weather.RUN_WINDOW_DIFFUSE_HORIZONTAL_IRRADIANCE,
            "ghi": Weather.RUN_WINDOW_GLOBAL_HORIZONTAL_IRRADIANCE,
            "azimuth": Weather.RUN_WINDOW_AZIMUTH,
            "apparent_zenith": Weather.RUN_WINDOW_APPARENT_ZENITH,
            "temperature": Weather.RUN_WINDOW_TEMPERATURE_OUTSIDE,
            "wind_speed": Weather.RUN_WINDOW_WIND_SPEED,
        }
        number_of_timesteps = self.my_simulation_parameters.timesteps
        values_per_series = {name: self.simulation_repository.get_entry(key) for name, key in series.items()}
        for name, values in values_per_series.items():
            if len(values) != number_of_timesteps:
                raise ValueError(
                    f"The weather series '{series[name]}' in this simulation's sim repository "
                    f"holds {len(values)} values but the simulation has "
                    f"{number_of_timesteps} timesteps. The series do not match the "
                    f"simulation parameters (wrong resolution or duration)."
                )
        return PvWeatherSeries.of(**values_per_series)

    def cache_entry(self, calculation_inputs: PvSeriesInputs) -> CacheEntry:
        """Look the produced series up in the cache under the key of the producer that makes it.

        The key is ``sha256(artifact kind : code fingerprint : third-party fingerprint : DTO JSON)``
        (``roadmap/cache_service_spec.md`` §3). The two fingerprints are read from the producer
        module's import closure, which includes the binary ``.npy`` serializer and deserializer, so
        an edit to the calculation or its on-disk format invalidates the entry by itself without
        manual version suffixes, and the DTO carries the weather's own key, so an edit to the
        weather invalidates it too.

        Args:
            calculation_inputs: the DTO from :meth:`build_calculation_inputs`.

        Returns:
            CacheEntry: where the entry is or will be, and whether it is there.
        """
        key = CacheKey.for_producer(ARTIFACT_KIND, calculation, calculation_inputs)
        return CacheClient.from_environment().lookup_producer(key, self.my_simulation_parameters.cache_locations())

    def interpolate(self, pd_database: Any, year: Any) -> Any:
        """Interpolates."""
        lastday = pd.Series(
            pd_database[-1],
            index=[pd.to_datetime(datetime.datetime(year, 12, 31, 22, 59), utc=True).tz_convert("Europe/Berlin")],
        )

        pd_database = pd_database.append(lastday)
        pd_database = pd_database.sort_index()
        return pd_database.resample("1min").asfreq().interpolate(method="linear").tolist()


# The public name of this class is the package, not the submodule.
PVSystem.__module__ = "hisim.components.generic_pv_system"
