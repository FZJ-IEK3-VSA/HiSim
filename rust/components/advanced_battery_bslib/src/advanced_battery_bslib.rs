//! HiSim's AC-coupled battery `Battery` as a whole plain Rust component, mirroring
//! `hisim/components/advanced_battery_bslib.py`.
//!
//! [`BatteryTwin`] implements `i_save_state`, `i_restore_state` and `i_simulate`. It publishes the start-of-step
//! charging limits, hands the set point to [`crate::bslib::ACBatMod`], and publishes bslib's three numbers as the
//! twelve outputs of the component. `BatteryState` is the component's state dataclass (not bslib's enum of the same
//! name); `BslibChargingParameters` is the component's adapter for the bounds the energy manager reads.
//!
//! Two values live outside the saved state, as in Python: bslib's `_threshold` flag on the bslib object, and the
//! component's once-only `negative_soa_warning` flag, which `i_restore_state` does not reset. The step ignores
//! `force_convergence` and the timestep index.
//!
//! The constructor reads the realized configuration, the run's step length and the ports, then does what
//! `Battery.__init__` does: refuse an impossible size, look the system up in bslib's database, derive the model's
//! numbers and the charging bounds, and set the initial state. `Battery.i_prepare_simulation` prepares nothing.
//! The KPI and cost code and the wiring stay Python's.

use hisim_component::loadtypes::InstallationLocation;
use hisim_component::numbers::{py_float_repr, py_min};
use hisim_component::state::StateField;
use hisim_component::{
    Component, Declaration, Fields, Handover, Memento, Outputs, Refusal, SimulationParameters, StateRecord, StateValue,
    Step,
};
use hisim_postprocessing::{CapexCostDataClass, ComponentRun, KpiEntry, OpexCostDataClass};

use crate::bslib::{ACBatMod, CustomSizes, SimulateRequest};
use crate::ports::{BatteryInputs, BatteryOutputs};

/// `Battery.SECONDS_PER_HOUR`: the seconds in an hour, which convert Wh to W over a step in s.
pub const SECONDS_PER_HOUR: f64 = 3600.0;

/// `Battery.INITIAL_STATE_OF_CHARGE`: a half-charged battery before the first step.
pub const INITIAL_STATE_OF_CHARGE: f64 = 0.5;

/// The configuration's capacity field, which `refuse_an_impossible_size` names in its refusal.
const CAPACITY_FIELD: &str = "custom_battery_capacity_generic_in_kilowatt_hour";

/// The configuration's inverter-power field, which `refuse_an_impossible_size` names in its refusal.
const INVERTER_POWER_FIELD: &str = "custom_pv_inverter_power_generic_in_watt";

/// The snapshot path of the once-only warning flag `self.negative_soa_warning`.
pub const NEGATIVE_SOA_WARNING_PATH: &str = "negative_soa_warning";

/// The snapshot path of bslib's public `p_bs_norm`, which `charge_battery` and `discharge_battery` create on the
/// first conversion. The snapshot sees it from then on.
pub const P_BS_NORM_PATH: &str = "ac_coupled_battery_object.p_bs_norm";

/// `BatteryConfig`: the four realized fields `Battery.__init__` reads.
///
/// The configuration's reader has decoded, resolved and validated every field before the hand-over is written, so
/// this struct reads the sized numbers as their declared `float` type and the location as its enum's wire spelling.
/// It does not check the component identity or repeat the reader's validation.
#[derive(Debug, Clone, PartialEq)]
pub struct BatteryConfig {
    /// `system_id`: the battery's identifier in bslib's database.
    pub system_id: String,
    /// `custom_battery_capacity_generic_in_kilowatt_hour`: the resolved capacity, in kWh.
    pub custom_battery_capacity_generic_in_kilowatt_hour: f64,
    /// `custom_pv_inverter_power_generic_in_watt`: the resolved inverter power, in W.
    pub custom_pv_inverter_power_generic_in_watt: f64,
    /// `installation_location`: where the battery stands, which decides where its losses go.
    pub installation_location: InstallationLocation,
}

impl BatteryConfig {
    /// Read the realized configuration's fields with their Python types.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing, is not of its declared type, or names no location.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            system_id: fields.str("system_id")?.to_string(),
            custom_battery_capacity_generic_in_kilowatt_hour: fields.f64_or_nan(CAPACITY_FIELD)?,
            custom_pv_inverter_power_generic_in_watt: fields.f64_or_nan(INVERTER_POWER_FIELD)?,
            installation_location: fields.wire_enum::<InstallationLocation>("installation_location")?,
        })
    }
}

/// `Battery.refuse_an_impossible_size`: return the capacity in kWh and inverter power in W, refusing a size that
/// is not finite or not above 0.
///
/// The check covers both fields of every bslib system, even a non-generic one whose power the model ignores. Python
/// uses `config.component_id.name` in the message; a realized configuration's name is the hand-over's component
/// name. There is no upper bound: bslib's generic systems scale linearly with both numbers.
///
/// # Errors
/// A `ValueError` refusal naming the first field that is not a finite number above 0.
pub fn refuse_an_impossible_size(config: &BatteryConfig, component_name: &str) -> Result<(f64, f64), Refusal> {
    let capacity_in_kilowatt_hour = config.custom_battery_capacity_generic_in_kilowatt_hour;
    let inverter_power_in_watt = config.custom_pv_inverter_power_generic_in_watt;
    for (field_name, value, unit) in
        [(CAPACITY_FIELD, capacity_in_kilowatt_hour, "kWh"), (INVERTER_POWER_FIELD, inverter_power_in_watt, "W")]
    {
        if !(value.is_finite() && value > 0.0) {
            return Err(Refusal::value_error(format!(
                "{component_name}: the bslib battery's {field_name} must be a finite number above 0 {unit}, got \
                 {} {unit}: bslib sizes the battery from it.",
                py_float_repr(value)
            )));
        }
    }
    Ok((capacity_in_kilowatt_hour, inverter_power_in_watt))
}

/// Python's `repr` of a plain string, as `of_battery` names a system id in its own refusal.
fn quoted_system_id(text: &str) -> String {
    format!("'{}'", text.replace('\\', "\\\\").replace('\'', "\\'"))
}

/// `BslibChargingParameters`: the bounds of one bslib battery that the component's step computes with.
///
/// `of_battery` reads four private attributes of bslib's model, which this crate derives from the configuration,
/// and `__post_init__` refuses a bound a NaN, an infinity, a negative number or a threshold above 1 would give.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BslibChargingParameters {
    /// `capacity_in_watt_hour`: the usable capacity, in Wh.
    pub capacity_in_watt_hour: f64,
    /// `rated_charging_power_in_watt`: the rated AC charging power of the converter, in W.
    pub rated_charging_power_in_watt: f64,
    /// `minimum_charging_power_in_watt`: the smallest AC power the converter charges with, in W.
    pub minimum_charging_power_in_watt: f64,
    /// `recharge_threshold_state_of_charge`: the SOC below which a blocked battery charges again.
    pub recharge_threshold_state_of_charge: f64,
}

impl BslibChargingParameters {
    /// `BslibChargingParameters.__post_init__`: refuse a bound that is not a finite number of at least 0, or a
    /// recharge threshold above 1.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the first field that is wrong and the value Python would print.
    fn checked(self) -> Result<Self, Refusal> {
        for (field_name, value) in [
            ("capacity_in_watt_hour", self.capacity_in_watt_hour),
            ("rated_charging_power_in_watt", self.rated_charging_power_in_watt),
            ("minimum_charging_power_in_watt", self.minimum_charging_power_in_watt),
            ("recharge_threshold_state_of_charge", self.recharge_threshold_state_of_charge),
        ] {
            if !value.is_finite() || value < 0.0 {
                return Err(Refusal::value_error(format!(
                    "The bslib battery's {field_name} must be a finite number of at least 0, got {}: the battery's \
                     charging limits are computed from it.",
                    py_float_repr(value)
                )));
            }
        }
        if self.recharge_threshold_state_of_charge > 1.0 {
            return Err(Refusal::value_error(format!(
                "The bslib battery's recharge_threshold_state_of_charge must be a state of charge of at most 1, got \
                 {}.",
                py_float_repr(self.recharge_threshold_state_of_charge)
            )));
        }
        Ok(self)
    }

    /// `BslibChargingParameters.of_battery`: the four bounds of a built bslib model, checked and named by system.
    ///
    /// # Errors
    /// A `ValueError` refusal wrapping `__post_init__`'s refusal with the system id, as Python does for the
    /// DC-coupled and inverter-only rows whose numbers are NaN.
    pub fn of_battery(battery: &ACBatMod, system_id: &str) -> Result<Self, Refusal> {
        let parameters = Self {
            capacity_in_watt_hour: battery.parameters.e_bat,
            rated_charging_power_in_watt: battery.parameters.p_ac2bat_in,
            minimum_charging_power_in_watt: battery.parameters.p_ac2bat_min,
            recharge_threshold_state_of_charge: battery.parameters.soc_threshold,
        };
        let system = quoted_system_id(system_id);
        parameters.checked().map_err(|error| {
            Refusal::new(
                &error.class_name,
                format!("The bslib system {system} cannot be simulated as an AC-coupled battery: {}", error.message),
            )
        })
    }

    /// `BslibChargingParameters.recharging_is_blocked`: bslib's own `_threshold` flag after a simulated step.
    pub fn recharging_is_blocked(battery: &ACBatMod) -> bool {
        battery.threshold
    }
}

hisim_component::state_record! {
    /// `BatteryState`: the battery's state between steps, with the Python field names and kinds.
    pub struct BatteryState {
        /// `state_of_charge`: dimensionless, 0.5 before the first step, sometimes slightly below 0.
        state_of_charge: f64,
        /// `recharging_is_blocked`: a copy of bslib's recharge hysteresis flag after the step.
        recharging_is_blocked: bool,
    }
}

/// `Battery.__init__`'s `state` and `state.clone()` into `previous_state`, half charged and not blocked.
fn initial_memento() -> Memento<BatteryState> {
    Memento::from_initial_state(BatteryState { state_of_charge: INITIAL_STATE_OF_CHARGE, recharging_is_blocked: false })
}

/// The keyword-only arguments of `Battery.maximum_charging_power_in_watt`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MaximumChargingPowerRequest {
    /// `state_of_charge`: the state of charge at the start of the step.
    pub state_of_charge: f64,
    /// `recharging_is_blocked`: whether the component's state says the recharge hysteresis blocks charging.
    pub recharging_is_blocked: bool,
    /// `seconds_per_timestep`: the step length, an `int` in Python, in s.
    pub seconds_per_timestep: f64,
}

/// `Battery.maximum_charging_power_in_watt`: the largest AC power the battery takes in one step, in W.
///
/// The start-of-step state decides it: at or above the charging limit (1, or the recharge threshold while blocked)
/// the battery takes nothing; below it, the smaller of the rated power and the power that fills the remaining
/// capacity within the step bounds it; a bound not above the minimum charging power is published as 0 W.
///
/// # Errors
/// A `ValueError` refusal if the step length is not positive, as Python raises.
pub fn maximum_charging_power_in_watt(
    parameters: &BslibChargingParameters,
    request: &MaximumChargingPowerRequest,
) -> Result<f64, Refusal> {
    let seconds_per_timestep = request.seconds_per_timestep;
    if seconds_per_timestep <= 0.0 {
        return Err(Refusal::value_error(format!("The step length must be positive, got {seconds_per_timestep} s.")));
    }
    let charging_limit_state_of_charge =
        if request.recharging_is_blocked { parameters.recharge_threshold_state_of_charge } else { 1.0 };
    if request.state_of_charge >= charging_limit_state_of_charge {
        return Ok(0.0);
    }
    let remaining_capacity_in_watt_hour = parameters.capacity_in_watt_hour * (1.0 - request.state_of_charge);
    let filling_power_in_watt = remaining_capacity_in_watt_hour * SECONDS_PER_HOUR / seconds_per_timestep;
    let bound_in_watt = py_min(parameters.rated_charging_power_in_watt, filling_power_in_watt);
    if bound_in_watt <= parameters.minimum_charging_power_in_watt {
        return Ok(0.0);
    }
    Ok(bound_in_watt)
}

/// The keyword-only arguments of `Battery.losses_in_watt`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LossesRequest {
    /// `ac_power_in_watt`: the AC power bslib used, in W.
    pub ac_power_in_watt: f64,
    /// `dc_power_in_watt`: the DC power at the cells, in W.
    pub dc_power_in_watt: f64,
    /// `stored_energy_increase_in_watt_hour`: the cells' energy increase over the step, in Wh.
    pub stored_energy_increase_in_watt_hour: f64,
    /// `seconds_per_timestep`: the step length, an `int` in Python, in s.
    pub seconds_per_timestep: f64,
}

/// `Battery.losses_in_watt`: the inverter's and the cells' loss of one step, in W.
///
/// The stored energy's increase in Wh becomes a power with `Wh * 3600.0 / seconds_per_timestep`; the inverter's
/// loss is `AC - DC` and the cells' loss `DC - stored increase in W`.
pub fn losses_in_watt(request: &LossesRequest) -> (f64, f64) {
    let stored_energy_increase_in_watt =
        request.stored_energy_increase_in_watt_hour * SECONDS_PER_HOUR / request.seconds_per_timestep;
    (request.ac_power_in_watt - request.dc_power_in_watt, request.dc_power_in_watt - stored_energy_increase_in_watt)
}

/// `Battery.released_heat_in_watt`: the losses on the output of the location, the other output at 0.0, in W.
///
/// `InstallationLocation.releases_into_heated_zone` decides which of the two fixed outputs carries the losses.
pub fn released_heat_in_watt(installation_location: InstallationLocation, losses_in_watt: f64) -> (f64, f64) {
    if installation_location.releases_into_heated_zone() {
        (losses_in_watt, 0.0)
    } else {
        (0.0, losses_in_watt)
    }
}

/// `Battery.i_simulate`, `i_save_state` and `i_restore_state` as a [`Component`], built as a whole component.
#[derive(Debug, Clone)]
pub struct BatteryTwin {
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s.
    seconds_per_timestep: f64,
    /// `self.charging_parameters`: the bounds the start-of-step maximum and minimum read.
    charging_parameters: BslibChargingParameters,
    /// `self.ac_coupled_battery_object`: bslib's model, with its own unsaved hysteresis flag.
    ac_coupled_battery_object: ACBatMod,
    /// `self.installation_location`: where the losses go.
    installation_location: InstallationLocation,
    /// `self.negative_soa_warning`: once-only warning flag, outside the saved state.
    negative_soa_warning: bool,
    /// `self.state` and `self.previous_state`: the state and the copy saved at the start of the step.
    state: Memento<BatteryState>,
    /// The component's inputs, bound to their positions.
    inputs: BatteryInputs,
    /// The component's outputs, bound to their positions.
    outputs: BatteryOutputs,
}

impl BatteryTwin {
    /// `Battery.i_prepare_simulation`: nothing to prepare.
    fn i_prepare_simulation(&self) {}
}

/// `Battery`'s post-processing methods (bead 4fhq.37.3). The Python class does not declare `MODELS_NO_DEVICE`, so
/// the battery answers all three itself rather than taking a deviceless component's zero-cost defaults;
/// [`crate::kpis`] holds the port of each method and of `get_battery_aging_information`.
impl hisim_postprocessing::ComponentKpis for BatteryTwin {
    /// `get_component_kpi_entries`: the class reports no entries of its own.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        Ok(crate::kpis::component_kpi_entries(run))
    }

    /// `get_cost_opex`: the priced storage losses and the capital costs' maintenance under the BATTERY tag.
    ///
    /// # Errors
    /// Python's `ValueError` for a run without a stored-energy output of this battery, the `KeyError` of the fuel
    /// table, or the refusal of the capital costs.
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        crate::kpis::cost_opex::<Self>(run)
    }

    /// `get_cost_capex`: the shared helper's costs, cut down to the run's charge cycles and written back into the
    /// configuration.
    ///
    /// # Errors
    /// The `ValueError` or `KeyError` refusal of the shared helper, or a `ZeroDivisionError` for a zero capacity.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        crate::kpis::cost_capex(config, parameters)
    }
}

impl Component for BatteryTwin {
    /// `Battery.__init__` and `i_prepare_simulation`: build the component from its configuration, the run's
    /// simulation parameters and its ports.
    ///
    /// Python's order is kept: the configuration's sizes are checked first, then bslib's row is loaded and derived,
    /// then the charging bounds are read from that model and checked, then the ports are bound. The state and the
    /// once-only warning flag are the values `__init__` sets.
    ///
    /// # Errors
    /// A `ValueError` refusal for an impossible size, an unknown location or system id, a system whose charging
    /// bounds are not finite, a missing or mistyped configuration or simulation-parameter field, or a port the
    /// component does not declare.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let simulation_parameters = handover.parameters()?;
        let config = BatteryConfig::from_fields(&handover.config)?;
        let (capacity, inverter_power) = refuse_an_impossible_size(&config, &handover.component_name)?;
        let sizes = CustomSizes { p_inv_custom: inverter_power, e_bat_custom: capacity };
        let ac_coupled_battery_object = ACBatMod::from_system(&config.system_id, &sizes)?;
        let charging_parameters = BslibChargingParameters::of_battery(&ac_coupled_battery_object, &config.system_id)?;
        let component = Self {
            seconds_per_timestep: simulation_parameters.seconds_per_timestep as f64,
            charging_parameters,
            ac_coupled_battery_object,
            installation_location: config.installation_location,
            negative_soa_warning: true,
            state: initial_memento(),
            inputs: BatteryInputs::bind(handover)?,
            outputs: BatteryOutputs::bind(handover)?,
        };
        component.i_prepare_simulation();
        Ok(component)
    }

    /// `Battery.__init__`'s declaration, from the realized configuration and the run's simulation parameters.
    ///
    /// # Errors
    /// A `ValueError` refusal for every configuration `Battery.__init__` refuses, and for a field the configuration
    /// reader cannot read.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    /// `Battery.i_simulate`: publish the start-of-step limits, then bslib's step as all twelve outputs.
    ///
    /// `timestep` and `force_convergence` are read by nobody, as in Python. The state written at the end is the
    /// step's new state of charge and a copy of bslib's own hysteresis flag.
    ///
    /// # Errors
    /// A `ValueError` refusal for a step length of at most 0 s, which `maximum_charging_power_in_watt` raises.
    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let seconds_per_timestep = self.seconds_per_timestep;
        let ports = self.outputs;
        let start_state_of_charge = self.state.current.state_of_charge;
        let maximum = maximum_charging_power_in_watt(
            &self.charging_parameters,
            &MaximumChargingPowerRequest {
                state_of_charge: start_state_of_charge,
                recharging_is_blocked: self.state.current.recharging_is_blocked,
                seconds_per_timestep,
            },
        )?;
        outputs.set(ports.maximum_charging_power, maximum);
        outputs.set(ports.minimum_charging_power, self.charging_parameters.minimum_charging_power_in_watt);

        let set_point_for_ac_battery_power_in_watt = self.inputs.loading_power_input.value(inputs);
        let results = self.ac_coupled_battery_object.simulate(&SimulateRequest {
            p_load: set_point_for_ac_battery_power_in_watt,
            soc: start_state_of_charge,
            dt: seconds_per_timestep,
        });
        if self.negative_soa_warning && results.soc < 0.0 {
            self.negative_soa_warning = false;
        }

        let (charging_power_in_watt, discharging_power_in_watt) = if results.p_bs > 0.0 {
            (results.p_bs, 0.0)
        } else if results.p_bs < 0.0 {
            (0.0, results.p_bs)
        } else {
            (0.0, 0.0)
        };
        outputs.set(ports.ac_battery_power, results.p_bs);
        outputs.set(ports.dc_battery_power, results.p_bat);
        outputs.set(ports.state_of_charge, results.soc);
        let stored_energy_increase_in_watt_hour =
            (results.soc - start_state_of_charge) * self.charging_parameters.capacity_in_watt_hour;
        outputs.set(ports.stored_energy_increase, stored_energy_increase_in_watt_hour);
        let (inverter_loss_in_watt, cell_loss_in_watt) = losses_in_watt(&LossesRequest {
            ac_power_in_watt: results.p_bs,
            dc_power_in_watt: results.p_bat,
            stored_energy_increase_in_watt_hour,
            seconds_per_timestep,
        });
        outputs.set(ports.inverter_loss, inverter_loss_in_watt);
        outputs.set(ports.cell_loss, cell_loss_in_watt);
        let (heat_to_heated_zone_in_watt, heat_loss_in_watt) =
            released_heat_in_watt(self.installation_location, inverter_loss_in_watt + cell_loss_in_watt);
        outputs.set(ports.heat_to_heated_zone, heat_to_heated_zone_in_watt);
        outputs.set(ports.heat_loss, heat_loss_in_watt);
        outputs.set(ports.charging_power, charging_power_in_watt);
        outputs.set(ports.discharging_power, discharging_power_in_watt);

        self.state.current.state_of_charge = results.soc;
        self.state.current.recharging_is_blocked =
            BslibChargingParameters::recharging_is_blocked(&self.ac_coupled_battery_object);
        Ok(())
    }

    /// `Battery.i_save_state`: copy `self.state` to `self.previous_state`.
    fn save_state(&mut self) {
        self.state.save();
    }

    /// `Battery.i_restore_state`: copy `self.previous_state` back to `self.state`.
    ///
    /// Neither bslib's hysteresis flag nor `negative_soa_warning` is restored, as in Python.
    fn restore_state(&mut self) {
        self.state.restore();
    }

    /// The state under the snapshot's dotted paths, with Python's kinds (the warning flag a bool).
    ///
    /// `ac_coupled_battery_object.p_bs_norm` appears only after the first charge or discharge, as bslib creates
    /// that attribute then; the snapshot of a component that never converted does not hold the path.
    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * BatteryState::FIELDS.len() + 2);
        self.state.push_entries(&mut entries);
        entries.push((NEGATIVE_SOA_WARNING_PATH.to_string(), self.negative_soa_warning.to_state_value()));
        if let Some(p_bs_norm) = self.ac_coupled_battery_object.p_bs_norm {
            entries.push((P_BS_NORM_PATH.to_string(), p_bs_norm.to_state_value()));
        }
        entries
    }

    /// Set a state value by its dotted path; paths the twin does not model are ignored.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        if path == NEGATIVE_SOA_WARNING_PATH {
            self.negative_soa_warning = bool::from_state_value(value, path)?;
            return Ok(());
        }
        if path == P_BS_NORM_PATH {
            self.ac_coupled_battery_object.p_bs_norm = Some(f64::from_state_value(value, path)?);
            return Ok(());
        }
        self.state.set(path, value)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::{Handover, StateValue};
    use serde_json::{json, Value};

    use super::*;

    /// A real whole hand-over of a 900 s generic battery in an unheated space, as Python writes it.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    // The bslib 0.7 database is a fixed external table, shipped as `data/bslib_database.csv`; the harness checks
    // the crate's copy against the installed bslib. Each cell a test uses names its source on its own line.
    const SG1_C_IN: f64 = 18.23; // source: data/bslib_database.csv, row SG1, AC2BAT_c_in (W)
    const SOC_H: f64 = 0.98; // source: data/bslib_database.csv, rows SG1 and S2, SOC_h
    const S2_E_BAT: f64 = 8.99; // source: data/bslib_database.csv, row S2, E_BAT (kWh)
    const S2_P_AC2BAT_IN: f64 = 3572.0; // source: data/bslib_database.csv, row S2, P_AC2BAT_in (W)
    const S2_C_IN: f64 = 35.85; // source: data/bslib_database.csv, row S2, AC2BAT_c_in (W)
    const S2_P_PERI_AC: f64 = 1.0; // source: data/bslib_database.csv, row S2, P_PERI_AC (W)

    /// Round bounds for the tests: 10 kWh, a 5 kW rated power, a 100 W minimum and a recharge limit of 0.9.
    /// They are no system's numbers; every expected power below follows from the law alone.
    fn parameters() -> BslibChargingParameters {
        BslibChargingParameters {
            capacity_in_watt_hour: 10000.0,
            rated_charging_power_in_watt: 5000.0,
            minimum_charging_power_in_watt: 100.0,
            recharge_threshold_state_of_charge: 0.9,
        }
    }

    /// The same bounds with a 1 000 W minimum, so a nearly full battery's filling power falls below it.
    fn high_minimum_parameters() -> BslibChargingParameters {
        BslibChargingParameters { minimum_charging_power_in_watt: 1000.0, ..parameters() }
    }

    /// One call of `maximum_charging_power_in_watt` with a positive step length.
    fn maximum(
        parameters: &BslibChargingParameters,
        state_of_charge: f64,
        recharging_is_blocked: bool,
        seconds_per_timestep: f64,
    ) -> f64 {
        maximum_charging_power_in_watt(
            parameters,
            &MaximumChargingPowerRequest { state_of_charge, recharging_is_blocked, seconds_per_timestep },
        )
        .expect("a positive step length")
    }

    /// The two sizes of a configuration, for the direct refusal tests.
    fn config(capacity: f64, inverter_power: f64) -> BatteryConfig {
        BatteryConfig {
            system_id: "SG1".to_string(),
            custom_battery_capacity_generic_in_kilowatt_hour: capacity,
            custom_pv_inverter_power_generic_in_watt: inverter_power,
            installation_location: InstallationLocation::UnheatedSpace,
        }
    }

    /// A whole hand-over of the example's shape with some of its values changed.
    fn edited_text(edits: impl FnOnce(&mut Value)) -> String {
        let mut value: Value = serde_json::from_str(EXAMPLE).expect("the example is JSON");
        edits(&mut value);
        value.to_string()
    }

    /// Parse a hand-over and build its twin.
    fn twin_from(text: &str) -> (Handover, BatteryTwin) {
        let handover = Handover::parse(text).expect("a readable hand-over");
        let twin = BatteryTwin::from_handover(&handover).expect("a buildable hand-over");
        (handover, twin)
    }

    /// Build a twin from the recorded hand-over with some of its values changed.
    fn twin_edited(edits: impl FnOnce(&mut Value)) -> (Handover, BatteryTwin) {
        twin_from(&edited_text(edits))
    }

    /// The example hand-over with round sizes (10 kWh, 5 kW), so every derived number is readable.
    fn round_handover() -> (Handover, BatteryTwin) {
        twin_edited(|value| {
            value["config"]["custom_battery_capacity_generic_in_kilowatt_hour"] = json!(10.0);
            value["config"]["custom_pv_inverter_power_generic_in_watt"] = json!(5000.0);
        })
    }

    /// Build the refusal of a changed hand-over's configuration.
    fn error_edited(edits: impl FnOnce(&mut Value)) -> Refusal {
        let handover = Handover::parse(&edited_text(edits)).expect("a readable hand-over");
        BatteryTwin::from_handover(&handover).expect_err("a refused configuration")
    }

    /// One call of the twin, with all twelve outputs unset before it.
    fn simulate(twin: &mut BatteryTwin, handover: &Handover, set_point: f64) -> Outputs {
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(Step { timestep: 0, force_convergence: false }, &[set_point], &mut outputs).expect("a step");
        outputs
    }

    /// The value an output of one call holds, by its Python name.
    fn output(handover: &Handover, outputs: &Outputs, name: &str) -> f64 {
        let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
        outputs.values()[index].expect("the step sets it")
    }

    /// A published maximum above the rated power, above what fills the cells in one step, or below the converter's
    /// minimum would make the energy manager offer a power bslib refuses. A NaN start state must keep the rated
    /// bound (it fails every comparison and Python's `min` keeps its first argument), and a step length that is not
    /// positive must raise Python's `ValueError`.
    #[test]
    fn maximum_charging_power_in_watt_follows_all_its_branches() {
        let bounds = parameters();
        // 10 000 Wh at SOC 0.5 leaves 5 000 Wh, which fills in 900 s at 20 000 W: the 5 000 W rated power binds.
        assert_eq!(maximum(&bounds, 0.5, false, 900.0), 5000.0);
        // SOC 15/16 leaves 10 000/16 = 625 Wh, which fills in 900 s at 625 × 4 = 2 500 W: the filling power binds.
        assert_eq!(maximum(&bounds, 0.9375, false, 900.0), 2500.0);
        // The same 625 Wh fills in 60 s at 37 500 W, so the rated power binds again.
        assert_eq!(maximum(&bounds, 0.9375, false, 60.0), 5000.0);
        // SOC 63/64 leaves 10 000/64 = 156.25 Wh, which fills at 625 W; below the 1 000 W minimum that is 0 W.
        assert_eq!(maximum(&high_minimum_parameters(), 0.984375, false, 900.0), 0.0);
        // At or above the charging limit of 1, or 0.9 while blocked, the battery takes nothing. The blocked
        // branch is the difference between 2 500 W and 0 W at one and the same SOC of 15/16.
        assert_eq!(maximum(&bounds, 1.0, false, 900.0), 0.0);
        assert_eq!(maximum(&bounds, f64::INFINITY, false, 900.0), 0.0);
        assert_eq!(maximum(&bounds, 0.9, true, 900.0), 0.0);
        assert_eq!(maximum(&bounds, 0.9375, true, 900.0), 0.0);
        assert_eq!(maximum(&bounds, 0.9375, false, 900.0), 2500.0);
        // A NaN SOC fails `>=`, `1 - NaN` is NaN, and `min(5000, NaN)` keeps 5000: the rated power is published.
        assert_eq!(maximum(&bounds, f64::NAN, false, 900.0), 5000.0);
        for seconds_per_timestep in [0.0, -0.0, -60.0, f64::NEG_INFINITY] {
            let error = maximum_charging_power_in_watt(
                &bounds,
                &MaximumChargingPowerRequest {
                    state_of_charge: 0.5,
                    recharging_is_blocked: false,
                    seconds_per_timestep,
                },
            )
            .expect_err("a non-positive step length");
            assert_eq!(error.class_name, "ValueError", "{error}");
            assert!(error.message.contains("The step length must be positive"), "{error}");
        }
    }

    /// Losses that are not the differences of the three published numbers would break the step's energy balance:
    /// the AC power is the stored increase in W plus the inverter's and the cells' loss.
    #[test]
    fn losses_in_watt_are_the_differences_of_the_three_published_numbers() {
        // One-hour step with 1 000 W AC, 950 W DC and 930 Wh stored: 1 000 − 950 = 50 W at the inverter,
        // 950 − 930 Wh/1 h = 20 W at the cells.
        let charge = losses_in_watt(&LossesRequest {
            ac_power_in_watt: 1000.0,
            dc_power_in_watt: 950.0,
            stored_energy_increase_in_watt_hour: 930.0,
            seconds_per_timestep: 3600.0,
        });
        assert_eq!(charge, (50.0, 20.0));
        assert_eq!(1000.0, 930.0 * SECONDS_PER_HOUR / 3600.0 + charge.0 + charge.1);
        // Discharging: −1 000 W AC, −1 060 W DC and −1 080 Wh stored give 60 W and 20 W of losses.
        let discharge = losses_in_watt(&LossesRequest {
            ac_power_in_watt: -1000.0,
            dc_power_in_watt: -1060.0,
            stored_energy_increase_in_watt_hour: -1080.0,
            seconds_per_timestep: 3600.0,
        });
        assert_eq!(discharge, (60.0, 20.0));
        assert_eq!(-1000.0, -1080.0 * SECONDS_PER_HOUR / 3600.0 + discharge.0 + discharge.1);
        // A 900 s step turns 250 Wh into 250 × 3600 / 900 = 1 000 W: 1 200 W AC, 1 100 W DC loses 100 W twice.
        assert_eq!(
            losses_in_watt(&LossesRequest {
                ac_power_in_watt: 1200.0,
                dc_power_in_watt: 1100.0,
                stored_energy_increase_in_watt_hour: 250.0,
                seconds_per_timestep: 900.0,
            }),
            (100.0, 100.0)
        );
    }

    /// Losses sent to the wrong output, or to both, would double the heat in the building or lose it from the
    /// balance: only the heated zone's output carries them, and the pair always sums to the losses.
    #[test]
    fn released_heat_in_watt_follows_the_location() {
        for (location, expected) in [
            (InstallationLocation::HeatedZone, (80.0, 0.0)),
            (InstallationLocation::UnheatedSpace, (0.0, 80.0)),
            (InstallationLocation::Outdoors, (0.0, 80.0)),
        ] {
            let (in_zone, out_of_house) = released_heat_in_watt(location, 80.0);
            assert_eq!((in_zone, out_of_house), expected, "{location:?}");
            assert_eq!(in_zone + out_of_house, 80.0);
            assert_eq!(in_zone > 0.0, location.releases_into_heated_zone());
        }
    }

    /// A generic battery sized with the wrong configured number would publish charging limits the energy manager
    /// acts on but bslib refuses. From a 10 kWh / 5 kW hand-over: capacity 10 000 Wh, rated power 5 000 W,
    /// minimum power the row's `AC2BAT_c_in` times the inverter power in kW, threshold the row's `SOC_h`.
    #[test]
    fn a_generic_handover_derives_its_bounds_from_the_configured_sizes() {
        let (handover, twin) = round_handover();
        assert_eq!(twin.seconds_per_timestep, 900.0); // source: tests/handover_example.json, simulation_parameters
        assert_eq!(handover.parameters().expect("whole hand-over").year, 2021); // source: tests/handover_example.json
        assert_eq!(twin.charging_parameters.capacity_in_watt_hour, 10.0 * 1000.0);
        assert_eq!(twin.charging_parameters.rated_charging_power_in_watt, 5000.0);
        assert_eq!(twin.charging_parameters.minimum_charging_power_in_watt, SG1_C_IN * (5000.0 / 1000.0));
        assert_eq!(twin.charging_parameters.recharge_threshold_state_of_charge, SOC_H);
        assert_eq!(twin.ac_coupled_battery_object.parameters.e_bat, 10.0 * 1000.0);
        assert_eq!(twin.ac_coupled_battery_object.parameters.p_ac2bat_in, 5000.0);
        assert_eq!(twin.ac_coupled_battery_object.parameters.p_ac2bat_min, SG1_C_IN * (5000.0 / 1000.0));
        assert!(twin.ac_coupled_battery_object.generic);
        assert!(!twin.ac_coupled_battery_object.threshold);
        assert_eq!(twin.installation_location, InstallationLocation::UnheatedSpace);
        assert_eq!(
            twin.state.current,
            BatteryState { state_of_charge: INITIAL_STATE_OF_CHARGE, recharging_is_blocked: false }
        );
        assert_eq!(twin.state.saved, twin.state.current);
        assert!(twin.negative_soa_warning);
    }

    /// A non-generic system that took the configured sizes, or a step length read from the hand-over's own field
    /// instead of the run's simulation parameters, would compute with the wrong battery and the wrong step.
    #[test]
    fn a_siemens_handover_ignores_the_configured_sizes_and_reads_the_run_parameters() {
        let (_, twin) = twin_edited(|value| {
            value["config"]["system_id"] = json!("S2");
            value["config"]["installation_location"] = json!("HEATED_ZONE");
            value["config"]["custom_battery_capacity_generic_in_kilowatt_hour"] = json!(10.0);
            value["config"]["custom_pv_inverter_power_generic_in_watt"] = json!(5000.0);
            value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
            value["seconds_per_timestep"] = json!(900);
        });
        // The run's 60 s step wins over the hand-over's own 900 s field.
        assert_eq!(twin.seconds_per_timestep, 60.0);
        // S2's own 8.99 kWh is 8 990 Wh, its rated charging power 3 572 W and its minimum the curve's 35.85 W
        // with no generic scaling, whatever the configured 10 kWh / 5 kW say.
        assert_eq!(twin.charging_parameters.capacity_in_watt_hour, S2_E_BAT * 1000.0);
        assert_eq!(twin.charging_parameters.rated_charging_power_in_watt, S2_P_AC2BAT_IN);
        assert_eq!(twin.charging_parameters.minimum_charging_power_in_watt, S2_C_IN);
        assert_eq!(twin.charging_parameters.recharge_threshold_state_of_charge, SOC_H);
        assert!(!twin.ac_coupled_battery_object.generic);
        assert_eq!(twin.ac_coupled_battery_object.parameters.e_bat, S2_E_BAT * 1000.0);
        assert_eq!(twin.ac_coupled_battery_object.parameters.p_peri_ac, S2_P_PERI_AC);
        assert_eq!(twin.installation_location, InstallationLocation::HeatedZone);
        assert_eq!(twin.state.current.state_of_charge, INITIAL_STATE_OF_CHARGE);
    }

    /// `refuse_an_impossible_size`: a size that is not a finite number above 0 would divide by zero, idle the
    /// battery or reverse a charge. Every such size must be refused with Python's class, the first bad field and
    /// the part of the message a caller reads; a valid pair must come back unchanged.
    #[test]
    fn impossible_sizes_are_refused_with_value_error() {
        for (capacity, inverter_power, field) in [
            (0.0, 5000.0, CAPACITY_FIELD),
            (-1.0, 5000.0, CAPACITY_FIELD),
            (f64::NAN, 5000.0, CAPACITY_FIELD),
            (f64::INFINITY, 5000.0, CAPACITY_FIELD),
            (f64::NEG_INFINITY, 5000.0, CAPACITY_FIELD),
            (10.0, 0.0, INVERTER_POWER_FIELD),
            (10.0, -1.0, INVERTER_POWER_FIELD),
            (10.0, f64::NAN, INVERTER_POWER_FIELD),
            (10.0, f64::INFINITY, INVERTER_POWER_FIELD),
            (10.0, f64::NEG_INFINITY, INVERTER_POWER_FIELD),
        ] {
            let error =
                refuse_an_impossible_size(&config(capacity, inverter_power), "Battery").expect_err("a bad size");
            assert_eq!(error.class_name, "ValueError", "{error}");
            assert!(error.message.contains(field), "{error}");
            assert!(error.message.contains("must be a finite number above 0"), "{error}");
            assert!(error.message.contains("Battery:"), "{error}");
        }
        // A NaN is spelled Python's way in the message, so a caller sees which value was refused.
        let nan = refuse_an_impossible_size(&config(f64::NAN, 5000.0), "Battery").expect_err("a NaN size");
        assert!(nan.message.contains("got nan kWh"), "{nan}");
        let inf = refuse_an_impossible_size(&config(10.0, f64::INFINITY), "Battery").expect_err("an infinite size");
        assert!(inf.message.contains("got inf W"), "{inf}");
        assert_eq!(refuse_an_impossible_size(&config(10.0, 5000.0), "Battery").expect("a valid size"), (10.0, 5000.0));
    }

    /// A whole component needs the run's parameters; a hand-over without them must be refused at construction,
    /// not silently built with a default step length.
    #[test]
    fn a_handover_without_simulation_parameters_is_refused() {
        let refusal = error_edited(|value| {
            value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
        });
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
    }

    /// An unknown system id, or a database row whose charging bounds are NaN, must fail at construction with
    /// Python's `ValueError`: an unknown one with bslib's own message, an incomplete one wrapped with its system id.
    #[test]
    fn unknown_and_incomplete_bslib_systems_are_refused() {
        let unknown = error_edited(|value| value["config"]["system_id"] = json!("NO_SUCH_SYSTEM"));
        assert_eq!(unknown.class_name, "ValueError");
        assert_eq!(unknown.message, "Parameters for model NO_SUCH_SYSTEM could not be found in database.");
        for system_id in ["S3", "S4", "S5", "INV1", "INV2"] {
            let error = error_edited(|value| value["config"]["system_id"] = json!(system_id));
            assert_eq!(error.class_name, "ValueError", "{system_id}: {error}");
            assert!(error.message.contains(system_id), "{error}");
            assert!(error.message.contains("cannot be simulated as an AC-coupled battery"), "{error}");
            assert!(error.message.contains("must be a finite number of at least 0"), "{error}");
        }
    }

    /// `BslibChargingParameters.__post_init__` must refuse a non-finite or negative value of every field and a
    /// recharge threshold above 1, all as Python's `ValueError` naming the field a caller can correct.
    #[test]
    fn every_post_init_refusal_is_a_value_error() {
        for (field, value) in [
            ("capacity_in_watt_hour", f64::NAN),
            ("capacity_in_watt_hour", -1.0),
            ("capacity_in_watt_hour", f64::INFINITY),
            ("rated_charging_power_in_watt", f64::NAN),
            ("rated_charging_power_in_watt", -1.0),
            ("rated_charging_power_in_watt", f64::INFINITY),
            ("minimum_charging_power_in_watt", f64::NAN),
            ("minimum_charging_power_in_watt", -1.0),
            ("minimum_charging_power_in_watt", f64::INFINITY),
            ("recharge_threshold_state_of_charge", f64::NAN),
            ("recharge_threshold_state_of_charge", -1.0),
            ("recharge_threshold_state_of_charge", f64::INFINITY),
        ] {
            let mut bounds = parameters();
            if field == "capacity_in_watt_hour" {
                bounds.capacity_in_watt_hour = value;
            } else if field == "rated_charging_power_in_watt" {
                bounds.rated_charging_power_in_watt = value;
            } else if field == "minimum_charging_power_in_watt" {
                bounds.minimum_charging_power_in_watt = value;
            } else {
                bounds.recharge_threshold_state_of_charge = value;
            }
            let error = bounds.checked().expect_err("a bad bound");
            assert_eq!(error.class_name, "ValueError", "{error}");
            assert!(error.message.contains(field), "{error}");
            assert!(error.message.contains("must be a finite number of at least 0"), "{error}");
        }
        let mut high = parameters();
        high.recharge_threshold_state_of_charge = 1.5;
        let error = high.checked().expect_err("a threshold above 1");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("at most 1"), "{error}");
        assert!(parameters().checked().is_ok());
        // Zero is allowed by "at least 0", so only a negative or non-finite bound is refused.
        assert!(BslibChargingParameters {
            capacity_in_watt_hour: 0.0,
            rated_charging_power_in_watt: 0.0,
            minimum_charging_power_in_watt: 0.0,
            recharge_threshold_state_of_charge: 0.0,
        }
        .checked()
        .is_ok());
    }

    /// A snapshot with a wrong dotted path or a wrong state kind would restore a run onto the wrong field. The
    /// two state records are float and bool as Python's dataclass declares, and the warning flag is a bool too.
    #[test]
    fn get_state_names_every_path_with_python_kinds() {
        let (_, twin) = twin_from(EXAMPLE);
        let state = twin.get_state();
        assert_eq!(state.len(), 5);
        assert_eq!(state[0], ("state.state_of_charge".to_string(), StateValue::Float(0.5)));
        assert_eq!(state[1], ("state.recharging_is_blocked".to_string(), StateValue::Bool(false)));
        assert_eq!(state[2], ("previous_state.state_of_charge".to_string(), StateValue::Float(0.5)));
        assert_eq!(state[3], ("previous_state.recharging_is_blocked".to_string(), StateValue::Bool(false)));
        assert_eq!(state[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(true)));
    }

    /// bslib creates `p_bs_norm` on the first conversion only; the snapshot must then hold its normalized AC
    /// power (the AC power divided by the rated charging power) under Python's dotted path, restore a float to it
    /// and refuse a bool with Python's class.
    #[test]
    fn the_bslib_p_bs_norm_path_appears_after_a_conversion() {
        let (handover, mut twin) = round_handover();
        assert!(twin.get_state().iter().all(|(path, _)| path != P_BS_NORM_PATH));
        // 2 500 W is above the 91.15 W minimum and below the 5 000 W rating, so it passes unchanged:
        // p_bs_norm = 2 500 / 5 000 = 0.5.
        let outputs = simulate(&mut twin, &handover, 2500.0);
        assert_eq!(output(&handover, &outputs, "AcBatteryPowerUsed"), 2500.0);
        assert_eq!(twin.ac_coupled_battery_object.p_bs_norm, Some(0.5));
        let state = twin.get_state();
        assert_eq!(state.len(), 6);
        assert_eq!(state[5], (P_BS_NORM_PATH.to_string(), StateValue::Float(0.5)));
        twin.set_state(P_BS_NORM_PATH, &StateValue::Float(0.25)).expect("a float");
        assert_eq!(twin.ac_coupled_battery_object.p_bs_norm, Some(0.25));
        let error = twin.set_state(P_BS_NORM_PATH, &StateValue::Bool(true)).expect_err("a bool");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains(P_BS_NORM_PATH), "{error}");
    }

    /// The once-only warning flag lives outside the state record, so a save/restore of a step's state must not
    /// bring it back; a value of the wrong kind must be refused with Python's class and the path a caller reads.
    #[test]
    fn the_once_only_warning_flag_is_outside_the_saved_state() {
        let (_, mut twin) = twin_from(EXAMPLE);
        twin.set_state(NEGATIVE_SOA_WARNING_PATH, &StateValue::Bool(false)).expect("a bool");
        twin.set_state("state.state_of_charge", &StateValue::Float(0.25)).expect("a float");
        twin.save_state();
        twin.set_state("state.state_of_charge", &StateValue::Float(0.75)).expect("a float");
        twin.restore_state();
        let state = twin.get_state();
        assert_eq!(state[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(false)));
        assert_eq!(state[2], ("previous_state.state_of_charge".to_string(), StateValue::Float(0.25)));
        assert_eq!(twin.state.current.state_of_charge, 0.25);
        // An unknown path is ignored, and a value of the wrong kind is refused.
        assert!(twin.set_state("unknown.path", &StateValue::Float(1.0)).is_ok());
        let error = twin.set_state(NEGATIVE_SOA_WARNING_PATH, &StateValue::Float(1.0)).expect_err("a float");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains(NEGATIVE_SOA_WARNING_PATH), "{error}");
    }

    /// A step whose cells end below empty must clear the once-only warning flag; a restore of the state must not
    /// set it again. bslib caps a draw at 90 % of the cells' content but then adds the converter's loss at the
    /// cells, so a nearly empty battery ends below 0: at SOC 0.005 the fleet's 22.27 kWh hold 111.35 Wh, the cap
    /// is 111.35 × 3600 / 900 × 0.9 = 400.86 W, and the loss makes the cells give more than they hold.
    #[test]
    fn a_negative_state_of_charge_clears_the_warning_flag_outside_the_state() {
        let (handover, mut twin) = twin_from(EXAMPLE);
        twin.set_state("state.state_of_charge", &StateValue::Float(0.005)).expect("a float");
        let outputs = simulate(&mut twin, &handover, -1000.0);
        assert!(output(&handover, &outputs, "StateOfCharge") < 0.0);
        assert_eq!(twin.get_state()[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(false)));
        twin.save_state();
        twin.restore_state();
        assert_eq!(twin.get_state()[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(false)));
        twin.set_state(NEGATIVE_SOA_WARNING_PATH, &StateValue::Bool(true)).expect("a bool");
        assert_eq!(twin.get_state()[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(true)));
    }

    /// Every output must be set in every step, the published flows must close the balance, and a step must be a
    /// pure function of the saved state and this pass's set point: a pass that leaves a value behind would make a
    /// repeated timestep depend on the pass that came before it.
    #[test]
    fn the_step_sets_twelve_outputs_and_repeats_from_the_saved_state() {
        let (handover, mut twin) = twin_from(EXAMPLE);
        twin.save_state();
        twin.restore_state();
        let first = simulate(&mut twin, &handover, 4000.0);
        assert_eq!(first.values().iter().filter(|value| value.is_some()).count(), 12);
        let ac = output(&handover, &first, "AcBatteryPowerUsed");
        assert!(ac > 0.0);
        let stored = output(&handover, &first, "StoredEnergyIncreaseInWattHour");
        let inverter = output(&handover, &first, "InverterLossInWatt");
        let cell = output(&handover, &first, "CellLossInWatt");
        assert!((ac - (stored * SECONDS_PER_HOUR / 900.0 + inverter + cell)).abs() < 1e-9, "the balance closes");
        assert_eq!(output(&handover, &first, "ChargingPower") + output(&handover, &first, "DischargingPower"), ac);
        // The example's battery stands in an unheated space, so the losses leave the house.
        assert_eq!(output(&handover, &first, "HeatToHeatedZoneInWatt"), 0.0);
        assert_eq!(output(&handover, &first, "HeatLossInWatt"), inverter + cell);
        twin.restore_state();
        let _other = simulate(&mut twin, &handover, -4000.0);
        twin.restore_state();
        let again = simulate(&mut twin, &handover, 4000.0);
        for (have, want) in again.values().iter().zip(first.values()) {
            assert_eq!(have.map(f64::to_bits), want.map(f64::to_bits), "a pass left a value behind");
        }
    }

    /// Reading bslib's own flag for the published maximum, or the component's state field for the charging
    /// branch, would charge a battery the energy manager was told cannot charge. The two are separate: a debug
    /// state setter can make them disagree on a whole component, and the step must follow each one where Python does.
    #[test]
    fn bslibs_flag_and_the_component_state_are_separate() {
        let (handover, mut normal) = round_handover();
        let (_, mut blocked) = round_handover();
        blocked.set_state("state.state_of_charge", &StateValue::Float(0.99)).expect("a float");
        blocked.set_state("state.recharging_is_blocked", &StateValue::Bool(true)).expect("a bool");
        let normal_outputs = simulate(&mut normal, &handover, 1000.0);
        let blocked_outputs = simulate(&mut blocked, &handover, 1000.0);
        // Half charged, the 5 kW rating binds; at 0.99 the blocked state is above the row's 0.98 threshold.
        assert_eq!(output(&handover, &normal_outputs, "MaximumChargingPowerInWatt"), 5000.0);
        assert_eq!(output(&handover, &blocked_outputs, "MaximumChargingPowerInWatt"), 0.0);
        // bslib's own unset flag still lets the blocked component charge.
        assert!(output(&handover, &blocked_outputs, "AcBatteryPowerUsed") > 0.0);
        assert!(!blocked.ac_coupled_battery_object.threshold);
        assert!(!blocked.state.current.recharging_is_blocked);
    }
}
