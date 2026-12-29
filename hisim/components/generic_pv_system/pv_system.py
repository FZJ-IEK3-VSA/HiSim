"""The PV system component: the array around the cached series.

Part of the ``hisim.components.generic_pv_system`` package (see the package ``__init__`` for the
layout): this module holds the component, which simulates the electricity generation of a photovoltaic
installation from weather data and the array's peak power. Its configuration is in
:mod:`hisim.components.generic_pv_system.config`, and the calculation itself in
:mod:`hisim.components.generic_pv_system.calculation` -- a static producer whose cache key carries a
fingerprint of its own source and of the weather series it consumes, so a change to either can no longer
be served from a cache written before it (``roadmap/cache_service_spec.md`` §3). The preparation phase runs it
before sizing (:mod:`hisim.components.generic_pv_system.preparation`).

What is left here is the component around that series: its inputs and outputs, the peak power it scales the
ratios with, and the cost and KPI declarations.
"""

import datetime
import math
from typing import Any, ClassVar, List, Optional, Tuple

import pandas as pd

from hisim import component as cp, loadtypes as lt, log, utils
from hisim.components.generic_pv_system import calculation
from hisim.components.generic_pv_system.calculation import PvWattsInverter
from hisim.components.generic_pv_system.config import PVSystemConfig

# The package's ``__init__`` offers the two codec functions as names of this module. It is part of every PV cache key, so
# the names stay here until a change that moves the keys anyway.
from hisim.components.generic_pv_system.preparation import PvPowerRatioSeries, PvSeriesStep, read_pv_series, write_pv_series  # noqa: F401  # pylint: disable=unused-import
from hisim.config import DisplayConfig, concrete
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance
from hisim.contracts.energy_ports import EnergyPort, StatisticTag
from hisim.contracts.kpi_names import PhotovoltaicKpiNames
from hisim.contracts.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.preparation.step import PreparedKind
from hisim.simulationparameters import SimulationParameters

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


class PVSystem(cp.PhysicsComponent):
    """Simulates PV Output based on weather data and peak power.

    Parameters
    ----------
    time : int, optional
        Simulation timeline. The default is 2019.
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
    a 10 kWp array of the default modules receives 44.0 kW of sunlight, gives 7.73 kW DC after the system losses and
    7.50 kW AC through its 9.09 kW generic PVWatts inverter, and so loses 36.3 kW on the roof and 0.24 kW in its inverter.

    Dirt, shade, cables and faults (:attr:`PVSystemConfig.system_loss_in_percent`) come off the DC power before the
    inverter converts or limits it, because they lower the power that reaches it. So an array can deliver up to its
    inverter's rating, and the inverter works at the lower load. The electricity they cost counts to the modules' loss,
    as sunlight that is not converted.
    """

    # Lifecycle cost engine declaration (roadmap/cost_spec.md §9.2).
    cost_relevance = CostRelevance.PRICED

    #: The most an array's inverters may draw at night, in W per W of the modules' peak power. Of the inverters up to 2 kW in
    #: the bundled CEC and Sandia files the highest night draw is 0.80 % of the rating (Heart Transverter HT2000), and the
    #: rating may be twice the module's peak power (``MAX_PACO_PER_MODULE_PEAK_POWER``). That gives 1.6 %, rounded up here. A
    #: larger draw is a wrong sign and no night draw.
    LARGEST_NIGHT_DRAW_PER_PEAK_POWER: ClassVar[float] = 0.02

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
    #: The modules' DC power at their maximum power point after the system losses, the power the inverter receives, in W.
    DcPowerInWatt = "DcPowerInWatt"
    #: What does not reach the inverter: the solar power on the modules minus the DC power, in W.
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
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initialize the class."""
        self.my_simulation_parameters = my_simulation_parameters
        self.pvconfig = config
        #: The array's power ratios over the run's window, a reference to the calculation's prepared result. Set in
        #: i_prepare_simulation.
        self.power_ratio_series: PvPowerRatioSeries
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
            statistic=self.statistic_tag(),
        )

        self.electricity_energy_output_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricityEnergyOutput,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT_HOUR,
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
                "The modules' DC power at their maximum power point after the system losses, in W: the power the inverter receives. It equals "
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
                "What does not reach the inverter as DC power, in W: the solar power on the modules minus the DC power, system losses included. "
                "It is counted as unconverted sunlight that stays on the roof."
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

    def statistic_tag(self) -> Optional[StatisticTag]:
        """Return the statistic tag of the electricity output: the array's peak power and the area of its modules.

        The area is the one the solar power on the modules is computed for, so the report's irradiation is the
        simulated one: 10 kW of the CEC module "Trina Solar TSM-435NE09RC.05" (435.16 W, 1.98 m²) have 45.5 m².

        Returns:
            The tag, or ``None`` for an array of 0 W, which has no yield per kW and no modules.

        Raises:
            ValueError: If the peak power is not finite or is negative.
            KeyError: If the module is not in its database.
        """
        peak_power_in_watt = self.require_valid_peak_power_in_watt()
        if peak_power_in_watt == 0.0:
            return None
        return StatisticTag(
            lt.StatisticRole.ELECTRIC_OUTPUT_POWER,
            rated_in_watt=peak_power_in_watt,
            module_area_in_square_metre=PvSeriesStep.module_area_in_square_metre(self.pvconfig, peak_power_in_watt),
        )

    def get_cost_facts(self) -> ComponentCostFacts:
        """Cost facts for the lifecycle cost engine (roadmap/cost_spec.md §3.3, §9.1).

        Declares the PV array as one priced subject: a `PV` entry of the cost database, sized by
        its **installed module power in kW**. The config holds that power in *watts*, so the
        `1e-3` is the conversion into the kilowatts the database prices in (EUR/kW); without it a
        10 kW array would be costed as if it were 10 MW. Note this is the module power, not an
        area — PV is never sized in m² here, even though the sizing helper starts from roof area.

        Investment, lifetime and embodied CO2 come from the cost database.

        Returns:
            The facts for this PV system; never None, since the class declares `PRICED`.
        """
        config = self.config
        return ComponentCostFacts(
            asset_class=lt.ComponentType.PV,
            size=concrete(config.power_in_watt) * 1e-3,
            size_unit=lt.Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.ROOFTOP_PV,
        )

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Return the AC electricity this array generated over the run, in kWh, as its component KPI.

        Each array reports its own unrounded production under ``KpiTagEnumClass.ROOFTOP_PV`` so multi-array
        buildings keep per-instance yields beside the building's derived ``General`` total. What a named microinverter
        draws at night, a small negative power, counts as consumption and is not subtracted, by the rule of the
        building's total (:meth:`KpiHelperClass.generated_power_in_watt`). For example, an array of 5 kW delivering
        2,000 W for 2 hours and drawing 10 W at night reports 4.0 kWh.

        Args:
            all_outputs: Every output of the run, in column order.
            postprocessing_results: The per-step values of every output of the run, each in its declared unit.

        Returns:
            A one-element list containing this array's unrounded ``PV production`` entry in kWh.

        Raises:
            ValueError: If ``all_outputs`` holds no ``ElectricityOutput`` output in W for this array, or if its power is
                missing in a step or lower than any night draw (:attr:`LARGEST_NIGHT_DRAW_PER_PEAK_POWER`).
        """
        ac_power_in_watt = KpiHelperClass.output_series(
            all_outputs=all_outputs,
            results=postprocessing_results,
            component_name=self.component_name,
            field_name=self.ElectricityOutput,
            unit=lt.Units.WATT,
        )
        peak_power_in_watt = self.require_valid_peak_power_in_watt()
        largest_draw_in_watt = self.LARGEST_NIGHT_DRAW_PER_PEAK_POWER * peak_power_in_watt
        if not (ac_power_in_watt >= -largest_draw_in_watt).all():
            raise ValueError(
                f"{self.component_name} reports an AC power of {ac_power_in_watt.min()} W; an inverter of {peak_power_in_watt} W of "
                f"modules draws at most {largest_draw_in_watt} W at night, so the sign of the power is wrong or a value is missing."
            )
        pv_production_in_kwh = KpiHelperClass.compute_total_energy_from_power_timeseries(
            power_timeseries_in_watt=KpiHelperClass.generated_power_in_watt(ac_power_in_watt.to_frame()),
            time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
        )
        return [
            KpiEntry(
                name=PhotovoltaicKpiNames.PRODUCTION,
                unit="kWh",
                value=pv_production_in_kwh,
                tag=KpiTagEnumClass.ROOFTOP_PV,
                description=self.component_name,
            )
        ]

    def get_default_connections_from_weather(self):
        """Get default connections from weather."""

        connections = []
        weather_classname = "Weather"
        connections.append(
            cp.ComponentConnection(
                PVSystem.TemperatureOutside,
                weather_classname,
                "TemperatureOutside",
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.DirectNormalIrradiance,
                weather_classname,
                "DirectNormalIrradiance",
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.DirectNormalIrradianceExtra,
                weather_classname,
                "DirectNormalIrradianceExtra",
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.DiffuseHorizontalIrradiance,
                weather_classname,
                "DiffuseHorizontalIrradiance",
            )
        )
        connections.append(
            cp.ComponentConnection(
                PVSystem.GlobalHorizontalIrradiance,
                weather_classname,
                "GlobalHorizontalIrradiance",
            )
        )
        connections.append(cp.ComponentConnection(PVSystem.Azimuth, weather_classname, "Azimuth"))
        connections.append(
            cp.ComponentConnection(
                PVSystem.ApparentZenith,
                weather_classname,
                "ApparentZenith",
            )
        )
        connections.append(cp.ComponentConnection(PVSystem.WindSpeed, weather_classname, "WindSpeed"))
        return connections

    def i_simulate(
        self,
        timestep: int,
        stsv: cp.SingleTimeStepValues,
        force_convergence: bool,
    ) -> None:
        """Simulate the component by looking up the precomputed power ratio.

        The power ratios for the whole simulation period are computed in one
        vectorized pvlib run (or loaded from the cache file) in the preparation
        phase, so simulating a timestep reduces to indexing
        into those arrays and scaling by the configured peak power; the system
        losses are already in the DC and the AC ratio. The weather
        input channels declared in ``__init__`` are therefore not read here;
        they remain wired to document and enforce the dependency on the weather
        component.
        """
        # item() gives a Python float, with which the arithmetic below is faster than with a numpy scalar.
        ac_power_in_watt = self.power_ratio_series.ac_power_ratio.item(timestep) * self.peak_power_in_watt
        dc_power_in_watt = self.power_ratio_series.dc_power_ratio.item(timestep) * self.peak_power_in_watt
        solar_power_in_watt = self.power_ratio_series.solar_power_on_modules_ratio.item(timestep) * self.peak_power_in_watt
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
        """Look the array's power ratios up in the calculation's prepared series and check its peak power.

        The preparation phase read or computed the ratios before sizing (``PV_POWER_RATIO_SERIES``,
        :class:`hisim.components.generic_pv_system.preparation.PvSeriesStep`); nothing is computed here. A component whose
        configuration did not pass the phase raises :class:`hisim.preparation.store.SeriesNotPreparedError`.

        The configured peak power is resolved and checked here once, as ``peak_power_in_watt``, which
        every step multiplies the ratios with; the system losses are already in the DC and the AC ratio. The generic
        inverter's size is logged.
        """
        self.peak_power_in_watt = self.require_valid_peak_power_in_watt()
        self.log_generic_inverter_size()
        self.power_ratio_series = self.prepared_series.result_for(self.component_name, PreparedKind.PV_POWER_RATIO_SERIES)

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
