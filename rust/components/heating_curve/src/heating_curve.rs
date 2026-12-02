//! `HeatingCurveController` of `hisim/components/heating_curve.py`: its construction, one day's supply temperature
//! set point and heating season, and the stateless component's lifecycle.
//!
//! [`HeatingCurveTwin::from_handover`] builds the whole component from the realized configuration, the run's
//! simulation parameters and its ports. It mirrors `__init__`: `EmitterDesign.for_type` picks the design point from
//! the emitter type, the three temperatures are read as `float(concrete(...))`, each is checked finite in the order
//! Python uses, and the design day must be colder than the room. `StatelessComponent.i_prepare_simulation` is a
//! no-op and `get_state`/`set_state` stay for debugging, since the curve holds no state.
//!
//! The step reads the day's mean outside temperature and the energy manager's raise of the room set temperature,
//! then publishes the supply temperature of the heating curve and whether the day belongs to the heating season.
//! The curve itself is the emitter's design point on the design day: at no load the supply is the room set
//! temperature, and it rises with the load fraction along the emitter's exponent to the design supply temperature.
//! A day warmer than the room set temperature takes the cooling branch, whose supply is the room set temperature
//! floored at [`MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS`]; the raise does not apply there.
//!
//! Python's operations are kept in their order and Python's comparisons keep their spelling. In particular the two
//! refusals are negations, `not raised > design_day` and `not load_fraction >= 0.0`, so a NaN in either operand is
//! refused as Python refuses it. The power is Python's float `**`, the C library's `pow`, as Rust's `powf` is.

use hisim_component::numbers::{py_float_repr, py_max};
use hisim_component::{
    Component, Declaration, Fields, Handover, InputPort, Outputs, Refusal, SimulationParameters, StateValue, Step,
};

use crate::config::{
    HeatDistributionSystemType, HeatingCurveControllerConfig, DESIGN_DAY_FIELD, ROOM_FIELD, THRESHOLD_FIELD,
};
use crate::ports::{HeatingCurveInputs, HeatingCurveOutputs};

/// `HeatingCurveController.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS`: the lowest supply temperature in the
/// cooling case, in °C. Colder water would let the room air condense on a floor heating.
pub const MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS: f64 = 19.0;

/// `EmitterDesign.for_type`: a floor heating's maximal supply temperature on the design day, in °C.
const FLOORHEATING_SUPPLY_IN_CELSIUS: f64 = 35.0;
/// `EmitterDesign.for_type`: a floor heating's maximal return temperature on the design day, in °C.
const FLOORHEATING_RETURN_IN_CELSIUS: f64 = 28.0;
/// `EmitterDesign.for_type`: a floor heating's emitter exponent, dimensionless.
const FLOORHEATING_EXPONENT: f64 = 1.1;
/// `EmitterDesign.for_type`: a low-temperature radiator's maximal supply temperature on the design day, in °C.
const LOW_TEMPERATURE_RADIATOR_SUPPLY_IN_CELSIUS: f64 = 55.0;
/// `EmitterDesign.for_type`: a low-temperature radiator's maximal return temperature on the design day, in °C.
const LOW_TEMPERATURE_RADIATOR_RETURN_IN_CELSIUS: f64 = 45.0;
/// `EmitterDesign.for_type`: a low-temperature radiator's emitter exponent, dimensionless.
const LOW_TEMPERATURE_RADIATOR_EXPONENT: f64 = 1.2;
/// `EmitterDesign.for_type`: a radiator's maximal supply temperature on the design day, in °C.
const RADIATOR_SUPPLY_IN_CELSIUS: f64 = 70.0;
/// `EmitterDesign.for_type`: a radiator's maximal return temperature on the design day, in °C.
const RADIATOR_RETURN_IN_CELSIUS: f64 = 55.0;
/// `EmitterDesign.for_type`: a radiator's emitter exponent, dimensionless.
const RADIATOR_EXPONENT: f64 = 1.3;

/// `EmitterDesign`: the design point of an emitter type, the temperatures it runs at on the coldest day and the
/// exponent of its heat output over the temperature difference to the room.
///
/// The emitter hands the circuit's heat to the room: a floor heating or a radiator. `EmitterDesign.for_type` picks
/// these three values from the emitter type in `__init__`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EmitterDesign {
    /// The supply temperature on the design day, in °C.
    pub maximal_supply_temperature_in_celsius: f64,
    /// The return temperature on the design day, in °C.
    pub maximal_return_temperature_in_celsius: f64,
    /// The emitter exponent of its heat output over the temperature difference to the room, dimensionless.
    pub exponent: f64,
}

impl EmitterDesign {
    /// `EmitterDesign.for_type`: return the design point of an emitter type.
    ///
    /// The values are the ones of the hplib heating-system table Python's match uses: floor heating 35/28 °C with
    /// exponent 1.1, low-temperature radiators 55/45 °C with 1.2, radiators 70/55 °C with 1.3. Rust's enum is
    /// closed, so Python's `assert_never` branch has no counterpart; an unknown wire name is refused as a
    /// `ValueError` by [`Fields::wire_enum`](hisim_component::Fields::wire_enum).
    pub fn for_type(heat_distribution_system_type: HeatDistributionSystemType) -> Self {
        match heat_distribution_system_type {
            HeatDistributionSystemType::FloorHeating => Self {
                maximal_supply_temperature_in_celsius: FLOORHEATING_SUPPLY_IN_CELSIUS,
                maximal_return_temperature_in_celsius: FLOORHEATING_RETURN_IN_CELSIUS,
                exponent: FLOORHEATING_EXPONENT,
            },
            HeatDistributionSystemType::LowTemperatureRadiator => Self {
                maximal_supply_temperature_in_celsius: LOW_TEMPERATURE_RADIATOR_SUPPLY_IN_CELSIUS,
                maximal_return_temperature_in_celsius: LOW_TEMPERATURE_RADIATOR_RETURN_IN_CELSIUS,
                exponent: LOW_TEMPERATURE_RADIATOR_EXPONENT,
            },
            HeatDistributionSystemType::Radiator => Self {
                maximal_supply_temperature_in_celsius: RADIATOR_SUPPLY_IN_CELSIUS,
                maximal_return_temperature_in_celsius: RADIATOR_RETURN_IN_CELSIUS,
                exponent: RADIATOR_EXPONENT,
            },
        }
    }
}

/// The five keyword-only arguments of `HeatingCurveController.supply_temperature_set_in_celsius`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SupplyTemperatureRequest {
    /// The day's mean outside temperature, in °C.
    pub daily_average_outside_temperature_in_celsius: f64,
    /// The room temperature the building is heated to, in °C.
    pub room_set_temperature_in_celsius: f64,
    /// The energy manager's raise of the room set temperature, in K.
    pub room_set_temperature_raise_in_kelvin: f64,
    /// The outside temperature of the design day, in °C.
    pub heating_reference_temperature_in_celsius: f64,
    /// The design point of the emitter.
    pub emitter_design: EmitterDesign,
}

/// The two keyword-only arguments of `HeatingCurveController.is_heating_season`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatingSeasonRequest {
    /// The day's mean outside temperature, in °C.
    pub daily_average_outside_temperature_in_celsius: f64,
    /// The day mean at or below which space heating runs, in °C.
    pub heating_threshold_in_celsius: f64,
}

/// `HeatingCurveController.supply_temperature_set_in_celsius`: return the supply temperature of the heating curve
/// for a day, in °C.
///
/// On a heating day the supply runs from the room set temperature at no load up to the emitter's design supply
/// temperature on the design day: with the load fraction `x = (T_room - T_out) / (T_room - T_ref)`, the supply is
/// `T_room + x ** (1 / n) * (T_max - T_room)`, `n` being the emitter exponent. The energy manager's raise lifts
/// the room set temperature of this branch. On a day warmer than the unraised room set temperature the supply is
/// `max(room, 19.0)` and the raise is ignored. For example, a floor heating (35 °C, n = 1.1) for a 20 °C room and
/// a -7 °C design day asks for 28.79073817878373 °C on a 5 °C day.
///
/// Python's `max` comes from [`py_max`], which keeps the first argument on a tie and has no NaN special case.
/// Neither an infinite nor a huge day mean is clamped: `+inf` takes the cooling branch, `-inf` gives an infinite
/// supply.
///
/// # Errors
/// A `ValueError` refusal if the raised room set temperature is not warmer than the design day, or if the load
/// fraction is negative or NaN. Both checks are negations of the comparison Python writes, so a NaN raise or day
/// mean is refused instead of publishing a NaN supply.
#[allow(clippy::neg_cmp_op_on_partial_ord)] // Python's two refusals are negated comparisons: a NaN fails them and is refused, as a `<=` would not
pub fn supply_temperature_set_in_celsius(request: &SupplyTemperatureRequest) -> Result<f64, Refusal> {
    let SupplyTemperatureRequest {
        daily_average_outside_temperature_in_celsius,
        room_set_temperature_in_celsius,
        room_set_temperature_raise_in_kelvin,
        heating_reference_temperature_in_celsius,
        emitter_design,
    } = *request;

    if room_set_temperature_in_celsius < daily_average_outside_temperature_in_celsius {
        return Ok(py_max(room_set_temperature_in_celsius, MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS));
    }
    let raised_room_set_temperature_in_celsius = room_set_temperature_in_celsius + room_set_temperature_raise_in_kelvin;
    if !(raised_room_set_temperature_in_celsius > heating_reference_temperature_in_celsius) {
        return Err(Refusal::new(
            "ValueError",
            format!(
                "The heating curve's raised room set temperature, {} °C, must be warmer than its design day, {} °C.",
                py_float_repr(raised_room_set_temperature_in_celsius),
                py_float_repr(heating_reference_temperature_in_celsius)
            ),
        ));
    }
    let load_fraction = (raised_room_set_temperature_in_celsius - daily_average_outside_temperature_in_celsius)
        / (raised_room_set_temperature_in_celsius - heating_reference_temperature_in_celsius);
    if !(load_fraction >= 0.0) {
        return Err(Refusal::new(
            "ValueError",
            format!(
                "The heating curve's load fraction must be at least 0, got {} from a day mean of {} °C, a room set \
                 temperature of {} °C raised by {} K and a design day of {} °C.",
                py_float_repr(load_fraction),
                py_float_repr(daily_average_outside_temperature_in_celsius),
                py_float_repr(room_set_temperature_in_celsius),
                py_float_repr(room_set_temperature_raise_in_kelvin),
                py_float_repr(heating_reference_temperature_in_celsius)
            ),
        ));
    }
    Ok(raised_room_set_temperature_in_celsius
        + load_fraction.powf(1.0 / emitter_design.exponent)
            * (emitter_design.maximal_supply_temperature_in_celsius - raised_room_set_temperature_in_celsius))
}

/// `HeatingCurveController.is_heating_season`: return whether space heating runs on a day, from its mean outside
/// temperature in °C and the heating threshold in °C.
///
/// Space heating runs on a day whose mean outside temperature is at or below the threshold: with an 18 °C
/// threshold, a day at 18 °C is in the heating season and a day at 18.1 °C is not. A NaN day mean compares false
/// and is outside the season, though the step refuses such a day in the supply temperature first.
pub fn is_heating_season(request: &HeatingSeasonRequest) -> bool {
    request.daily_average_outside_temperature_in_celsius <= request.heating_threshold_in_celsius
}

/// `SingleTimeStepValues.get_input_value`: an unconnected input reads 0.0, whatever the value list holds.
fn input_value(port: InputPort, inputs: &[f64]) -> f64 {
    if port.is_connected() {
        port.value(inputs)
    } else {
        0.0
    }
}

/// `HeatingCurveController.__init__`: refuse a threshold, design day or room set temperature that is not finite.
///
/// `math.isfinite` is used in Python's order: threshold, design day, room. A strict-JSON `null` reaches this check
/// as a NaN, so a configuration that Python's constructor would decline is not silently defaulted in Rust.
///
/// # Errors
/// A `ValueError` refusal naming the first field that is NaN or infinite.
pub(crate) fn check_temperatures_are_finite(threshold: f64, design_day: f64, room: f64) -> Result<(), Refusal> {
    for (field_name, temperature_in_celsius) in
        [(THRESHOLD_FIELD, threshold), (DESIGN_DAY_FIELD, design_day), (ROOM_FIELD, room)]
    {
        if !temperature_in_celsius.is_finite() {
            return Err(Refusal::value_error(format!(
                "The heating curve's {field_name} must be a finite temperature in °C, got {}.",
                py_float_repr(temperature_in_celsius)
            )));
        }
    }
    Ok(())
}

/// `HeatingCurveController.__init__`: refuse a design day that is not colder than the room the curve heats.
///
/// The finite-temperature check has run first, so Python's exact `>=` comparison has no NaN here.
///
/// # Errors
/// A `ValueError` refusal naming both temperatures.
pub(crate) fn check_design_day_is_colder(design_day: f64, room: f64) -> Result<(), Refusal> {
    if design_day >= room {
        return Err(Refusal::value_error(format!(
            "The heating curve's design day must be colder than the room it heats: the heating reference temperature \
             is {} °C and the room set temperature {} °C.",
            py_float_repr(design_day),
            py_float_repr(room)
        )));
    }
    Ok(())
}

/// `HeatingCurveController.i_simulate`, `i_save_state` and `i_restore_state` as a [`Component`], built as a whole
/// component from its configuration, the run's simulation parameters and its ports.
///
/// The curve holds no state: every free pass computes both outputs from its inputs alone, while a forced pass
/// publishes nothing, so the simulator keeps the outputs of the last free pass. The supply temperature is computed
/// before the heating season, as in Python, so a day the supply temperature refuses leaves the season unset too.
#[derive(Debug, Clone)]
pub struct HeatingCurveTwin {
    /// `self.config`: the resolved configuration `__init__` reads its four sized fields from.
    config: HeatingCurveControllerConfig,
    /// `self.my_simulation_parameters`: the run's parameters `Component.__init__` holds.
    my_simulation_parameters: SimulationParameters,
    /// `self.room_set_temperature_in_celsius`: the room temperature the building is heated to, in °C.
    pub room_set_temperature_in_celsius: f64,
    /// `self.heating_reference_temperature_in_celsius`: the outside temperature of the design day, in °C.
    pub heating_reference_temperature_in_celsius: f64,
    /// `self.heating_threshold_in_celsius`: the day mean at or below which space heating runs, in °C.
    pub heating_threshold_in_celsius: f64,
    /// `self.emitter_design`: the emitter's design point, derived from the configuration's emitter type.
    pub emitter_design: EmitterDesign,
    /// The two inputs, bound to their positions in the hand-over's input list.
    inputs: HeatingCurveInputs,
    /// The two outputs, bound to their positions in the hand-over's output list.
    outputs: HeatingCurveOutputs,
}

impl HeatingCurveTwin {
    /// `StatelessComponent.i_prepare_simulation`: the heating curve has nothing to prepare.
    fn i_prepare_simulation(&self) {}

    /// The resolved configuration the component was built from.
    pub fn config(&self) -> HeatingCurveControllerConfig {
        self.config
    }

    /// The run's simulation parameters the component was built with.
    pub fn simulation_parameters(&self) -> &SimulationParameters {
        &self.my_simulation_parameters
    }
}

/// `HeatingCurveController.MODELS_NO_DEVICE`: it stands for no device, so it reports no KPIs and costs nothing.
impl hisim_postprocessing::ComponentKpis for HeatingCurveTwin {
    const MODELS_NO_DEVICE: bool = true;
}

impl Component for HeatingCurveTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let my_simulation_parameters = handover.parameters()?.clone();
        let config = HeatingCurveControllerConfig::from_fields(&handover.config)?;
        let emitter_design = EmitterDesign::for_type(config.heat_distribution_system_type);
        let heating_reference_temperature_in_celsius = config.heating_reference_temperature_in_celsius;
        let room_set_temperature_in_celsius = config.set_heating_temperature_for_building_in_celsius;
        let heating_threshold_in_celsius = config.set_heating_threshold_outside_temperature_in_celsius;
        check_temperatures_are_finite(
            heating_threshold_in_celsius,
            heating_reference_temperature_in_celsius,
            room_set_temperature_in_celsius,
        )?;
        check_design_day_is_colder(heating_reference_temperature_in_celsius, room_set_temperature_in_celsius)?;
        let inputs = HeatingCurveInputs::bind(handover)?;
        let outputs = HeatingCurveOutputs::bind(handover)?;
        let component = Self {
            config,
            my_simulation_parameters,
            room_set_temperature_in_celsius,
            heating_reference_temperature_in_celsius,
            heating_threshold_in_celsius,
            emitter_design,
            inputs,
            outputs,
        };
        component.i_prepare_simulation();
        Ok(component)
    }

    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if step.force_convergence {
            return Ok(());
        }
        let daily_average_outside_temperature_in_celsius =
            input_value(self.inputs.daily_average_outside_temperature, inputs);
        let ports = self.outputs;
        outputs.set(
            ports.supply_temperature_set,
            supply_temperature_set_in_celsius(&SupplyTemperatureRequest {
                daily_average_outside_temperature_in_celsius,
                room_set_temperature_in_celsius: self.room_set_temperature_in_celsius,
                room_set_temperature_raise_in_kelvin: input_value(self.inputs.building_temperature_modifier, inputs),
                heating_reference_temperature_in_celsius: self.heating_reference_temperature_in_celsius,
                emitter_design: self.emitter_design,
            })?,
        );
        // Python publishes `float(is_heating_season(...))`: 1.0 or 0.0.
        let heating_season = if is_heating_season(&HeatingSeasonRequest {
            daily_average_outside_temperature_in_celsius,
            heating_threshold_in_celsius: self.heating_threshold_in_celsius,
        }) {
            1.0
        } else {
            0.0
        };
        outputs.set(ports.heating_season, heating_season);
        Ok(())
    }

    fn save_state(&mut self) {}

    fn restore_state(&mut self) {}

    fn get_state(&self) -> Vec<(String, StateValue)> {
        Vec::new()
    }

    fn set_state(&mut self, _path: &str, _value: &StateValue) -> Result<(), Refusal> {
        Ok(())
    }
}
