"""Stratified domestic-hot-water cylinder component: N explicit layers, interchangeable with ``SimpleDHWStorage``.

Implements :class:`StratifiedDHWStorageConfig` and :class:`StratifiedDHWStorage` from
``roadmap/stratified_water_storage_spec.md`` (§4.1–§4.8). The component exposes the same inputs, outputs, energy
ports, fluid loops, default connections and sizing laws as :class:`~hisim.components.simple_water_storage.SimpleDHWStorage`,
while integrating ``N >= 2`` equal-volume horizontal water layers through
:class:`~hisim.components.stratified_dhw_storage.layers.StratifiedLayers` under the D1 combined sub-stepping rule.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from functools import partial
from typing import Callable, ClassVar, List, Sequence, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

import hisim.component as cp
from hisim import hydronics, loadtypes as lt, utils
from hisim.component import ComponentInput, ComponentOutput, SingleTimeStepValues
from hisim.components.shared import HouseholdWarmWaterDemandConfig
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig, SimpleWaterStorage
from hisim.components.stratified_dhw_storage.layers import InvertedSensorPocketsError, LayerStep, LayerWeights, StratifiedLayers
from hisim.config import ComponentID, ConfigBase, DisplayConfig, Sizable, Size, concrete, preset, sized_field
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.energy_port import EnergyPort, FluidLoop, LoopFluid, StatisticTag
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class StratifiedDHWStorageConfig(ConfigBase):
    """Configuration of :class:`StratifiedDHWStorage`, the N-layer bivalent domestic-hot-water cylinder.

    Carries the shared domestic-hot-water storage fields of :class:`SimpleDHWStorageConfig` (volume sized from the
    building's apartment count, installation location following the technical room, wall U-value) plus the
    stratification geometry (layer count, coil inlet/outlet heights, upper/lower sensor pocket heights and effective
    vertical conductivity).

    Parameter sources (D8, bead ``hisim-stratified-cylinder-defaults-1eff``): ``number_of_layers = 10`` is the owner's
    choice of 2026-11-28 from full-year layer-convergence measurements (``roadmap/stratified_water_storage_spec.md``
    §7.4). Coil and sensor-pocket heights are normalized to the active water span ``(z - z_KW) / (z_WW - z_KW)`` from
    European 280–300 l bivalent solar cylinder technical datasheets: Viessmann Vitocell 100-B Typ CVBC 300 l
    (*Datenblatt 5811513*, ``KW = 83 mm``, ``WW = 1607 mm``), Buderus Logalux SM300/5 (*Planungsunterlagen*,
    ``EK = 80 mm``, ``AW = 1355 mm``), Reflex Storatherm Solar SB 300/2 (*Datasheet SB 300/2*, ``KW = 90 mm``,
    ``WW = 1725 mm``), TWL SO 300 (*Datenblatt SO 300*, ``KW = 205 mm``, ``WW = 1180 mm``), and Wolf SEM-2-300
    (*Planungsunterlagen*). Effective vertical conductivity ``1.5 W/(m K)`` combines liquid water at 50 °C (VDI Heat
    Atlas) with axial carbon-steel shell conduction (TRNSYS Type 60 / Type 340, Drück 2006) inside the EN 12977-3 /
    IEA SHC Task 32 empirical range.
    """

    MAIN_CLASS = "hisim.components.stratified_dhw_storage.StratifiedDHWStorage"

    component_id: ComponentID
    #: Heat the vessel loses to its surroundings, per square metre of surface and kelvin of difference; the mixed
    #: cylinder's default.
    heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = dataclasses.field(
        default=SimpleDHWStorageConfig.heat_transfer_coefficient_in_watt_per_m2_per_kelvin, metadata={"unit": lt.Units.WATT_PER_SQUARE_METER_PER_KELVIN}
    )
    #: Volume of the vessel. Sizable: left ``AUTO`` it is computed from the apartment count by the mixed cylinder's law,
    #: :attr:`SimpleDHWStorageConfig.VOLUME_LAW`.
    volume_heating_water_storage_in_liter: Sizable[float] = sized_field(
        rule=SimpleDHWStorageConfig.VOLUME_LAW, unit=lt.Units.LITER
    )
    #: Where the vessel stands: in the heated zone, in an unheated space or outdoors. Sizable: left ``AUTO`` it follows
    #: the building's technical room (``technical_room_location``).
    installation_location: Sizable[lt.InstallationLocation] = sized_field(
        rule=Size.TECHNICAL_ROOM_LOCATION, value_type=lt.InstallationLocation
    )
    #: Number of equal-volume horizontal water layers ``N >= 2`` (owner choice of 2026-11-28, D8; re-verified against
    #: sourced port heights in ``roadmap/stratified_water_storage_spec.md`` §7.4).
    number_of_layers: int = 10
    #: Primary (backup) coil inlet height as a fraction of active tank water height from the bottom. Mean of three
    #: 300 l bivalent solar cylinder datasheets: Viessmann Vitocell 100-B CVBC 300 l (Datenblatt 5811513,
    #: HV 1362 mm / span 83–1607 mm = 0.839), Buderus Logalux SM300/5 (VS2 1118 mm / span 80–1355 mm = 0.814),
    #: Reflex Storatherm Solar SB 300/2 (HV 1424 mm / span 90–1725 mm = 0.816); mean 0.823, rounded to 0.82.
    primary_coil_inlet_height_as_fraction_of_height: float = 0.82
    #: Primary (backup) coil outlet height as a fraction of active tank water height from the bottom (upper 40 %
    #: backup ready volume, VDI 6002 Blatt 1). From Viessmann Vitocell 100-B CVBC 300 l (HR 1002 mm -> 0.603),
    #: Buderus Logalux SM300/5 (RS2 813 mm -> 0.575), Reflex Storatherm Solar SB 300/2 (HR 1064 mm -> 0.596), and
    #: TWL SO 300 (RL2 895 mm / span 205–1180 mm -> 0.708); 3-OEM mean 0.591, 4-OEM median 0.600, rounded to 0.60.
    primary_coil_outlet_height_as_fraction_of_height: float = 0.60
    #: Secondary (solar) coil inlet height as a fraction of active tank water height from the bottom. In this 1D
    #: direct-stream coil model, a helical solar coil is represented by its effective heat-release midpoint
    #: ``0.5 * (h_SR + h_SV)`` (entering at the physical top stub ``~0.52`` would dump hot summer supply above the
    #: lower half without heating the lower coil zone). Midpoints of four European 280–300 l bivalent solar cylinders:
    #: Viessmann Vitocell 100-B CVBC 300 l (HRs 267 mm..HVs 882 mm -> 0.121..0.524, mid 0.322), Buderus Logalux
    #: SM300/5 (RS1 318 mm..VS1 722 mm -> 0.187..0.504, mid 0.345), Reflex Storatherm Solar SB 300/2
    #: (SR 254 mm..SV 964 mm -> 0.100..0.535, mid 0.318), TWL SO 300 (RL1 205 mm..VL1 795 mm -> 0.000..0.605,
    #: mid 0.303); 4-OEM mean 0.322, rounded to 0.32.
    secondary_coil_inlet_height_as_fraction_of_height: float = 0.32
    #: Secondary (solar) coil outlet height as a fraction of active tank water height from the bottom. From
    #: Viessmann Vitocell 100-B CVBC 300 l (HRs 267 mm -> 0.121), Buderus Logalux SM300/5 (RS1 318 mm -> 0.187),
    #: Reflex Storatherm Solar SB 300/2 (SR 254 mm -> 0.100), and TWL SO 300 (RL1 205 mm -> 0.000); 4-OEM mean
    #: 0.102, rounded to 0.10.
    secondary_coil_outlet_height_as_fraction_of_height: float = 0.10
    #: Upper sensor pocket height (backup controllers, M1/SPR1) as a fraction of active tank water height from the
    #: bottom, at the mid-height of the upper backup coil (Wolf SEM-2-300 Planungsunterlagen: backup sensor 1154 mm
    #: at exact midpoint of backup coil 974–1334 mm). Midpoints of backup coils: Viessmann CVBC 300 l (1182 mm ->
    #: 0.721; circulation/sensor port Z 1122 mm -> 0.682), Buderus SM300/5 (966 mm -> 0.695), Reflex SB 300/2
    #: (1244 mm -> 0.706); mean 0.707, rounded to 0.70.
    upper_sensor_height_as_fraction_of_height: float = 0.70
    #: Lower sensor pocket height (solar controller & collector inlet, SPR/F1/M2) as a fraction of active tank water
    #: height from the bottom, just above the solar coil return (VDI 6002 Blatt 1). From Viessmann Vitocell 100-B
    #: CVBC 300 l (Datenblatt 5811513, lower SPR pocket 340 mm above HRs 267 mm -> 0.169) and TWL SO 300 (Datenblatt
    #: SO 300, F1 solar sensor 315 mm above RL1 205 mm -> 0.113); mean 0.141, rounded to 0.14.
    lower_sensor_height_as_fraction_of_height: float = 0.14
    #: Effective vertical thermal conductivity (water + enamelled carbon-steel shell + internal fixtures) in W/(m K).
    #: Liquid water at 50 °C (0.64 W/(m K), VDI Heat Atlas) plus axial conduction of a 2.5 mm carbon-steel shell
    #: (lambda_steel = 50 W/(m K), A_wall / A_water = 2 s / R = 0.0185 on a 250 l H = 4 R tank -> +0.92 W/(m K),
    #: TRNSYS Type 60 / Type 340 wall-conduction law -> 1.56 W/(m K)), within the EN 12977-3 / TRNSYS Type 340
    #: (Drück 2006, ITW Stuttgart) & IEA SHC Task 32 range of 1.0–2.5 W/(m K) for solar DHW stores; rounded to 1.5.
    effective_vertical_conductivity_in_watt_per_meter_kelvin: float = 1.5

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "StratifiedDHWStorageConfig":
        """The fleet's stratified bivalent domestic-hot-water cylinder, scaled to the building it stands in.

        Uses ``N = 10`` layers (D8) with volume and installation location left ``AUTO`` so a file switches between
        :class:`~hisim.components.simple_water_storage.SimpleDHWStorage` and :class:`StratifiedDHWStorage` by
        changing only the class path. Port and sensor-pocket heights are sourced from European 280–300 l bivalent
        solar cylinder datasheets (Viessmann Vitocell 100-B Typ CVBC 300 l *Datenblatt 5811513*, Buderus Logalux
        SM300/5 *Planungsunterlagen*, Reflex Storatherm Solar SB 300/2, TWL SO 300, Wolf SEM-2-300; primary coil
        0.82–0.60, secondary solar coil 0.32–0.10 using the helical coil's effective heat-release midpoint, upper
        sensor pocket 0.70, lower sensor pocket 0.14), and effective vertical thermal conductivity (1.5 W/(m K)) is
        sourced from VDI Heat Atlas water conductivity plus steel-wall axial conduction within the EN 12977-3 /
        TRNSYS Type 340 (Drück 2006, ITW Stuttgart) & IEA SHC Task 32 range.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            StratifiedDHWStorageConfig: The preset configuration, with volume and installation location unsized.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass(frozen=True)
class StratifiedTankState:
    """The stratified cylinder's state between simulation steps: its N start-of-step layer temperatures.

    Layer 1 (bottom) is at index 0 and layer ``N`` (top) is at index ``N - 1``. Frozen so saving and restoring copy
    it whole without aliasing.
    """

    #: Start-of-step layer temperatures ``T0_1 .. T0_N`` from bottom to top, in °C.
    layer_temperatures_in_celsius: Tuple[float, ...]


class StratifiedDHWStorage(SimpleWaterStorage):
    """N-layer stratified domestic-hot-water cylinder, interchangeable with ``SimpleDHWStorage``.

    Integrates ``N >= 2`` equal-volume horizontal water layers over each simulation step with
    :class:`~hisim.components.stratified_dhw_storage.layers.StratifiedLayers` using the combined sub-stepping rule
    (D1, ``roadmap/stratified_water_storage_spec.md`` §4.3–§4.4):

    * ``n = 1`` in a flow-free pass (every coil flow and the tap demand are zero);
    * otherwise ``n = max(ceil(dt / 60 s), ceil(max_k Co_k), n_max)``, where ``n_max`` is the step's running maximum
      sub-step count (reset to 1 in :meth:`i_save_state` and preserved across :meth:`i_restore_state`).

    Exposes the exact shared interface of :class:`~hisim.components.simple_water_storage.SimpleDHWStorage` (inputs,
    outputs, fluid loops, energy ports, default connections and cost relevance), with the existing start/end sensor
    outputs reading the upper sensor pocket, the lower-pocket outputs reading the lower sensor pocket, and additional
    per-layer start temperatures plus ``NumberOfSubsteps`` for diagnostics and tests.
    """

    cost_relevance = CostRelevance.PRICED

    #: The temperature of every layer before the first step, in °C: the mixed cylinder's, a tank at half its usable charge.
    INITIAL_TEMPERATURE_IN_CELSIUS: ClassVar[float] = SimpleDHWStorage.INITIAL_TEMPERATURE_IN_CELSIUS

    # Inputs (exact shared interface with SimpleDHWStorage)
    WaterTemperatureFromHeatGenerator = "WaterTemperatureFromHeatGenerator"
    WaterMassFlowRateFromHeatGenerator = "WaterMassFlowRateFromHeatGenerator"
    WaterTemperatureFromSecondaryHeatGenerator = "WaterTemperatureFromSecondaryHeatGenerator"
    WaterMassFlowRateFromSecondaryHeatGenerator = "WaterMassFlowRateFromSecondaryHeatGenerator"
    WaterConsumption = "WaterConsumption"

    # Outputs (exact shared interface with SimpleDHWStorage)
    #: Mean over the sub-steps of the primary charging coil's outlet layer temperature, the primary circuit return.
    StepMeanWaterTemperatureToHeatGeneratorInCelsius = "StepMeanWaterTemperatureToHeatGeneratorInCelsius"
    #: Mean over the sub-steps of the secondary charging coil's outlet layer temperature, the secondary circuit return.
    StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius = (
        "StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius"
    )
    WaterTemperatureFromHeatGeneratorOutput = "WaterTemperatureFromHeatGenerator"
    WaterTemperatureFromSecondaryHeatGeneratorOutput = "WaterTemperatureFromSecondaryHeatGenerator"
    #: Upper sensor pocket start-of-step temperature ``T0``, read by backup controllers.
    WaterTemperatureAtStartOfStepInCelsius = "WaterTemperatureAtStartOfStepInCelsius"
    #: Upper sensor pocket end-of-step temperature ``T_end``, read by the solar controller's part-load control.
    WaterTemperatureAtEndOfStepInCelsius = "WaterTemperatureAtEndOfStepInCelsius"
    #: Lower sensor pocket start-of-step temperature ``T0``, read by the solar controller and collector inlet sensor.
    LowerSensorWaterTemperatureAtStartOfStepInCelsius = "LowerSensorWaterTemperatureAtStartOfStepInCelsius"
    #: Lower sensor pocket end-of-step temperature ``T_end``.
    LowerSensorWaterTemperatureAtEndOfStepInCelsius = "LowerSensorWaterTemperatureAtEndOfStepInCelsius"
    #: Mean start-of-step temperature of the layers from the primary coil's outlet to the upper sensor pocket, the backup's
    #: charge-control zone. A heat pump's COP follows it and the next one while a long step warms the tank.
    ChargeControlTemperatureAtStartOfStepInCelsius = "ChargeControlTemperatureAtStartOfStepInCelsius"
    #: Mean end-of-step temperature of the same zone, read by the backups' part-load controls.
    ChargeControlTemperatureAtEndOfStepInCelsius = "ChargeControlTemperatureAtEndOfStepInCelsius"
    #: Mean end-of-step temperature of the same zone without the primary charging circuit, for the same controls.
    ChargeControlTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius = (
        "ChargeControlTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius"
    )
    #: Upper sensor pocket end-of-step temperature without the primary charging circuit.
    WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius = "WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius"
    #: Upper sensor pocket end-of-step temperature without the secondary charging circuit.
    WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius"
    )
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
    WaterMassFlowRateToHeatGenerator = "WaterMassFlowRateToHeatGenerator"
    WaterMassFlowRateToSecondaryHeatGenerator = "WaterMassFlowRateToSecondaryHeatGenerator"

    # Stratified-only diagnostic outputs (§4.1, §4.5)
    #: Number of explicit sub-steps executed by the combined rule in the pass.
    NumberOfSubsteps = "NumberOfSubsteps"

    @staticmethod
    def layer_temperature_output_name(layer: int) -> str:
        """Return the output field name for 1-based layer ``layer``'s start-of-step temperature."""
        return f"WaterTemperatureOfLayer{layer}AtStartOfStepInCelsius"

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: StratifiedDHWStorageConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct the stratified domestic-hot-water cylinder and declare its channels and default connections."""
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.config: StratifiedDHWStorageConfig = config

        self.build()

        initial_layers = tuple(self.INITIAL_TEMPERATURE_IN_CELSIUS for _ in range(self.layers.number_of_layers))
        self.state = StratifiedTankState(layer_temperatures_in_celsius=initial_layers)
        self.previous_state = dataclasses.replace(self.state)
        #: Running maximum sub-step count ``n_max`` of the current simulation step (reset in ``i_save_state``, survives
        #: ``i_restore_state``; D1, §4.8).
        self.largest_number_of_substeps_in_step: int = 1

        self._declare_inputs()
        self._declare_outputs()
        self._register_default_connections()

    def _declare_inputs(self) -> None:
        """Declare the shared DHW storage inputs and charging fluid loops."""
        self.water_consumption_channel: ComponentInput = self.add_input(
            self.component_name, self.WaterConsumption, lt.LoadTypes.WARM_WATER, lt.Units.LITER, True
        )
        self.installation_location: lt.InstallationLocation = concrete(self.config.installation_location)
        self.surrounding_temperature_channel: ComponentInput = self.add_surrounding_temperature_inputs(
            self.installation_location
        )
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

    def _declare_outputs(self) -> None:
        """Declare all shared DHW storage outputs plus the per-layer and sub-step diagnostic outputs."""
        self.water_temperature_to_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.StepMeanWaterTemperatureToHeatGeneratorInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The mean over the sub-steps of the primary charging coil's outlet layer temperature, the return "
                "temperature of the primary charging circuit: it makes m c (T_sup - T̄_ret) dt the heat the circuit brings."
            ),
            fluid_loop=self.generator_loop.temperature_out,
        )
        self.water_temperature_secondary_heat_generator_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The mean over the sub-steps of the secondary charging coil's outlet layer temperature, the return "
                "temperature of the secondary charging circuit: it makes m c (T_sup - T̄_ret) dt the heat the circuit brings."
            ),
            fluid_loop=self.secondary_generator_loop.temperature_out,
        )
        self.water_mass_flow_rate_to_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description="The primary charging circuit's flow, kg/s, passed back unchanged: the tank pumps nothing.",
            fluid_loop=self.generator_loop.flow_out,
        )
        self.water_mass_flow_rate_to_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowRateToSecondaryHeatGenerator,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description="The secondary charging circuit's flow, kg/s, passed back unchanged: the tank pumps nothing.",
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
            output_description="Water temperature [°C] from secondary DHW heat generator.",
        )
        self.water_temperature_at_start_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The upper sensor pocket's temperature at the start of the step, T0. Backup generator controllers "
                "decide on it, since it does not change while the step iterates."
            ),
        )
        self.water_temperature_at_end_of_step_in_celsius_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtEndOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The upper sensor pocket's temperature at the end of the step, T_end.",
            statistic=StatisticTag(lt.StatisticRole.STORAGE_TEMPERATURE),
        )
        self.lower_sensor_water_temperature_at_start_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.LowerSensorWaterTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The lower sensor pocket's temperature at the start of the step, T0. The solar controller and "
                "collector inlet sensor read it, since it does not change while the step iterates."
            ),
        )
        self.lower_sensor_water_temperature_at_end_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.LowerSensorWaterTemperatureAtEndOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The lower sensor pocket's temperature at the end of the step, T_end.",
        )
        self.charge_control_temperature_at_start_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ChargeControlTemperatureAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Heat-capacity-weighted mean start-of-step temperature of the backup charge-control zone (layers "
                "between the primary coil outlet and the upper sensor pocket, inclusive)."
            ),
        )
        self.charge_control_temperature_at_end_of_step_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ChargeControlTemperatureAtEndOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Heat-capacity-weighted mean end-of-step temperature of the backup charge-control zone (layers "
                "between the primary coil outlet and the upper sensor pocket, inclusive), rising smoothly across "
                "charge-front crossings for backup part-load control."
            ),
        )
        self.charge_control_temperature_at_end_of_step_without_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ChargeControlTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Heat-capacity-weighted mean end-of-step temperature of the backup charge-control zone without the "
                "primary charging circuit, in °C."
            ),
        )
        self.water_temperature_at_end_of_step_without_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The upper sensor pocket's end temperature with the primary charging circuit at 0 flow, °C; the end temperature without part load.",
        )
        self.water_temperature_at_end_of_step_without_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The upper sensor pocket's end temperature with the secondary charging circuit at 0 flow, °C; the end temperature without part load.",
        )
        self.temperature_loss_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.StandbyTemperatureLoss,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The standby heat loss of the step divided by the tank's total heat capacity, in kelvin.",
        )
        self.thermal_energy_in_storage_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyInStorage,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The total heat the tank holds at the end of the step, counted from 0 °C: sum_k C_k T_end,k.",
            aggregation=lt.OutputAggregation.MEAN,
        )
        self.thermal_energy_from_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The heat the primary charging circuit brought over the step, m c (T_sup - T̄_ret) dt.",
        )
        self.thermal_energy_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The heat the secondary charging circuit brought over the step, m c (T_sup - T̄_ret) dt.",
        )
        self.thermal_energy_dhw_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyConsumptionDHW,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The heat the tap drew over the step, summed across the sub-steps, positive.",
        )
        self.thermal_energy_unmet_dhw_in_watt_hour_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyUnmetDHWInWattHour,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The hot-water heat demand of the step the tank could not cover, summed across the sub-steps.",
        )
        self.thermal_energy_increase_in_storage_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyIncreaseInStorage,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            output_description="The change of the heat the tank holds over the step, sum_k C_k (T_end,k - T0_k).",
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
            output_description="The mean heat flow the tap drew over the step, positive.",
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
            output_description="The heat flow of the primary charging circuit, m c (T_sup - T̄_ret).",
        )
        self.thermal_power_from_secondary_heat_generator_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerFromSecondaryHeatGenerator,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The heat flow of the secondary charging circuit, m c (T_sup - T̄_ret).",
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
            output_description="The mean hot-water mass flow drawn from the top layer by the tap mixing valve over the step.",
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
        """Register default connections from all six charging and demand partners."""
        self.add_default_connections(self.get_default_connections_from_more_advanced_heat_pump())
        self.add_default_connections(self.get_default_connections_from_generic_dhw_boiler())
        self.add_default_connections(self.get_default_connections_from_district_heating())
        self.add_default_connections(self.get_default_connections_from_lpg_household())
        self.add_default_connections(self.get_default_connections_from_solar_thermal_system())
        self.add_default_connections(self.get_default_connections_from_electric_heating())

    def get_default_connections_from_more_advanced_heat_pump(self) -> List[cp.ComponentConnection]:
        """Get advanced heat pump default connections."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromHeatGenerator, "MoreAdvancedHeatPumpHPLib", "TemperatureOutputDHW"),
            cp.ComponentConnection(self.WaterMassFlowRateFromHeatGenerator, "MoreAdvancedHeatPumpHPLib", "MassFlowOutputDHW"),
        ]

    def get_default_connections_from_lpg_household(self) -> List[cp.ComponentConnection]:
        """Get household default connections."""
        return [cp.ComponentConnection(self.WaterConsumption, "LpgHousehold", "WaterConsumption")]

    def get_default_connections_from_generic_dhw_boiler(self) -> List[cp.ComponentConnection]:
        """Get generic DHW boiler default connections."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromHeatGenerator, "GenericBoiler", "WaterOutputTemperatureDhw"),
            cp.ComponentConnection(self.WaterMassFlowRateFromHeatGenerator, "GenericBoiler", "WaterOutputMassFlowDhw"),
        ]

    def get_default_connections_from_solar_thermal_system(self) -> List[cp.ComponentConnection]:
        """Return default connections from the solar thermal collector into the secondary coil."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromSecondaryHeatGenerator, "SolarThermalSystem", "WaterTemperatureOutput"),
            cp.ComponentConnection(self.WaterMassFlowRateFromSecondaryHeatGenerator, "SolarThermalSystem", "WaterMassFlowOutput"),
        ]

    def get_default_connections_from_district_heating(self) -> List[cp.ComponentConnection]:
        """Get DHW district heating default connections."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromHeatGenerator, "DistrictHeating", "WaterOutputDhwTemperature"),
            cp.ComponentConnection(self.WaterMassFlowRateFromHeatGenerator, "DistrictHeating", "WaterOutputDhwMassFlowRate"),
        ]

    def get_default_connections_from_electric_heating(self) -> List[cp.ComponentConnection]:
        """Get DHW electric heating default connections."""
        return [
            cp.ComponentConnection(self.WaterTemperatureFromHeatGenerator, "ElectricHeating", "WaterOutputDhwTemperature"),
            cp.ComponentConnection(self.WaterMassFlowRateFromHeatGenerator, "ElectricHeating", "WaterOutputDhwMassFlowRate"),
        ]

    def build(self) -> None:
        """Build the immutable N-layer geometry and validate all build-time invariants (§4.7, D6).

        Raises:
            InvertedSensorPocketsError: If the upper sensor pocket lies below the lower one. The backup would then read
                the cold bottom and the collector the hot top. Or if it lies below the outlet of the primary coil: the
                backup would then never warm the sensor that ends its charge.
            StratifiedTankConfigError: If a layer count, a height or the conduction is refused by the layers.
            HydronicsError: If the volume, the wall or the conductivity is refused by the layers.
        """
        cfg = self.config
        volume_in_liter = concrete(cfg.volume_heating_water_storage_in_liter)
        #: Whether the run's steps are long enough for part load, whose controllers read the end temperatures without a coil.
        self.runs_part_load: bool = self.my_simulation_parameters.runs_part_load()
        if cfg.upper_sensor_height_as_fraction_of_height < cfg.lower_sensor_height_as_fraction_of_height:
            raise InvertedSensorPocketsError(
                f"The hot-water tank {self.component_name} has its upper sensor pocket at "
                f"{cfg.upper_sensor_height_as_fraction_of_height!r} of its height, below its lower one at "
                f"{cfg.lower_sensor_height_as_fraction_of_height!r}."
            )
        warm_water_demand = HouseholdWarmWaterDemandConfig
        self.layers: StratifiedLayers = StratifiedLayers.from_tank_geometry(
            volume_in_liter=volume_in_liter,
            number_of_layers=cfg.number_of_layers,
            heat_transfer_coefficient_w_per_m2_k=cfg.heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
            effective_vertical_conductivity_w_per_m_k=cfg.effective_vertical_conductivity_in_watt_per_meter_kelvin,
            coil_height_fractions=(
                (cfg.primary_coil_inlet_height_as_fraction_of_height, cfg.primary_coil_outlet_height_as_fraction_of_height),
                (cfg.secondary_coil_inlet_height_as_fraction_of_height, cfg.secondary_coil_outlet_height_as_fraction_of_height),
            ),
            tap_temperature_c=warm_water_demand.ww_temperature_demand - warm_water_demand.temperature_difference_hot,
            mains_water_temperature_c=warm_water_demand.freshwater_temperature,
            dt_s=float(self.seconds_per_timestep),
        )
        if cfg.upper_sensor_height_as_fraction_of_height < cfg.primary_coil_outlet_height_as_fraction_of_height:
            raise InvertedSensorPocketsError(
                f"The hot-water tank {self.component_name} has its upper sensor pocket at "
                f"{cfg.upper_sensor_height_as_fraction_of_height!r} of its height, below the outlet of its primary coil at "
                f"{cfg.primary_coil_outlet_height_as_fraction_of_height!r}: the backup would never warm its own sensor."
            )
        self.upper_sensor_weights: LayerWeights = StratifiedLayers.height_weights(
            cfg.upper_sensor_height_as_fraction_of_height, self.layers.number_of_layers
        )
        self.lower_sensor_weights: LayerWeights = StratifiedLayers.height_weights(
            cfg.lower_sensor_height_as_fraction_of_height, self.layers.number_of_layers
        )
        #: How much each layer counts in the backup's charge-control temperature: half of it is the temperature at the height
        #: of the primary coil's outlet, half the mean from there to the upper sensor pocket. The outlet's half keeps the
        #: COP of a heat pump's long step near the water that returns from its coil.
        outlet_weights = self.layers.coil_ports[0].outlet_weights
        zone_weights = StratifiedLayers.interval_weights(
            cfg.primary_coil_outlet_height_as_fraction_of_height,
            cfg.upper_sensor_height_as_fraction_of_height,
            self.layers.number_of_layers,
        )
        cc_accum: dict[int, float] = {}
        for layer, weight in outlet_weights:
            cc_accum[layer] = cc_accum.get(layer, 0.0) + 0.5 * weight
        for layer, weight in zone_weights:
            cc_accum[layer] = cc_accum.get(layer, 0.0) + 0.5 * weight
        self.charge_control_weights: LayerWeights = tuple(sorted(cc_accum.items()))
        self.total_heat_capacity_in_joule_per_kelvin: float = (
            self.layers.layer_heat_capacity_j_per_k * self.layers.number_of_layers
        )

    def charge_control_temperature_in_celsius(self, layer_temperatures_in_celsius: Sequence[float]) -> float:
        """Return the mean temperature of the backup's charge-control zone, in °C.

        The zone reaches from the height of the primary coil's outlet to the height of the upper sensor pocket. The mean
        over it, read from the linearly interpolated layer profile, is blended in equal parts with the temperature at the
        outlet (:attr:`charge_control_weights`). For example, a tank that warms evenly from 50 °C at the outlet to 54 °C at
        the pocket gives 51 °C. Why not the sensor alone: in a long step it stays put until the warm front reaches it and
        then jumps to nearly the supply temperature, while the mean rises steadily with the heat the backup brings. No layer
        is warmer than the one above, so the mean is never above the sensor's temperature: once the mean has reached a
        target, the sensor has too, and the next step ends the charge.

        Args:
            layer_temperatures_in_celsius: The temperature of every layer of this tank, bottom to top, in °C.

        Returns:
            The blended mean of the zone, in °C.
        """
        return StratifiedLayers.weighted_temperature(layer_temperatures_in_celsius, self.charge_control_weights)

    def i_prepare_simulation(self) -> None:
        """Refuse a charging coil that is wired by half, before the first step.

        Raises:
            CoilWiredByHalfError: If only one of a coil's two inputs is wired.
        """
        for mass_flow_input, temperature_input in (
            (self.water_mass_flow_rate_heat_generator_input_channel, self.water_temperature_heat_generator_input_channel),
            (self.water_mass_flow_rate_secondary_heat_generator_input_channel, self.water_temperature_secondary_heat_generator_input_channel),
        ):
            self.refuse_a_coil_wired_by_half(
                component_name=self.component_name, mass_flow_input=mass_flow_input, temperature_input=temperature_input
            )

    def write_to_report(self) -> List[str]:
        """Write a report."""
        return self.config.get_string_dict()

    def i_save_state(self) -> None:
        """Save the layer temperatures at the start of a new step and reset the step's running maximum ``n_max`` to 1."""
        self.previous_state = dataclasses.replace(self.state)
        self.largest_number_of_substeps_in_step = 1

    def i_restore_state(self) -> None:
        """Restore the layer temperatures for the next pass while preserving the step's running maximum ``n_max``."""
        self.state = dataclasses.replace(self.previous_state)

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Check that both the coldest and hottest converged layer temperatures lie in the plausible range (§4.6)."""
        temperatures = self.state.layer_temperatures_in_celsius
        self.check_converged_mean_water_temperature(min(temperatures), "stratified DHW water storage")
        self.check_converged_mean_water_temperature(max(temperatures), "stratified DHW water storage")

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Integrate the N layers over the step under the combined sub-stepping rule and publish all ports."""
        primary_flow = stsv.get_input_value(self.water_mass_flow_rate_heat_generator_input_channel)
        secondary_flow = stsv.get_input_value(self.water_mass_flow_rate_secondary_heat_generator_input_channel)
        stsv.set_output_value(self.water_mass_flow_rate_to_heat_generator_channel, primary_flow)
        stsv.set_output_value(self.water_mass_flow_rate_to_secondary_heat_generator_channel, secondary_flow)

        demand_in_kg_per_second = (
            stsv.get_input_value(self.water_consumption_channel)
            * hydronics.Water.DENSITY_KG_PER_LITER
            / self.seconds_per_timestep
        )
        primary = hydronics.Inflow(
            primary_flow, stsv.get_input_value(self.water_temperature_heat_generator_input_channel)
        )
        secondary = hydronics.Inflow(
            secondary_flow, stsv.get_input_value(self.water_temperature_secondary_heat_generator_input_channel)
        )
        coil_streams = (primary, secondary)
        start_temperatures = self.state.layer_temperatures_in_celsius
        surrounding_c = stsv.get_input_value(self.surrounding_temperature_channel)

        step_with_streams = partial(
            self.layers.step,
            t0_c_per_layer=start_temperatures,
            demand_kg_per_s=demand_in_kg_per_second,
            t_amb_c=surrounding_c,
        )
        layer_step = step_with_streams(
            coil_streams=coil_streams, largest_earlier_number_of_substeps=self.largest_number_of_substeps_in_step
        )
        self.largest_number_of_substeps_in_step = max(
            self.largest_number_of_substeps_in_step, layer_step.number_of_substeps
        )

        end_layers_without_primary = self.end_temperatures_without_coil_in_celsius(
            0, layer_step, coil_streams, step_with_streams
        )
        end_layers_without_secondary = self.end_temperatures_without_coil_in_celsius(
            1, layer_step, coil_streams, step_with_streams
        )
        end_without_primary_c = StratifiedLayers.weighted_temperature(end_layers_without_primary, self.upper_sensor_weights)
        end_without_secondary_c = StratifiedLayers.weighted_temperature(end_layers_without_secondary, self.upper_sensor_weights)
        stsv.set_output_value(
            self.charge_control_temperature_at_end_of_step_without_heat_generator_channel,
            self.charge_control_temperature_in_celsius(end_layers_without_primary),
        )
        stsv.set_output_value(self.water_temperature_at_end_of_step_without_heat_generator_channel, end_without_primary_c)
        stsv.set_output_value(
            self.water_temperature_at_end_of_step_without_secondary_heat_generator_channel, end_without_secondary_c
        )

        self._publish_step(stsv, start_temperatures, coil_streams, demand_in_kg_per_second, surrounding_c, layer_step)
        self.state = StratifiedTankState(layer_temperatures_in_celsius=layer_step.t_end_c_per_layer)

    def end_temperatures_without_coil_in_celsius(
        self,
        coil: int,
        layer_step: LayerStep,
        coil_streams: Sequence[hydronics.Inflow],
        step_with_streams: Callable[..., LayerStep],
    ) -> Tuple[float, ...]:
        """Return the layer temperatures the tank would end the step at with one charging coil's flow at 0.

        Everything else stays as in this pass: the other coil, the demand, the surroundings and the number of sub-steps.
        A part-load controller compares the result with the step's own end temperature, so both have to be computed in
        sub-steps of the same length; only a step in which no water is left to move takes one, as every flow-free pass
        does. At and below the part-load threshold nothing reads the result, so there, and for a coil without flow, it
        is the step's own end temperatures and nothing is computed again.

        Args:
            coil: The coil's place in ``coil_streams``: 0 the primary one, 1 the secondary one.
            layer_step: This pass's step with both coils.
            coil_streams: The supply of each coil in this pass.
            step_with_streams: :meth:`StratifiedLayers.step` of this pass, open for its ``coil_streams`` and its
                ``largest_earlier_number_of_substeps``.

        Returns:
            The end temperature of each layer without the coil, bottom to top, in °C.
        """
        if not self.runs_part_load or coil_streams[coil].mass_flow_kg_per_s <= 0.0:
            return layer_step.t_end_c_per_layer
        streams = list(coil_streams)
        streams[coil] = hydronics.Inflow(0.0, streams[coil].temperature_c)
        return step_with_streams(
            coil_streams=streams, largest_earlier_number_of_substeps=layer_step.number_of_substeps
        ).t_end_c_per_layer

    def _publish_step(
        self,
        stsv: SingleTimeStepValues,
        start_temperatures: Tuple[float, ...],
        coil_streams: Sequence[hydronics.Inflow],
        demand_in_kg_per_second: float,
        surrounding_c: float,
        layer_step: LayerStep,
    ) -> None:
        """Publish all temperatures, heats, powers, flows and diagnostics from one :class:`LayerStep`."""
        dt_s = float(self.seconds_per_timestep)
        j_per_wh = hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        primary, secondary = coil_streams
        t_ret_primary_c, t_ret_secondary_c = layer_step.coil_return_c_per_coil
        heat_primary_j, heat_secondary_j = layer_step.coil_heat_j_per_coil

        stsv.set_output_value(self.water_temperature_to_heat_generator_channel, t_ret_primary_c)
        stsv.set_output_value(self.water_temperature_secondary_heat_generator_output_channel, t_ret_secondary_c)
        stsv.set_output_value(self.water_temperature_from_heat_generator_channel, primary.temperature_c)
        stsv.set_output_value(self.water_temperature_from_secondary_heat_generator_channel, secondary.temperature_c)
        stsv.set_output_value(
            self.water_temperature_at_start_of_step_channel,
            StratifiedLayers.weighted_temperature(start_temperatures, self.upper_sensor_weights),
        )
        stsv.set_output_value(
            self.water_temperature_at_end_of_step_in_celsius_channel,
            StratifiedLayers.weighted_temperature(layer_step.t_end_c_per_layer, self.upper_sensor_weights),
        )
        stsv.set_output_value(
            self.lower_sensor_water_temperature_at_start_of_step_channel,
            StratifiedLayers.weighted_temperature(start_temperatures, self.lower_sensor_weights),
        )
        stsv.set_output_value(
            self.lower_sensor_water_temperature_at_end_of_step_channel,
            StratifiedLayers.weighted_temperature(layer_step.t_end_c_per_layer, self.lower_sensor_weights),
        )
        stsv.set_output_value(
            self.charge_control_temperature_at_start_of_step_channel,
            self.charge_control_temperature_in_celsius(start_temperatures),
        )
        stsv.set_output_value(
            self.charge_control_temperature_at_end_of_step_channel,
            self.charge_control_temperature_in_celsius(layer_step.t_end_c_per_layer),
        )
        stsv.set_output_value(
            self.temperature_loss_channel, layer_step.loss_j / self.total_heat_capacity_in_joule_per_kelvin
        )
        stsv.set_output_value(
            self.thermal_energy_in_storage_channel,
            self.layers.layer_heat_capacity_j_per_k * math.fsum(layer_step.t_end_c_per_layer) / j_per_wh,
        )
        stsv.set_output_value(self.thermal_energy_from_heat_generator_channel, heat_primary_j / j_per_wh)
        stsv.set_output_value(self.thermal_energy_from_secondary_heat_generator_channel, heat_secondary_j / j_per_wh)
        stsv.set_output_value(self.thermal_energy_dhw_channel, layer_step.tap_heat_j / j_per_wh)
        stsv.set_output_value(self.thermal_energy_unmet_dhw_in_watt_hour_channel, layer_step.tap_unmet_heat_j / j_per_wh)
        stsv.set_output_value(self.thermal_energy_increase_in_storage_channel, layer_step.stored_energy_change_j / j_per_wh)
        self.publish_surroundings(stsv, self.installation_location, surrounding_c, layer_step.loss_j / dt_s)
        stsv.set_output_value(self.thermal_power_dhw_channel, layer_step.tap_heat_j / dt_s)
        stsv.set_output_value(self.thermal_power_from_heat_generator_channel, heat_primary_j / dt_s)
        stsv.set_output_value(self.thermal_power_from_secondary_heat_generator_channel, heat_secondary_j / dt_s)
        stsv.set_output_value(self.water_mass_flow_rate_dhw_output_channel, demand_in_kg_per_second)
        stsv.set_output_value(
            self.hot_water_mass_flow_rate_from_storage_in_kg_per_second_channel, layer_step.tap_hot_water_kg_per_s
        )
        for channel, temp_c in zip(self.layer_temperature_channels, start_temperatures, strict=True):
            stsv.set_output_value(channel, temp_c)
        stsv.set_output_value(self.number_of_substeps_channel, float(layer_step.number_of_substeps))

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculate KPIs for the stratified DHW storage (unmet DHW heat demand and standby heat loss)."""
        list_of_kpi_entries: List[KpiEntry] = []
        for index, output in enumerate(all_outputs):
            if (
                output.component_name == self.component_name
                and output.field_name == self.ThermalEnergyUnmetDHWInWattHour
                and output.unit == lt.Units.WATT_HOUR
            ):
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
