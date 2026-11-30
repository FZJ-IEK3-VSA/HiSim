//! `hisim/components/loadprofilegenerator_utsp_connector.py`: the occupancy's series from its cache entries
//! and from the five result files of a shipped predefined profile.
//!
//! One entry holds the minute profiles of one LoadProfileGenerator request, as
//! [`crate::minute_profile_json`] reads them. [`read_minute_profile`] reads the same five series from the
//! shipped bodily-activity JSON files and semicolon-separated sum-profile CSVs. `minute_values_of` turns
//! each household's five series into the occupancy's quantities; [`crate::lpg_local_time`] puts those
//! minutes on the run's standard-time clock and cuts the window; [`series_of_the_run`] averages to the
//! timestep; and [`sum_occupancy_series`] sums the households of all entries. Python is the master:
//! every operation keeps its order, including `sum` from the int 0, left to right (Python 3.11, not the
//! compensated `sum` Python 3.12 added), and `pandas.Series * 1000 * 60`.

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::Refusal;

use crate::csv::read_lpg_column;
use crate::local::hash_of;
use crate::lpg_local_time::{first_label_in_year, window_in_standard_time, SECONDS_PER_MINUTE};
use crate::minute_profile_json::{read_activity_profile, read_cached_minute_profiles};
pub use crate::minute_profile_json::{MinuteProfile, NumberSeries};
use crate::producer_manifest;
use crate::python_json::legacy_json_text;
use crate::window_offset::{parse_time, NaiveTimestamp, Window};

/// `UtspLpgConnector.BODY_HEAT_PER_PERSON_IN_WATT`: awake and asleep, in W.
const BODY_HEAT_PER_PERSON_IN_WATT: [i64; 2] = [150, 100];
/// Python's `3600 / seconds_per_timestep`, in s.
const SECONDS_PER_HOUR: f64 = 3_600.0;
/// Python's `simulation_time_span.days * 24`.
const HOURS_PER_DAY: i64 = 24;
/// The first factor of `pd.Series(kWh per minute) * 1000 * 60`, in W per kW.
const WATT_PER_KILOWATT: f64 = 1_000.0;
/// The first factor of an `int64` pandas series' multiplication, in W per kW.
const WATT_PER_KILOWATT_AS_INT: i64 = 1_000;
/// The second factor of `pd.Series(kWh per minute) * 1000 * 60`, in s per minute.
const SECONDS_PER_MINUTE_AS_FLOAT: f64 = 60.0;
/// `cache_readers.OCCUPANCY_ATTRIBUTES`, the component attributes the reader returns.
const OCCUPANCY_ATTRIBUTES: [&str; 5] = [
    "electricity_consumption",
    "heating_by_residents",
    "water_consumption",
    "heating_by_devices",
    "number_of_residents",
];
/// The `component_name` of the reference's `SimpleNamespace`.
const COMPONENT_NAME: &str = "the occupancy";
/// The `data_acquisition_mode.name` of the reference's `SimpleNamespace` on a cache hit.
const DATA_ACQUISITION_MODE: &str = "cache";
/// The Python exception class of `WindowOffset.resolve`.
const WINDOW_OFFSET_ERROR: &str = "WindowOffsetError";
/// The Python exception class of a float division by zero.
const ZERO_DIVISION_ERROR: &str = "ZeroDivisionError";
/// The Python exception class of `int()` of an infinity or of an int outside this reader's range.
const OVERFLOW_ERROR: &str = "OverflowError";
/// The smallest `i64`, as the float `int()` bounds check needs it.
const I64_MIN_AS_FLOAT: f64 = -9_223_372_036_854_775_808.0;
/// One past the largest `i64`, as a float: `i64::MAX as f64` rounds up to this power of two.
const I64_MAX_PLUS_ONE_AS_FLOAT: f64 = 9_223_372_036_854_775_808.0;
/// `UtspLpgConnector.MINUTE_PROFILE_CACHE_CONTENT`: what a minute-profile cache entry holds.
const MINUTE_PROFILE_CACHE_CONTENT: &str = "lpg_minute_profiles";
/// `UtspLpgConnector.MINUTE_PROFILE_CACHE_VERSION`: the version in a minute-profile entry's key.
const MINUTE_PROFILE_CACHE_VERSION: i64 = 2;
/// `datetime.MINYEAR`: the first year `SimulationParameters.full_year` can ask the generator for.
const PYTHON_MIN_YEAR: i64 = 1;
/// `datetime.MAX_YEAR`: the last year `lpg_request_days` can name as the next 1 January.
const PYTHON_MAX_YEAR: i64 = 9999;
/// `read_minute_profile`'s column of the electricity and device-heat sum profiles, `Sum [kWh]`.
const SUM_KWH_COLUMN: &str = "Sum [kWh]";
/// `read_minute_profile`'s column of the warm-water sum profile, `Sum [L]`.
const SUM_LITER_COLUMN: &str = "Sum [L]";

/// `LpgResultFiles`: the five result files of one household the shipped predefined profile holds.
///
/// A generator result also has flexibility and car files, and the UTSP hands over file contents rather
/// than paths; the occupancy's five run series need only these five paths.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LpgResultFiles {
    /// The electricity sum profile, `SumProfiles.HH1.Electricity.csv` or its `NoFlex` variant.
    pub electricity: String,
    /// The warm-water sum profile, `SumProfiles.HH1.Warm Water.csv`.
    pub warm_water: String,
    /// The devices' heat-gain sum profile, `SumProfiles.HH1.Inner Device Heat Gains.csv`.
    pub inner_device_heat_gains: String,
    /// The residents at a high activity level, `BodilyActivityLevel.High.HH1.json`.
    pub high_activity: String,
    /// The residents at a low activity level, `BodilyActivityLevel.Low.HH1.json`.
    pub low_activity: String,
}

/// `UtspLpgConnector.read_minute_profile` of a shipped profile: the two activity JSONs and three CSV columns.
///
/// The files hold one value per wall-clock minute, in the generator's units. [`common_start_time`] gives
/// the profile's first minute; the car and flexibility fields of a generator profile stay empty here,
/// because the five series this reader serves do not read them.
///
/// # Errors
/// A `ValueError` naming a file that cannot be read, is not JSON or CSV or states a different start;
/// a `TypeError` naming a missing or mistyped activity field; a `KeyError` naming a missing CSV column.
pub fn read_minute_profile(result_files: &LpgResultFiles) -> Result<MinuteProfile, Refusal> {
    let (high_start, high) = read_activity_profile(&result_files.high_activity)?;
    let (low_start, low) = read_activity_profile(&result_files.low_activity)?;
    let start_time = common_start_time(&high_start, &low_start)?;
    let electricity = read_lpg_column(&result_files.electricity, SUM_KWH_COLUMN)?;
    let warm_water = read_lpg_column(&result_files.warm_water, SUM_LITER_COLUMN)?;
    let inner_device_heat_gains = read_lpg_column(&result_files.inner_device_heat_gains, SUM_KWH_COLUMN)?;
    Ok(MinuteProfile::new(start_time, high, low, electricity, warm_water, inner_device_heat_gains))
}

/// `UtspLpgConnector.common_start_time`: the one `StartTime` both bodily-activity files state.
///
/// # Errors
/// A `ValueError` naming both starts, as Python's set of two different strings raises.
pub fn common_start_time(first: &str, second: &str) -> Result<String, Refusal> {
    let mut starts = BTreeSet::new();
    starts.insert(first.to_string());
    starts.insert(second.to_string());
    if starts.len() != 1 {
        let sorted: Vec<&String> = starts.iter().collect();
        return Err(Refusal::value_error(format!(
            "The bodily-activity files of {COMPONENT_NAME} state different starts, {sorted:?}; the files of one \
             household come from one LoadProfileGenerator calculation and start together."
        )));
    }
    Ok(first.to_string())
}

/// One Python number, whose kind matters to `+`, `sum`, `/` and `int()`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) enum PyNumber {
    /// A Python `int`, or a value from an `int64` pandas column.
    Int(i64),
    /// A Python `float`, or a value from a `float64` pandas column.
    Float(f64),
}

impl PyNumber {
    /// A Python `int`.
    pub(crate) fn int(value: i64) -> Self {
        Self::Int(value)
    }

    /// A Python `float`.
    pub(crate) fn float(value: f64) -> Self {
        Self::Float(value)
    }

    /// The bits the Python value gives when the harness packs it as a double.
    fn to_f64(self) -> f64 {
        match self {
            Self::Int(value) => value as f64,
            Self::Float(value) => value,
        }
    }

    /// Python's `self + other`, keeping an int when both operands are ints.
    fn add(self, other: Self) -> Self {
        match (self, other) {
            (Self::Int(left), Self::Int(right)) => match left.checked_add(right) {
                Some(sum) => Self::Int(sum),
                None => Self::Float(left as f64 + right as f64),
            },
            (Self::Int(left), Self::Float(right)) => Self::Float(left as f64 + right),
            (Self::Float(left), Self::Int(right)) => Self::Float(left + right as f64),
            (Self::Float(left), Self::Float(right)) => Self::Float(left + right),
        }
    }

    /// Python's `factor * self`, where the factor is one of the component's integer constants.
    fn multiplied_by_int(self, factor: i64) -> Self {
        match self {
            Self::Int(value) => match value.checked_mul(factor) {
                Some(product) => Self::Int(product),
                None => Self::Float(factor as f64 * value as f64),
            },
            Self::Float(value) => Self::Float(factor as f64 * value),
        }
    }

    /// Python's `self / divisor`, which is always a float for a nonzero integer divisor.
    ///
    /// # Errors
    /// A `ZeroDivisionError` for a zero divisor, as Python's float division raises.
    fn divided_by_int(self, divisor: i64) -> Result<Self, Refusal> {
        if divisor == 0 {
            return Err(Refusal::new(
                ZERO_DIVISION_ERROR,
                format!("The run divides {self:?} by a timestep of 0 minutes."),
            ));
        }
        Ok(Self::Float(self.to_f64() / (divisor as f64)))
    }

    /// `int(self)`, truncating toward zero and keeping Python's int kind.
    ///
    /// # Errors
    /// A `ValueError` for a NaN mean of the number of residents, as Python's `int()` raises; an
    /// `OverflowError` for an infinity.
    fn int_of_float(self, what: &str) -> Result<Self, Refusal> {
        truncated_int(self.to_f64(), what)
    }
}

impl NumberSeries {
    /// `pd.to_numeric(pd.Series(values)).tolist()`: the same values, with the column's one Python kind.
    fn as_py_numbers(&self) -> Vec<PyNumber> {
        match self {
            Self::Integers(values) => values.iter().copied().map(PyNumber::int).collect(),
            Self::Floats(values) => values.iter().copied().map(PyNumber::float).collect(),
        }
    }

    /// `pd.to_numeric(pd.Series(values) * 1000 * 60).tolist()`.
    ///
    /// A `float64` column multiplies by 1000.0 and then by 60.0; an `int64` column wraps at 64 bits
    /// twice, as NumPy 2's integer multiplication does.
    fn in_watt(&self) -> Vec<PyNumber> {
        match self {
            Self::Integers(values) => values
                .iter()
                .map(|value| {
                    PyNumber::int(value.wrapping_mul(WATT_PER_KILOWATT_AS_INT).wrapping_mul(SECONDS_PER_MINUTE))
                })
                .collect(),
            Self::Floats(values) => values
                .iter()
                .map(|value| PyNumber::float((value * WATT_PER_KILOWATT) * SECONDS_PER_MINUTE_AS_FLOAT))
                .collect(),
        }
    }
}

/// Python 3.11's `sum`: from the int 0, left to right, with no compensation.
fn python_sum(values: &[PyNumber]) -> PyNumber {
    let mut total = PyNumber::int(0);
    for value in values {
        total = total.add(*value);
    }
    total
}

/// Python's `int(float)`, including its two refusals and its truncation toward zero.
///
/// A Python int outside `i64` is held as a float here; the harness packs it as a double anyway, and
/// such an int would make the source's pandas column an object column rather than an `int64` one.
///
/// # Errors
/// A `ValueError` for NaN, an `OverflowError` for either infinity.
fn truncated_int(value: f64, what: &str) -> Result<PyNumber, Refusal> {
    if value.is_nan() {
        return Err(Refusal::value_error(format!("cannot convert float NaN to integer for {what}.")));
    }
    if value.is_infinite() {
        return Err(Refusal::new(OVERFLOW_ERROR, format!("cannot convert float infinity to integer for {what}.")));
    }
    let truncated = value.trunc();
    if (I64_MIN_AS_FLOAT..I64_MAX_PLUS_ONE_AS_FLOAT).contains(&truncated) {
        Ok(PyNumber::int(truncated as i64))
    } else {
        Ok(PyNumber::float(truncated))
    }
}

/// Python's `int(float)` where the caller needs the int as an `i64`.
///
/// # Errors
/// A `ValueError` for NaN and an `OverflowError` for an infinity or an int outside `i64`.
fn python_int(value: f64, what: &str) -> Result<i64, Refusal> {
    match truncated_int(value, what)? {
        PyNumber::Int(number) => Ok(number),
        PyNumber::Float(number) => {
            Err(Refusal::new(OVERFLOW_ERROR, format!("{what} is the out-of-range int {number}.")))
        }
    }
}

/// The five columns of `minute_values_of`, one row per wall-clock minute of the profile.
struct MinuteValues {
    /// `0 + high + low`, one Python int or float per minute.
    number_of_residents: Vec<PyNumber>,
    /// `(0.0 + 150 * high) + 100 * low`, in W.
    heating_by_residents: Vec<PyNumber>,
    /// `electricity_per_minute_in_kwh * 1000 * 60`, in W.
    electricity_consumption: Vec<PyNumber>,
    /// Warm water as read, in l.
    water_consumption: Vec<PyNumber>,
    /// `inner_device_heat_gains_per_minute_in_kwh * 1000 * 60`, in W.
    inner_device_heat_gains: Vec<PyNumber>,
}

impl MinuteValues {
    /// The number of rows of `pd.DataFrame`, after all five columns were cut to their shortest length.
    fn len(&self) -> usize {
        self.number_of_residents.len()
    }

    /// `pandas.DataFrame`: one dtype per column, so a single float makes all of that column floats.
    fn normalize_kinds(&mut self) {
        normalize_column_kind(&mut self.number_of_residents);
        normalize_column_kind(&mut self.heating_by_residents);
        normalize_column_kind(&mut self.electricity_consumption);
        normalize_column_kind(&mut self.water_consumption);
        normalize_column_kind(&mut self.inner_device_heat_gains);
    }

    /// `pd.DataFrame({name: values[:minutes_in_common] ...})`.
    fn truncate_to_shortest(&mut self) {
        let shortest = [
            self.number_of_residents.len(),
            self.heating_by_residents.len(),
            self.electricity_consumption.len(),
            self.water_consumption.len(),
            self.inner_device_heat_gains.len(),
        ]
        .into_iter()
        .min()
        .unwrap_or(0);
        self.number_of_residents.truncate(shortest);
        self.heating_by_residents.truncate(shortest);
        self.electricity_consumption.truncate(shortest);
        self.water_consumption.truncate(shortest);
        self.inner_device_heat_gains.truncate(shortest);
    }

    /// `minute_values.iloc[window_positions].reset_index(drop=True)`.
    ///
    /// # Errors
    /// A `WindowOffsetError` naming the source and column when a position is not a row of the profile.
    fn window_of(&self, positions: &[usize], source: &str) -> Result<Self, Refusal> {
        Ok(Self {
            number_of_residents: column_at(&self.number_of_residents, positions, "number_of_residents", source)?,
            heating_by_residents: column_at(&self.heating_by_residents, positions, "heating_by_residents", source)?,
            electricity_consumption: column_at(
                &self.electricity_consumption,
                positions,
                "electricity_consumption",
                source,
            )?,
            water_consumption: column_at(&self.water_consumption, positions, "water_consumption", source)?,
            inner_device_heat_gains: column_at(
                &self.inner_device_heat_gains,
                positions,
                "inner_device_heat_gains",
                source,
            )?,
        })
    }
}

/// Give one column the one kind `pandas.DataFrame` infers from all of its values.
fn normalize_column_kind(values: &mut [PyNumber]) {
    if values.iter().any(|value| matches!(value, PyNumber::Float(_))) {
        for value in values.iter_mut() {
            if let PyNumber::Int(number) = *value {
                *value = PyNumber::float(number as f64);
            }
        }
    }
}

/// One column's rows of a window, as `iloc` reads them by position.
fn column_at(values: &[PyNumber], positions: &[usize], name: &str, source: &str) -> Result<Vec<PyNumber>, Refusal> {
    positions
        .iter()
        .map(|position| {
            values.get(*position).copied().ok_or_else(|| {
                Refusal::new(WINDOW_OFFSET_ERROR, format!("{source} has no row {position} of {name} in the profile."))
            })
        })
        .collect()
}

/// `UtspLpgConnector.minute_values_of`: one household's minutes in the occupancy's quantities.
///
/// # Errors
/// A `ValueError` for an inconsistency between a series' length and its values, which the reader's
/// own parsing makes impossible.
fn minute_values_of(minute_profile: &MinuteProfile) -> Result<MinuteValues, Refusal> {
    let activity = [&minute_profile.persons_at_high_activity, &minute_profile.persons_at_low_activity];
    let minutes_of_activity = activity[0].len().min(activity[1].len());
    let mut number_of_residents = vec![PyNumber::int(0); minutes_of_activity];
    let mut heating_by_residents = vec![PyNumber::float(0.0); minutes_of_activity];
    for (level, gain) in BODY_HEAT_PER_PERSON_IN_WATT.into_iter().enumerate() {
        let series =
            activity.get(level).ok_or_else(|| Refusal::value_error("A profile has no bodily-activity level."))?;
        for (minute, (number, heat)) in number_of_residents.iter_mut().zip(heating_by_residents.iter_mut()).enumerate()
        {
            let value = series.py_number_at(minute).ok_or_else(|| {
                Refusal::value_error(format!("A bodily-activity series ends before minute {minute}."))
            })?;
            *number = (*number).add(value);
            *heat = (*heat).add(value.multiplied_by_int(gain));
        }
    }
    let mut values = MinuteValues {
        number_of_residents,
        heating_by_residents,
        electricity_consumption: minute_profile.electricity_per_minute_in_kwh.in_watt(),
        water_consumption: minute_profile.warm_water_per_minute_in_liter.as_py_numbers(),
        inner_device_heat_gains: minute_profile.inner_device_heat_gains_per_minute_in_kwh.in_watt(),
    };
    values.normalize_kinds();
    values.truncate_to_shortest();
    Ok(values)
}

/// `OccupancySeries`: the five series of one household, one value per timestep.
///
/// The fields hold Python's int or float kind, because [`sum_occupancy_series`] adds them with Python
/// 3.11's `sum` from the int 0. [`OccupancySeries::as_f64_map`] gives a lone shipped profile's values
/// without that sum, as `build` leaves a predefined profile's series untouched.
#[derive(Debug, Clone)]
pub struct OccupancySeries {
    /// Electrical power, in W.
    electricity_consumption: Vec<PyNumber>,
    /// Devices' heat gains, in W.
    heating_by_devices: Vec<PyNumber>,
    /// Warm water, in l per timestep.
    water_consumption: Vec<PyNumber>,
    /// Residents' body heat, in W.
    heating_by_residents: Vec<PyNumber>,
    /// Residents at home, an int per timestep when the step is longer than a minute.
    number_of_residents: Vec<PyNumber>,
}

impl OccupancySeries {
    /// The five series as the component's attributes, by their Python names and as doubles.
    #[must_use]
    pub fn as_f64_map(&self) -> BTreeMap<String, Vec<f64>> {
        let to_doubles = |values: &[PyNumber]| values.iter().map(|value| value.to_f64()).collect::<Vec<f64>>();
        let mut series = BTreeMap::new();
        series.insert("electricity_consumption".to_string(), to_doubles(&self.electricity_consumption));
        series.insert("heating_by_devices".to_string(), to_doubles(&self.heating_by_devices));
        series.insert("water_consumption".to_string(), to_doubles(&self.water_consumption));
        series.insert("heating_by_residents".to_string(), to_doubles(&self.heating_by_residents));
        series.insert("number_of_residents".to_string(), to_doubles(&self.number_of_residents));
        series
    }
}

/// `value_dict` of `tests.rust_references.cache_readers.occupancy_series`, in its attribute order.
struct ValueDict {
    /// One household's series per entry, in the order the paths and households were read.
    electricity_consumption: Vec<Vec<PyNumber>>,
    /// One household's residents' body heat series.
    heating_by_residents: Vec<Vec<PyNumber>>,
    /// One household's warm-water series.
    water_consumption: Vec<Vec<PyNumber>>,
    /// One household's devices' heat series.
    heating_by_devices: Vec<Vec<PyNumber>>,
    /// One household's number-of-residents series.
    number_of_residents: Vec<Vec<PyNumber>>,
}

impl ValueDict {
    /// An occupancy with no households yet.
    fn new() -> Self {
        Self {
            electricity_consumption: Vec::new(),
            heating_by_residents: Vec::new(),
            water_consumption: Vec::new(),
            heating_by_devices: Vec::new(),
            number_of_residents: Vec::new(),
        }
    }

    /// Append one household's five series, as `build` does after `series_of_the_run`.
    fn push(&mut self, series: OccupancySeries) {
        self.electricity_consumption.push(series.electricity_consumption);
        self.heating_by_residents.push(series.heating_by_residents);
        self.water_consumption.push(series.water_consumption);
        self.heating_by_devices.push(series.heating_by_devices);
        self.number_of_residents.push(series.number_of_residents);
    }

    /// `get_result_lists_by_summing_over_value_dict`: every timestep's `sum` over the households.
    fn summed(self) -> BTreeMap<String, Vec<f64>> {
        let mut summed = BTreeMap::new();
        for name in OCCUPANCY_ATTRIBUTES {
            summed.insert(name.to_string(), Vec::new());
        }
        summed.insert("electricity_consumption".to_string(), sum_households(&self.electricity_consumption));
        summed.insert("heating_by_residents".to_string(), sum_households(&self.heating_by_residents));
        summed.insert("water_consumption".to_string(), sum_households(&self.water_consumption));
        summed.insert("heating_by_devices".to_string(), sum_households(&self.heating_by_devices));
        summed.insert("number_of_residents".to_string(), sum_households(&self.number_of_residents));
        summed
    }
}

/// `UtspLpgConnector.get_result_lists_by_summing_over_value_dict`: sum every timestep of the households.
///
/// The households arrive in the order Python's `build` read them: the profiles of every request, in the
/// requests' order. An empty list gives five empty series, as `zip(*value_dict[name])` gives no timesteps.
#[must_use]
pub fn sum_occupancy_series(series: Vec<OccupancySeries>) -> BTreeMap<String, Vec<f64>> {
    let mut value_dict = ValueDict::new();
    for household in series {
        value_dict.push(household);
    }
    value_dict.summed()
}

/// `[sum(x) for x in zip(*value_dict[name])]`: Python's `sum` from the int 0, per timestep.
fn sum_households(lists: &[Vec<PyNumber>]) -> Vec<f64> {
    let timesteps = lists.iter().map(Vec::len).min().unwrap_or(0);
    (0..timesteps)
        .map(|timestep| {
            let mut total = PyNumber::int(0);
            for household in lists {
                if let Some(value) = household.get(timestep) {
                    total = total.add(*value);
                }
            }
            total.to_f64()
        })
        .collect()
}

/// Apply one averaging operation to every `range(0, steps_desired_in_minutes, minutes_per_timestep)`.
fn per_step<F>(
    values: &[PyNumber],
    window_minutes: usize,
    minutes_per_timestep: usize,
    operation: F,
) -> Result<Vec<PyNumber>, Refusal>
where
    F: Fn(&[PyNumber]) -> Result<PyNumber, Refusal>,
{
    if minutes_per_timestep == 0 {
        return Err(Refusal::value_error("A timestep of 0 minutes cannot be sliced.".to_string()));
    }
    let mut result = Vec::new();
    let mut start = 0;
    while start < window_minutes {
        let end = start.saturating_add(minutes_per_timestep).min(window_minutes);
        let from = start.min(values.len());
        let to = end.min(values.len());
        let minutes = values.get(from..to).unwrap_or(&[]);
        result.push(operation(minutes)?);
        start = start.saturating_add(minutes_per_timestep);
    }
    Ok(result)
}

/// `sum(minutes) / minutes_per_timestep` for a power series.
fn averages(values: &[PyNumber], window_minutes: usize, minutes_per_timestep: i64) -> Result<Vec<PyNumber>, Refusal> {
    let step = usize::try_from(minutes_per_timestep).map_err(|_| {
        Refusal::value_error(format!("A timestep of {minutes_per_timestep} minutes is not a slice length."))
    })?;
    per_step(values, window_minutes, step, |minutes| python_sum(minutes).divided_by_int(minutes_per_timestep))
}

/// `sum(minutes)` for the warm water, which is a volume and is not averaged.
fn sums(values: &[PyNumber], window_minutes: usize, minutes_per_timestep: i64) -> Result<Vec<PyNumber>, Refusal> {
    let step = usize::try_from(minutes_per_timestep).map_err(|_| {
        Refusal::value_error(format!("A timestep of {minutes_per_timestep} minutes is not a slice length."))
    })?;
    per_step(values, window_minutes, step, |minutes| Ok(python_sum(minutes)))
}

/// `int(sum(minutes) / minutes_per_timestep)` for the number of residents.
fn integer_means(
    values: &[PyNumber],
    window_minutes: usize,
    minutes_per_timestep: i64,
) -> Result<Vec<PyNumber>, Refusal> {
    let step = usize::try_from(minutes_per_timestep).map_err(|_| {
        Refusal::value_error(format!("A timestep of {minutes_per_timestep} minutes is not a slice length."))
    })?;
    per_step(values, window_minutes, step, |minutes| {
        python_sum(minutes).divided_by_int(minutes_per_timestep)?.int_of_float("the number of residents")
    })
}

/// The run's window and timestep, parsed once from the arguments all households share.
#[derive(Debug, Clone)]
pub struct Run {
    /// `start_date`, read in standard time without a time zone.
    start: NaiveTimestamp,
    /// `datetime.isoformat()`'s text of `start_date`, for `WindowOffset.resolve`'s refusals.
    start_text: String,
    /// Whether `start_date` carries a time zone, which `WindowOffset.resolve` refuses.
    start_has_time_zone: bool,
    /// `int(start_date.year)`, the year the profile's first label is laid onto.
    year: i128,
    /// `(end_date - start_date).days`.
    days: i64,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
}

/// `series_of_the_run`'s derived lengths of the run.
struct SeriesParameters {
    /// `int(seconds_per_timestep / 60)`.
    minutes_per_timestep: i64,
    /// `int(days * 24 * (3600 / seconds_per_timestep)) * minutes_per_timestep`, the window in minutes.
    window_minutes: usize,
}

impl Run {
    /// Read `start_date` and `end_date` from their `datetime.isoformat()` text.
    ///
    /// # Errors
    /// A `ValueError` naming a text that is not a standard-time date and time; a `TypeError` when the
    /// end carries a time zone, as Python cannot subtract it from a naive start.
    pub fn new(window_start: &str, window_end: &str, seconds_per_timestep: i64) -> Result<Self, Refusal> {
        let start_time = parse_time(window_start).map_err(|reason| {
            Refusal::value_error(format!(
                "The run's start_date {window_start:?} cannot be read as a datetime: {reason}."
            ))
        })?;
        let end_time = parse_time(window_end).map_err(|reason| {
            Refusal::value_error(format!("The run's end_date {window_end:?} cannot be read as a datetime: {reason}."))
        })?;
        if end_time.has_time_zone {
            return Err(Refusal::new("TypeError", format!("The run's end_date {window_end:?} carries a time zone.")));
        }
        let days = start_time.instant.days_until(end_time.instant);
        let days = i64::try_from(days)
            .map_err(|_| Refusal::value_error("The run's span is too long for a Python datetime."))?;
        Ok(Self {
            start: start_time.instant,
            start_text: window_start.to_string(),
            start_has_time_zone: start_time.has_time_zone,
            year: start_time.instant.year(),
            days,
            seconds_per_timestep,
        })
    }

    /// `WindowOffset.resolve`'s window of minutes, at the profile's one-minute resolution.
    fn window(&self, window_minutes: usize) -> Window {
        Window {
            start: self.start,
            start_text: self.start_text.clone(),
            start_has_time_zone: self.start_has_time_zone,
            timesteps: window_minutes,
            seconds_per_timestep: SECONDS_PER_MINUTE,
        }
    }

    /// `series_of_the_run`'s step check and its three lengths, in Python's arithmetic order.
    ///
    /// # Errors
    /// A `ValueError` for a step that is not a whole number of minutes or for an out-of-range int;
    /// a `ZeroDivisionError` for a zero step; a `WindowOffsetError` for a window of negative length.
    fn series_parameters(&self) -> Result<SeriesParameters, Refusal> {
        if self.seconds_per_timestep.rem_euclid(SECONDS_PER_MINUTE) != 0 {
            return Err(Refusal::value_error(format!(
                "The LoadProfileGenerator profile of {COMPONENT_NAME} has one value per minute, so the run's timestep must be a whole multiple of a minute; {} s is not.",
                self.seconds_per_timestep
            )));
        }
        let minutes_per_timestep = python_int(
            self.seconds_per_timestep as f64 / SECONDS_PER_MINUTE_AS_FLOAT,
            "the run's minutes per timestep",
        )?;
        if self.seconds_per_timestep == 0 {
            return Err(Refusal::new(ZERO_DIVISION_ERROR, "The run's timestep is 0 s, so 3600 / 0 cannot be divided."));
        }
        let hours = self
            .days
            .checked_mul(HOURS_PER_DAY)
            .ok_or_else(|| Refusal::value_error("The run's whole days do not fit in Python's int arithmetic."))?;
        let steps_float = (hours as f64) * (SECONDS_PER_HOUR / (self.seconds_per_timestep as f64));
        let steps = python_int(steps_float, "the run's number of timesteps")?;
        let window_minutes = steps.checked_mul(minutes_per_timestep).ok_or_else(|| {
            Refusal::new(WINDOW_OFFSET_ERROR, "The run's window in minutes is too long to read.".to_string())
        })?;
        if window_minutes < 0 {
            return Err(Refusal::new(
                WINDOW_OFFSET_ERROR,
                format!("{} asks for a window of {window_minutes} minutes.", source_text()),
            ));
        }
        let window_minutes = usize::try_from(window_minutes)
            .map_err(|_| Refusal::new(WINDOW_OFFSET_ERROR, "The run's window is too long to read.".to_string()))?;
        Ok(SeriesParameters { minutes_per_timestep, window_minutes })
    }
}

/// The `source` of `LpgLocalTime.window_in_standard_time`, as `series_of_the_run` builds it.
fn source_text() -> String {
    format!("The LoadProfileGenerator profile of {COMPONENT_NAME} ({DATA_ACQUISITION_MODE})")
}

/// `UtspLpgConnector.series_of_the_run`: one household's minutes on the run's clock and timestep.
///
/// # Errors
/// A `ValueError` for a step that is not a whole number of minutes or a NaN mean of the number of
/// residents; a `WindowOffsetError` for a window the profile cannot serve.
pub fn series_of_the_run(run: &Run, minute_profile: &MinuteProfile) -> Result<OccupancySeries, Refusal> {
    let parameters = run.series_parameters()?;
    let minute_values = minute_values_of(minute_profile)?;
    let first_label = first_label_in_year(&minute_profile.start_time, run.year)?;
    let window = run.window(parameters.window_minutes);
    let source = source_text();
    let positions =
        window_in_standard_time(minute_values.len(), first_label, &window, parameters.window_minutes, &source)?;
    let initial_data = minute_values.window_of(&positions, &source)?;

    let mut electricity_consumption = initial_data.electricity_consumption;
    let mut heating_by_residents = initial_data.heating_by_residents;
    let mut number_of_residents = initial_data.number_of_residents;
    let mut water_consumption = initial_data.water_consumption;
    let mut heating_by_devices = initial_data.inner_device_heat_gains;
    if parameters.minutes_per_timestep > 1 {
        electricity_consumption =
            averages(&electricity_consumption, parameters.window_minutes, parameters.minutes_per_timestep)?;
        heating_by_devices = averages(&heating_by_devices, parameters.window_minutes, parameters.minutes_per_timestep)?;
        water_consumption = sums(&water_consumption, parameters.window_minutes, parameters.minutes_per_timestep)?;
        heating_by_residents =
            averages(&heating_by_residents, parameters.window_minutes, parameters.minutes_per_timestep)?;
        number_of_residents =
            integer_means(&number_of_residents, parameters.window_minutes, parameters.minutes_per_timestep)?;
    }
    Ok(OccupancySeries {
        electricity_consumption,
        heating_by_devices,
        water_consumption,
        heating_by_residents,
        number_of_residents,
    })
}

/// `tests.rust_references.cache_readers.occupancy_series`: the occupancy's five series per timestep,
/// summed over the households of every entry, by the component's attributes.
///
/// Every entry is read as `read_cached_minute_profiles` reads it, and every household becomes the run's
/// series in the order of the paths. No paths (or only empty entries) give five empty series, as
/// `zip(*value_dict[name])` gives no timesteps.
///
/// # Errors
/// A `ValueError` for an unreadable or non-JSON file, a step that is not a whole number of minutes or
/// a NaN mean of the number of residents; a `TypeError` naming a household's fields; a
/// `WindowOffsetError` for a window a profile cannot serve.
pub fn occupancy_series(
    paths: &[String],
    window_start: &str,
    window_end: &str,
    seconds_per_timestep: i64,
) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    let mut series = Vec::new();
    let mut run: Option<Run> = None;
    for path in paths {
        for minute_profile in read_cached_minute_profiles(path)? {
            if run.is_none() {
                run = Some(Run::new(window_start, window_end, seconds_per_timestep)?);
            }
            let Some(current_run) = run.as_ref() else {
                return Err(Refusal::value_error("The run's window could not be read."));
            };
            series.push(series_of_the_run(current_run, &minute_profile)?);
        }
    }
    Ok(sum_occupancy_series(series))
}

/// The occupancy's five summed series from minute profiles that a caller has already read.
///
/// A whole component reads validated cache entries through [`occupancy_series`]; this entry point lets a
/// caller that has its own source of [`MinuteProfile`] values use the same window, clock and summation.
///
/// # Errors
/// A `ValueError` for a step that is not a whole number of minutes or a NaN mean of the number of
/// residents; a `WindowOffsetError` for a window a profile cannot serve.
pub fn occupancy_series_from_profiles(
    profiles: &[MinuteProfile],
    window_start: &str,
    window_end: &str,
    seconds_per_timestep: i64,
) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    let mut series = Vec::with_capacity(profiles.len());
    let mut run: Option<Run> = None;
    for profile in profiles {
        if run.is_none() {
            run = Some(Run::new(window_start, window_end, seconds_per_timestep)?);
        }
        let Some(current_run) = run.as_ref() else {
            return Err(Refusal::value_error("The run's window could not be read."));
        };
        series.push(series_of_the_run(current_run, profile)?);
    }
    Ok(sum_occupancy_series(series))
}

/// `tests/rust_references/cache_keys.py::lpg_minute_profile_key`: an occupancy's legacy key material and digest.
///
/// `UtspLpgConnector.minute_profile_key_material` puts the key view's `to_json` first, then what the
/// entry holds, its version and the calendar year the LoadProfileGenerator is asked for;
/// `CacheEntryMetadata.hash_of` names the entry's file. The view arrives as JSON text with its keys in
/// the dataclass's order, as `UtspLpgConnectorConfig.cache_key_view().to_json()` writes them.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the module was built without one, for a view
/// that is not exactly one JSON value, or for a year Python's `datetime.date` cannot name.
pub fn lpg_minute_profile_key(view_text: &str, year: i64) -> Result<(String, String), Refusal> {
    producer_manifest::manifest()?;
    minute_profile_key_material(view_text, year)
}

/// `UtspLpgConnector.minute_profile_key_material` and the digest of `CacheEntryMetadata.hash_of`.
fn minute_profile_key_material(view_text: &str, year: i64) -> Result<(String, String), Refusal> {
    let legacy_json = legacy_json_text(view_text)?;
    let (first_day, last_day) = lpg_request_days(year)?;
    let material = format!(
        "{legacy_json}:{MINUTE_PROFILE_CACHE_CONTENT}:version={MINUTE_PROFILE_CACHE_VERSION}:lpg_request={first_day}..{last_day}"
    );
    let digest = hash_of(&material);
    Ok((material, digest))
}

/// `UtspLpgConnector.lpg_request_days`: 1 January of the run's year through 1 January of the next.
///
/// `datetime.date(...).strftime(cls.LPG_DATE_FORMAT)` does not zero-pad a year below 1000; a year
/// without a valid following 1 January is refused, as Python's `datetime.date` would be.
fn lpg_request_days(year: i64) -> Result<(String, String), Refusal> {
    let next_year = year.checked_add(1).ok_or_else(|| year_refusal(year))?;
    if year < PYTHON_MIN_YEAR || next_year > PYTHON_MAX_YEAR {
        return Err(year_refusal(year));
    }
    Ok((format!("{year}-01-01"), format!("{next_year}-01-01")))
}

/// The `ValueError` of a year outside Python's `datetime.date` calendar.
fn year_refusal(year: i64) -> Refusal {
    Refusal::value_error(format!(
        "The run's year {year} is not a Python calendar year whose next 1 January can be requested."
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_files::{remove, write};

    /// One cache entry of one household, with the same text for each of its five series.
    fn entry_of(numbers: &str) -> String {
        format!(
            "[{{\"start_time\": \"2021-01-01T00:00:00\", \"persons_at_high_activity\": [{numbers}], \
             \"persons_at_low_activity\": [{numbers}], \"electricity_per_minute_in_kwh\": [{numbers}], \
             \"warm_water_per_minute_in_liter\": [{numbers}], \"inner_device_heat_gains_per_minute_in_kwh\": [{numbers}], \
             \"flexibility\": {{}}, \"car_states\": [], \"car_locations\": [], \"driving_distances\": []}}]"
        )
    }

    /// Repeat one JSON number `minutes` times, as a test profile's series.
    fn repeated(value: &str, minutes: usize) -> String {
        vec![value; minutes].join(", ")
    }

    /// A step of 90 s is a `ValueError` before the household's minutes are computed.
    #[test]
    fn a_step_that_is_not_whole_minutes_is_a_value_error() {
        let path = write("occupancy_step.cache", &entry_of("1.0"));
        let refusal = occupancy_series(std::slice::from_ref(&path), "2021-01-01T00:00:00", "2021-01-02T00:00:00", 90)
            .expect_err("90 s is not a whole number of minutes");
        remove(&path);
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("90 s"), "{}", refusal.message);
    }

    /// A NaN mean of the number of residents is Python's `ValueError` from `int(float("nan"))`.
    #[test]
    fn a_nan_mean_of_residents_is_a_value_error() {
        let mut low = vec!["0.0"; 1440];
        low[100] = "NaN";
        let numbers = repeated("0.0", 1440);
        let entry = format!(
            "[{{\"start_time\": \"2021-01-01T00:00:00\", \"persons_at_high_activity\": [{numbers}], \
             \"persons_at_low_activity\": [{}], \"electricity_per_minute_in_kwh\": [{numbers}], \
             \"warm_water_per_minute_in_liter\": [{numbers}], \"inner_device_heat_gains_per_minute_in_kwh\": [{numbers}], \
             \"flexibility\": {{}}, \"car_states\": [], \"car_locations\": [], \"driving_distances\": []}}]",
            low.join(", ")
        );
        let path = write("occupancy_nan_mean.cache", &entry);
        let refusal = occupancy_series(std::slice::from_ref(&path), "2021-01-01T00:00:00", "2021-01-02T00:00:00", 900)
            .expect_err("a NaN mean cannot be an int");
        remove(&path);
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("NaN"), "{}", refusal.message);
    }

    /// JSON ints stay Python ints through the persons' sums and the `int64` electricity multiplication.
    #[test]
    fn an_int_field_reads_as_its_value() {
        let path = write("occupancy_ints.cache", &entry_of("2, 1"));
        let households = read_cached_minute_profiles(&path).expect("the entry parses");
        remove(&path);
        let values = minute_values_of(&households[0]).expect("the minutes compute");
        assert_eq!(values.number_of_residents, vec![PyNumber::int(4), PyNumber::int(2)]);
        assert_eq!(values.heating_by_residents, vec![PyNumber::float(500.0), PyNumber::float(250.0)]);
        assert_eq!(values.electricity_consumption, vec![PyNumber::int(120_000), PyNumber::int(60_000)]);
        assert_eq!(values.water_consumption, vec![PyNumber::int(2), PyNumber::int(1)]);
    }

    /// Python's `sum` starts from the int 0, so a lone `-0.0` becomes `0.0`.
    #[test]
    fn a_household_sum_starts_from_the_int_zero() {
        let summed = sum_households(&[vec![PyNumber::float(-0.0)]]);
        assert_eq!(summed[0].to_bits(), 0.0f64.to_bits());
    }

    /// No paths read no households and give five empty series, without checking the run's step.
    #[test]
    fn no_paths_give_five_empty_series() {
        let series = occupancy_series(&[], "not a date", "not a date", 90).expect("there is no household to read");
        assert_eq!(series.len(), OCCUPANCY_ATTRIBUTES.len());
        for name in OCCUPANCY_ATTRIBUTES {
            assert!(series[name].is_empty(), "{name} is empty");
        }
    }
}

#[cfg(test)]
mod key_tests {
    //! `UtspLpgConnector.minute_profile_key_material`, checked against Python for three run years.

    use super::*;

    /// The key view a Python run writes, re-indented as the harness gives it to the Rust module.
    const VIEW: &str = "{\n  \"name\": \"UTSPConnector\",\n  \"guid\": \"\"\n}";

    /// The material is the `to_json` view, the content, version and whole calendar year; its digest names the entry.
    #[test]
    fn an_occupancy_key_follows_the_run_year() {
        let cases: [(i64, &str); 3] = [
            (2019, "9d7e160c120e524fec655bacc2ed03b02a4c6f0b478e0777770886a16a2953f2"),
            (2021, "f9b7ded53fb85c5a5b61806d444d200fb84e981510b8b77bf38ddd4c8b548733"),
            (2024, "40aac908ab3727b5b0d1e9f3ff56c00bf514d0b5bbfadaf0f0f1c43cce9f5877"),
        ];
        for (year, digest) in cases {
            let (material, found) = minute_profile_key_material(VIEW, year).expect("the view and year are valid");
            assert_eq!(
                material,
                format!(
                    "{{\"name\": \"UTSPConnector\", \"guid\": \"\"}}:lpg_minute_profiles:version=2:lpg_request={year}-01-01..{}-01-01",
                    year + 1
                )
            );
            assert_eq!(found, digest);
        }
    }

    /// A year whose next 1 January is outside `datetime.date` is a `ValueError` naming the year.
    #[test]
    fn a_year_outside_python_calendar_is_refused() {
        for year in [0, 9999, i64::MAX] {
            let refusal = minute_profile_key_material(VIEW, year).expect_err("Python cannot name the next year");
            assert_eq!(refusal.class_name, "ValueError");
            assert!(refusal.message.contains(&year.to_string()), "{}", refusal.message);
        }
    }

    /// A key view that is not exactly one JSON value is a `ValueError` before a digest is computed.
    #[test]
    fn a_key_view_without_one_json_value_is_refused() {
        for view in ["{", "{} x"] {
            let refusal = minute_profile_key_material(view, 2021).expect_err("the view is not one JSON value");
            assert_eq!(refusal.class_name, "ValueError", "{view}");
            assert!(refusal.message.contains("not one value"), "{}", refusal.message);
        }
    }
}
