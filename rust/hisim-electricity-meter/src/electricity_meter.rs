//! HiSim's `ElectricityMeter` step in plain Rust, mirroring `hisim/components/electricity_meter.py`: `i_simulate`,
//! `i_save_state`, `i_restore_state`, `ElectricityMeterState` and the sums the step reads.
//!
//! One pass sums the two electricity channels exactly rounded (`math.fsum`), converts both totals from W to Wh,
//! publishes the grid import and export in W and in Wh and adds the step's energy to two cumulative totals. Python
//! is the master: every expression keeps its operations in Python's order, including the two different differences
//! and Python's `sum` of a district meter's building feeds. The step is a pure function of the state saved at the
//! start of the timestep and of this pass's inputs; `force_convergence` changes nothing.
//!
//! The channels' readings, their factors and the building-tagged inputs come from the hand-over by name
//! (`hisim.rust_engine.twins.meter_extra`); the twin never derives them from the wiring. A wiring the Python step
//! refuses is carried as `wiring_refusal` and raised by every call of `simulate`.

use hisim_twin::numbers::fsum;
use hisim_twin::{Handover, Memento, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::Value;

use crate::loadtypes::DistrictNames;
use crate::ports::{self, DistrictOutputs, ElectricityMeterOutputs, NamedInput, Reading};

/// `3600` of `ElectricityMeter.i_simulate`: the seconds in one hour, for the W to Wh conversion.
pub const SECONDS_PER_HOUR: f64 = 3600.0;

hisim_twin::state_record! {
    /// `ElectricityMeterState`: the two totals the meter carries from step to step, in Wh.
    pub struct ElectricityMeterState {
        /// Production since the run began, in Wh.
        cumulative_production_in_watt_hour: f64,
        /// Consumption since the run began, in Wh.
        cumulative_consumption_in_watt_hour: f64,
    }
}

/// The grid exchange over one step, in Wh: the `if / elif / else` of `ElectricityMeter.i_simulate`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GridExchangeInWattHour {
    /// What the house feeds into the grid over the step, in Wh; zero for an import or a NaN balance.
    pub electricity_to_grid_in_watt_hour: f64,
    /// What the house takes from the grid over the step, in Wh; zero for an export or a NaN balance.
    pub electricity_from_grid_in_watt_hour: f64,
}

/// Return the grid import and export of one step from the Wh difference, in Wh.
///
/// The Wh difference is `production_in_watt_hour - consumption_in_watt_hour` (a negative one is an import). Zero
/// and NaN both take Python's `else` branch, which publishes 0.0 on both sides.
pub fn grid_exchange_in_watt_hour(difference_in_watt_hour: f64) -> GridExchangeInWattHour {
    if difference_in_watt_hour < 0.0 {
        return GridExchangeInWattHour {
            electricity_to_grid_in_watt_hour: 0.0,
            electricity_from_grid_in_watt_hour: -difference_in_watt_hour,
        };
    }
    if difference_in_watt_hour > 0.0 {
        return GridExchangeInWattHour {
            electricity_to_grid_in_watt_hour: difference_in_watt_hour,
            electricity_from_grid_in_watt_hour: 0.0,
        };
    }
    GridExchangeInWattHour { electricity_to_grid_in_watt_hour: 0.0, electricity_from_grid_in_watt_hour: 0.0 }
}

/// Return one channel's `math.fsum(factor * value for each reading)`, in W.
///
/// The products keep the hand-over's summation order. An exactly rounded sum turns the `-0.0` of a battery that
/// is not discharging into `+0.0`, as CPython's `math.fsum` does; a NaN reading makes the total NaN.
///
/// # Errors
/// A `ValueError` for `inf + -inf` and an `OverflowError` for an intermediate overflow of finite summands, as
/// `math.fsum` raises them.
pub fn channel_total_in_watt(readings: &[Reading], inputs: &[f64]) -> Result<f64, Refusal> {
    let products: Vec<f64> = readings.iter().map(|reading| reading.factor * reading.input.value(inputs)).collect();
    fsum(&products)
}

/// Return Python's `sum` of a district meter's building-tagged inputs, in W.
///
/// The sum starts from the int `0`, adds left to right in the hand-over's order, and needs no factor: these feeds
/// are published with the sign they carry. An empty list gives `0.0`.
pub fn building_total_in_watt(inputs_of_buildings: &[NamedInput], inputs: &[f64]) -> f64 {
    // Python's int 0 becomes +0.0 on the first addition, so 0 + -0.0 is +0.0.
    let mut total = 0.0f64;
    for input in inputs_of_buildings {
        total += input.value(inputs);
    }
    total
}

/// What `readings_of_channel` and `get_dynamic_inputs` derive from the wiring, carried by the hand-over by name.
#[derive(Debug, Clone)]
pub struct MeterWiring {
    /// The production channel's readings, in `math.fsum`'s order.
    pub production_readings: Vec<Reading>,
    /// The consumption channel's readings, in `math.fsum`'s order.
    pub consumption_readings: Vec<Reading>,
    /// A district meter's building production feeds, in Python `sum`'s order.
    pub production_inputs_building: Vec<NamedInput>,
    /// A district meter's building consumption feeds, in Python `sum`'s order.
    pub consumption_inputs_building: Vec<NamedInput>,
}

impl MeterWiring {
    /// Read the four lists of input names from the hand-over's extra and bind each name once.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first missing or mistyped list, or a name the hand-over does not declare.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let extra = &handover.extra;
        Ok(Self {
            production_readings: ports::readings(handover, extra, "production_readings")?,
            consumption_readings: ports::readings(handover, extra, "consumption_readings")?,
            production_inputs_building: ports::named_inputs(handover, extra, "production_inputs_building")?,
            consumption_inputs_building: ports::named_inputs(handover, extra, "consumption_inputs_building")?,
        })
    }
}

/// `ElectricityMeterTwin`: one electricity meter's step, its two totals and its memento, in plain Rust.
#[derive(Debug, Clone)]
pub struct ElectricityMeterTwin {
    /// `self.seconds_per_timestep`, the step length in s; the attributes hold what the step computes with.
    seconds_per_timestep: f64,
    /// The channel readings and building feeds the first step derives from the wiring, in the hand-over.
    wiring: MeterWiring,
    /// The two outputs `ElectricityMeter.__init__` declares only for a district; None for a single building.
    district_outputs: Option<DistrictOutputs>,
    /// The refusal `readings_of_channel` raises for a rejected wiring; None for an accepted one.
    wiring_refusal: Option<Refusal>,
    /// `state` and `previous_state`, the memento of the two cumulative totals.
    state: Memento<ElectricityMeterState>,
    /// The twelve outputs every meter declares, bound to their positions once.
    outputs: ElectricityMeterOutputs,
}

impl Twin for ElectricityMeterTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let is_district = is_district(handover)?;
        Ok(Self {
            seconds_per_timestep: handover.attributes.f64("seconds_per_timestep")?,
            wiring: MeterWiring::from_handover(handover)?,
            district_outputs: if is_district { Some(DistrictOutputs::bind(handover)?) } else { None },
            wiring_refusal: wiring_refusal_from_handover(handover)?,
            state: Memento::from_attributes(handover)?,
            outputs: ElectricityMeterOutputs::bind(handover)?,
        })
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if let Some(refusal) = &self.wiring_refusal {
            return Err(refusal.clone());
        }

        let production_in_watt = channel_total_in_watt(&self.wiring.production_readings, inputs)?;
        let consumption_uncontrolled_in_watt = channel_total_in_watt(&self.wiring.consumption_readings, inputs)?;

        if let Some(district) = self.district_outputs {
            let surplus = building_total_in_watt(&self.wiring.production_inputs_building, inputs);
            outputs.set(district.surplus_electricity_unused_to_district_ems_from_building_ems_output, surplus);
            let consumption = building_total_in_watt(&self.wiring.consumption_inputs_building, inputs);
            outputs.set(district.electricity_consumption_building_uncontrolled_in_watt, consumption);
        }

        let difference_in_watt = production_in_watt - consumption_uncontrolled_in_watt;
        let production_in_watt_hour = production_in_watt * self.seconds_per_timestep / SECONDS_PER_HOUR;
        let consumption_in_watt_hour = consumption_uncontrolled_in_watt * self.seconds_per_timestep / SECONDS_PER_HOUR;
        let difference_in_watt_hour = production_in_watt_hour - consumption_in_watt_hour;

        let cumulative_production_in_watt_hour =
            self.state.current.cumulative_production_in_watt_hour + production_in_watt_hour;
        let cumulative_consumption_in_watt_hour =
            self.state.current.cumulative_consumption_in_watt_hour + consumption_in_watt_hour;
        let grid = grid_exchange_in_watt_hour(difference_in_watt_hour);

        // The W outputs branch on the W difference, the Wh outputs on the Wh difference; a NaN misses both.
        outputs.set(
            self.outputs.electricity_to_grid_in_watt,
            if difference_in_watt > 0.0 { difference_in_watt } else { 0.0 },
        );
        outputs.set(
            self.outputs.electricity_from_grid_in_watt,
            if difference_in_watt < 0.0 { -difference_in_watt } else { 0.0 },
        );
        outputs.set(self.outputs.electricity_production_in_watt, production_in_watt);
        outputs.set(self.outputs.electricity_consumption_uncontrolled_in_watt, consumption_uncontrolled_in_watt);
        outputs.set(self.outputs.electricity_available, difference_in_watt);
        outputs.set(self.outputs.electricity_to_and_from_grid, difference_in_watt_hour);
        outputs.set(self.outputs.electricity_to_grid, grid.electricity_to_grid_in_watt_hour);
        outputs.set(self.outputs.electricity_from_grid, grid.electricity_from_grid_in_watt_hour);
        outputs.set(self.outputs.electricity_consumption, consumption_in_watt_hour);
        outputs.set(self.outputs.electricity_production, production_in_watt_hour);
        outputs.set(self.outputs.cumulative_electricity_consumption, cumulative_consumption_in_watt_hour);
        outputs.set(self.outputs.cumulative_electricity_production, cumulative_production_in_watt_hour);

        self.state.current.cumulative_production_in_watt_hour = cumulative_production_in_watt_hour;
        self.state.current.cumulative_consumption_in_watt_hour = cumulative_consumption_in_watt_hour;
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        self.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::new();
        self.state.push_entries(&mut entries);
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.state.set(path, value)?;
        Ok(())
    }
}

/// Return the hand-over's `is_district`, checked against `DistrictNames.is_district` of the configuration's building.
///
/// `meter_extra` answers the same question when it writes the hand-over, so a disagreement means the twin was
/// built from a record that does not describe this component, and the two district outputs would go unwritten.
///
/// # Errors
/// A `ValueError` refusal if a value is missing or mistyped, or if the flag and the building disagree.
fn is_district(handover: &Handover) -> Result<bool, Refusal> {
    let stated = handover.extra.bool("is_district")?;
    let component_id = handover.config.fields("component_id")?;
    let value = component_id.value("building")?;
    let building = if value.is_null() {
        None
    } else {
        Some(value.as_str().ok_or_else(|| wrong_type("config.component_id.building", "a name or null", value))?)
    };
    let derived = DistrictNames::is_district(building);
    if stated != derived {
        return Err(Refusal::value_error(format!(
            "The hand-over of {} says is_district is {stated}, but its building {building:?} gives {derived}.",
            handover.component_name
        )));
    }
    Ok(stated)
}

/// Return the refusal `readings_of_channel` raises for a rejected wiring, by Python class and message.
///
/// The hand-over writes it as `"<class>: <message>"`; `Refusal` puts those two parts back together when the PyO3
/// layer raises it. `readings_sorted` never becomes true in the Python step when this refuses, so every call
/// raises it, not just the first.
///
/// # Errors
/// A `ValueError` refusal if the key is missing, is neither a string nor null, or names no exception class.
fn wiring_refusal_from_handover(handover: &Handover) -> Result<Option<Refusal>, Refusal> {
    let text = match handover.extra.value("wiring_refusal")? {
        Value::Null => return Ok(None),
        value => value.as_str().ok_or_else(|| wrong_type("wiring_refusal", "a string or null", value))?,
    };
    let (class_name, message) = text.split_once(": ").ok_or_else(|| {
        Refusal::value_error(format!("The hand-over's wiring_refusal names no Python exception class: {text}."))
    })?;
    Ok(Some(Refusal::new(class_name, message)))
}

/// The refusal for a hand-over value of the wrong JSON type.
fn wrong_type(key: &str, expected: &str, value: &Value) -> Refusal {
    Refusal::value_error(format!("The hand-over's {key} should be {expected}, got {value}."))
}
