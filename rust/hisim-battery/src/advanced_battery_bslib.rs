//! HiSim's AC-coupled battery `Battery` as a plain Rust twin of its Python step, mirroring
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
//! Configuration, `__init__`, `refuse_an_impossible_size`, the wiring and the KPI and cost code stay Python's;
//! the hand-over carries everything the step reads of them.

use hisim_twin::numbers::py_min;
use hisim_twin::state::StateField;
use hisim_twin::{Fields, Handover, Kind, Memento, Outputs, Refusal, StateRecord, StateValue, Step, Twin};

use crate::bslib::{ACBatMod, ACBatModParameters, SimulateRequest, MIRRORED_BSLIB_VERSION};
use crate::ports::{BatteryInputs, BatteryOutputs};

/// `Battery.SECONDS_PER_HOUR`: the seconds in an hour, which convert Wh to W over a step in s.
pub const SECONDS_PER_HOUR: f64 = 3600.0;

/// The snapshot path of the once-only warning flag `self.negative_soa_warning`.
pub const NEGATIVE_SOA_WARNING_PATH: &str = "negative_soa_warning";

/// The snapshot path of bslib's public `p_bs_norm`, which `charge_battery` and `discharge_battery` create on the
/// first conversion. The snapshot sees it from then on, although the hand-over's attributes do not hold it yet.
pub const P_BS_NORM_PATH: &str = "ac_coupled_battery_object.p_bs_norm";

/// `BslibChargingParameters`: the bounds of one bslib battery that the component's step computes with.
///
/// Its `of_battery` and `__post_init__` checks belong to `__init__`, not to the step, so the twin reads the record
/// the hand-over's attributes hold after `__init__` instead of deriving the numbers again.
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
    /// Read the charging parameters from the hand-over's attributes, as Python's `__init__` left them.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field the hand-over lacks or mistypes (`null` is a NaN).
    pub fn from_attributes(attributes: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            capacity_in_watt_hour: attributes.f64_or_nan("charging_parameters.capacity_in_watt_hour")?,
            rated_charging_power_in_watt: attributes.f64_or_nan("charging_parameters.rated_charging_power_in_watt")?,
            minimum_charging_power_in_watt: attributes
                .f64_or_nan("charging_parameters.minimum_charging_power_in_watt")?,
            recharge_threshold_state_of_charge: attributes
                .f64_or_nan("charging_parameters.recharge_threshold_state_of_charge")?,
        })
    }

    /// `BslibChargingParameters.recharging_is_blocked`: bslib's own `_threshold` flag after a simulated step.
    pub fn recharging_is_blocked(battery: &ACBatMod) -> bool {
        battery.threshold
    }
}

hisim_twin::state_record! {
    /// `BatteryState`: the battery's state between steps, with the Python field names and kinds.
    pub struct BatteryState {
        /// `state_of_charge`: dimensionless, 0.5 before the first step, sometimes slightly below 0.
        state_of_charge: f64,
        /// `recharging_is_blocked`: a copy of bslib's recharge hysteresis flag after the step.
        recharging_is_blocked: bool,
    }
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
/// `releases_into_heated_zone` is `InstallationLocation.releases_into_heated_zone`, which the hand-over's
/// `releases_into_heated_zone` carries as a bool.
pub fn released_heat_in_watt(releases_into_heated_zone: bool, losses_in_watt: f64) -> (f64, f64) {
    if releases_into_heated_zone {
        (losses_in_watt, 0.0)
    } else {
        (0.0, losses_in_watt)
    }
}

/// `Battery.i_simulate`, `i_save_state` and `i_restore_state` as a [`Twin`].
#[derive(Debug, Clone)]
pub struct BatteryTwin {
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s.
    seconds_per_timestep: f64,
    /// `self.charging_parameters`: the bounds the start-of-step maximum and minimum read.
    charging_parameters: BslibChargingParameters,
    /// `self.ac_coupled_battery_object`: bslib's model, with its own unsaved hysteresis flag.
    ac_coupled_battery_object: ACBatMod,
    /// `self.installation_location.releases_into_heated_zone`: where the losses go.
    releases_into_heated_zone: bool,
    /// `self.negative_soa_warning`: once-only warning flag, outside the saved state.
    negative_soa_warning: bool,
    /// `self.state` and `self.previous_state`: the state and the copy saved at the start of the step.
    state: Memento<BatteryState>,
    /// The component's inputs, bound to their positions.
    inputs: BatteryInputs,
    /// The component's outputs, bound to their positions.
    outputs: BatteryOutputs,
}

impl Twin for BatteryTwin {
    /// Build the twin from the hand-over, refusing a bslib release whose equations it does not mirror.
    ///
    /// # Errors
    /// A `ValueError` refusal for a `bslib_version` other than "0.7", a missing or mistyped hand-over value, a
    /// state field whose declared kind differs, or a port the component does not declare.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let version = handover.extra.str("bslib_version")?;
        if version != MIRRORED_BSLIB_VERSION {
            return Err(Refusal::value_error(format!(
                "The battery's Rust twin mirrors bslib {MIRRORED_BSLIB_VERSION}, but the hand-over names bslib {version}."
            )));
        }
        let parameters = ACBatModParameters::from_fields(&handover.extra.fields("bslib_parameters")?)?;
        let generic = handover.extra.bool("bslib_generic")?;
        let threshold = handover.extra.bool("bslib_recharge_hysteresis_set")?;
        let charging_parameters = BslibChargingParameters::from_attributes(&handover.attributes)?;
        handover.check_state_kinds("", &[(NEGATIVE_SOA_WARNING_PATH, Kind::Bool)])?;
        Ok(Self {
            seconds_per_timestep: handover.seconds_per_timestep as f64,
            charging_parameters,
            ac_coupled_battery_object: ACBatMod::new(parameters, generic, threshold),
            releases_into_heated_zone: handover.extra.bool("releases_into_heated_zone")?,
            negative_soa_warning: handover.attributes.bool(NEGATIVE_SOA_WARNING_PATH)?,
            state: Memento::from_attributes(handover)?,
            inputs: BatteryInputs::bind(handover)?,
            outputs: BatteryOutputs::bind(handover)?,
        })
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
            released_heat_in_watt(self.releases_into_heated_zone, inverter_loss_in_watt + cell_loss_in_watt);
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
    use hisim_twin::{Handover, StateValue};
    use serde_json::{json, Value};

    use super::*;

    /// A real hand-over of a 900 s generic battery (22.27 kWh, 11 136.14 W) in an unheated space.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// SG1 at 10 kWh and a 5 kW inverter: the parameters of the harness's reference configuration.
    fn parameters() -> BslibChargingParameters {
        BslibChargingParameters {
            capacity_in_watt_hour: 10000.0,
            rated_charging_power_in_watt: 5000.0,
            minimum_charging_power_in_watt: 91.15,
            recharge_threshold_state_of_charge: 0.98,
        }
    }

    /// Parse a hand-over and build its twin.
    fn twin_from(text: &str) -> (Handover, BatteryTwin) {
        let handover = Handover::parse(text).expect("a readable hand-over");
        let twin = BatteryTwin::from_handover(&handover).expect("a buildable hand-over");
        (handover, twin)
    }

    /// Build a twin from the recorded hand-over with some of its values changed.
    fn twin_edited(edits: impl FnOnce(&mut Value)) -> (Handover, BatteryTwin) {
        let mut value: Value = serde_json::from_str(EXAMPLE).expect("the example is JSON");
        edits(&mut value);
        twin_from(&value.to_string())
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

    /// `maximum_charging_power_in_watt`: the rated bound, the filling bound, the minimum's floor, the two charging
    /// limits, a NaN state of charge and the refusal of a non-positive step length.
    #[test]
    fn maximum_charging_power_in_watt_follows_all_its_branches() {
        let cases: &[(f64, bool, f64, f64)] = &[
            (0.5, false, 900.0, 5000.0),
            (0.999, false, 900.0, 0.0),
            (1.0, false, 900.0, 0.0),
            (0.99, true, 900.0, 0.0),
            (0.99, false, 900.0, 400.00000000000034),
            (0.98, true, 900.0, 0.0),
            (0.5, false, 60.0, 5000.0),
            (f64::NAN, false, 900.0, 5000.0),
        ];
        for (state_of_charge, recharging_is_blocked, seconds_per_timestep, expected) in cases {
            let got = maximum_charging_power_in_watt(
                &parameters(),
                &MaximumChargingPowerRequest {
                    state_of_charge: *state_of_charge,
                    recharging_is_blocked: *recharging_is_blocked,
                    seconds_per_timestep: *seconds_per_timestep,
                },
            )
            .expect("a positive step length");
            assert_eq!(got, *expected, "at SOC {state_of_charge}, blocked {recharging_is_blocked}");
        }
        for (seconds_per_timestep, expected) in [
            (0.0, "The step length must be positive, got 0 s."),
            (-60.0, "The step length must be positive, got -60 s."),
        ] {
            let error = maximum_charging_power_in_watt(
                &parameters(),
                &MaximumChargingPowerRequest {
                    state_of_charge: 0.5,
                    recharging_is_blocked: false,
                    seconds_per_timestep,
                },
            )
            .expect_err("a non-positive step length");
            assert_eq!(error.class_name, "ValueError");
            assert_eq!(error.message, expected);
        }
    }

    /// The two losses are differences of bslib's numbers, with the stored Wh converted to W in Python's order.
    #[test]
    fn losses_in_watt_are_the_differences_of_the_three_published_numbers() {
        assert_eq!(
            losses_in_watt(&LossesRequest {
                ac_power_in_watt: 1000.0,
                dc_power_in_watt: 950.0,
                stored_energy_increase_in_watt_hour: 930.0,
                seconds_per_timestep: 3600.0,
            }),
            (50.0, 20.0)
        );
        assert_eq!(
            losses_in_watt(&LossesRequest {
                ac_power_in_watt: -1000.0,
                dc_power_in_watt: -1060.0,
                stored_energy_increase_in_watt_hour: -1080.0,
                seconds_per_timestep: 3600.0,
            }),
            (60.0, 20.0)
        );
    }

    /// The losses go to one of two fixed outputs; the other is Python's float `0.0`.
    #[test]
    fn released_heat_in_watt_follows_the_location() {
        assert_eq!(released_heat_in_watt(true, 80.0), (80.0, 0.0));
        assert_eq!(released_heat_in_watt(false, 80.0), (0.0, 80.0));
    }

    /// A twin of bslib 0.7's equations must not run another release's numbers.
    #[test]
    fn another_bslib_version_is_refused_with_its_name() {
        let handover = Handover::parse(&EXAMPLE.replace("\"bslib_version\": \"0.7\"", "\"bslib_version\": \"0.8\""))
            .expect("parses");
        let error = BatteryTwin::from_handover(&handover).expect_err("another release");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("0.7") && error.message.contains("0.8"), "{error}");
    }

    /// A missing bslib parameter must fail at construction instead of defaulting to 0.
    #[test]
    fn a_missing_bslib_parameter_is_refused() {
        let text = EXAMPLE.replace("\"E_BAT\":", "\"NO_SUCH_PARAMETER\":");
        let handover = Handover::parse(&text).expect("parses");
        let error = BatteryTwin::from_handover(&handover).expect_err("missing parameter");
        assert!(error.message.contains("E_BAT"), "{error}");
    }

    /// The state snapshot uses Python's dotted paths and kinds, including the flag outside the state record.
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

    /// bslib's `p_bs_norm` is a snapshot path only after a conversion; the twin reports and restores it.
    #[test]
    fn the_bslib_p_bs_norm_path_appears_after_a_conversion() {
        let (handover, mut twin) = twin_from(EXAMPLE);
        assert!(twin.get_state().iter().all(|(path, _)| path != P_BS_NORM_PATH));
        let outputs = simulate(&mut twin, &handover, 4000.0);
        assert!(output(&handover, &outputs, "AcBatteryPowerUsed") > 0.0);
        let state = twin.get_state();
        assert_eq!(state.len(), 6);
        assert_eq!(state[5], (P_BS_NORM_PATH.to_string(), StateValue::Float(0.359190886608825)));
        twin.set_state(P_BS_NORM_PATH, &StateValue::Float(0.25)).expect("a float");
        assert_eq!(twin.ac_coupled_battery_object.p_bs_norm, Some(0.25));
        assert!(twin.set_state(P_BS_NORM_PATH, &StateValue::Bool(true)).is_err());
    }

    /// `set_state` accepts the flag and both state records, and a restore does not bring the flag back.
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
        assert!(twin.set_state(NEGATIVE_SOA_WARNING_PATH, &StateValue::Float(1.0)).is_err());
    }

    /// A step that takes the state of charge below 0 clears the once-only warning flag, which no restore resets.
    #[test]
    fn a_negative_state_of_charge_clears_the_warning_flag_outside_the_state() {
        let (handover, mut twin) = twin_from(EXAMPLE);
        // Recorded from Python on this hand-over: a draw just above the minimum leaves the cells below empty.
        twin.set_state("state.state_of_charge", &StateValue::Float(0.0028507254305812865)).expect("a float");
        let outputs = simulate(&mut twin, &handover, -452.29511678633736);
        assert!(output(&handover, &outputs, "StateOfCharge") < 0.0);
        assert_eq!(twin.get_state()[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(false)));
        twin.save_state();
        twin.restore_state();
        assert_eq!(twin.get_state()[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(false)));
        twin.set_state(NEGATIVE_SOA_WARNING_PATH, &StateValue::Bool(true)).expect("a bool");
        assert_eq!(twin.get_state()[4], (NEGATIVE_SOA_WARNING_PATH.to_string(), StateValue::Bool(true)));
    }

    /// Every output is set in every step; a step is a pure function of the saved state and this pass's set point.
    #[test]
    fn the_step_sets_twelve_outputs_and_repeats_from_the_saved_state() {
        let (handover, mut twin) = twin_from(EXAMPLE);
        twin.save_state();
        twin.restore_state();
        let first = simulate(&mut twin, &handover, 4000.0);
        assert_eq!(first.values().iter().filter(|value| value.is_some()).count(), 12);
        assert!(output(&handover, &first, "AcBatteryPowerUsed") > 0.0);
        twin.restore_state();
        let _other = simulate(&mut twin, &handover, -4000.0);
        twin.restore_state();
        let again = simulate(&mut twin, &handover, 4000.0);
        for (have, want) in again.values().iter().zip(first.values()) {
            assert_eq!(have.map(f64::to_bits), want.map(f64::to_bits), "a pass left a value behind");
        }
    }

    /// The two hysteresis values are separate: bslib's own flag decides `get_battery_state`, the state field
    /// decides the published maximum. A hand-over may start with them disagreeing.
    #[test]
    fn bslibs_flag_and_the_component_state_are_separate() {
        let (handover, mut normal) = twin_from(EXAMPLE);
        let (_, mut blocked) = twin_edited(|value| {
            value["attributes"]["state.state_of_charge"] = json!(0.99);
            value["attributes"]["state.recharging_is_blocked"] = json!(true);
            value["bslib_recharge_hysteresis_set"] = json!(false);
        });
        let normal_outputs = simulate(&mut normal, &handover, 1000.0);
        let blocked_outputs = simulate(&mut blocked, &handover, 1000.0);
        assert_eq!(output(&handover, &normal_outputs, "MaximumChargingPowerInWatt"), 11136.14);
        // The component's blocked state publishes 0 W, while bslib's own unset flag still lets it charge.
        assert_eq!(output(&handover, &blocked_outputs, "MaximumChargingPowerInWatt"), 0.0);
        assert!(output(&handover, &blocked_outputs, "AcBatteryPowerUsed") > 0.0);
        assert!(!blocked.ac_coupled_battery_object.threshold);
        assert!(!blocked.state.current.recharging_is_blocked);
    }
}
