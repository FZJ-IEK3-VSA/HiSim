"""Stratified space-heating buffer storage component: N explicit layers, interchangeable with ``SimpleHotWaterStorage``.

Holds :class:`StratifiedHotWaterStorageConfig` and :class:`StratifiedHotWaterStorage`. The component exposes exact interface parity with
:class:`~hisim.components.simple_water_storage.SimpleHotWaterStorage` (inputs, outputs, fluid loops, energy ports,
default connections, sizing laws and economics), while integrating ``N >= 2`` equal-volume horizontal water layers
through :class:`~hisim.components.stratified_dhw_storage.layers.StratifiedLayers`, several sub-steps
per step where water flows, with direct (no-coil) hydraulic ports for the generator and heat-distribution circuits.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from typing import ClassVar, Dict, List, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

import hisim.component as cp
from hisim import hydronics, loadtypes as lt, utils
from hisim.component import ComponentInput, ComponentOutput, SingleTimeStepValues
from hisim.components.simple_water_storage import HotWaterStorageSizingEnum, PositionHotWaterStorageInSystemSetup, SimpleHotWaterStorageConfig, SimpleWaterStorage
from hisim.components.stratified_dhw_storage.layers import InvertedCoilPortsError, InvertedSensorPocketsError, LayerStep, LayerWeights, StratifiedLayers
from hisim.config import ComponentID, ConfigBase, DisplayConfig, FactContribution, Sizable, Size, SizingContext, SizingLaw, concrete, preset, sized_field
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort, FluidLoop, LoopFluid, StatisticTag
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters


class WholeStepsTooLongError(ValueError):
    """The run's steps are longer than 600 s, but its part-load threshold makes every circuit of the buffer run whole steps."""


@dataclass_json
@dataclass
class StratifiedHotWaterStorageConfig(ConfigBase):
    """Configuration of :class:`StratifiedHotWaterStorage`, the N-layer stratified space-heating buffer.

    Carries the shared space-heating buffer fields and sizing laws of :class:`SimpleHotWaterStorageConfig` (volume
    sized from the generator's maximal thermal power and ``sizing_option``, installation location following the
    technical room, wall U-value, parallel/series position) plus the stratification geometry (layer count, direct
    hydraulic port heights for the generator and heat-distribution circuits, upper/mid/lower sensor pocket heights
    and effective vertical conductivity).
    """

    MAIN_CLASS = "hisim.components.stratified_hot_water_storage.StratifiedHotWaterStorage"

    #: Litres of buffer volume per kilowatt of installed generator power, matching :class:`SimpleHotWaterStorageConfig`.
    LITRES_PER_KILOWATT_BY_SIZING_OPTION: ClassVar[Dict[HotWaterStorageSizingEnum, float]] = (
        SimpleHotWaterStorageConfig.LITRES_PER_KILOWATT_BY_SIZING_OPTION
    )

    #: Sizing law of the vessel's volume: identical to :attr:`SimpleHotWaterStorageConfig.VOLUME_LAW`.
    VOLUME_LAW: ClassVar[SizingLaw] = SimpleHotWaterStorageConfig.VOLUME_LAW

    component_id: ComponentID
    #: Heat the vessel loses to its surroundings, per square metre of surface and kelvin of difference: the value of the
    #: mixed buffer, whose source stands at :attr:`SimpleHotWaterStorageConfig.heat_transfer_coefficient_in_watt_per_m2_per_kelvin`.
    heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = dataclasses.field(
        default=2.0, metadata={"unit": lt.Units.WATT_PER_SQUARE_METER_PER_KELVIN}
    )
    #: Where the vessel sits, which decides its wiring: only ``PARALLEL_TO_HEAT_SOURCE`` declares generator inputs.
    position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup = (
        PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE
    )
    #: Which kind of generator this vessel buffers, selecting the litres-per-kW factor of :data:`VOLUME_LAW`.
    sizing_option: HotWaterStorageSizingEnum = HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM
    #: Volume of the vessel. Sizable: left ``AUTO`` it is computed by :data:`VOLUME_LAW` from the generator's power.
    volume_heating_water_storage_in_liter: Sizable[float] = sized_field(
        rule=VOLUME_LAW,
        unit=lt.Units.LITER,
        note="the generator's power in kW times the litres per kW of the sibling sizing_option",
    )
    #: Where the vessel stands: in the heated zone, in an unheated space or outdoors. Sizable: left ``AUTO`` it follows
    #: the building's technical room (``technical_room_location``).
    installation_location: Sizable[lt.InstallationLocation] = sized_field(
        rule=Size.TECHNICAL_ROOM_LOCATION, value_type=lt.InstallationLocation
    )
    #: Number of equal-volume horizontal water layers ``N >= 2``. The default is that of ``StratifiedDHWStorage``,
    #: whose layers this buffer uses.
    number_of_layers: int = 10
    # The six port heights are estimates: a buffer with four pipes, connected at the top and at the bottom of the tank.
    #: Primary generator supply port height as a fraction of tank height from the bottom (direct top inlet).
    primary_generator_inlet_height_as_fraction_of_height: float = 1.0
    #: Primary generator return port height as a fraction of tank height from the bottom (direct bottom return).
    primary_generator_outlet_height_as_fraction_of_height: float = 0.0
    #: Secondary generator supply port height as a fraction of tank height from the bottom (direct top inlet).
    secondary_generator_inlet_height_as_fraction_of_height: float = 1.0
    #: Secondary generator return port height as a fraction of tank height from the bottom (direct bottom return).
    secondary_generator_outlet_height_as_fraction_of_height: float = 0.0
    #: Heat-distribution supply draw port height as a fraction of tank height from the bottom (direct top draw).
    heat_distribution_outlet_height_as_fraction_of_height: float = 1.0
    #: Heat-distribution return port height as a fraction of tank height from the bottom (direct bottom return).
    heat_distribution_inlet_height_as_fraction_of_height: float = 0.0
    # The three sensor pockets are diagnostic; no controller reads them. Their heights are estimates: the middle of the
    # tank and one fifth of its height from either end.
    #: Upper sensor pocket height as a fraction of tank height from the bottom (diagnostic pocket).
    upper_sensor_height_as_fraction_of_height: float = 0.8
    #: Mid sensor pocket height as a fraction of tank height from the bottom (diagnostic pocket).
    mid_sensor_height_as_fraction_of_height: float = 0.5
    #: Lower sensor pocket height as a fraction of tank height from the bottom (diagnostic pocket).
    lower_sensor_height_as_fraction_of_height: float = 0.2
    #: Effective vertical conductivity of the water and the tank's steel shell together, in W/(m K): an estimate. The sum by
    #: which ``StratifiedDHWStorage`` gets its value would give 1.4 for a buffer of 386 l.
    effective_vertical_conductivity_in_watt_per_meter_kelvin: float = 1.0

    @staticmethod
    def sizing_facts(config: "StratifiedHotWaterStorageConfig", ctx: SizingContext) -> dict:
        """Contribute the buffer's total water heat capacity for surrounding controllers, in J/K."""
        del ctx
        return {
            "storage_heat_capacity_in_joule_per_kelvin": SimpleHotWaterStorageConfig.heat_capacity_in_joule_per_kelvin_of(
                float(concrete(config.volume_heating_water_storage_in_liter))
            )
        }

    #: Sizing facts this config contributes: identical to :attr:`SimpleHotWaterStorageConfig.SIZING_CONTRIBUTIONS`.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution.with_provenance(
            {"storage_heat_capacity_in_joule_per_kelvin": ("volume_heating_water_storage_in_liter",)},
            compute=sizing_facts,
        ),
    )

    @preset
    @classmethod
    def preset_buffer(cls, name: str) -> "StratifiedHotWaterStorageConfig":
        """The fleet's stratified space-heating buffer vessel, scaled to the generator it buffers.

        Uses ``N = 10`` layers, direct top-inlet / bottom-return generator ports (1.0 / 0.0), direct top-draw /
        bottom-return heat-distribution ports (1.0 / 0.0), and ``lambda_eff = 1.0 W/(m K)``, with volume and
        installation location left ``AUTO`` so a file switches between
        :class:`~hisim.components.simple_water_storage.SimpleHotWaterStorage` and :class:`StratifiedHotWaterStorage`
        by changing only the class path.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            StratifiedHotWaterStorageConfig: The preset configuration, with volume and installation location unsized.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass(frozen=True)
class StratifiedBufferState:
    """The stratified buffer's state between simulation steps: its N start-of-step layer temperatures.

    Layer 1 (bottom) is at index 0 and layer ``N`` (top) is at index ``N - 1``. Frozen so saving and restoring copy
    it whole without aliasing.
    """

    #: Start-of-step layer temperatures ``T0_1 .. T0_N`` from bottom to top, in °C.
    layer_temperatures_in_celsius: Tuple[float, ...]


class StratifiedHotWaterStorage(SimpleWaterStorage):
    """N-layer stratified space-heating buffer, interchangeable with ``SimpleHotWaterStorage``.

    Integrates ``N >= 2`` equal-volume horizontal water layers over each simulation step with
    :class:`~hisim.components.stratified_dhw_storage.layers.StratifiedLayers` in ``n`` sub-steps:

    * ``n = 1`` in a flow-free pass (all circuit flows are zero);
    * otherwise ``n = max(ceil(dt / 60 s), ceil(max_k Co_k), n_max)``, where ``n_max`` is the step's running maximum
      sub-step count (reset to 1 in :meth:`i_save_state` and preserved across :meth:`i_restore_state`).

    Direct hydraulic ports let heat generators inject supply at the top and draw colder return water from the bottom,
    while the heat distribution system draws warmer supply from the top and returns cooled water to the bottom.
    Buoyancy inversion merging mixes inverted layers after every sub-step (supporting both heating and cooling flows)
    while conserving total stored energy and the capacity-weighted mean temperature exactly.

    Control and coarse-step part-load outputs (``WaterTemperatureAtStartOfStepInCelsius``,
    ``WaterTemperatureAtEndOfStepInCelsius`` and the three ``Without...`` counterfactual end temperatures) publish the
    capacity-weighted mean across all layers so that part-load control above the run's part-load threshold (600 s by
    default) remains smooth across buoyancy merges and consistent with the hysteresis sensor and total buffer heat
    capacity. The mean end temperature is not exactly linear in a circuit's part-load ratio, because the circuits read
    their own layers and not the mean, so a part-load rule that lands the mixed buffer in one pass needs a few here.
    """

    cost_relevance = CostRelevance.PRICED

    #: Initial uniform water temperature of every layer before step 0, in °C (matching ``SimpleHotWaterStorage``).
    INITIAL_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 35.0

    #: Longest step in which the buffer's circuits may run whole steps, in s. In longer ones they overshoot: with whole
    #: steps the heat-pump house's buffer ended up to 2.8 K above its target at 900 s and 4.1 K at 3600 s, and its
    #: space-heating electricity left the 60 s run by up to 1.0 % and 2.3 % (a week in January and one in April 2021).
    LONGEST_WHOLE_STEP_IN_SECONDS: ClassVar[float] = 600.0

    # Inputs (exact shared interface with SimpleHotWaterStorage)
    WaterTemperatureToHeatDistribution = "WaterTemperatureToHeatDistribution"
    WaterTemperatureFromHeatDistribution = "WaterTemperatureFromHeatDistribution"
    WaterTemperatureFromHeatGenerator = "WaterTemperatureFromHeatGenerator"
    WaterTemperatureFromSecondaryHeatGenerator = "WaterTemperatureFromSecondaryHeatGenerator"
    WaterMassFlowRateFromSecondaryHeatGenerator = "WaterMassFlowRateFromSecondaryHeatGenerator"
    WaterMassFlowRateFromHeatGenerator = "WaterMassFlowRateFromHeatGenerator"
    WaterMassFlowRateFromHeatDistributionSystem = "WaterMassFlowRateFromHeatDistributionSystem"

    # Outputs (exact shared interface with SimpleHotWaterStorage)
    WaterTemperatureToHeatGenerator = "WaterTemperatureToHeatGenerator"
    WaterTemperatureToSecondaryHeatGenerator = "WaterTemperatureToSecondaryHeatGenerator"
    #: Return temperature of the heat distribution circuit entering the buffer, in °C (generator return when idle).
    HeatDistributionReturnTemperatureInCelsius = "HeatDistributionReturnTemperatureInCelsius"
    WaterMassFlowRateToHeatGenerator = "WaterMassFlowRateToHeatGenerator"
    WaterMassFlowRateToSecondaryHeatGenerator = "WaterMassFlowRateToSecondaryHeatGenerator"
    WaterMassFlowRateToHeatDistributionSystem = "WaterMassFlowRateToHeatDistributionSystem"
    WaterMeanTemperatureInStorage = "WaterMeanTemperatureInStorage"
    WaterTemperatureAtStartOfStepInCelsius = "WaterTemperatureAtStartOfStepInCelsius"
    WaterTemperatureAtEndOfStepInCelsius = "WaterTemperatureAtEndOfStepInCelsius"
    WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius"
    )
    WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius"
    )
    WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius"
    )
    ThermalEnergyInStorage = "ThermalEnergyInStorage"
    ThermalEnergyFromHeatGenerator = "ThermalEnergyFromHeatGenerator"
    ThermalEnergyFromSecondaryHeatGenerator = "ThermalEnergyFromSecondaryHeatGenerator"
    ThermalEnergyFromHeatDistribution = "ThermalEnergyFromHeatDistribution"
    ThermalEnergyIncreaseInStorage = "ThermalEnergyIncreaseInStorage"
    ThermalPowerConsumptionHeatDistribution = "ThermalPowerConsumptionHeatDistribution"
    ThermalPowerFromHeatGenerator = "ThermalPowerFromHeatGenerator"
    ThermalPowerFromSecondaryHeatGenerator = "ThermalPowerFromSecondaryHeatGenerator"

    # Stratified-only diagnostic outputs
    UpperSensorWaterTemperatureAtStartOfStepInCelsius = "UpperSensorWaterTemperatureAtStartOfStepInCelsius"
    MidSensorWaterTemperatureAtStartOfStepInCelsius = "MidSensorWaterTemperatureAtStartOfStepInCelsius"
    LowerSensorWaterTemperatureAtStartOfStepInCelsius = "LowerSensorWaterTemperatureAtStartOfStepInCelsius"
    NumberOfSubsteps = "NumberOfSubsteps"

    @staticmethod
    def layer_temperature_output_name(layer: int) -> str:
        """Return the output field name for 1-based layer ``layer``'s start-of-step temperature."""
        return f"WaterTemperatureOfLayer{layer}AtStartOfStepInCelsius"

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: StratifiedHotWaterStorageConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct the stratified space-heating buffer and declare its channels and default connections."""
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.waterstorageconfig = config
        self.position_hot_water_storage_in_system = config.position_hot_water_storage_in_system

        self.build()

        initial_layers = tuple(self.INITIAL_TEMPERATURE_IN_CELSIUS for _ in range(self.layers.number_of_layers))
        self.state = StratifiedBufferState(layer_temperatures_in_celsius=initial_layers)
        self.previous_state = dataclasses.replace(self.state)
        #: Running maximum sub-step count ``n_max`` of the current simulation step (reset in ``i_save_state``, survives
        #: ``i_restore_state``).
        self.largest_number_of_substeps_in_step: int = 1

        self._declare_inputs()
        self._declare_outputs()
        self._register_default_connections()

    def _is_parallel(self) -> bool:
        """Return whether the buffer is wired parallel to its heat source."""
        return (
            self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE
        )

    def _declare_inputs(self) -> None:
        """Declare the shared space-heating buffer inputs and fluid loops."""
        parallel = self._is_parallel()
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
        self.installation_location: lt.InstallationLocation = concrete(self.waterstorageconfig.installation_location)
        self.surrounding_temperature_channel: ComponentInput = self.add_surrounding_temperature_inputs(
            self.installation_location
        )

    def _declare_outputs(self) -> None:
        """Declare all shared space-heating buffer outputs plus layer, pocket and sub-step diagnostics."""
        parallel = self._is_parallel()
        self.water_temperature_heat_distribution_system_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureToHeatDistribution,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Sub-step mean temperature at the heat distribution's outlet height (the top layer by "
                "default), the supply temperature sent to the heat distribution system."
            ),
            fluid_loop=self.distribution_loop.temperature_out,
        )
        self.water_temperature_heat_generator_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureToHeatGenerator,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Sub-step mean temperature at the primary generator's outlet height (the bottom layer by "
                "default), the return temperature sent back to the primary heat generator."
            ),
            fluid_loop=self.generator_loop.temperature_out if parallel else None,
        )
        self.water_temperature_secondary_heat_generator_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureToSecondaryHeatGenerator,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Sub-step mean temperature at the secondary generator's outlet height (the bottom layer by "
                "default), the return temperature sent back to the secondary heat generator."
            ),
            fluid_loop=self.secondary_generator_loop.temperature_out if parallel else None,
        )
        self.heat_distribution_return_temperature_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.HeatDistributionReturnTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Return temperature of the heat distribution circuit entering the buffer, in °C "
                "(generator return layer temperature when distribution flow is 0)."
            ),
        )
        self.water_mass_flow_rate_to_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description="The generator loop's flow, kg/s, passed back unchanged: the buffer pumps nothing.",
            fluid_loop=self.generator_loop.flow_out if parallel else None,
        )
        self.water_mass_flow_rate_to_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToSecondaryHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The secondary generator loop's flow, kg/s, passed back unchanged: the buffer pumps nothing."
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
            output_description="Capacity-weighted mean temperature of all buffer layers at the start of the step, °C.",
            statistic=StatisticTag(lt.StatisticRole.STORAGE_TEMPERATURE),
        )
        self.water_temperature_at_start_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Capacity-weighted mean temperature of all buffer layers at the start of the step, °C; read by "
                "controllers for hysteresis decisions."
            ),
        )
        self.water_temperature_at_end_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtEndOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Capacity-weighted mean temperature of all buffer layers at the end of the step, °C; invariant under "
                "buoyancy merging so coarse-step part-load rules stay smooth."
            ),
        )
        self.water_temperature_at_end_of_step_without_circuit_channels: Tuple[ComponentOutput, ...] = tuple(
            self.add_output(
                self.component_name,
                field_name,
                lt.LoadTypes.TEMPERATURE,
                lt.Units.CELSIUS,
                output_description=(
                    f"Capacity-weighted mean end-of-step buffer temperature had {circuit} had zero flow in this step, "
                    "in °C. Meaningful above the part-load threshold; at and below it, repeats the end temperature."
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
            output_description="Total heat stored in all buffer layers at the end of the step, sum_k C_k T_end,k / 3600, Wh, with C_k in J/K.",
            aggregation=lt.OutputAggregation.MEAN,
        )
        self.thermal_energy_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="Heat transferred by the primary generator circuit over the step, Wh.",
        )
        self.thermal_energy_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="Heat transferred by the secondary generator circuit over the step, Wh.",
        )
        self.thermal_energy_input_heat_distribution_system_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromHeatDistribution,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="Signed heat transferred by the distribution circuit into the buffer over the step, Wh.",
        )
        self.thermal_energy_increase_in_storage_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyIncreaseInStorage,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="Change of stored heat across all buffer layers over the step, sum_k C_k (T_end,k - T0_k) / 3600, Wh, with C_k in J/K.",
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
            output_description="Mean heat flow drawn by the heat distribution circuit over the step, W.",
        )
        self.thermal_power_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerFromHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="Mean heat flow transferred by the primary generator circuit over the step, W.",
        )
        self.thermal_power_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="Mean heat flow transferred by the secondary generator circuit over the step, W.",
        )
        self.upper_sensor_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.UpperSensorWaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="Upper sensor pocket start-of-step temperature, °C.",
        )
        self.mid_sensor_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.MidSensorWaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="Mid sensor pocket start-of-step temperature, °C.",
        )
        self.lower_sensor_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.LowerSensorWaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="Lower sensor pocket start-of-step temperature, °C.",
        )
        self.layer_temperature_channels: Tuple[ComponentOutput, ...] = tuple(
            self.add_output(
                self.component_name,
                self.layer_temperature_output_name(layer_num),
                lt.LoadTypes.TEMPERATURE,
                lt.Units.CELSIUS,
                output_description=f"Layer {layer_num} temperature at the start of the step, T0_{layer_num}, in °C (1 = bottom).",
            )
            for layer_num in range(1, self.layers.number_of_layers + 1)
        )
        self.number_of_substeps_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.NumberOfSubsteps,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Number of explicit sub-steps executed by the combined rule in this pass.",
            aggregation=lt.OutputAggregation.MEAN,
        )

    def _register_default_connections(self) -> None:
        """Register default connections from heat distribution, heat pump and boiler."""
        self.add_default_connections(self.get_default_connections_from_heat_distribution_system())
        self.add_default_connections(self.get_default_connections_from_more_advanced_heat_pump())
        self.add_default_connections(self.get_default_connections_from_generic_boiler())

    def get_default_connections_from_heat_distribution_system(self) -> List[cp.ComponentConnection]:
        """Get heat distribution default connections."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromHeatDistribution, "HeatDistribution", "WaterTemperatureOutput"),
            cp.ComponentConnection(self.WaterMassFlowRateFromHeatDistributionSystem, "HeatDistribution", "WaterMassFlowHDS"),
        ]

    def get_default_connections_from_more_advanced_heat_pump(self) -> List[cp.ComponentConnection]:
        """Get advanced heat pump default connections."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromHeatGenerator, "MoreAdvancedHeatPumpHPLib", "TemperatureOutputSH"),
            cp.ComponentConnection(self.WaterMassFlowRateFromHeatGenerator, "MoreAdvancedHeatPumpHPLib", "MassFlowOutputSH"),
        ]

    def get_default_connections_from_generic_boiler(self) -> List[cp.ComponentConnection]:
        """Get generic boiler default connections."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromHeatGenerator, "GenericBoiler", "WaterOutputTemperatureSh"),
            cp.ComponentConnection(self.WaterMassFlowRateFromHeatGenerator, "GenericBoiler", "WaterOutputMassFlowSh"),
        ]

    def build(self) -> None:
        """Build the immutable N-layer geometry and validate all build-time invariants.

        Raises:
            WholeStepsTooLongError: If a step is longer than :attr:`LONGEST_WHOLE_STEP_IN_SECONDS` and the run's part-load
                threshold is at or above it, so that every circuit would run whole steps.
            InvertedCoilPortsError: If a generator's return lies above its supply, or the distribution's return above
                its supply.
            InvertedSensorPocketsError: If the three sensor pockets are not in the order of their names.
            StratifiedTankConfigError: If a layer count, a height or the conduction is refused by the layers.
            HydronicsError: If the volume, the wall or the conductivity is refused by the layers.
        """
        cfg = self.waterstorageconfig
        parameters = self.my_simulation_parameters
        if self.seconds_per_timestep > self.LONGEST_WHOLE_STEP_IN_SECONDS and not parameters.runs_part_load():
            raise WholeStepsTooLongError(
                f"The space-heating buffer {self.component_name!r} cannot run {self.seconds_per_timestep:g} s steps with "
                f"part_load_above_seconds = {parameters.part_load_above_seconds:g} s: every circuit would run whole steps, "
                f"and above {self.LONGEST_WHOLE_STEP_IN_SECONDS:g} s those overshoot the buffer's target. Lower "
                f"part_load_above_seconds below {self.seconds_per_timestep:g} s, or run with shorter steps."
            )
        volume_in_liter = float(concrete(cfg.volume_heating_water_storage_in_liter))
        if cfg.primary_generator_outlet_height_as_fraction_of_height > cfg.primary_generator_inlet_height_as_fraction_of_height:
            raise InvertedCoilPortsError(
                f"Primary generator outlet height ({cfg.primary_generator_outlet_height_as_fraction_of_height!r}) "
                f"lies above inlet height ({cfg.primary_generator_inlet_height_as_fraction_of_height!r})."
            )
        if cfg.secondary_generator_outlet_height_as_fraction_of_height > cfg.secondary_generator_inlet_height_as_fraction_of_height:
            raise InvertedCoilPortsError(
                f"Secondary generator outlet height ({cfg.secondary_generator_outlet_height_as_fraction_of_height!r}) "
                f"lies above inlet height ({cfg.secondary_generator_inlet_height_as_fraction_of_height!r})."
            )
        if cfg.heat_distribution_inlet_height_as_fraction_of_height > cfg.heat_distribution_outlet_height_as_fraction_of_height:
            raise InvertedCoilPortsError(
                f"Heat-distribution return inlet height ({cfg.heat_distribution_inlet_height_as_fraction_of_height!r}) "
                f"lies above supply draw outlet height ({cfg.heat_distribution_outlet_height_as_fraction_of_height!r})."
            )
        # The buffer has no tap. The layers ask for a tap and a mains temperature all the same; a demand of 0 uses neither.
        self.layers: StratifiedLayers = StratifiedLayers.from_tank_geometry(
            volume_in_liter=volume_in_liter,
            number_of_layers=cfg.number_of_layers,
            heat_transfer_coefficient_w_per_m2_k=cfg.heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
            effective_vertical_conductivity_w_per_m_k=cfg.effective_vertical_conductivity_in_watt_per_meter_kelvin,
            coil_height_fractions=(
                (cfg.primary_generator_inlet_height_as_fraction_of_height, cfg.primary_generator_outlet_height_as_fraction_of_height),
                (cfg.secondary_generator_inlet_height_as_fraction_of_height, cfg.secondary_generator_outlet_height_as_fraction_of_height),
                (cfg.heat_distribution_inlet_height_as_fraction_of_height, cfg.heat_distribution_outlet_height_as_fraction_of_height),
            ),
            tap_temperature_c=40.0,
            mains_water_temperature_c=10.0,
            dt_s=float(self.seconds_per_timestep),
            allow_upward_circuits=True,
        )
        self.upper_sensor_weights: LayerWeights = StratifiedLayers.height_weights(
            cfg.upper_sensor_height_as_fraction_of_height, self.layers.number_of_layers
        )
        self.mid_sensor_weights: LayerWeights = StratifiedLayers.height_weights(
            cfg.mid_sensor_height_as_fraction_of_height, self.layers.number_of_layers
        )
        self.lower_sensor_weights: LayerWeights = StratifiedLayers.height_weights(
            cfg.lower_sensor_height_as_fraction_of_height, self.layers.number_of_layers
        )
        sensor_heights = (
            cfg.upper_sensor_height_as_fraction_of_height,
            cfg.mid_sensor_height_as_fraction_of_height,
            cfg.lower_sensor_height_as_fraction_of_height,
        )
        if not sensor_heights[0] >= sensor_heights[1] >= sensor_heights[2]:
            raise InvertedSensorPocketsError(
                f"The buffer {self.component_name!r} has its upper, mid and lower sensor pockets at {sensor_heights} of its "
                "height; none may lie above the one named before it."
            )
        self.heat_capacity_in_joule_per_kelvin: float = (
            self.layers.layer_heat_capacity_j_per_k * self.layers.number_of_layers
        )

    def i_prepare_simulation(self) -> None:
        """Refuse a secondary generator circuit that is wired by half, before the first step."""
        if self._is_parallel():
            self.refuse_a_coil_wired_by_half(
                component_name=self.component_name,
                mass_flow_input=self.water_mass_flow_rate_secondary_heat_generator_input_channel,
                temperature_input=self.water_temperature_secondary_heat_generator_input_channel,
            )

    def write_to_report(self) -> List[str]:
        """Write a report."""
        return self.waterstorageconfig.get_string_dict()

    def i_save_state(self) -> None:
        """Save the layer temperatures at the start of a new step and reset the step's running maximum ``n_max`` to 1."""
        self.previous_state = dataclasses.replace(self.state)
        self.largest_number_of_substeps_in_step = 1

    def i_restore_state(self) -> None:
        """Restore the layer temperatures for the next pass while preserving the step's running maximum ``n_max``."""
        self.state = dataclasses.replace(self.previous_state)

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Check that the converged temperature of every layer lies in the plausible range; NaN lies outside it.

        Each layer is checked by itself, because the smallest and the largest of a list pass over a NaN inside it.
        """
        del timestep, stsv
        for temperature_in_celsius in self.state.layer_temperatures_in_celsius:
            self.check_converged_mean_water_temperature(temperature_in_celsius, "stratified water storage")

    def _pass_flows_on(self, stsv: SingleTimeStepValues) -> Tuple[float, float, float]:
        """Publish each loop's flow unchanged and return ``(primary_flow, secondary_flow, distribution_flow)``."""
        parallel = self._is_parallel()
        primary_flow = stsv.get_input_value(self.water_mass_flow_rate_heat_generator_input_channel) if parallel else 0.0
        secondary_flow = (
            stsv.get_input_value(self.water_mass_flow_rate_secondary_heat_generator_input_channel) if parallel else 0.0
        )
        distribution_flow = stsv.get_input_value(self.water_mass_flow_rate_heat_distribution_system_input_channel)
        stsv.set_output_value(self.water_mass_flow_rate_to_heat_generator_channel, primary_flow)
        stsv.set_output_value(self.water_mass_flow_rate_to_secondary_heat_generator_channel, secondary_flow)
        stsv.set_output_value(self.water_mass_flow_rate_to_heat_distribution_system_channel, distribution_flow)
        return primary_flow, secondary_flow, distribution_flow

    def _circuit_streams(
        self, stsv: SingleTimeStepValues, primary_flow: float, secondary_flow: float, distribution_flow: float
    ) -> Tuple[hydronics.Inflow, hydronics.Inflow, hydronics.Inflow]:
        """Build the three inflows ``(primary_generator, secondary_generator, heat_distribution)``."""
        if self._is_parallel():
            primary = hydronics.Inflow(
                primary_flow, stsv.get_input_value(self.water_temperature_heat_generator_input_channel)
            )
            secondary = hydronics.Inflow(
                secondary_flow, stsv.get_input_value(self.water_temperature_secondary_heat_generator_input_channel)
            )
        else:
            primary = hydronics.Inflow(0.0, 0.0)
            secondary = hydronics.Inflow(0.0, 0.0)
        distribution = hydronics.Inflow(
            distribution_flow, stsv.get_input_value(self.water_temperature_heat_distribution_system_input_channel)
        )
        return primary, secondary, distribution

    def _mean_temperature(self, temperatures_c: Tuple[float, ...]) -> float:
        """Return the equal-capacity mean temperature across all layers, in °C."""
        return math.fsum(temperatures_c) / self.layers.number_of_layers

    def _end_temperatures_without_circuits(
        self,
        *,
        start_temperatures: Tuple[float, ...],
        streams: Tuple[hydronics.Inflow, hydronics.Inflow, hydronics.Inflow],
        surrounding_c: float,
        mean_end_c: float,
        number_of_substeps: int,
    ) -> Tuple[float, float, float]:
        """Return capacity-weighted mean end temperatures with each circuit idled in turn (for coarse-step part load).

        For example, with only the heat pump and the radiators flowing, the first value is the buffer's end temperature
        had the radiators alone drawn from it. The step is repeated in at least as many sub-steps as the pass itself, so
        that the difference between both end temperatures is what the circuit did and not a coarser integration; only if
        no other circuit flows is it one sub-step, as in every pass without flow. At and below the part-load threshold
        no controller uses these values, and the end temperature is returned for all three.

        Args:
            start_temperatures: The layers' temperatures at the start of the step, bottom first, in °C.
            streams: The inflows of the primary generator, the secondary generator and the heat distribution.
            surrounding_c: The temperature around the buffer, in °C.
            mean_end_c: The mean end temperature of the pass with all circuits, in °C.
            number_of_substeps: The number of sub-steps of that pass.

        Returns:
            The mean end temperatures without each of the three circuits, in °C; ``mean_end_c`` for one without flow.
        """
        if not self.my_simulation_parameters.runs_part_load():
            return (mean_end_c, mean_end_c, mean_end_c)
        results: List[float] = []
        for idx, stream in enumerate(streams):
            if stream.mass_flow_kg_per_s <= 0.0:
                results.append(mean_end_c)
                continue
            without = list(streams)
            without[idx] = hydronics.Inflow(0.0, stream.temperature_c)
            wo_step = self.layers.step(
                t0_c_per_layer=start_temperatures,
                coil_streams=without,
                demand_kg_per_s=0.0,
                t_amb_c=surrounding_c,
                largest_earlier_number_of_substeps=number_of_substeps,
            )
            results.append(self._mean_temperature(wo_step.t_end_c_per_layer))
        return (results[0], results[1], results[2])

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Integrate the N layers in sub-steps and publish all buffer ports."""
        del timestep, force_convergence
        primary_flow, secondary_flow, distribution_flow = self._pass_flows_on(stsv)
        streams = self._circuit_streams(stsv, primary_flow, secondary_flow, distribution_flow)
        start_temperatures = self.state.layer_temperatures_in_celsius
        surrounding_c = stsv.get_input_value(self.surrounding_temperature_channel)

        layer_step = self.layers.step(
            t0_c_per_layer=start_temperatures,
            coil_streams=streams,
            demand_kg_per_s=0.0,
            t_amb_c=surrounding_c,
            largest_earlier_number_of_substeps=self.largest_number_of_substeps_in_step,
        )
        self.largest_number_of_substeps_in_step = max(
            self.largest_number_of_substeps_in_step, layer_step.number_of_substeps
        )
        mean_end_c = self._mean_temperature(layer_step.t_end_c_per_layer)
        end_without_circuits = self._end_temperatures_without_circuits(
            start_temperatures=start_temperatures,
            streams=streams,
            surrounding_c=surrounding_c,
            mean_end_c=mean_end_c,
            number_of_substeps=layer_step.number_of_substeps,
        )
        self._publish_step(
            stsv, start_temperatures, surrounding_c, layer_step, mean_end_c, end_without_circuits, distribution=streams[2]
        )
        self.state = StratifiedBufferState(layer_temperatures_in_celsius=layer_step.t_end_c_per_layer)

    def _publish_step(
        self,
        stsv: SingleTimeStepValues,
        start_temperatures: Tuple[float, ...],
        surrounding_c: float,
        layer_step: LayerStep,
        mean_end_c: float,
        end_without_circuits: Tuple[float, float, float],
        *,
        distribution: hydronics.Inflow,
    ) -> None:
        """Publish all buffer temperatures, energies, powers, surroundings and diagnostics from one ``LayerStep``.

        The return temperature of the heat distribution is passed on as it arrives (``distribution``); while its water
        stands still, the port carries the generator's return temperature.
        """
        dt_s = float(self.seconds_per_timestep)
        j_per_wh = hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        t_ret_primary_c, t_ret_secondary_c, t_sup_distribution_c = layer_step.coil_return_c_per_coil
        heat_primary_j, heat_secondary_j, heat_distribution_j = layer_step.coil_heat_j_per_coil
        mean_start_c = self._mean_temperature(start_temperatures)

        stsv.set_output_value(self.water_temperature_heat_distribution_system_output_channel, t_sup_distribution_c)
        stsv.set_output_value(self.water_temperature_heat_generator_output_channel, t_ret_primary_c)
        stsv.set_output_value(self.water_temperature_secondary_heat_generator_output_channel, t_ret_secondary_c)
        stsv.set_output_value(
            self.heat_distribution_return_temperature_channel, distribution.temperature_or_idle_c(t_ret_primary_c)
        )
        stsv.set_output_value(self.water_temperature_mean_channel, mean_start_c)
        stsv.set_output_value(self.water_temperature_at_start_of_step_channel, mean_start_c)
        stsv.set_output_value(self.water_temperature_at_end_of_step_channel, mean_end_c)
        for channel, end_wo_c in zip(
            self.water_temperature_at_end_of_step_without_circuit_channels, end_without_circuits, strict=True
        ):
            stsv.set_output_value(channel, end_wo_c)

        stsv.set_output_value(
            self.thermal_energy_in_storage_channel,
            self.layers.layer_heat_capacity_j_per_k * math.fsum(layer_step.t_end_c_per_layer) / j_per_wh,
        )
        stsv.set_output_value(self.thermal_energy_from_heat_generator_channel, heat_primary_j / j_per_wh)
        stsv.set_output_value(self.thermal_energy_from_secondary_heat_generator_channel, heat_secondary_j / j_per_wh)
        stsv.set_output_value(self.thermal_energy_input_heat_distribution_system_channel, heat_distribution_j / j_per_wh)
        stsv.set_output_value(
            self.thermal_energy_increase_in_storage_channel, layer_step.stored_energy_change_j / j_per_wh
        )
        self.publish_surroundings(stsv, self.installation_location, surrounding_c, layer_step.loss_j / dt_s)
        stsv.set_output_value(self.thermal_power_heat_distribution_channel, -heat_distribution_j / dt_s)
        stsv.set_output_value(self.thermal_power_from_heat_generator_channel, heat_primary_j / dt_s)
        stsv.set_output_value(self.thermal_power_from_secondary_heat_generator_channel, heat_secondary_j / dt_s)

        stsv.set_output_value(
            self.upper_sensor_channel,
            StratifiedLayers.weighted_temperature(start_temperatures, self.upper_sensor_weights),
        )
        stsv.set_output_value(
            self.mid_sensor_channel,
            StratifiedLayers.weighted_temperature(start_temperatures, self.mid_sensor_weights),
        )
        stsv.set_output_value(
            self.lower_sensor_channel,
            StratifiedLayers.weighted_temperature(start_temperatures, self.lower_sensor_weights),
        )
        for channel, temp_c in zip(self.layer_temperature_channels, start_temperatures, strict=True):
            stsv.set_output_value(channel, temp_c)
        stsv.set_output_value(self.number_of_substeps_channel, float(layer_step.number_of_substeps))

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Return the standby heat loss of the buffer over the run."""
        return [
            KpiEntry(
                name="Standby heat loss of Hot water storage",
                unit="kWh",
                value=self.standby_heat_loss_kpi_value_in_kilowatt_hour(all_outputs, postprocessing_results),
                tag=KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING,
                description=self.component_name,
            )
        ]
