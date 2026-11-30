//! `json.load` and `LpgMinuteProfile(**household)` of `UtspLpgConnector.read_cached_minute_profiles`.
//!
//! Python writes one cache entry as `json.dump([vars(profile) for profile in profiles], file)`: a list of
//! households, each with exactly the ten fields of `LpgMinuteProfile`. This reader keeps the start and the five
//! series and skips the four car and flexibility values without building a JSON tree. Python's `json` writes an
//! int as an int, a float in its shortest round-trip form and a non-finite float as the bare token `NaN`,
//! `Infinity` or `-Infinity`; Rust's `str::parse::<f64>` is correctly rounded, so every kept number has the bits
//! Python's `float()` gives, and `-0.0` keeps its sign. A skipped value is still checked as JSON, including
//! those bare tokens in the large car and flexibility objects.

use std::array;

use hisim_component::Refusal;

use crate::loadprofilegenerator_utsp_connector::PyNumber;

/// The ten fields of `LpgMinuteProfile`, in the order its dataclass declares them.
const FIELD_NAMES: [&str; 10] = [
    "start_time",
    "persons_at_high_activity",
    "persons_at_low_activity",
    "electricity_per_minute_in_kwh",
    "warm_water_per_minute_in_liter",
    "inner_device_heat_gains_per_minute_in_kwh",
    "flexibility",
    "car_states",
    "car_locations",
    "driving_distances",
];
/// The four fields of the car and flexibility data, which the occupancy reader skips.
const IGNORED_FIELDS: [&str; 4] = ["flexibility", "car_states", "car_locations", "driving_distances"];
/// The Python exception class `LpgMinuteProfile(**household)` raises for another set of fields.
const TYPE_ERROR: &str = "TypeError";
/// The largest nesting of a skipped car or flexibility value; a deeper one is refused, not recursed into.
const MAX_NESTING: usize = 64;

/// One household of an occupancy's cache entry or shipped result files, with the five series the occupancy reads.
///
/// The four car and flexibility fields of Python's `LpgMinuteProfile` are not needed for the five run series;
/// [`read_cached_minute_profiles`] still checks them as JSON before it skips them.
#[derive(Debug)]
pub struct MinuteProfile {
    /// The first wall-clock minute, ISO 8601 without a time zone.
    pub(crate) start_time: String,
    /// The residents at a high activity level per minute.
    pub(crate) persons_at_high_activity: NumberSeries,
    /// The residents at a low activity level per minute.
    pub(crate) persons_at_low_activity: NumberSeries,
    /// The household's electricity per minute, in kWh.
    pub(crate) electricity_per_minute_in_kwh: NumberSeries,
    /// The household's warm-water draw per minute, in l.
    pub(crate) warm_water_per_minute_in_liter: NumberSeries,
    /// The devices' heat gains per minute, in kWh.
    pub(crate) inner_device_heat_gains_per_minute_in_kwh: NumberSeries,
}

/// One of a household's five series, in the one dtype `pandas.Series` gives the whole list.
///
/// The dtype matters: Python's `sum` starts from the int 0 and an `int64` column's multiplication by
/// 1000 and 60 wraps at 64 bits, while a `float64` column's does not.
#[derive(Debug)]
pub enum NumberSeries {
    /// An `int64` series: every number is an int that fits an `i64`, and Python keeps it as an int.
    Integers(Vec<i64>),
    /// A `float64` series: at least one number is a float, `NaN`, an infinity or `null`.
    Floats(Vec<f64>),
}

impl MinuteProfile {
    /// `LpgMinuteProfile`'s six fields the occupancy's five run series read, in the dataclass's order.
    #[must_use]
    pub fn new(
        start_time: String,
        persons_at_high_activity: NumberSeries,
        persons_at_low_activity: NumberSeries,
        electricity_per_minute_in_kwh: NumberSeries,
        warm_water_per_minute_in_liter: NumberSeries,
        inner_device_heat_gains_per_minute_in_kwh: NumberSeries,
    ) -> Self {
        Self {
            start_time,
            persons_at_high_activity,
            persons_at_low_activity,
            electricity_per_minute_in_kwh,
            warm_water_per_minute_in_liter,
            inner_device_heat_gains_per_minute_in_kwh,
        }
    }
}

impl NumberSeries {
    /// `len(values)`: how many minutes the profile holds in this series.
    pub(crate) fn len(&self) -> usize {
        match self {
            Self::Integers(values) => values.len(),
            Self::Floats(values) => values.len(),
        }
    }

    /// One value of the series, as Python's `int` or `float`, or `None` past its end.
    pub(crate) fn py_number_at(&self, minute: usize) -> Option<PyNumber> {
        match self {
            Self::Integers(values) => values.get(minute).copied().map(PyNumber::int),
            Self::Floats(values) => values.get(minute).copied().map(PyNumber::float),
        }
    }
}

/// JSON number of one minute, before a series decides its one pandas dtype.
#[derive(Debug, Clone, Copy)]
pub(crate) enum NumberValue {
    /// A JSON int Python's `json.load` holds as an `int`.
    Integer(i64),
    /// A JSON float, a bare non-finite token or `null`, held as a Python `float` or NaN.
    Float(f64),
}

/// The fields of one household as they are read, so a duplicate key overwrites as Python's dict does.
struct ProfileFields {
    /// `start_time`, once read.
    start_time: Option<String>,
    /// The five minute series, in `LpgMinuteProfile`'s order after `start_time`.
    series: [Option<NumberSeries>; 5],
    /// Whether each of the ten dataclass fields has been read.
    present: [bool; 10],
}

impl ProfileFields {
    /// An empty household, whose fields the object's keys fill.
    fn new() -> Self {
        Self { start_time: None, series: array::from_fn(|_| None), present: [false; 10] }
    }

    /// `LpgMinuteProfile(**household)`: refuse a missing field, then build the household.
    ///
    /// # Errors
    /// A `TypeError` naming the first missing field of the dataclass.
    fn build(self, path: &str) -> Result<MinuteProfile, Refusal> {
        for (position, name) in FIELD_NAMES.iter().enumerate() {
            if !self.present[position] {
                return Err(type_error(path, name, "is missing from the household"));
            }
        }
        let [high, low, electricity, water, devices] = self.series;
        Ok(MinuteProfile {
            start_time: self.start_time.ok_or_else(|| type_error(path, FIELD_NAMES[0], "is not a string"))?,
            persons_at_high_activity: high.ok_or_else(|| type_error(path, FIELD_NAMES[1], "is not a list"))?,
            persons_at_low_activity: low.ok_or_else(|| type_error(path, FIELD_NAMES[2], "is not a list"))?,
            electricity_per_minute_in_kwh: electricity
                .ok_or_else(|| type_error(path, FIELD_NAMES[3], "is not a list"))?,
            warm_water_per_minute_in_liter: water.ok_or_else(|| type_error(path, FIELD_NAMES[4], "is not a list"))?,
            inner_device_heat_gains_per_minute_in_kwh: devices
                .ok_or_else(|| type_error(path, FIELD_NAMES[5], "is not a list"))?,
        })
    }
}

/// A series under construction: ints until the first float makes pandas give the whole column dtype `float64`.
pub(crate) struct NumberSeriesBuilder {
    /// The ints read so far, while the column is still an `int64` series.
    integers: Vec<i64>,
    /// The floats read after the column became a `float64` series.
    floats: Vec<f64>,
    /// Whether the column is still an `int64` series.
    all_integers: bool,
}

impl NumberSeriesBuilder {
    /// A series with no minutes yet, as Python's empty list becomes an `int64` series.
    pub(crate) fn new() -> Self {
        Self { integers: Vec::new(), floats: Vec::new(), all_integers: true }
    }

    /// Append one JSON number or CSV field in the list's order.
    pub(crate) fn push(&mut self, value: NumberValue) {
        match value {
            NumberValue::Integer(number) if self.all_integers => self.integers.push(number),
            NumberValue::Integer(number) => self.floats.push(number as f64),
            NumberValue::Float(number) => {
                self.promote();
                self.floats.push(number);
            }
        }
    }

    /// Turn the ints read so far into floats, as `pandas.Series` does when one value is a float.
    fn promote(&mut self) {
        if self.all_integers {
            self.floats.extend(self.integers.iter().map(|number| *number as f64));
            self.integers = Vec::new();
            self.all_integers = false;
        }
    }

    /// The finished series, in the one dtype its values gave it.
    pub(crate) fn finish(self) -> NumberSeries {
        if self.all_integers {
            NumberSeries::Integers(self.integers)
        } else {
            NumberSeries::Floats(self.floats)
        }
    }
}

/// `UtspLpgConnector.read_cached_minute_profiles`: read one JSON list of households from a cache entry.
///
/// # Errors
/// A `ValueError` naming the file when it cannot be read, is not UTF-8 or is not JSON; a `TypeError`
/// naming a field when a household's fields are not those of `LpgMinuteProfile` or hold another kind.
pub(crate) fn read_cached_minute_profiles(path: &str) -> Result<Vec<MinuteProfile>, Refusal> {
    let bytes = std::fs::read(path)
        .map_err(|error| Refusal::value_error(format!("The occupancy cache entry {path} cannot be read: {error}.")))?;
    let text = std::str::from_utf8(&bytes).map_err(|error| {
        Refusal::value_error(format!("The occupancy cache entry {path} is not UTF-8 JSON: {error}."))
    })?;
    Parser::new(path, text.as_bytes()).parse_entry()
}

/// `json.load` of one shipped bodily-activity file: its `StartTime` and its `Values` minute series.
///
/// `UtspLpgConnector.read_minute_profile` reads the two activity files before the three sum-profile CSVs.
/// The file's other keys (the name and the time resolution) are checked as JSON but read no further.
///
/// # Errors
/// A `ValueError` naming the file when it cannot be read, is not UTF-8 or is not JSON; a `TypeError`
/// when `StartTime` or `Values` is missing or has another kind.
pub(crate) fn read_activity_profile(path: &str) -> Result<(String, NumberSeries), Refusal> {
    let bytes = std::fs::read(path).map_err(|error| {
        Refusal::value_error(format!("The occupancy activity file {path} cannot be read: {error}."))
    })?;
    let text = std::str::from_utf8(&bytes).map_err(|error| {
        Refusal::value_error(format!("The occupancy activity file {path} is not UTF-8 JSON: {error}."))
    })?;
    Parser::new_activity(path, text.as_bytes()).parse_activity()
}

/// A byte reader of one entry or activity file, naming the file and the byte in every JSON refusal.
struct Parser<'a> {
    /// The file, for the refusals.
    path: &'a str,
    /// What kind of file this is, for the refusals.
    label: &'a str,
    /// The UTF-8 JSON text, as bytes so the large skipped values do not have to be decoded.
    bytes: &'a [u8],
    /// The next byte to read.
    position: usize,
}

impl<'a> Parser<'a> {
    /// A reader at the first byte of one cache entry's text.
    fn new(path: &'a str, bytes: &'a [u8]) -> Self {
        Self { path, label: "occupancy cache entry", bytes, position: 0 }
    }

    /// A reader at the first byte of one shipped activity file's text.
    fn new_activity(path: &'a str, bytes: &'a [u8]) -> Self {
        Self { path, label: "occupancy activity file", bytes, position: 0 }
    }

    /// `json.load`: one list of households and nothing else after its closing bracket.
    ///
    /// # Errors
    /// A `ValueError` for JSON that is not such a list; a `TypeError` for a household's fields.
    fn parse_entry(&mut self) -> Result<Vec<MinuteProfile>, Refusal> {
        self.expect_byte(b'[')?;
        let mut households = Vec::new();
        self.skip_whitespace();
        if self.peek() == Some(b']') {
            self.position += 1;
        } else {
            loop {
                households.push(self.parse_household()?);
                self.skip_whitespace();
                match self.peek() {
                    Some(b',') => self.position += 1,
                    Some(b']') => {
                        self.position += 1;
                        break;
                    }
                    _ => return Err(self.error("expected a comma or the end of the list of households")),
                }
            }
        }
        self.skip_whitespace();
        if self.position != self.bytes.len() {
            return Err(self.error("extra data after the list of households"));
        }
        Ok(households)
    }

    /// `json.load` of one activity file: an object whose `StartTime` is a string and `Values` a minute series.
    ///
    /// Python's dict keeps the last value of a duplicate key, so this reader overwrites rather than refusing.
    ///
    /// # Errors
    /// A `ValueError` for invalid JSON; a `TypeError` naming a missing field or one of another kind.
    fn parse_activity(&mut self) -> Result<(String, NumberSeries), Refusal> {
        self.expect_byte(b'{')?;
        let mut start_time = None;
        let mut values = None;
        self.skip_whitespace();
        if self.peek() == Some(b'}') {
            self.position += 1;
        } else {
            loop {
                self.skip_whitespace();
                let key = self.parse_string()?;
                self.expect_byte(b':')?;
                match key.as_str() {
                    "StartTime" => {
                        self.skip_whitespace();
                        if self.peek() != Some(b'"') {
                            self.skip_value(0)?;
                            return Err(type_error(self.path, &key, "is not a string"));
                        }
                        start_time = Some(self.parse_string()?);
                    }
                    "Values" => values = Some(self.parse_series(&key)?),
                    _ => self.skip_value(0)?,
                }
                self.skip_whitespace();
                match self.peek() {
                    Some(b',') => self.position += 1,
                    Some(b'}') => {
                        self.position += 1;
                        break;
                    }
                    _ => return Err(self.error("expected a comma or the end of the activity file")),
                }
            }
        }
        self.skip_whitespace();
        if self.position != self.bytes.len() {
            return Err(self.error("extra data after the activity file"));
        }
        let start =
            start_time.ok_or_else(|| type_error(self.path, "StartTime", "is missing from the activity file"))?;
        let values = values.ok_or_else(|| type_error(self.path, "Values", "is missing from the activity file"))?;
        Ok((start, values))
    }

    /// `LpgMinuteProfile(**household)`: one object with exactly the dataclass's ten fields.
    ///
    /// # Errors
    /// A `ValueError` for invalid JSON or a `TypeError` naming a field that is missing or unknown.
    fn parse_household(&mut self) -> Result<MinuteProfile, Refusal> {
        self.expect_byte(b'{')?;
        let mut fields = ProfileFields::new();
        self.skip_whitespace();
        if self.peek() != Some(b'}') {
            loop {
                self.skip_whitespace();
                let key = self.parse_string()?;
                self.expect_byte(b':')?;
                let Some(position) = FIELD_NAMES.iter().position(|name| *name == key) else {
                    self.skip_value(0)?;
                    return Err(type_error(self.path, &key, "is not a field of LpgMinuteProfile"));
                };
                self.parse_field_value(&key, &mut fields)?;
                fields.present[position] = true;
                self.skip_whitespace();
                match self.peek() {
                    Some(b',') => self.position += 1,
                    Some(b'}') => {
                        self.position += 1;
                        break;
                    }
                    _ => return Err(self.error("expected a comma or the end of a household")),
                }
            }
        } else {
            self.position += 1;
        }
        fields.build(self.path)
    }

    /// Read one known field, or skip the car and flexibility values the five series do not use.
    ///
    /// # Errors
    /// A `TypeError` naming the field when its value is not of the kind the component reads.
    fn parse_field_value(&mut self, field: &str, fields: &mut ProfileFields) -> Result<(), Refusal> {
        self.skip_whitespace();
        match field {
            "start_time" => {
                if self.peek() != Some(b'"') {
                    self.skip_value(0)?;
                    return Err(type_error(self.path, field, "is not a string"));
                }
                fields.start_time = Some(self.parse_string()?);
            }
            "persons_at_high_activity" => fields.series[0] = Some(self.parse_series(field)?),
            "persons_at_low_activity" => fields.series[1] = Some(self.parse_series(field)?),
            "electricity_per_minute_in_kwh" => fields.series[2] = Some(self.parse_series(field)?),
            "warm_water_per_minute_in_liter" => fields.series[3] = Some(self.parse_series(field)?),
            "inner_device_heat_gains_per_minute_in_kwh" => fields.series[4] = Some(self.parse_series(field)?),
            ignored if IGNORED_FIELDS.contains(&ignored) => self.skip_value(0)?,
            _ => return Err(type_error(self.path, field, "is not a field of LpgMinuteProfile")),
        }
        Ok(())
    }

    /// Read one list of numbers, giving the whole list one pandas dtype.
    ///
    /// # Errors
    /// A `ValueError` for invalid JSON or a `TypeError` naming a field whose element is not a number.
    fn parse_series(&mut self, field: &str) -> Result<NumberSeries, Refusal> {
        self.expect_byte(b'[')?;
        let mut builder = NumberSeriesBuilder::new();
        self.skip_whitespace();
        if self.peek() == Some(b']') {
            self.position += 1;
            return Ok(builder.finish());
        }
        loop {
            builder.push(self.parse_series_value(field)?);
            self.skip_whitespace();
            match self.peek() {
                Some(b',') => self.position += 1,
                Some(b']') => {
                    self.position += 1;
                    return Ok(builder.finish());
                }
                _ => return Err(self.error("expected a comma or the end of a minute series")),
            }
        }
    }

    /// Read one minute: a JSON number, a bare Python non-finite token, `null` or a bool.
    ///
    /// # Errors
    /// A `ValueError` for invalid JSON or a `TypeError` naming the field for another kind of value.
    fn parse_series_value(&mut self, field: &str) -> Result<NumberValue, Refusal> {
        self.skip_whitespace();
        match self.peek() {
            Some(b'N') => {
                self.expect_literal(b"NaN")?;
                Ok(NumberValue::Float(f64::NAN))
            }
            Some(b'I') => {
                self.expect_literal(b"Infinity")?;
                Ok(NumberValue::Float(f64::INFINITY))
            }
            Some(b'-') if self.starts_with(b"-Infinity") => {
                self.expect_literal(b"-Infinity")?;
                Ok(NumberValue::Float(f64::NEG_INFINITY))
            }
            Some(b'n') => {
                self.expect_literal(b"null")?;
                Ok(NumberValue::Float(f64::NAN))
            }
            Some(b't') => {
                self.expect_literal(b"true")?;
                Ok(NumberValue::Integer(1))
            }
            Some(b'f') => {
                self.expect_literal(b"false")?;
                Ok(NumberValue::Integer(0))
            }
            Some(b'-' | b'0'..=b'9') => self.parse_number(),
            Some(b'"') => {
                self.skip_string()?;
                Err(type_error(self.path, field, "holds a string where the component reads a number"))
            }
            Some(b'{' | b'[') => {
                self.skip_value(0)?;
                Err(type_error(self.path, field, "holds an object or list where the component reads a number"))
            }
            _ => Err(self.error("expected a number in a minute series")),
        }
    }

    /// `json.load`'s number: an int as its value, a float with a correctly rounded conversion.
    ///
    /// An int outside `i64` is converted as a float; the generator's files hold no such ints, and
    /// a `pandas.Series` of them would no longer be an `int64` column.
    ///
    /// # Errors
    /// A `ValueError` naming the file when the number is not JSON or not a finite float's spelling.
    fn parse_number(&mut self) -> Result<NumberValue, Refusal> {
        let (text, is_float) = self.scan_number()?;
        if is_float {
            let number =
                text.parse::<f64>().map_err(|error| self.error(&format!("{text:?} is not a float: {error}")))?;
            return Ok(NumberValue::Float(number));
        }
        match text.parse::<i64>() {
            Ok(number) => Ok(NumberValue::Integer(number)),
            Err(_) => {
                let number =
                    text.parse::<f64>().map_err(|error| self.error(&format!("{text:?} is not a number: {error}")))?;
                Ok(NumberValue::Float(number))
            }
        }
    }

    /// Scan a JSON number and return its text and whether Python's `json` reads it as a float.
    ///
    /// # Errors
    /// A `ValueError` when the text is not one JSON number.
    fn scan_number(&mut self) -> Result<(&'a str, bool), Refusal> {
        let start = self.position;
        let is_float = self.skip_number_syntax()?;
        let slice = self.bytes.get(start..self.position).ok_or_else(|| self.error("a number ends past the file"))?;
        let text =
            std::str::from_utf8(slice).map_err(|error| self.error(&format!("a number is not UTF-8: {error}")))?;
        Ok((text, is_float))
    }

    /// Advance over one JSON number's spelling, without converting it.
    ///
    /// # Errors
    /// A `ValueError` naming the file for a leading zero, a missing digit or another invalid number.
    fn skip_number_syntax(&mut self) -> Result<bool, Refusal> {
        if self.peek() == Some(b'-') {
            self.position += 1;
        }
        match self.peek() {
            Some(b'0') => {
                self.position += 1;
                if self.peek().is_some_and(|byte| byte.is_ascii_digit()) {
                    return Err(self.error("a number has a leading zero"));
                }
            }
            Some(b'1'..=b'9') => self.skip_digits(),
            _ => return Err(self.error("expected the integer part of a number")),
        }
        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.position += 1;
            self.expect_digits()?;
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            is_float = true;
            self.position += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.position += 1;
            }
            self.expect_digits()?;
        }
        Ok(is_float)
    }

    /// Skip a run of ASCII digits, which may be empty.
    fn skip_digits(&mut self) {
        while self.peek().is_some_and(|byte| byte.is_ascii_digit()) {
            self.position += 1;
        }
    }

    /// Skip a run of at least one ASCII digit.
    ///
    /// # Errors
    /// A `ValueError` when no digit follows a decimal point or an exponent marker.
    fn expect_digits(&mut self) -> Result<(), Refusal> {
        if !self.peek().is_some_and(|byte| byte.is_ascii_digit()) {
            return Err(self.error("expected a digit in a number"));
        }
        self.skip_digits();
        Ok(())
    }

    /// Decode one JSON string, including `\\u` escapes and surrogate pairs.
    ///
    /// # Errors
    /// A `ValueError` naming the file for an unterminated string, a control byte or a bad escape.
    fn parse_string(&mut self) -> Result<String, Refusal> {
        self.expect_byte(b'"')?;
        let mut decoded = Vec::new();
        loop {
            let byte = self.peek().ok_or_else(|| self.error("an unterminated string"))?;
            match byte {
                b'"' => {
                    self.position += 1;
                    break;
                }
                b'\\' => {
                    self.position += 1;
                    let escape = self.peek().ok_or_else(|| self.error("an unterminated string escape"))?;
                    self.position += 1;
                    self.decode_escape(escape, &mut decoded)?;
                }
                0..=0x1f => return Err(self.error("an unescaped control byte in a string")),
                _ => {
                    decoded.push(byte);
                    self.position += 1;
                }
            }
        }
        String::from_utf8(decoded).map_err(|error| self.error(&format!("a string is not UTF-8: {error}")))
    }

    /// Append one escape of a JSON string to `decoded`.
    ///
    /// # Errors
    /// A `ValueError` for an unknown escape, a bad `\\u` escape or an unpaired surrogate.
    fn decode_escape(&mut self, escape: u8, decoded: &mut Vec<u8>) -> Result<(), Refusal> {
        match escape {
            b'"' | b'\\' | b'/' => decoded.push(escape),
            b'b' => decoded.push(0x08),
            b'f' => decoded.push(0x0c),
            b'n' => decoded.push(b'\n'),
            b'r' => decoded.push(b'\r'),
            b't' => decoded.push(b'\t'),
            b'u' => {
                let code = self.unicode_code_point()?;
                let character = char::from_u32(code).ok_or_else(|| self.error("an unpaired Unicode surrogate"))?;
                let mut buffer = [0u8; 4];
                decoded.extend_from_slice(character.encode_utf8(&mut buffer).as_bytes());
            }
            _ => return Err(self.error("an unknown string escape")),
        }
        Ok(())
    }

    /// Read one `\\uXXXX` code point, consuming a following low surrogate when one is required.
    ///
    /// # Errors
    /// A `ValueError` for a bad hex escape or a high surrogate without its low surrogate.
    fn unicode_code_point(&mut self) -> Result<u32, Refusal> {
        let first = self.read_hex4()?;
        if !(0xd800..=0xdbff).contains(&first) {
            return Ok(first);
        }
        if !self.starts_with(b"\\u") {
            return Err(self.error("a high Unicode surrogate has no low surrogate"));
        }
        self.position += 2;
        let second = self.read_hex4()?;
        if !(0xdc00..=0xdfff).contains(&second) {
            return Err(self.error("a high Unicode surrogate has no low surrogate"));
        }
        Ok(0x10000 + ((first - 0xd800) << 10) + (second - 0xdc00))
    }

    /// Read four hexadecimal digits of a `\\u` escape.
    ///
    /// # Errors
    /// A `ValueError` when a digit is missing or is not hexadecimal.
    fn read_hex4(&mut self) -> Result<u32, Refusal> {
        let mut code = 0;
        for _ in 0..4 {
            let byte = self.peek().ok_or_else(|| self.error("an unterminated Unicode escape"))?;
            let digit = hex_value(byte).ok_or_else(|| self.error("a Unicode escape is not hexadecimal"))?;
            code = code * 16 + u32::from(digit);
            self.position += 1;
        }
        Ok(code)
    }

    /// Skip one JSON string without decoding it, checking its escapes and control bytes.
    ///
    /// # Errors
    /// A `ValueError` for an unterminated string, a control byte or a bad escape.
    fn skip_string(&mut self) -> Result<(), Refusal> {
        self.expect_byte(b'"')?;
        loop {
            let byte = self.peek().ok_or_else(|| self.error("an unterminated string"))?;
            match byte {
                b'"' => {
                    self.position += 1;
                    return Ok(());
                }
                b'\\' => {
                    self.position += 1;
                    let escape = self.peek().ok_or_else(|| self.error("an unterminated string escape"))?;
                    self.position += 1;
                    if escape == b'u' {
                        self.read_hex4()?;
                    } else if !matches!(escape, b'"' | b'\\' | b'/' | b'b' | b'f' | b'n' | b'r' | b't') {
                        return Err(self.error("an unknown string escape"));
                    }
                }
                0..=0x1f => return Err(self.error("an unescaped control byte in a string")),
                _ => self.position += 1,
            }
        }
    }

    /// Skip one value of a car or flexibility field, checking that it is valid JSON.
    ///
    /// # Errors
    /// A `ValueError` for invalid JSON or a nesting deeper than [`MAX_NESTING`].
    fn skip_value(&mut self, depth: usize) -> Result<(), Refusal> {
        if depth > MAX_NESTING {
            return Err(self.error("a car or flexibility value is nested too deeply"));
        }
        self.skip_whitespace();
        match self.peek() {
            Some(b'{') => self.skip_object(depth),
            Some(b'[') => self.skip_array(depth),
            Some(b'"') => self.skip_string(),
            Some(b't') => self.expect_literal(b"true"),
            Some(b'f') => self.expect_literal(b"false"),
            Some(b'n') => self.expect_literal(b"null"),
            Some(b'N') => self.expect_literal(b"NaN"),
            Some(b'I') => self.expect_literal(b"Infinity"),
            Some(b'-') if self.starts_with(b"-Infinity") => self.expect_literal(b"-Infinity"),
            Some(b'-' | b'0'..=b'9') => self.skip_number_syntax().map(|_| ()),
            _ => Err(self.error("expected a JSON value")),
        }
    }

    /// Skip one JSON object of a car or flexibility field.
    ///
    /// # Errors
    /// A `ValueError` when a key, a colon, a comma or the closing brace is missing.
    fn skip_object(&mut self, depth: usize) -> Result<(), Refusal> {
        self.expect_byte(b'{')?;
        self.skip_whitespace();
        if self.peek() == Some(b'}') {
            self.position += 1;
            return Ok(());
        }
        loop {
            self.skip_string()?;
            self.expect_byte(b':')?;
            self.skip_value(depth + 1)?;
            self.skip_whitespace();
            match self.peek() {
                Some(b',') => self.position += 1,
                Some(b'}') => {
                    self.position += 1;
                    return Ok(());
                }
                _ => return Err(self.error("expected a comma or the end of an object")),
            }
        }
    }

    /// Skip one JSON array of a car or flexibility field.
    ///
    /// # Errors
    /// A `ValueError` when a comma or the closing bracket is missing.
    fn skip_array(&mut self, depth: usize) -> Result<(), Refusal> {
        self.expect_byte(b'[')?;
        self.skip_whitespace();
        if self.peek() == Some(b']') {
            self.position += 1;
            return Ok(());
        }
        loop {
            self.skip_value(depth + 1)?;
            self.skip_whitespace();
            match self.peek() {
                Some(b',') => self.position += 1,
                Some(b']') => {
                    self.position += 1;
                    return Ok(());
                }
                _ => return Err(self.error("expected a comma or the end of an array")),
            }
        }
    }

    /// Consume one JSON literal or Python's bare non-finite spelling.
    ///
    /// # Errors
    /// A `ValueError` naming the file when the text does not start with the literal.
    fn expect_literal(&mut self, literal: &[u8]) -> Result<(), Refusal> {
        if !self.starts_with(literal) {
            return Err(self.error("expected a JSON literal"));
        }
        self.position += literal.len();
        Ok(())
    }

    /// Consume one expected structural byte, after any JSON whitespace.
    ///
    /// # Errors
    /// A `ValueError` naming the file when another byte is there.
    fn expect_byte(&mut self, expected: u8) -> Result<(), Refusal> {
        self.skip_whitespace();
        if self.peek() != Some(expected) {
            return Err(self.error(&format!("expected {:?}", expected as char)));
        }
        self.position += 1;
        Ok(())
    }

    /// Whether the next bytes are exactly `literal`.
    fn starts_with(&self, literal: &[u8]) -> bool {
        let Some(end) = self.position.checked_add(literal.len()) else {
            return false;
        };
        self.bytes.get(self.position..end) == Some(literal)
    }

    /// The next byte, or `None` at the end of the file.
    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.position).copied()
    }

    /// Skip the four bytes `json`'s scanner treats as whitespace.
    fn skip_whitespace(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.position += 1;
        }
    }

    /// `json.JSONDecodeError`, a `ValueError`, naming the file and the byte that is wrong.
    fn error(&self, reason: &str) -> Refusal {
        Refusal::value_error(format!(
            "The {} {} is not JSON at byte {}: {reason}.",
            self.label, self.path, self.position
        ))
    }
}

/// `LpgMinuteProfile(**household)`'s `TypeError`, naming the field Python's constructor refuses.
fn type_error(path: &str, field: &str, reason: &str) -> Refusal {
    Refusal::new(TYPE_ERROR, format!("The household in {path} has a field {field:?} that {reason}."))
}

/// The value of one hexadecimal digit, or `None` for another byte.
fn hex_value(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_files::{remove, write};

    /// One entry with the same numbers in all five series and a car object Python writes.
    fn entry_with(numbers: &str, ignored: &str) -> String {
        format!(
            "[{{\"start_time\": \"2021-01-01T00:00:00\", \"persons_at_high_activity\": [{numbers}], \
             \"persons_at_low_activity\": [{numbers}], \"electricity_per_minute_in_kwh\": [{numbers}], \
             \"warm_water_per_minute_in_liter\": [{numbers}], \"inner_device_heat_gains_per_minute_in_kwh\": [{numbers}], \
             \"flexibility\": {ignored}, \"car_states\": {{\"Name\": \"a \\\"quoted\\\" car\", \"Values\": [NaN]}}, \
             \"car_locations\": [], \"driving_distances\": {{}}}}]"
        )
    }

    /// A bare `NaN`, both infinities, `-0.0`, subnormals and long decimals read with Python's bits.
    #[test]
    fn python_json_float_tokens_keep_their_bits() {
        let numbers = "-0.0, 5e-324, -5e-324, 1.7976931348623157e308, 0.30000000000000004, 123456789.12345679, 1e22, NaN, Infinity, -Infinity, null, 2";
        let path = write("json_floats.cache", &entry_with(numbers, "{\"Events\": [NaN, Infinity, -Infinity]}"));
        let households = read_cached_minute_profiles(&path).expect("the entry parses");
        remove(&path);
        let NumberSeries::Floats(values) = &households[0].electricity_per_minute_in_kwh else {
            panic!("a float in the list makes the whole pandas column float64");
        };
        assert_eq!(values[0].to_bits(), (-0.0f64).to_bits());
        assert_eq!(values[1].to_bits(), 5e-324f64.to_bits());
        assert_eq!(values[2].to_bits(), (-5e-324f64).to_bits());
        assert_eq!(values[3], f64::MAX);
        assert_eq!(values[4], 0.30000000000000004);
        assert_eq!(values[5], 123456789.12345679);
        assert_eq!(values[6], 1e22);
        assert_eq!(values[7].to_bits(), f64::NAN.to_bits());
        assert_eq!(values[8], f64::INFINITY);
        assert_eq!(values[9], f64::NEG_INFINITY);
        assert_eq!(values[10].to_bits(), f64::NAN.to_bits());
        assert_eq!(values[11], 2.0);
    }

    /// JSON ints stay ints, as `pandas.Series` gives an all-int list the `int64` dtype.
    #[test]
    fn an_int_field_stays_an_int_column() {
        let path = write("json_ints.cache", &entry_with("2, 0, -1", "{}"));
        let households = read_cached_minute_profiles(&path).expect("the entry parses");
        remove(&path);
        let NumberSeries::Integers(values) = &households[0].persons_at_high_activity else {
            panic!("an all-int list is an int64 column");
        };
        assert_eq!(values, &[2, 0, -1]);
    }

    /// A field missing from a household is a `TypeError` naming it, not a defaulted series.
    #[test]
    fn a_missing_field_is_a_type_error_naming_it() {
        let entry = entry_with("1.0", "{}").replace("\"warm_water_per_minute_in_liter\": [1.0], ", "");
        let path = write("json_missing.cache", &entry);
        let refusal = read_cached_minute_profiles(&path).expect_err("a field is missing");
        remove(&path);
        assert_eq!(refusal.class_name, "TypeError");
        assert!(refusal.message.contains("warm_water_per_minute_in_liter"), "{}", refusal.message);
    }

    /// An extra field is refused with Python's exception class even after its value parses as JSON.
    #[test]
    fn an_extra_field_is_a_type_error_naming_it() {
        let entry =
            entry_with("1.0", "{}").replace("\"car_locations\": []", "\"car_locations\": [], \"surprise\": [NaN]");
        let path = write("json_extra.cache", &entry);
        let refusal = read_cached_minute_profiles(&path).expect_err("a field is unknown");
        remove(&path);
        assert_eq!(refusal.class_name, "TypeError");
        assert!(refusal.message.contains("surprise"), "{}", refusal.message);
    }

    /// A file that is not JSON is a `ValueError` naming the file.
    #[test]
    fn a_file_that_is_not_json_is_a_value_error_naming_it() {
        let path = write("json_broken.cache", "[{\"start_time\": ");
        let refusal = read_cached_minute_profiles(&path).expect_err("the JSON is truncated");
        remove(&path);
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains(&path), "{}", refusal.message);
    }

    /// A shipped bodily-activity file's start and float values keep `json.load`'s kinds.
    #[test]
    fn an_activity_file_reads_its_start_and_values() {
        let path = write(
            "activity_high.json",
            "{\n  \"Name\": \"Person Count for Activity Level High HH1\",\n  \"TimeResolution\": \"00:01:00\",\n  \"StartTime\": \"2021-01-01T00:00:00\",\n  \"Values\": [2.0, 1.0]\n}\n",
        );
        let (start, values) = read_activity_profile(&path).expect("the activity file parses");
        remove(&path);
        assert_eq!(start, "2021-01-01T00:00:00");
        let NumberSeries::Floats(values) = values else {
            panic!("a float in Values gives a float64 series");
        };
        assert_eq!(values, [2.0, 1.0]);
    }
}
