//! HiSim's `Building` as a whole Rust component, mirroring `hisim/components/building/building.py`: `build()`,
//! `i_simulate`, `i_save_state`, `i_restore_state`, the state it carries and every equation of the ISO 13790 5R1C
//! solve.
//!
//! [`BuildingTwin`] derives its envelope, conductances, window geometries, initial state and solar-gain series from
//! the realized configuration, the run's simulation parameters, the ports as wired and the weather's key digest
//! before its first step. It then solves the three nodes, computes the losses and the theoretical demand and
//! publishes every output, with Python's order of operations down to the three additions of the gains, the
//! connected-only delivered heat and the solved node temperatures the losses use before airing. `float(...)` in the
//! Python formulas is the identity on an already-float expression, as is `stsv.set_output_value`'s `float(value)` on
//! the values published here.

use hisim_component::numbers::{py_float_repr, py_max};
use hisim_component::state::StateField;
use hisim_component::{
    Component, Declaration, Fields, Handover, InputPort, Memento, Outputs, Refusal, SimulationParameters, StateRecord,
    StateValue, Step,
};
use hisim_postprocessing::{CapexCostDataClass, ComponentRun, KpiEntry, OpexCostDataClass};

use crate::caching::{lookup_producer, CacheKey};
use crate::config::BuildingConfig;
use crate::dynamic_component::channel_inputs;
use crate::information::BuildingInformation;
use crate::ports::{BuildingInputs, BuildingOutputs};
use crate::solar_gains::{SolarGainsInputs, WindowGeometry, ARTIFACT_KIND};

/// Seconds in an hour: `SECONDS_PER_HOUR` in `building.py`, and the `3.6e3` that turns a step's watts into Wh.
pub const SECONDS_PER_HOUR: f64 = 3600.0;
/// How far above the cooling set temperature the room must be before the occupants open the windows, in K
/// (`Building.WINDOW_OPENING_MARGIN_IN_KELVIN`).
pub const WINDOW_OPENING_MARGIN_IN_KELVIN: f64 = 0.01;
/// The trial heating power per conditioned floor area of ISO 13790 C.4.2, in W/m²
/// (`heating_power_in_watt_per_m2` in `calc_indoor_air_temperature_ten_step_two`).
pub const HEATING_POWER_IN_WATT_PER_M2: f64 = 10.0;
/// The zero thermal power of the demand's first step, in W (`zero_thermal_power_delivered_in_watt = 0`).
pub const ZERO_THERMAL_POWER_DELIVERED_IN_WATT: f64 = 0.0;
/// The share of the internal gains ISO 13790 C.1-C.3 gives to the air node, the complementary half going to the
/// surface and mass nodes and to the window surfaces.
pub const INTERNAL_GAINS_SHARE_TO_AIR_NODE: f64 = 0.5;
/// Crank-Nicolson's half-step coefficient in C.4 and C.9, dimensionless.
pub const CRANK_NICOLSON_HALF_STEP: f64 = 0.5;
/// The unity from which the gain split subtracts the mass and window shares in C.2, dimensionless.
pub const TOTAL_GAINS_SHARE: f64 = 1.0;

/// The snapshot path of the flag the first step sets outside the state record.
const INTERNAL_HEAT_GAIN_INPUTS_CHECKED_PATH: &str = "internal_heat_gain_inputs_checked";
/// The snapshot path of the window flag the step sets outside the state record.
const WINDOW_OPEN_PATH: &str = "window_open";
/// `Weather.SERIES_ARTIFACT_KEY`: the sim repository entry the building declares it reads (D20).
const WEATHER_SERIES_ARTIFACT_KEY: &str = "weather_series_artifact_key";

hisim_component::state_record! {
    /// The three values `BuildingState` carries between steps, a plain class rather than a dataclass: the two
    /// temperatures the step starts from and the thermal mass's heat capacity.
    pub struct BuildingState {
        /// `t_m`, the thermal mass's end-of-step temperature in °C, which the next step starts from.
        thermal_mass_temperature_in_celsius: f64,
        /// The indoor air temperature at the end of the last step, in °C, after any airing.
        indoor_air_temperature_in_celsius: f64,
        /// `c_m`, the thermal mass's heat capacity in J/K, unchanged by the step.
        thermal_capacitance_in_joule_per_kelvin: f64,
    }
}

/// The heat flows by which the heated zone loses heat to the outside in one step, each in W
/// (`BuildingHeatLossesInWatt`): three conductances against the solved node temperatures, and the share of the gains
/// that reaches no node.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BuildingHeatLossesInWatt {
    /// `H_ve (theta_air - theta_e)`: the ventilation's loss from the indoor air node, in W.
    pub ventilation_in_watt: f64,
    /// `H_tr_w (theta_s - theta_e)`: the loss through windows and doors from the surface node, in W.
    pub windows_and_doors_in_watt: f64,
    /// `H_tr_em (theta_m - theta_e)`: the loss through the opaque elements from the thermal mass, in W.
    pub opaque_in_watt: f64,
    /// `H_tr_w / (h_ms A_t) (0.5 Phi_int + Phi_sol)`: the gains on the window surfaces, in W.
    pub gains_lost_through_windows_in_watt: f64,
}

/// The conductances `Building.build()` derives once, in W/K, and the share of the gains lost through the windows.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Conductances {
    /// `H_ve`, the ventilation conductance, in W/K.
    pub thermal_conductance_by_ventilation_in_watt_per_kelvin: f64,
    /// `H_tr_is`, the conductance between the indoor air and the internal surface, in W/K.
    pub heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin: f64,
    /// `H_tr_w`, the conductance through windows and doors, in W/K.
    pub transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin: f64,
    /// `H_tr_ms`, the internal part of the opaque elements' conductance, in W/K.
    pub internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: f64,
    /// `H_tr_op`, the opaque elements' conductance before the mass-to-surface split, in W/K.
    pub transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: f64,
    /// `H_tr_em`, the external part of the opaque elements' conductance, in W/K.
    pub external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: f64,
    /// `H_tr_w / (h_ms A_t)`, dimensionless: the gains on the window surfaces.
    pub share_of_gains_lost_through_windows: f64,
}

impl Conductances {
    /// `H_tr_1` of C.6, in W/K: the conductance of the ventilation and the air-to-surface path in series.
    fn transmission_heat_transfer_coeff_1_in_watt_per_kelvin(&self) -> f64 {
        1.0 / (1.0 / self.thermal_conductance_by_ventilation_in_watt_per_kelvin
            + 1.0 / self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin)
    }

    /// `H_tr_2` of C.7, in W/K: `H_tr_1` plus the windows' and doors' conductance.
    fn transmission_heat_transfer_coeff_2_in_watt_per_kelvin(&self) -> f64 {
        self.transmission_heat_transfer_coeff_1_in_watt_per_kelvin()
            + self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
    }

    /// `H_tr_3` of C.8, in W/K: `H_tr_2` and the mass-to-surface conductance in series.
    fn transmission_heat_transfer_coeff_3_in_watt_per_kelvin(&self) -> f64 {
        1.0 / (1.0 / self.transmission_heat_transfer_coeff_2_in_watt_per_kelvin()
            + 1.0 / self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin)
    }
}

/// The building component's step: everything `i_simulate`, `i_save_state` and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct BuildingTwin {
    /// `buildingconfig.enable_opening_windows`: whether the occupants may air the room.
    enable_opening_windows: bool,
    /// `buildingconfig.initial_internal_temperature_in_celsius`: the temperature an aired room falls back to, in °C.
    initial_internal_temperature_in_celsius: f64,
    /// `set_heating_temperature_in_celsius`: the heating setpoint, in °C.
    set_heating_temperature_in_celsius: f64,
    /// `set_cooling_temperature_in_celsius`: the cooling setpoint, in °C.
    set_cooling_temperature_in_celsius: f64,
    /// `floor_adjustment_factor`: the fraction `b` of the inside-to-outside difference the cellar sees.
    floor_adjustment_factor: f64,
    /// `seconds_per_timestep` of the building, which the Crank-Nicolson solve divides the capacity by, in s.
    seconds_per_timestep: i64,
    /// `my_simulation_parameters.seconds_per_timestep`, which turns a step's power into energy, in s.
    simulation_seconds_per_timestep: i64,
    /// `my_building_information`: the areas, capacity and floor area the step reads.
    my_building_information: BuildingInformation,
    /// The conductances `build()` computed and the share of the gains lost through the windows.
    conductances: Conductances,
    /// The solar-gain series, one value per timestep, in W; the twin never produces it.
    solar_heat_gain_through_windows: Vec<f64>,
    /// The device-heat channel's inputs, in the channel's summation order.
    device_heat_inputs: Vec<InputPort>,
    /// `state` and `previous_state`: the pair saved and restored around every pass of a timestep.
    state: Memento<BuildingState>,
    /// Whether the first step has checked the internal-heat-gain inputs; outside the state pair, never restored.
    internal_heat_gain_inputs_checked: bool,
    /// 1 while the occupants air the room, 0 otherwise; outside the state pair, never restored.
    window_open: i64,
    /// The inputs `Building.__init__` declares by name.
    inputs: BuildingInputs,
    /// The outputs the step sets in every pass.
    outputs: BuildingOutputs,
}

/// The values one pass gathers from `stsv`, in `i_simulate`'s order, before it solves the nodes.
#[derive(Debug, Clone, Copy)]
struct StepInputs {
    /// `HeatingByResidents`, in W.
    internal_heat_gains_through_occupancy_in_watt: f64,
    /// `HeatingByDevices`, in W.
    internal_heat_gains_through_devices_in_watt: f64,
    /// The sum of the device-heat channel's inputs, in W.
    heat_released_by_devices_in_watt: f64,
    /// Occupancy plus devices plus released heat, in that order, in W.
    internal_heat_gains_in_watt: f64,
    /// `TemperatureOutside`, in °C.
    temperature_outside_in_celsius: f64,
    /// `BuildingTemperatureModifierInKelvin`, in K.
    building_temperature_modifier_in_kelvin: f64,
    /// `ThermalPowerDelivered` plus `ThermalPowerCHP`, connected ones only, in W.
    thermal_power_delivered_in_watt: f64,
    /// The solar gain of this timestep, in W.
    solar_heat_gain_through_windows_in_watt: f64,
}

/// The three heat flows of C.1-C.3, in W: the gains split over the air, surface and mass nodes.
#[derive(Debug, Clone, Copy)]
struct HeatFlows {
    /// `Phi_ia`, in W.
    heat_flux_indoor_air_in_watt: f64,
    /// `Phi_st`, in W.
    heat_flux_internal_room_surface_in_watt: f64,
    /// `Phi_m`, in W.
    heat_flux_thermal_mass_in_watt: f64,
}

/// The keyword arguments of `Building.calc_crank_nicolson`.
#[derive(Debug, Clone, Copy)]
struct CrankNicolsonRequest {
    /// `Phi_int`, in W.
    internal_heat_gains_in_watt: f64,
    /// `Phi_sol`, in W.
    solar_heat_gains_in_watt: f64,
    /// `theta_e`, in °C.
    outside_temperature_in_celsius: f64,
    /// `T_m,t-1`, in °C.
    thermal_mass_temperature_prev_in_celsius: f64,
    /// `Phi_HC`, in W.
    thermal_power_delivered_in_watt: f64,
}

/// The results of `Building.calc_crank_nicolson`: the node temperatures and the heat flows that produced them.
#[derive(Debug, Clone, Copy)]
struct CrankNicolsonResult {
    /// `T_m`, the step's mean thermal mass temperature, in °C.
    thermal_mass_average_bulk_temperature_in_celsius: f64,
    /// `T_s`, the internal surface temperature, in °C.
    internal_room_surface_temperature_in_celsius: f64,
    /// `T_air`, the indoor air temperature before airing, in °C.
    indoor_air_temperature_in_celsius: f64,
    /// `Phi_m`, in W.
    heat_flux_to_thermal_mass_in_watt: f64,
    /// `Phi_st`, in W.
    heat_flux_to_internal_room_surface_in_watt: f64,
    /// `T_m,t`, the end-of-step thermal mass temperature, in °C.
    next_thermal_mass_temperature_in_celsius: f64,
    /// `Phi_ia`, in W.
    heat_flux_to_indoor_air_in_watt: f64,
    /// `Phi_m_tot`, in W.
    total_thermal_mass_heat_flux_in_watt: f64,
}

/// The five arguments of `Building.calc_total_thermal_mass_heat_flux_in_watt` (C.5).
#[derive(Debug, Clone, Copy)]
struct TotalFluxRequest {
    /// `theta_e`, in °C.
    temperature_outside_in_celsius: f64,
    /// `Phi_HC`, in W.
    thermal_power_delivered_in_watt: f64,
    /// `Phi_m`, in W.
    heat_flux_thermal_mass_in_watt: f64,
    /// `Phi_st`, in W.
    heat_flux_internal_room_surface_in_watt: f64,
    /// `Phi_ia`, in W.
    heat_flux_indoor_air_in_watt: f64,
}

/// The five arguments of `Building.calc_temperature_of_internal_room_surfaces_in_celsius` (C.10).
#[derive(Debug, Clone, Copy)]
struct SurfaceTemperatureRequest {
    /// `theta_e` and `t_supply`, in °C.
    temperature_outside_in_celsius: f64,
    /// `T_m`, the mean thermal mass temperature, in °C.
    thermal_mass_temperature_in_celsius: f64,
    /// `Phi_HC`, in W.
    thermal_power_delivered_in_watt: f64,
    /// `Phi_st`, in W.
    heat_flux_internal_room_surface_in_watt: f64,
    /// `Phi_ia`, in W.
    heat_flux_indoor_air_in_watt: f64,
}

/// The four arguments of `Building.calc_temperature_of_the_inside_air_in_celsius` (C.11).
#[derive(Debug, Clone, Copy)]
struct IndoorAirTemperatureRequest {
    /// `theta_e` and `t_supply`, in °C.
    temperature_outside_in_celsius: f64,
    /// `T_s`, in °C.
    temperature_internal_room_surfaces_in_celsius: f64,
    /// `Phi_HC`, in W.
    thermal_power_delivered_in_watt: f64,
    /// `Phi_ia`, in W.
    heat_flux_indoor_air_in_watt: f64,
}

/// The six keyword arguments of `Building.heat_losses_to_outside_in_watt`.
#[derive(Debug, Clone, Copy)]
struct HeatLossRequest {
    /// `theta_air` of the solve, in °C.
    indoor_air_temperature_in_celsius: f64,
    /// `theta_s` of the solve, in °C.
    internal_surface_temperature_in_celsius: f64,
    /// `theta_m` of the solve, in °C.
    thermal_mass_temperature_in_celsius: f64,
    /// `theta_e`, in °C.
    outside_temperature_in_celsius: f64,
    /// `Phi_int`, in W.
    internal_heat_gains_in_watt: f64,
    /// `Phi_sol`, in W.
    solar_heat_gains_in_watt: f64,
}

/// The five keyword arguments both steps of `Building.calc_indoor_air_temperature_*` take (C.4.2).
#[derive(Debug, Clone, Copy)]
struct NodeTemperaturesRequest {
    /// `T_m,t-1`, in °C.
    previous_thermal_mass_temperature_in_celsius: f64,
    /// `theta_e`, in °C.
    outside_temperature_in_celsius: f64,
    /// `T_m,t`, in °C.
    next_thermal_mass_temperature_in_celsius: f64,
    /// `Phi_st`, in W.
    heat_flux_internal_room_surface_in_watt: f64,
    /// `Phi_ia`, in W.
    heat_flux_indoor_air_in_watt: f64,
}

/// The seven arguments of `Building.calc_theoretical_thermal_building_demand_for_building`.
#[derive(Debug, Clone, Copy)]
struct DemandRequest {
    /// The heating setpoint plus the energy manager's modifier, in °C.
    set_heating_temperature_in_celsius: f64,
    /// The cooling setpoint, in °C.
    set_cooling_temperature_in_celsius: f64,
    /// `T_m,t-1`, in °C.
    previous_thermal_mass_temperature_in_celsius: f64,
    /// `theta_e`, in °C.
    outside_temperature_in_celsius: f64,
    /// `T_m,t`, in °C.
    next_thermal_mass_temperature_in_celsius: f64,
    /// `Phi_ia`, in W.
    heat_flux_indoor_air_in_watt: f64,
    /// `Phi_st`, in W.
    heat_flux_internal_room_surface_in_watt: f64,
}

/// The four arguments of `calc_theoretical_thermal_building_demand_when_heating_or_cooling_needed_step_two`.
#[derive(Debug, Clone, Copy)]
struct DemandStepTwoRequest {
    /// The trial power of 10 W/m² times the conditioned floor area, in W.
    ten_thermal_power_delivered_in_watt: f64,
    /// The setpoint the demand aims at, in °C.
    indoor_air_temperature_set_in_celsius: f64,
    /// `T_air,0`, in °C.
    indoor_air_temperature_zero_in_celsius: f64,
    /// `T_air,10`, in °C.
    indoor_air_temperature_ten_in_celsius: f64,
}

/// The four temperatures of `Building.occupants_open_the_windows`, in °C.
#[derive(Debug, Clone, Copy)]
struct AiringTemperatures {
    /// The configured initial indoor temperature an aired room falls back to.
    initial_temperature_in_celsius: f64,
    /// The cooling setpoint.
    set_cooling_temperature_in_celsius: f64,
    /// The solved indoor air temperature before airing.
    indoor_air_temperature_in_celsius: f64,
    /// The outside temperature.
    outside_temperature_in_celsius: f64,
}

/// The three arguments of `Building.unheated_cellar_temperature_in_celsius`.
#[derive(Debug, Clone, Copy)]
struct CellarTemperatures {
    /// The heated zone's air temperature at the start of the step, in °C.
    indoor_air_temperature_in_celsius: f64,
    /// The outside temperature, in °C.
    outside_temperature_in_celsius: f64,
    /// The floor's adjustment factor `b`, dimensionless.
    floor_adjustment_factor: f64,
}

/// The demand's heating and cooling parts, in W, and the three step energies, in Wh.
#[derive(Debug, Clone, Copy)]
struct DemandSplits {
    /// The heating part of the demand, in W, never negative.
    heating_in_watt: f64,
    /// The cooling part of the demand, in W, never positive.
    cooling_in_watt: f64,
    /// The signed demand of the step, in Wh.
    total_energy_in_watt_hour: f64,
    /// The heating part of the step's energy, in Wh.
    heating_energy_in_watt_hour: f64,
    /// The cooling part of the step's energy, in Wh.
    cooling_energy_in_watt_hour: f64,
}

/// Every value one pass publishes, gathered so `i_simulate` sets its outputs in one call.
#[derive(Debug, Clone, Copy)]
struct PublishedValues {
    /// `TemperatureMeanThermalMass`, in °C.
    thermal_mass_average_bulk_temperature_in_celsius: f64,
    /// `TemperatureInternalSurface`, in °C.
    internal_surface_temperature_in_celsius: f64,
    /// `TemperatureIndoorAir`, in °C.
    indoor_air_temperature_in_celsius: f64,
    /// `TemperatureIndoorAirAtStartOfStepInCelsius`, in °C.
    indoor_air_temperature_at_start_of_step_in_celsius: f64,
    /// `TemperatureUnheatedCellarInCelsius`, in °C.
    unheated_cellar_temperature_in_celsius: f64,
    /// `HeatReleasedByDevicesInWatt`, in W.
    heat_released_by_devices_in_watt: f64,
    /// `TotalThermalPowerToResidence`, in W.
    total_thermal_power_to_residence_in_watt: f64,
    /// `SolarGainThroughWindows`, in W.
    solar_heat_gain_through_windows_in_watt: f64,
    /// `InternalHeatGainsFromOccupancy`, in W.
    internal_heat_gains_from_residents_and_devices_in_watt: f64,
    /// `TheoreticalThermalBuildingDemand`, in W.
    theoretical_thermal_building_demand_in_watt: f64,
    /// `TheoreticalHeatingDemand`, in W.
    theoretical_heating_demand_in_watt: f64,
    /// `TheoreticalCoolingDemand`, in W.
    theoretical_cooling_demand_in_watt: f64,
    /// `TheoreticalThermalEnergyBuildingDemand`, in Wh.
    theoretical_thermal_energy_building_demand_in_watt_hour: f64,
    /// `TheoreticalHeatingEnergyDemand`, in Wh.
    theoretical_heating_energy_demand_in_watt_hour: f64,
    /// `TheoreticalCoolingEnergyDemand`, in Wh.
    theoretical_cooling_energy_demand_in_watt_hour: f64,
    /// `HeatFluxToThermalMass`, in W.
    internal_heat_flux_to_thermal_mass_in_watt: f64,
    /// `HeatFluxToInternalSurface`, in W.
    internal_heat_flux_to_internal_room_surface_in_watt: f64,
    /// `TotalThermalMassHeatFlux`, in W.
    total_thermal_mass_heat_flux_in_watt: f64,
    /// `OpenWindow`, 0 or 1, published as a float.
    window_open: i64,
    /// The four losses of the solve, in W.
    heat_losses: BuildingHeatLossesInWatt,
    /// `ThermalMassStoredEnergyIncreaseInWattHour`, in Wh.
    thermal_mass_stored_energy_increase_in_watt_hour: f64,
}

/// `Building`'s post-processing methods (bead 4fhq.37.3). The Python class does not declare `MODELS_NO_DEVICE`, so
/// the building reports its entries and its costs rather than taking the deviceless defaults; [`crate::kpis`] holds
/// the port of each method and of the two module functions its KPI method calls.
impl hisim_postprocessing::ComponentKpis for BuildingTwin {
    /// `get_component_kpi_entries`: the five building-information entries, then the output-driven entries of every
    /// own output in `all_outputs`' order.
    ///
    /// # Errors
    /// Python's `ZeroDivisionError` of the specific heating load, or the `ValueError` of a builtin extreme over an
    /// empty indoor-air column.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        let facts = crate::kpis::BuildingKpiFacts::from_information(
            &self.my_building_information,
            self.set_heating_temperature_in_celsius,
            self.set_cooling_temperature_in_celsius,
        );
        crate::kpis::component_kpi_entries(run, &facts)
    }

    /// `get_cost_opex`: the zero default, or the capital costs' maintenance under the BUILDING tag.
    ///
    /// # Errors
    /// A `ValueError` refusal for a capex field that is neither a number nor `None`, or the capital costs' refusal.
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        crate::kpis::cost_opex::<Self>(run)
    }

    /// `get_cost_capex`: the zero default, or the two one-time figures prorated over the simulated period.
    ///
    /// # Errors
    /// A `ValueError` refusal for a capex field that is neither a number nor `None`.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        crate::kpis::cost_capex(config, parameters)
    }
}

impl Component for BuildingTwin {
    /// Build the whole building from its configuration, the run's parameters, its ports and the weather's digest.
    ///
    /// `BuildingInformation` comes first, then `__init__`'s one check of the cellar's adjustment factor, then
    /// `build()`, the initial state pair, the solar gains by their producer key and the device-heat channel derived
    /// from the ports as wired. Python fetches the gains at its first timestep; the hand-over is written once every
    /// component has prepared, so this constructor can fetch them here.
    ///
    /// # Errors
    /// Every refusal of the configuration, TABULA table, heat-capacity class, cellar factor, cache key, cache
    /// entry, solar-gain CSV or port binding, with Python's exception class.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = BuildingConfig::from_fields(&handover.config)?;
        let weather_artifact_key = weather_artifact_key(handover)?;
        let information = BuildingInformation::from_config(&config, parameters)?;
        let initial_internal_temperature_in_celsius = config.initial_internal_temperature_in_celsius;
        let floor_adjustment_factor = information.floor_adjustment_factor;
        // As in `Building.__init__`, a factor outside [0, 1] refuses when the building is built, not only in a step.
        Self::unheated_cellar_temperature_in_celsius(&CellarTemperatures {
            indoor_air_temperature_in_celsius: initial_internal_temperature_in_celsius,
            outside_temperature_in_celsius: initial_internal_temperature_in_celsius,
            floor_adjustment_factor,
        })?;
        let (conductances, windows) = build(&information)?;
        let state = Memento::from_initial_state(BuildingState {
            thermal_mass_temperature_in_celsius: initial_internal_temperature_in_celsius,
            indoor_air_temperature_in_celsius: initial_internal_temperature_in_celsius,
            thermal_capacitance_in_joule_per_kelvin: information
                .thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin,
        });
        let solar_heat_gain_through_windows =
            fetch_solar_heat_gains_through_windows(&windows, parameters, weather_artifact_key)?;
        let ports = handover.dynamic_ports()?;
        Ok(Self {
            enable_opening_windows: config.enable_opening_windows,
            initial_internal_temperature_in_celsius,
            set_heating_temperature_in_celsius: config.set_heating_temperature_in_celsius,
            set_cooling_temperature_in_celsius: config.set_cooling_temperature_in_celsius,
            floor_adjustment_factor,
            seconds_per_timestep: parameters.seconds_per_timestep,
            simulation_seconds_per_timestep: parameters.seconds_per_timestep,
            my_building_information: information,
            conductances,
            solar_heat_gain_through_windows,
            device_heat_inputs: channel_inputs(handover, &ports)?,
            state,
            internal_heat_gain_inputs_checked: false,
            window_open: 0,
            inputs: BuildingInputs::bind(handover)?,
            outputs: BuildingOutputs::bind(handover)?,
        })
    }

    /// `Building.__init__` from its realized configuration and the run's parameters: check everything Python's
    /// constructor checks before it creates a port, then declare the ports, connections, channel and feed rule. The
    /// envelope, the cellar's factor and `build()` can refuse a configuration; no prepared data or wired port is read.
    ///
    /// # Errors
    /// The `ValueError` of `BuildingConfig.__post_init__`, the `IndexError`, `KeyError`, `ValueError`,
    /// `ZeroReferenceWindowAreaError` and `UnboundLocalError` of `BuildingInformation` and `build()`, and the
    /// `ValueError` of the cellar's adjustment factor, each with Python's exception class.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        let building_config = BuildingConfig::from_fields(config)?;
        let information = BuildingInformation::from_config(&building_config, parameters)?;
        let initial_temperature = building_config.initial_internal_temperature_in_celsius;
        Self::unheated_cellar_temperature_in_celsius(&CellarTemperatures {
            indoor_air_temperature_in_celsius: initial_temperature,
            outside_temperature_in_celsius: initial_temperature,
            floor_adjustment_factor: information.floor_adjustment_factor,
        })?;
        build(&information)?;
        crate::declaration::declaration()
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let read = self.read_inputs(step, inputs)?;
        // Python's first step checks its optional gains once and gathers the dynamic ports; this component derived
        // the channel at construction and logs nothing, so only the flag a trace sees changes here.
        self.internal_heat_gain_inputs_checked = true;
        let published = self.solve_step(&read)?;
        self.publish(outputs, &published);
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        self.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * BuildingState::FIELDS.len() + 2);
        self.state.push_entries(&mut entries);
        entries.push((
            INTERNAL_HEAT_GAIN_INPUTS_CHECKED_PATH.to_string(),
            self.internal_heat_gain_inputs_checked.to_state_value(),
        ));
        entries.push((WINDOW_OPEN_PATH.to_string(), self.window_open.to_state_value()));
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        match path {
            INTERNAL_HEAT_GAIN_INPUTS_CHECKED_PATH => {
                self.internal_heat_gain_inputs_checked = bool::from_state_value(value, path)?;
            }
            WINDOW_OPEN_PATH => self.window_open = i64::from_state_value(value, path)?,
            _ => {
                self.state.set(path, value)?;
            }
        }
        Ok(())
    }
}

/// `Building.get_building_params`: the ten areas and U-values Python returns, in its return order.
///
/// `build()` unpacks this tuple into attributes only the reports read; the conductances below multiply the values
/// `BuildingInformation` derived itself. The function stays here so a change to the Python tuple has one mirror.
pub fn get_building_params(information: &BuildingInformation) -> [f64; 10] {
    [
        information.floor_area_in_m2,
        information.floor_u_value_in_watt_per_m2_per_kelvin,
        information.facade_area_in_m2,
        information.facade_u_value_in_watt_per_m2_per_kelvin,
        information.roof_area_in_m2,
        information.roof_u_value_in_watt_per_m2_per_kelvin,
        information.window_area_in_m2,
        information.window_u_value_in_watt_per_m2_per_kelvin,
        information.door_area_in_m2,
        information.door_u_value_in_watt_per_m2_per_kelvin,
    ]
}

/// `Building.build`: params, conductances, the share of the gains lost through windows, then the window geometries.
///
/// # Errors
/// An `UnboundLocalError` refusal where Python's opaque-conductance function leaves its external part unbound, or a
/// `KeyError` for a window direction TABULA's geometry table does not name.
pub(crate) fn build(information: &BuildingInformation) -> Result<(Conductances, Vec<WindowGeometry>), Refusal> {
    // Python assigns these ten values to attributes only the reports read, so the whole component does not keep them.
    let _ = get_building_params(information);
    let conductances = get_conductances(information)?;
    let (windows, _total_scaled_windows_area) = get_windows(information)?;
    Ok((conductances, windows))
}

/// `Building.get_thermal_conductance_between_exterior_and_windows_and_door_in_watt_per_kelvin`: `H_tr_w`, W/K.
fn thermal_conductance_between_exterior_and_windows_and_door_in_watt_per_kelvin(
    information: &BuildingInformation,
) -> f64 {
    information.heat_conductance_window_in_watt_per_kelvin + information.heat_conductance_door_in_watt_per_kelvin
}

/// `Building.get_thermal_conductance_thermal_mass_and_internal_surface_in_watt_per_kelvin`: `H_tr_ms`, W/K.
fn thermal_conductance_thermal_mass_and_internal_surface_in_watt_per_kelvin(information: &BuildingInformation) -> f64 {
    information.effective_mass_area_in_m2
        * information.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
}

/// `Building.get_thermal_conductance_of_opaque_surfaces_in_watt_per_kelvin`: `H_tr_op` and `H_tr_em`, W/K.
fn thermal_conductance_of_opaque_surfaces_in_watt_per_kelvin(
    information: &BuildingInformation,
    internal_part: f64,
) -> Result<(f64, f64), Refusal> {
    let total = information.heat_conductance_facade_in_watt_per_kelvin
        + information.heat_conductance_roof_in_watt_per_kelvin
        + information.heat_conductance_floor_in_watt_per_kelvin;
    if total != 0.0 && internal_part != 0.0 {
        let external_part = 1.0 / ((1.0 / total) - (1.0 / internal_part));
        Ok((total, external_part))
    } else {
        Err(Refusal::new(
            "UnboundLocalError",
            "local variable 'external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin' referenced before assignment",
        ))
    }
}

/// `Building.get_thermal_conductance_indoor_air_and_internal_surface_in_watt_per_kelvin`: `H_tr_is`, W/K.
fn thermal_conductance_indoor_air_and_internal_surface_in_watt_per_kelvin(information: &BuildingInformation) -> f64 {
    information.total_internal_surface_area_in_m2
        * information.heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
}

/// `Building.build`'s `share_of_gains_lost_through_windows`: `H_tr_w / (h_ms A_t)`, dimensionless.
pub fn share_of_gains_lost_through_windows(
    information: &BuildingInformation,
    windows_and_doors_conductance: f64,
) -> f64 {
    windows_and_doors_conductance
        / (information.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
            * information.total_internal_surface_area_in_m2)
}

/// `Building.get_conductances`: the six conductances of EN ISO 13790 C.6-C.8 and the window-surface gain share.
///
/// # Errors
/// An `UnboundLocalError` refusal where Python's opaque-conductance function leaves its external part unbound.
pub fn get_conductances(information: &BuildingInformation) -> Result<Conductances, Refusal> {
    let windows_and_doors = thermal_conductance_between_exterior_and_windows_and_door_in_watt_per_kelvin(information);
    let internal_part = thermal_conductance_thermal_mass_and_internal_surface_in_watt_per_kelvin(information);
    let (opaque_total, external_part) =
        thermal_conductance_of_opaque_surfaces_in_watt_per_kelvin(information, internal_part)?;
    let indoor_air_and_surface = thermal_conductance_indoor_air_and_internal_surface_in_watt_per_kelvin(information);
    let ventilation = information.heat_conductance_ventilation_in_watt_per_kelvin;
    let share_denominator = information
        .heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
        * information.total_internal_surface_area_in_m2;
    if share_denominator == 0.0 {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    let share = share_of_gains_lost_through_windows(information, windows_and_doors);
    Ok(Conductances {
        thermal_conductance_by_ventilation_in_watt_per_kelvin: ventilation,
        heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin: indoor_air_and_surface,
        transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin: windows_and_doors,
        internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: internal_part,
        transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: opaque_total,
        external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: external_part,
        share_of_gains_lost_through_windows: share,
    })
}

/// `Building.get_windows`: one `WindowGeometry` per TABULA direction and their total scaled area, in m².
///
/// # Errors
/// A `KeyError` refusal for a direction the azimuth table does not name, as Python's dictionary lookup raises.
pub fn get_windows(information: &BuildingInformation) -> Result<(Vec<WindowGeometry>, f64), Refusal> {
    let mut windows = Vec::with_capacity(information.windows_directions.len());
    let mut total_windows_area = 0.0;
    for (index, direction) in information.windows_directions.iter().enumerate() {
        let area =
            information.scaled_window_areas_in_m2.get(index).copied().ok_or_else(|| {
                Refusal::new("IndexError", format!("The scaled window areas have no direction {index}."))
            })?;
        let tilt = if *direction == "Horizontal" { HORIZONTAL_TILT_IN_DEGREES } else { FACADE_TILT_IN_DEGREES };
        windows.push(WindowGeometry {
            tilt_angle_in_degrees: tilt,
            azimuth_angle_in_degrees: azimuth_of(direction)?,
            area_in_m2: area,
            frame_area_fraction_reduction_factor: information.reduction_factor_for_frame_area_fraction_of_window,
            glass_solar_transmittance: information.total_solar_energy_transmittance_for_perpedicular_radiation,
            nonperpendicular_reduction_factor: information.reduction_factor_for_non_perpedicular_radiation,
            external_shading_vertical_reduction_factor: information.reduction_factor_for_external_vertical_shading,
        });
        total_windows_area += area;
    }
    Ok((windows, total_windows_area))
}

/// `Building.get_windows`' azimuth table: south 180°, east 90°, north 0°, west 270°, horizontal without azimuth.
fn azimuth_of(direction: &str) -> Result<Option<f64>, Refusal> {
    let angle = match direction {
        "South" => Some(SOUTH_ANGLE_IN_DEGREES),
        "East" => Some(SOUTH_ANGLE_IN_DEGREES - RIGHT_ANGLE_IN_DEGREES),
        "North" => Some(SOUTH_ANGLE_IN_DEGREES - 2.0 * RIGHT_ANGLE_IN_DEGREES),
        "West" => Some(SOUTH_ANGLE_IN_DEGREES + RIGHT_ANGLE_IN_DEGREES),
        "Horizontal" => None,
        _ => return Err(Refusal::new("KeyError", format!("No window azimuth is defined for {direction:?}."))),
    };
    Ok(angle)
}

/// `Building.build_solar_gains_inputs`: the producer's DTO, with only its key-material fields.
pub(crate) fn build_solar_gains_inputs(
    windows: &[WindowGeometry],
    parameters: &SimulationParameters,
    weather_artifact_key: &str,
) -> SolarGainsInputs {
    SolarGainsInputs {
        weather_artifact_key: weather_artifact_key.to_string(),
        year: parameters.year,
        seconds_per_timestep: parameters.seconds_per_timestep,
        timesteps: parameters.timesteps,
        window_start: parameters.start_date.clone(),
        windows: windows.to_vec(),
    }
}

/// `Building.weather_artifact_key`: the weather's digest the hand-over's sim repository entry carries (D20).
fn weather_artifact_key(handover: &Handover) -> Result<&str, Refusal> {
    handover.repository_text(WEATHER_SERIES_ARTIFACT_KEY)
}

/// `Building.cache_entry`: the producer's key from the DTO's canonical JSON and the embedded manifest (D19).
pub(crate) fn cache_entry(calculation_inputs: &SolarGainsInputs) -> Result<CacheKey, Refusal> {
    CacheKey::for_producer(ARTIFACT_KIND, &calculation_inputs.key_json()?)
}

/// `Building.fetch_solar_heat_gains_through_windows`: find the keyed entry and read its one column, in W.
///
/// # Errors
/// A `ValueError` naming the artifact kind, digest and directories when no validated entry exists; a `KeyError` for a
/// cache file without the gains column; a `ValueError` for a field that is not a number.
fn fetch_solar_heat_gains_through_windows(
    windows: &[WindowGeometry],
    parameters: &SimulationParameters,
    weather_artifact_key: &str,
) -> Result<Vec<f64>, Refusal> {
    let inputs = build_solar_gains_inputs(windows, parameters, weather_artifact_key);
    let key = cache_entry(&inputs)?;
    let path = lookup_producer(&key, &parameters.cache_directories)?;
    hisim_cache::cache_readers::solar_gains(&path)
}

/// `Building.get_windows`' angles, in degrees.
const SOUTH_ANGLE_IN_DEGREES: f64 = 180.0;
/// A right angle, in degrees: a facade window's tilt and the east/west offset from south.
const RIGHT_ANGLE_IN_DEGREES: f64 = 90.0;
/// The tilt of a facade window, in degrees.
const FACADE_TILT_IN_DEGREES: f64 = 90.0;
/// The tilt of a horizontal roof light, in degrees.
const HORIZONTAL_TILT_IN_DEGREES: f64 = 0.0;

impl BuildingTwin {
    /// Gather `i_simulate`'s inputs in Python's order: occupancy, occupancy's devices, then the device-heat channel
    /// one port at a time, and only connected delivered-heat inputs.
    ///
    /// # Errors
    /// An `IndexError` refusal if the timestep has no solar gain in the cache entry's series, where Python's list
    /// indexing raises.
    fn read_inputs(&self, step: Step, inputs: &[f64]) -> Result<StepInputs, Refusal> {
        let internal_heat_gains_through_occupancy_in_watt = self.inputs.occupancy_heat_gain.value(inputs);
        let internal_heat_gains_through_devices_in_watt = self.inputs.device_heat_gain.value(inputs);
        let mut heat_released_by_devices_in_watt = 0.0;
        for port in &self.device_heat_inputs {
            // `stsv.get_input_value` answers 0.0 for an unconnected input, but the sum still adds that term.
            let value = if port.is_connected() { port.value(inputs) } else { 0.0 };
            heat_released_by_devices_in_watt += value;
        }
        let internal_heat_gains_in_watt = internal_heat_gains_through_occupancy_in_watt
            + internal_heat_gains_through_devices_in_watt
            + heat_released_by_devices_in_watt;
        let temperature_outside_in_celsius = self.inputs.temperature_outside.value(inputs);
        let building_temperature_modifier_in_kelvin = self.inputs.building_temperature_modifier.value(inputs);
        let mut thermal_power_delivered_in_watt = 0.0;
        if self.inputs.thermal_power_delivered.is_connected() {
            thermal_power_delivered_in_watt += self.inputs.thermal_power_delivered.value(inputs);
        }
        if self.inputs.thermal_power_chp.is_connected() {
            thermal_power_delivered_in_watt += self.inputs.thermal_power_chp.value(inputs);
        }
        Ok(StepInputs {
            internal_heat_gains_through_occupancy_in_watt,
            internal_heat_gains_through_devices_in_watt,
            heat_released_by_devices_in_watt,
            internal_heat_gains_in_watt,
            temperature_outside_in_celsius,
            building_temperature_modifier_in_kelvin,
            thermal_power_delivered_in_watt,
            solar_heat_gain_through_windows_in_watt: self.solar_gain_at_timestep(step.timestep)?,
        })
    }

    /// Solve the nodes, take the losses from the solved temperatures, air the room if the occupants open the
    /// windows, compute the theoretical demand and its split, and commit the two state temperatures.
    ///
    /// # Errors
    /// A `ValueError` refusal where the theoretical demand finds an air temperature that is neither within the set
    /// temperatures nor above or below them, or where the cellar's adjustment factor is outside [0, 1].
    fn solve_step(&mut self, read: &StepInputs) -> Result<PublishedValues, Refusal> {
        let previous_thermal_mass_temperature_in_celsius = self.state.current.thermal_mass_temperature_in_celsius;
        let indoor_air_temperature_at_start_of_step_in_celsius = self.state.current.indoor_air_temperature_in_celsius;
        let total_thermal_power_to_residence_in_watt = read.internal_heat_gains_in_watt
            + read.solar_heat_gain_through_windows_in_watt
            + read.thermal_power_delivered_in_watt;
        let solved = self.calc_crank_nicolson(&CrankNicolsonRequest {
            internal_heat_gains_in_watt: read.internal_heat_gains_in_watt,
            solar_heat_gains_in_watt: read.solar_heat_gain_through_windows_in_watt,
            outside_temperature_in_celsius: read.temperature_outside_in_celsius,
            thermal_mass_temperature_prev_in_celsius: previous_thermal_mass_temperature_in_celsius,
            thermal_power_delivered_in_watt: read.thermal_power_delivered_in_watt,
        });
        self.state.current.thermal_mass_temperature_in_celsius = solved.next_thermal_mass_temperature_in_celsius;
        // Airing moves no heat in this model: the losses use the node temperatures of the solve.
        let heat_losses = self.heat_losses_to_outside_in_watt(&HeatLossRequest {
            indoor_air_temperature_in_celsius: solved.indoor_air_temperature_in_celsius,
            internal_surface_temperature_in_celsius: solved.internal_room_surface_temperature_in_celsius,
            thermal_mass_temperature_in_celsius: solved.thermal_mass_average_bulk_temperature_in_celsius,
            outside_temperature_in_celsius: read.temperature_outside_in_celsius,
            internal_heat_gains_in_watt: read.internal_heat_gains_in_watt,
            solar_heat_gains_in_watt: read.solar_heat_gain_through_windows_in_watt,
        });
        let thermal_mass_stored_energy_increase_in_watt_hour =
            self.my_building_information.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
                * (solved.next_thermal_mass_temperature_in_celsius - previous_thermal_mass_temperature_in_celsius)
                / SECONDS_PER_HOUR;
        let (indoor_air_temperature_in_celsius, window_open) = self.aired_temperature(&solved, read);
        self.window_open = window_open;
        let set_heating_temperature_modified_in_celsius =
            self.set_heating_temperature_in_celsius + read.building_temperature_modifier_in_kelvin;
        let demand = self.calc_theoretical_thermal_building_demand_for_building(&DemandRequest {
            set_heating_temperature_in_celsius: set_heating_temperature_modified_in_celsius,
            set_cooling_temperature_in_celsius: self.set_cooling_temperature_in_celsius,
            previous_thermal_mass_temperature_in_celsius,
            outside_temperature_in_celsius: read.temperature_outside_in_celsius,
            next_thermal_mass_temperature_in_celsius: solved.next_thermal_mass_temperature_in_celsius,
            heat_flux_indoor_air_in_watt: solved.heat_flux_to_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt: solved.heat_flux_to_internal_room_surface_in_watt,
        })?;
        let demands = self.demand_splits(demand);
        let unheated_cellar_temperature_in_celsius =
            Self::unheated_cellar_temperature_in_celsius(&CellarTemperatures {
                indoor_air_temperature_in_celsius: indoor_air_temperature_at_start_of_step_in_celsius,
                outside_temperature_in_celsius: read.temperature_outside_in_celsius,
                floor_adjustment_factor: self.floor_adjustment_factor,
            })?;
        self.state.current.indoor_air_temperature_in_celsius = indoor_air_temperature_in_celsius;
        Ok(PublishedValues {
            thermal_mass_average_bulk_temperature_in_celsius: solved.thermal_mass_average_bulk_temperature_in_celsius,
            internal_surface_temperature_in_celsius: solved.internal_room_surface_temperature_in_celsius,
            indoor_air_temperature_in_celsius,
            indoor_air_temperature_at_start_of_step_in_celsius,
            unheated_cellar_temperature_in_celsius,
            heat_released_by_devices_in_watt: read.heat_released_by_devices_in_watt,
            total_thermal_power_to_residence_in_watt,
            solar_heat_gain_through_windows_in_watt: read.solar_heat_gain_through_windows_in_watt,
            internal_heat_gains_from_residents_and_devices_in_watt: read.internal_heat_gains_through_occupancy_in_watt
                + read.internal_heat_gains_through_devices_in_watt,
            theoretical_thermal_building_demand_in_watt: demand,
            theoretical_heating_demand_in_watt: demands.heating_in_watt,
            theoretical_cooling_demand_in_watt: demands.cooling_in_watt,
            theoretical_thermal_energy_building_demand_in_watt_hour: demands.total_energy_in_watt_hour,
            theoretical_heating_energy_demand_in_watt_hour: demands.heating_energy_in_watt_hour,
            theoretical_cooling_energy_demand_in_watt_hour: demands.cooling_energy_in_watt_hour,
            internal_heat_flux_to_thermal_mass_in_watt: solved.heat_flux_to_thermal_mass_in_watt,
            internal_heat_flux_to_internal_room_surface_in_watt: solved.heat_flux_to_internal_room_surface_in_watt,
            total_thermal_mass_heat_flux_in_watt: solved.total_thermal_mass_heat_flux_in_watt,
            window_open,
            heat_losses,
            thermal_mass_stored_energy_increase_in_watt_hour,
        })
    }

    /// The demand's heating and cooling parts, in W, and the three energies of the step, in Wh: a positive demand
    /// heats, a negative one cools, and either part is the float 0 where it does not apply.
    fn demand_splits(&self, demand: f64) -> DemandSplits {
        let heating = if demand > 0.0 { demand } else { 0.0 };
        let cooling = if demand < 0.0 { demand } else { 0.0 };
        DemandSplits {
            heating_in_watt: heating,
            cooling_in_watt: cooling,
            total_energy_in_watt_hour: self.energy_demand_in_watt_hour(demand),
            heating_energy_in_watt_hour: self.energy_demand_in_watt_hour(heating),
            cooling_energy_in_watt_hour: self.energy_demand_in_watt_hour(cooling),
        }
    }

    /// One step's energy from a power, in Wh: `demand * seconds_per_timestep / 3.6e3`.
    fn energy_demand_in_watt_hour(&self, demand_in_watt: f64) -> f64 {
        demand_in_watt * self.simulation_seconds_per_timestep as f64 / SECONDS_PER_HOUR
    }

    /// The indoor air temperature the step publishes and the window flag: airing replaces the solved temperature
    /// with Python's `max(initial, outside)` but leaves the solved one in the losses and the state's other fields.
    fn aired_temperature(&self, solved: &CrankNicolsonResult, read: &StepInputs) -> (f64, i64) {
        let temperatures = AiringTemperatures {
            initial_temperature_in_celsius: self.initial_internal_temperature_in_celsius,
            set_cooling_temperature_in_celsius: self.set_cooling_temperature_in_celsius,
            indoor_air_temperature_in_celsius: solved.indoor_air_temperature_in_celsius,
            outside_temperature_in_celsius: read.temperature_outside_in_celsius,
        };
        if self.enable_opening_windows && Self::occupants_open_the_windows(&temperatures) {
            (py_max(temperatures.initial_temperature_in_celsius, temperatures.outside_temperature_in_celsius), 1)
        } else {
            (solved.indoor_air_temperature_in_celsius, 0)
        }
    }

    /// Set every output `i_simulate` publishes, each as a float, in the order the Python step sets them.
    fn publish(&self, outputs: &mut Outputs, published: &PublishedValues) {
        let ports = self.outputs;
        outputs.set(ports.thermal_mass_temperature, published.thermal_mass_average_bulk_temperature_in_celsius);
        outputs.set(ports.internal_surface_temperature, published.internal_surface_temperature_in_celsius);
        outputs.set(ports.indoor_air_temperature, published.indoor_air_temperature_in_celsius);
        outputs.set(
            ports.indoor_air_temperature_at_start_of_step,
            published.indoor_air_temperature_at_start_of_step_in_celsius,
        );
        outputs.set(ports.unheated_cellar_temperature, published.unheated_cellar_temperature_in_celsius);
        outputs.set(ports.heat_released_by_devices, published.heat_released_by_devices_in_watt);
        outputs.set(ports.total_thermal_power_to_residence, published.total_thermal_power_to_residence_in_watt);
        outputs.set(ports.solar_gain_through_windows, published.solar_heat_gain_through_windows_in_watt);
        outputs.set(
            ports.internal_heat_gains_from_residents_and_devices,
            published.internal_heat_gains_from_residents_and_devices_in_watt,
        );
        outputs.set(ports.theoretical_thermal_building_demand, published.theoretical_thermal_building_demand_in_watt);
        outputs.set(ports.theoretical_heating_demand, published.theoretical_heating_demand_in_watt);
        outputs.set(ports.theoretical_cooling_demand, published.theoretical_cooling_demand_in_watt);
        outputs.set(
            ports.theoretical_thermal_energy_building_demand,
            published.theoretical_thermal_energy_building_demand_in_watt_hour,
        );
        outputs.set(ports.theoretical_heating_energy_demand, published.theoretical_heating_energy_demand_in_watt_hour);
        outputs.set(ports.theoretical_cooling_energy_demand, published.theoretical_cooling_energy_demand_in_watt_hour);
        outputs.set(ports.heat_flow_rate_to_thermal_mass_node, published.internal_heat_flux_to_thermal_mass_in_watt);
        outputs.set(
            ports.heat_flow_rates_to_internal_surface_node,
            published.internal_heat_flux_to_internal_room_surface_in_watt,
        );
        outputs.set(ports.total_heat_flow_rates_thermal_mass, published.total_thermal_mass_heat_flux_in_watt);
        outputs.set(ports.open_window, published.window_open as f64);
        outputs.set(ports.ventilation_loss, published.heat_losses.ventilation_in_watt);
        outputs.set(ports.transmission_loss_windows_and_doors, published.heat_losses.windows_and_doors_in_watt);
        outputs.set(ports.transmission_loss_opaque, published.heat_losses.opaque_in_watt);
        outputs.set(ports.gains_lost_through_windows, published.heat_losses.gains_lost_through_windows_in_watt);
        outputs
            .set(ports.thermal_mass_stored_energy_increase, published.thermal_mass_stored_energy_increase_in_watt_hour);
    }

    /// Read the solar gain of one timestep from the hand-over's series, in W, with Python's list indexing.
    ///
    /// # Errors
    /// An `IndexError` refusal when the timestep lies outside the series, as Python's list indexing raises.
    fn solar_gain_at_timestep(&self, timestep: i64) -> Result<f64, Refusal> {
        let length = self.solar_heat_gain_through_windows.len() as i64;
        let index = if timestep < 0 { timestep + length } else { timestep };
        if index < 0 || index >= length {
            return Err(Refusal::new("IndexError", format!("The solar gains have no timestep {timestep}.")));
        }
        Ok(self.solar_heat_gain_through_windows[index as usize])
    }

    /// `calc_internal_heat_flows_from_internal_gains_and_solar_gains`: the gain split of C.1-C.3, in W.
    fn calc_internal_heat_flows_from_internal_gains_and_solar_gains(
        &self,
        internal_heat_gains_in_watt: f64,
        solar_heat_gains_in_watt: f64,
    ) -> HeatFlows {
        let heat_flux_indoor_air_in_watt = INTERNAL_GAINS_SHARE_TO_AIR_NODE * internal_heat_gains_in_watt;
        let mass_area_share = self.my_building_information.effective_mass_area_in_m2
            / self.my_building_information.total_internal_surface_area_in_m2;
        let gains_to_surface_and_mass =
            INTERNAL_GAINS_SHARE_TO_AIR_NODE * internal_heat_gains_in_watt + solar_heat_gains_in_watt;
        let heat_flux_internal_room_surface_in_watt =
            (TOTAL_GAINS_SHARE - mass_area_share - self.conductances.share_of_gains_lost_through_windows)
                * gains_to_surface_and_mass;
        let heat_flux_thermal_mass_in_watt = mass_area_share * gains_to_surface_and_mass;
        HeatFlows {
            heat_flux_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt,
            heat_flux_thermal_mass_in_watt,
        }
    }

    /// `calc_total_thermal_mass_heat_flux_in_watt`: `Phi_m_tot` of C.5, in W, with the supply air at the outside
    /// temperature.
    fn calc_total_thermal_mass_heat_flux_in_watt(&self, request: &TotalFluxRequest) -> f64 {
        let t_supply = request.temperature_outside_in_celsius;
        let conductance = &self.conductances;
        let inner = request.heat_flux_internal_room_surface_in_watt
            + conductance.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin * t_supply
            + conductance.transmission_heat_transfer_coeff_1_in_watt_per_kelvin()
                * (((request.heat_flux_indoor_air_in_watt + request.thermal_power_delivered_in_watt)
                    / conductance.thermal_conductance_by_ventilation_in_watt_per_kelvin)
                    + t_supply);
        request.heat_flux_thermal_mass_in_watt
            + conductance.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
                * t_supply
            + conductance.transmission_heat_transfer_coeff_3_in_watt_per_kelvin() * inner
                / conductance.transmission_heat_transfer_coeff_2_in_watt_per_kelvin()
    }

    /// `calc_next_thermal_mass_temperature_in_celsius`: `T_m,t` of C.4, in °C, from `T_m,t-1` and `Phi_m_tot`.
    fn calc_next_thermal_mass_temperature_in_celsius(
        &self,
        previous_thermal_mass_temperature_in_celsius: f64,
        equivalent_heat_flux_in_watt: f64,
    ) -> f64 {
        let capacity_per_second =
            self.my_building_information.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
                / self.seconds_per_timestep as f64;
        let half_conductance = CRANK_NICOLSON_HALF_STEP
            * (self.conductances.transmission_heat_transfer_coeff_3_in_watt_per_kelvin()
                + self
                    .conductances
                    .external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin);
        (previous_thermal_mass_temperature_in_celsius * (capacity_per_second - half_conductance)
            + equivalent_heat_flux_in_watt)
            / (capacity_per_second + half_conductance)
    }

    /// `calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations`: `T_m` of C.9, in °C.
    fn calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations(
        previous_thermal_mass_temperature_in_celsius: f64,
        next_thermal_mass_temperature_in_celsius: f64,
    ) -> f64 {
        (previous_thermal_mass_temperature_in_celsius + next_thermal_mass_temperature_in_celsius) / 2.0
    }

    /// `calc_temperature_of_internal_room_surfaces_in_celsius`: `T_s` of C.10, in °C.
    fn calc_temperature_of_internal_room_surfaces_in_celsius(&self, request: &SurfaceTemperatureRequest) -> f64 {
        let t_supply = request.temperature_outside_in_celsius;
        let conductance = &self.conductances;
        let numerator = conductance
            .internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
            * request.thermal_mass_temperature_in_celsius
            + request.heat_flux_internal_room_surface_in_watt
            + conductance.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin * t_supply
            + conductance.transmission_heat_transfer_coeff_1_in_watt_per_kelvin()
                * (t_supply
                    + (request.heat_flux_indoor_air_in_watt + request.thermal_power_delivered_in_watt)
                        / conductance.thermal_conductance_by_ventilation_in_watt_per_kelvin);
        let denominator = conductance
            .internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
            + conductance.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
            + conductance.transmission_heat_transfer_coeff_1_in_watt_per_kelvin();
        numerator / denominator
    }

    /// `calc_temperature_of_the_inside_air_in_celsius`: `T_air` of C.11, in °C.
    fn calc_temperature_of_the_inside_air_in_celsius(&self, request: &IndoorAirTemperatureRequest) -> f64 {
        let t_supply = request.temperature_outside_in_celsius;
        let conductance = &self.conductances;
        let numerator = conductance.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin
            * request.temperature_internal_room_surfaces_in_celsius
            + conductance.thermal_conductance_by_ventilation_in_watt_per_kelvin * t_supply
            + request.thermal_power_delivered_in_watt
            + request.heat_flux_indoor_air_in_watt;
        let denominator = conductance.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin
            + conductance.thermal_conductance_by_ventilation_in_watt_per_kelvin;
        numerator / denominator
    }

    /// `calc_crank_nicolson`: the node temperatures, the three gain flows, `T_m,t` and `Phi_m_tot` of one step.
    fn calc_crank_nicolson(&self, request: &CrankNicolsonRequest) -> CrankNicolsonResult {
        let flows = self.calc_internal_heat_flows_from_internal_gains_and_solar_gains(
            request.internal_heat_gains_in_watt,
            request.solar_heat_gains_in_watt,
        );
        let total_thermal_mass_heat_flux_in_watt = self.calc_total_thermal_mass_heat_flux_in_watt(&TotalFluxRequest {
            temperature_outside_in_celsius: request.outside_temperature_in_celsius,
            thermal_power_delivered_in_watt: request.thermal_power_delivered_in_watt,
            heat_flux_thermal_mass_in_watt: flows.heat_flux_thermal_mass_in_watt,
            heat_flux_internal_room_surface_in_watt: flows.heat_flux_internal_room_surface_in_watt,
            heat_flux_indoor_air_in_watt: flows.heat_flux_indoor_air_in_watt,
        });
        let next_thermal_mass_temperature_in_celsius = self.calc_next_thermal_mass_temperature_in_celsius(
            request.thermal_mass_temperature_prev_in_celsius,
            total_thermal_mass_heat_flux_in_watt,
        );
        let thermal_mass_average_bulk_temperature_in_celsius =
            Self::calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations(
                request.thermal_mass_temperature_prev_in_celsius,
                next_thermal_mass_temperature_in_celsius,
            );
        let internal_room_surface_temperature_in_celsius =
            self.calc_temperature_of_internal_room_surfaces_in_celsius(&SurfaceTemperatureRequest {
                temperature_outside_in_celsius: request.outside_temperature_in_celsius,
                thermal_mass_temperature_in_celsius: thermal_mass_average_bulk_temperature_in_celsius,
                thermal_power_delivered_in_watt: request.thermal_power_delivered_in_watt,
                heat_flux_internal_room_surface_in_watt: flows.heat_flux_internal_room_surface_in_watt,
                heat_flux_indoor_air_in_watt: flows.heat_flux_indoor_air_in_watt,
            });
        let indoor_air_temperature_in_celsius =
            self.calc_temperature_of_the_inside_air_in_celsius(&IndoorAirTemperatureRequest {
                temperature_outside_in_celsius: request.outside_temperature_in_celsius,
                temperature_internal_room_surfaces_in_celsius: internal_room_surface_temperature_in_celsius,
                thermal_power_delivered_in_watt: request.thermal_power_delivered_in_watt,
                heat_flux_indoor_air_in_watt: flows.heat_flux_indoor_air_in_watt,
            });
        CrankNicolsonResult {
            thermal_mass_average_bulk_temperature_in_celsius,
            internal_room_surface_temperature_in_celsius,
            indoor_air_temperature_in_celsius,
            heat_flux_to_thermal_mass_in_watt: flows.heat_flux_thermal_mass_in_watt,
            heat_flux_to_internal_room_surface_in_watt: flows.heat_flux_internal_room_surface_in_watt,
            next_thermal_mass_temperature_in_celsius,
            heat_flux_to_indoor_air_in_watt: flows.heat_flux_indoor_air_in_watt,
            total_thermal_mass_heat_flux_in_watt,
        }
    }

    /// `heat_losses_to_outside_in_watt`: the four losses of the solved node temperatures, each in W.
    fn heat_losses_to_outside_in_watt(&self, request: &HeatLossRequest) -> BuildingHeatLossesInWatt {
        let conductance = &self.conductances;
        BuildingHeatLossesInWatt {
            ventilation_in_watt: conductance.thermal_conductance_by_ventilation_in_watt_per_kelvin
                * (request.indoor_air_temperature_in_celsius - request.outside_temperature_in_celsius),
            windows_and_doors_in_watt: conductance.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
                * (request.internal_surface_temperature_in_celsius - request.outside_temperature_in_celsius),
            opaque_in_watt: conductance
                .external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
                * (request.thermal_mass_temperature_in_celsius - request.outside_temperature_in_celsius),
            gains_lost_through_windows_in_watt: conductance.share_of_gains_lost_through_windows
                * (INTERNAL_GAINS_SHARE_TO_AIR_NODE * request.internal_heat_gains_in_watt
                    + request.solar_heat_gains_in_watt),
        }
    }

    /// `calc_theoretical_thermal_building_demand_for_building`: the signed demand of C.4, in W.
    ///
    /// # Errors
    /// A `ValueError` refusal where a NaN air temperature is neither within nor outside the set temperatures, as
    /// Python's fall-through branch raises.
    fn calc_theoretical_thermal_building_demand_for_building(&self, request: &DemandRequest) -> Result<f64, Refusal> {
        let temperatures = NodeTemperaturesRequest {
            previous_thermal_mass_temperature_in_celsius: request.previous_thermal_mass_temperature_in_celsius,
            outside_temperature_in_celsius: request.outside_temperature_in_celsius,
            next_thermal_mass_temperature_in_celsius: request.next_thermal_mass_temperature_in_celsius,
            heat_flux_internal_room_surface_in_watt: request.heat_flux_internal_room_surface_in_watt,
            heat_flux_indoor_air_in_watt: request.heat_flux_indoor_air_in_watt,
        };
        let indoor_air_temperature_zero_in_celsius = self.calc_indoor_air_temperature_zero_step_one(&temperatures);
        if request.set_heating_temperature_in_celsius <= indoor_air_temperature_zero_in_celsius
            && indoor_air_temperature_zero_in_celsius <= request.set_cooling_temperature_in_celsius
        {
            return Ok(0.0);
        }
        if indoor_air_temperature_zero_in_celsius > request.set_cooling_temperature_in_celsius
            || indoor_air_temperature_zero_in_celsius < request.set_heating_temperature_in_celsius
        {
            let (indoor_air_temperature_ten_in_celsius, ten_thermal_power_delivered_in_watt) =
                self.calc_indoor_air_temperature_ten_step_two(&temperatures);
            let indoor_air_temperature_set_in_celsius =
                if indoor_air_temperature_zero_in_celsius > request.set_cooling_temperature_in_celsius {
                    request.set_cooling_temperature_in_celsius
                } else {
                    request.set_heating_temperature_in_celsius
                };
            return Ok(self.calc_theoretical_thermal_building_demand_when_heating_or_cooling_needed_step_two(
                &DemandStepTwoRequest {
                    ten_thermal_power_delivered_in_watt,
                    indoor_air_temperature_set_in_celsius,
                    indoor_air_temperature_zero_in_celsius,
                    indoor_air_temperature_ten_in_celsius,
                },
            ));
        }
        Err(Refusal::value_error(format!(
            "Value error for theoretical building demand. Indoor_air_temp_zero has uncompatible value {} C.",
            py_float_repr(indoor_air_temperature_zero_in_celsius)
        )))
    }

    /// `calc_indoor_air_temperature_zero_step_one`: `T_air,0` of C.4.2 with no delivered heat, in °C.
    fn calc_indoor_air_temperature_zero_step_one(&self, request: &NodeTemperaturesRequest) -> f64 {
        self.indoor_air_temperature_at_power(request, ZERO_THERMAL_POWER_DELIVERED_IN_WATT)
    }

    /// `calc_indoor_air_temperature_ten_step_two`: `T_air,10` of C.4.2 with 10 W/m² delivered, in °C, and that
    /// trial power in W.
    fn calc_indoor_air_temperature_ten_step_two(&self, request: &NodeTemperaturesRequest) -> (f64, f64) {
        let ten_thermal_power_delivered_in_watt =
            HEATING_POWER_IN_WATT_PER_M2 * self.my_building_information.scaled_conditioned_floor_area_in_m2;
        let temperature = self.indoor_air_temperature_at_power(request, ten_thermal_power_delivered_in_watt);
        (temperature, ten_thermal_power_delivered_in_watt)
    }

    /// The two steps of C.4.2 solve C.9-C.11 for one delivered power; this is their shared node-temperature solve.
    fn indoor_air_temperature_at_power(
        &self,
        request: &NodeTemperaturesRequest,
        thermal_power_delivered_in_watt: f64,
    ) -> f64 {
        let thermal_mass_average_bulk_temperature_in_celsius =
            Self::calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations(
                request.previous_thermal_mass_temperature_in_celsius,
                request.next_thermal_mass_temperature_in_celsius,
            );
        let internal_room_surface_temperature_in_celsius =
            self.calc_temperature_of_internal_room_surfaces_in_celsius(&SurfaceTemperatureRequest {
                temperature_outside_in_celsius: request.outside_temperature_in_celsius,
                thermal_mass_temperature_in_celsius: thermal_mass_average_bulk_temperature_in_celsius,
                thermal_power_delivered_in_watt,
                heat_flux_internal_room_surface_in_watt: request.heat_flux_internal_room_surface_in_watt,
                heat_flux_indoor_air_in_watt: request.heat_flux_indoor_air_in_watt,
            });
        self.calc_temperature_of_the_inside_air_in_celsius(&IndoorAirTemperatureRequest {
            temperature_outside_in_celsius: request.outside_temperature_in_celsius,
            temperature_internal_room_surfaces_in_celsius: internal_room_surface_temperature_in_celsius,
            thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt: request.heat_flux_indoor_air_in_watt,
        })
    }

    /// `calc_theoretical_thermal_building_demand_when_heating_or_cooling_needed_step_two`: Eq. C.13, in W.
    fn calc_theoretical_thermal_building_demand_when_heating_or_cooling_needed_step_two(
        &self,
        request: &DemandStepTwoRequest,
    ) -> f64 {
        request.ten_thermal_power_delivered_in_watt
            * (request.indoor_air_temperature_set_in_celsius - request.indoor_air_temperature_zero_in_celsius)
            / (request.indoor_air_temperature_ten_in_celsius - request.indoor_air_temperature_zero_in_celsius)
    }

    /// `occupants_open_the_windows`: whether the room is above the cooling setpoint by more than the margin, the
    /// outside is cooler, and the aired room would fall back to a temperature below that setpoint.
    fn occupants_open_the_windows(temperatures: &AiringTemperatures) -> bool {
        temperatures.initial_temperature_in_celsius < temperatures.set_cooling_temperature_in_celsius
            && temperatures.set_cooling_temperature_in_celsius
                < temperatures.indoor_air_temperature_in_celsius - WINDOW_OPENING_MARGIN_IN_KELVIN
            && temperatures.outside_temperature_in_celsius < temperatures.indoor_air_temperature_in_celsius
    }

    /// `unheated_cellar_temperature_in_celsius`: the temperature below the heated zone, in °C, from the floor's
    /// adjustment factor `b`: `T_in - b (T_in - T_out)`.
    ///
    /// # Errors
    /// A `ValueError` refusal when `b` lies outside [0, 1], where the cellar would be beyond the indoor or the
    /// outside temperature. Python checks this both when the building is built and in every step.
    fn unheated_cellar_temperature_in_celsius(temperatures: &CellarTemperatures) -> Result<f64, Refusal> {
        if !(0.0 <= temperatures.floor_adjustment_factor && temperatures.floor_adjustment_factor <= 1.0) {
            return Err(Refusal::value_error(format!(
                "The floor's adjustment factor b is {}, but it is a fraction of the inside-to-outside \
                 temperature difference and lies between 0 and 1; the cellar's temperature cannot follow from it.",
                py_float_repr(temperatures.floor_adjustment_factor)
            )));
        }
        Ok(temperatures.indoor_air_temperature_in_celsius
            - temperatures.floor_adjustment_factor
                * (temperatures.indoor_air_temperature_in_celsius - temperatures.outside_temperature_in_celsius))
    }
}
