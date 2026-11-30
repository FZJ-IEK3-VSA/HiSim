//! `pandas.read_csv` of the files `pandas.DataFrame.to_csv` writes: one correctly rounded float per field.
//!
//! The producers write plain CSV: floats in Python's shortest round-trip form, a NaN as an empty
//! field (or `""` in a one-column file), and the weather's first column a naive standard-time label.
//! Only the columns a reader asks for are kept, looked up by their header name rather than by their
//! position. Rust's `str::parse::<f64>` is correctly rounded like pandas 3.1's float converter, so
//! every field's bits, the sign of `-0.0` included, come back as the components hold them. A large
//! weather file is split at line boundaries and read on several threads.

use hisim_component::Refusal;

use crate::minute_profile_json::{NumberSeries, NumberSeriesBuilder, NumberValue};
use crate::window_offset::{parse_time, NaiveTimestamp, ParsedTime};

/// The UTF-8 byte-order mark a CSV's header may carry.
const BOM: [u8; 3] = [0xEF, 0xBB, 0xBF];
/// Below this many bytes, spawning a thread costs more than the rows it would parse.
const MIN_PARALLEL_BYTES: usize = 1 << 20;
/// The most threads one file is split across, so a parallel test run keeps cores for its processes.
const MAX_WORKERS: usize = 4;

/// The fields of one CSV file a reader asks for, in the order it asks for them.
#[derive(Debug)]
pub struct Frame {
    /// One series per requested column.
    pub values: Vec<Vec<f64>>,
    /// The rows' naive standard-time labels, when an index column was requested.
    pub labels: Vec<NaiveTimestamp>,
    /// Whether any label carries a time zone, which `WindowOffset.resolve` refuses.
    pub labels_have_time_zone: bool,
}

/// What one field of a row is used for, as the header decides.
#[derive(Clone, Copy)]
enum FieldUse {
    /// A requested column: its index in the request and its name.
    Value(usize, &'static str),
    /// The row's standard-time label and the index column's name.
    Label(&'static str),
    /// A column no reader returns: the field is read but not kept.
    Skip,
}

/// The byte range and first line number of one part of a file.
struct ChunkSpec {
    /// The first byte of the part, at the start of a line.
    start: usize,
    /// The byte after the part's last line.
    end: usize,
    /// The 1-based line number of the part's first line; the header is line 1.
    first_line: usize,
}

/// One part's share of the requested series.
struct Chunk {
    /// One series per requested column.
    values: Vec<Vec<f64>>,
    /// The rows' naive standard-time labels.
    labels: Vec<NaiveTimestamp>,
    /// Whether any of this part's labels carries a time zone.
    labels_have_time_zone: bool,
}

impl Chunk {
    /// An empty part with one series per requested column.
    fn new(column_count: usize) -> Self {
        Self {
            values: (0..column_count).map(|_| Vec::new()).collect(),
            labels: Vec::new(),
            labels_have_time_zone: false,
        }
    }
}

/// `pandas.read_csv` of one of the cache's comma-separated files: read `columns` by name, with an index.
///
/// # Errors
/// A `KeyError` naming a column the header lacks; a `ValueError` naming the file, the line and the
/// field when the file cannot be read or a field is not a number or a standard-time label.
pub fn read_csv(path: &str, columns: &[&'static str], index: Option<&'static str>) -> Result<Frame, Refusal> {
    read_csv_with_separator(path, b',', columns, index)
}

/// `pandas.read_csv` with the separator its caller asks for, the cache's comma or the generator's semicolon.
///
/// # Errors
/// A `KeyError` naming a column the header lacks; a `ValueError` naming the file, the line and the
/// field when the file cannot be read or a field is not a number or a standard-time label.
fn read_csv_with_separator(
    path: &str,
    separator: u8,
    columns: &[&'static str],
    index: Option<&'static str>,
) -> Result<Frame, Refusal> {
    let bytes = std::fs::read(path).map_err(|error| {
        Refusal::value_error(format!("The cache file {path} cannot be read on line 1, field 1: {error}."))
    })?;
    let data = if bytes.starts_with(&BOM) { &bytes[BOM.len()..] } else { &bytes[..] };
    let header_end = data.iter().position(|byte| *byte == b'\n').map_or(data.len(), |position| position + 1);
    let Some(header_bytes) = data.get(..header_end) else {
        return Err(Refusal::value_error(format!("The cache file {path} has no header on line 1, field 1.")));
    };
    let header = header_fields(strip_line_ending(header_bytes), separator, path)?;
    let layout = layout(&header, columns, index, path)?;
    let Some(body) = data.get(header_end..) else {
        return Err(Refusal::value_error(format!("The cache file {path} has no rows on line 2, field 1.")));
    };
    let chunks = parse_chunks(body, &layout, columns.len(), path, separator)?;
    let mut frame = Frame {
        values: (0..columns.len()).map(|_| Vec::new()).collect(),
        labels: Vec::new(),
        labels_have_time_zone: false,
    };
    for chunk in chunks {
        for (destination, source) in frame.values.iter_mut().zip(chunk.values) {
            destination.extend(source);
        }
        frame.labels.extend(chunk.labels);
        frame.labels_have_time_zone |= chunk.labels_have_time_zone;
    }
    Ok(frame)
}

/// The header's field names, with `""` and doubled quotes read as `pandas.read_csv` reads them.
fn header_fields(line: &[u8], separator: u8, path: &str) -> Result<Vec<Vec<u8>>, Refusal> {
    let mut fields: Vec<Vec<u8>> = Vec::new();
    visit_fields(line, separator, &mut |_position, field| {
        fields.push(field.to_vec());
        Ok(())
    })?;
    if fields.is_empty() {
        return Err(Refusal::new("KeyError", format!("The cache file {path} has no header names on line 1, field 1.")));
    }
    Ok(fields)
}

/// The use of every field of a row, from the header's names rather than their positions.
fn layout(
    header: &[Vec<u8>],
    columns: &[&'static str],
    index: Option<&'static str>,
    path: &str,
) -> Result<Vec<FieldUse>, Refusal> {
    let mut uses = vec![FieldUse::Skip; header.len()];
    for (column_index, name) in columns.iter().enumerate() {
        let position = column_position(header, name, path)?;
        let Some(slot) = uses.get_mut(position) else {
            return Err(Refusal::value_error(format!(
                "The cache file {path} has no field {position} on line 1, field {name:?}."
            )));
        };
        *slot = FieldUse::Value(column_index, name);
    }
    if let Some(name) = index {
        let position = column_position(header, name, path)?;
        let Some(slot) = uses.get_mut(position) else {
            return Err(Refusal::value_error(format!(
                "The cache file {path} has no field {position} on line 1, field {name:?}."
            )));
        };
        *slot = FieldUse::Label(name);
    }
    Ok(uses)
}

/// `frame.columns.get_loc(name)`: where a header names a column, or a `KeyError` naming it.
fn column_position(header: &[Vec<u8>], name: &'static str, path: &str) -> Result<usize, Refusal> {
    header.iter().position(|field| field.as_slice() == name.as_bytes()).ok_or_else(|| {
        Refusal::new("KeyError", format!("The series from {path} has no column {name:?}, which the component reads."))
    })
}

/// Parse the file's rows, on several threads when it is large, returning the parts in row order.
fn parse_chunks(
    body: &[u8],
    layout: &[FieldUse],
    column_count: usize,
    path: &str,
    separator: u8,
) -> Result<Vec<Chunk>, Refusal> {
    let specs = split_body(body, worker_count(body.len()));
    if specs.len() <= 1 {
        return specs.iter().map(|spec| parse_chunk(body, spec, layout, column_count, path, separator)).collect();
    }
    let results: Vec<Result<Chunk, Refusal>> = std::thread::scope(|scope| {
        let handles: Vec<_> = specs
            .iter()
            .map(|spec| scope.spawn(move || parse_chunk(body, spec, layout, column_count, path, separator)))
            .collect();
        handles
            .into_iter()
            .map(|handle| {
                handle.join().unwrap_or_else(|_| {
                    Err(Refusal::value_error(format!(
                        "The cache file {path} could not be read on line 1, field 1: a reader stopped."
                    )))
                })
            })
            .collect()
    });
    results.into_iter().collect()
}

/// One thread for a small file, at most `MAX_WORKERS` for a large one.
fn worker_count(body_length: usize) -> usize {
    if body_length < MIN_PARALLEL_BYTES {
        return 1;
    }
    std::thread::available_parallelism().map_or(1, |parallelism| parallelism.get().min(MAX_WORKERS))
}

/// Split the file's rows into byte ranges that begin and end at line boundaries.
fn split_body(body: &[u8], workers: usize) -> Vec<ChunkSpec> {
    let mut specs = Vec::with_capacity(workers);
    if body.is_empty() {
        return specs;
    }
    let target = body.len().div_ceil(workers);
    let mut start = 0usize;
    let mut first_line = 2usize;
    while start < body.len() && specs.len() < workers {
        let goal = (start + target).min(body.len());
        let mut end = goal;
        while end < body.len() && body.get(end) != Some(&b'\n') {
            end += 1;
        }
        if end < body.len() {
            end += 1;
        }
        let lines = body.get(start..end).unwrap_or(&[]).iter().filter(|byte| **byte == b'\n').count();
        specs.push(ChunkSpec { start, end, first_line });
        first_line += lines;
        start = end;
    }
    specs
}

/// Parse one byte range of rows into its share of the requested series.
fn parse_chunk(
    body: &[u8],
    spec: &ChunkSpec,
    layout: &[FieldUse],
    column_count: usize,
    path: &str,
    separator: u8,
) -> Result<Chunk, Refusal> {
    let Some(bytes) = body.get(spec.start..spec.end) else {
        return Err(field_refusal(path, spec.first_line, "row", &[], "lies outside the file"));
    };
    let mut chunk = Chunk::new(column_count);
    for (row, raw_line) in bytes.split(|byte| *byte == b'\n').enumerate() {
        let line = strip_line_ending(raw_line);
        if line.is_empty() {
            continue;
        }
        let line_number = spec.first_line + row;
        let count = visit_fields(line, separator, &mut |position, field| {
            let Some(use_of_field) = layout.get(position) else {
                return Err(field_refusal(path, line_number, "row", field, "has more fields than the header"));
            };
            match *use_of_field {
                FieldUse::Skip => Ok(()),
                FieldUse::Value(column_index, name) => {
                    let value = parse_number(field, path, line_number, name)?;
                    let Some(values) = chunk.values.get_mut(column_index) else {
                        return Err(field_refusal(path, line_number, name, field, "has no series to fill"));
                    };
                    values.push(value);
                    Ok(())
                }
                FieldUse::Label(name) => {
                    let parsed = parse_label(field, path, line_number, name)?;
                    chunk.labels.push(parsed.instant);
                    chunk.labels_have_time_zone |= parsed.has_time_zone;
                    Ok(())
                }
            }
        })?;
        if count != layout.len() {
            return Err(field_refusal(
                path,
                line_number,
                "row",
                line,
                &format!("has {count} fields, but the header has {}", layout.len()),
            ));
        }
    }
    Ok(chunk)
}

/// Call `visit` once per CSV field, reading quotes only on the rare line that holds one.
fn visit_fields(
    line: &[u8],
    separator: u8,
    visit: &mut impl FnMut(usize, &[u8]) -> Result<(), Refusal>,
) -> Result<usize, Refusal> {
    if !line.contains(&b'"') {
        let mut count = 0;
        for (position, field) in line.split(|byte| *byte == separator).enumerate() {
            count = position + 1;
            visit(position, field)?;
        }
        return Ok(count);
    }
    let mut buffer = Vec::with_capacity(line.len());
    let mut in_quotes = false;
    let mut at_start = true;
    let mut position = 0usize;
    let mut index = 0usize;
    while let Some(&byte) = line.get(index) {
        if in_quotes {
            if byte == b'"' && line.get(index + 1) == Some(&b'"') {
                buffer.push(b'"');
                index += 1;
            } else if byte == b'"' {
                in_quotes = false;
            } else {
                buffer.push(byte);
            }
        } else if byte == b'"' && at_start {
            in_quotes = true;
            at_start = false;
        } else if byte == separator {
            visit(position, &buffer)?;
            buffer.clear();
            position += 1;
            at_start = true;
        } else {
            buffer.push(byte);
            at_start = false;
        }
        index += 1;
    }
    visit(position, &buffer)?;
    Ok(position + 1)
}

/// `pd.read_csv(file, sep=";", decimal=".", usecols=[column])[column]` of one shipped LPG result file.
///
/// The sum profiles have three semicolon-separated columns; the occupancy reads only `Sum [kWh]` or
/// `Sum [L]`. Pandas gives the whole column one dtype: `int64` when every field is an integer and
/// `float64` as soon as one field is a float or missing. The [`NumberSeries`] keeps that dtype, so
/// Python 3.11's `sum` and the multiplication into watt see the same Python ints and floats.
///
/// # Errors
/// A `KeyError` naming a column the header lacks; a `ValueError` naming the file, the line and the
/// field when the file cannot be read, a row has another number of fields or a field is not a number.
pub fn read_lpg_column(path: &str, column: &'static str) -> Result<NumberSeries, Refusal> {
    let bytes = std::fs::read(path).map_err(|error| {
        Refusal::value_error(format!("The LPG result file {path} cannot be read on line 1, field 1: {error}."))
    })?;
    let data = if bytes.starts_with(&BOM) { &bytes[BOM.len()..] } else { &bytes[..] };
    let header_end = data.iter().position(|byte| *byte == b'\n').map_or(data.len(), |position| position + 1);
    let header_bytes = data
        .get(..header_end)
        .ok_or_else(|| Refusal::value_error(format!("The LPG result file {path} has no header on line 1, field 1.")))?;
    let header = header_fields(strip_line_ending(header_bytes), b';', path)?;
    let position = column_position(&header, column, path)?;
    let body = data
        .get(header_end..)
        .ok_or_else(|| Refusal::value_error(format!("The LPG result file {path} has no rows on line 2, field 1.")))?;
    let mut builder = NumberSeriesBuilder::new();
    for (row, raw_line) in body.split(|byte| *byte == b'\n').enumerate() {
        let line = strip_line_ending(raw_line);
        if line.is_empty() {
            continue;
        }
        let line_number = row + 2;
        let count = visit_fields(line, b';', &mut |field_position, field| {
            if field_position == position {
                builder.push(parse_lpg_field(field, path, line_number, column)?);
            }
            Ok(())
        })?;
        if count != header.len() {
            return Err(field_refusal(
                path,
                line_number,
                "row",
                line,
                &format!("has {count} fields, but the header has {}", header.len()),
            ));
        }
    }
    Ok(builder.finish())
}

/// One LPG sum-profile field, as pandas' converter decides the column's one dtype from every field.
///
/// # Errors
/// A `ValueError` naming the file, line and column for a field that is neither an int, a missing
/// value nor a correctly rounded float.
fn parse_lpg_field(field: &[u8], path: &str, line: usize, column: &str) -> Result<NumberValue, Refusal> {
    let text = std::str::from_utf8(field).map_err(|_| field_refusal(path, line, column, field, "is not UTF-8 text"))?;
    let trimmed = text.trim_matches(|character: char| character.is_ascii_whitespace());
    if is_missing(trimmed.as_bytes()) {
        return Ok(NumberValue::Float(f64::NAN));
    }
    if let Ok(integer) = trimmed.parse::<i64>() {
        return Ok(NumberValue::Integer(integer));
    }
    let number = trimmed.parse::<f64>().map_err(|_| field_refusal(path, line, column, field, "is not a number"))?;
    Ok(NumberValue::Float(number))
}

/// `pandas.read_csv`'s float converter: an NA field is NaN, every other field one correctly rounded f64.
fn parse_number(field: &[u8], path: &str, line: usize, column: &str) -> Result<f64, Refusal> {
    let text = std::str::from_utf8(field).map_err(|_| field_refusal(path, line, column, field, "is not UTF-8 text"))?;
    let trimmed = text.trim_matches(|character: char| character.is_ascii_whitespace());
    if is_missing(trimmed.as_bytes()) {
        return Ok(f64::NAN);
    }
    trimmed.parse::<f64>().map_err(|_| field_refusal(path, line, column, field, "is not a number"))
}

/// `pandas.read_csv(parse_dates=[...])` of one label, as `WindowOffset.resolve` compares it.
fn parse_label(field: &[u8], path: &str, line: usize, column: &str) -> Result<ParsedTime, Refusal> {
    let text = std::str::from_utf8(field).map_err(|_| field_refusal(path, line, column, field, "is not UTF-8 text"))?;
    parse_time(text.trim()).map_err(|reason| field_refusal(path, line, column, field, &reason))
}

/// `STR_NA_VALUES`: the fields pandas 3.1 reads as NaN rather than as a number.
fn is_missing(field: &[u8]) -> bool {
    matches!(
        field,
        b"" | b"#N/A"
            | b"#N/A N/A"
            | b"#NA"
            | b"-1.#IND"
            | b"-1.#QNAN"
            | b"-NaN"
            | b"-nan"
            | b"1.#IND"
            | b"1.#QNAN"
            | b"<NA>"
            | b"N/A"
            | b"NA"
            | b"NULL"
            | b"NaN"
            | b"None"
            | b"n/a"
            | b"nan"
            | b"null"
    )
}

/// A field's `ValueError` naming the file, the 1-based line, the column and the field itself.
fn field_refusal(path: &str, line: usize, column: &str, field: &[u8], reason: &str) -> Refusal {
    let text = String::from_utf8_lossy(field);
    Refusal::value_error(format!(
        "The cache file {path} cannot be read on line {line}, field {column:?}: {reason}; the field is {text:?}."
    ))
}

/// A CSV line as `pandas.read_csv` sees it, without its LF and the CR of a CRLF file.
fn strip_line_ending(line: &[u8]) -> &[u8] {
    let mut end = line.len();
    if line.get(end.wrapping_sub(1)) == Some(&b'\n') {
        end -= 1;
    }
    if line.get(end.wrapping_sub(1)) == Some(&b'\r') {
        end -= 1;
    }
    line.get(..end).unwrap_or(&[])
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_files::{remove, write};

    /// Exponent form, a subnormal, the largest finite float and signed zero keep Python's exact bits.
    #[test]
    fn a_field_in_exponent_form_keeps_python_bits() {
        let path = write(
            "exponents.cache",
            "a,b\n5.551115123125783e-17,1e+22\n-0.0,5e-324\n\"\",1.7976931348623157e+308\n-5e-324,2.5e-05\n",
        );
        let frame = read_csv(&path, &["a", "b"], None).expect("the file reads");
        remove(&path);
        assert_eq!(frame.values[0][0].to_bits(), 0x3c90_0000_0000_0000);
        assert_eq!(frame.values[1][0].to_bits(), 0x4480_f0cf_064d_d592);
        assert_eq!(frame.values[0][1].to_bits(), 0x8000_0000_0000_0000);
        assert_eq!(frame.values[1][1].to_bits(), 0x0000_0000_0000_0001);
        assert_eq!(frame.values[0][2].to_bits(), 0x7ff8_0000_0000_0000);
        assert_eq!(frame.values[1][2].to_bits(), 0x7fef_ffff_ffff_ffff);
        assert_eq!(frame.values[0][3].to_bits(), 0x8000_0000_0000_0001);
        assert_eq!(frame.values[1][3].to_bits(), 0x3efa_36e2_eb1c_432d);
    }

    /// Columns are looked up by their header name, not by the position the producer gave them.
    #[test]
    fn columns_are_looked_up_by_name() {
        let path = write("reordered.cache", "b,a\n2.5,1.25\n");
        let frame = read_csv(&path, &["a", "b"], None).expect("the file reads");
        remove(&path);
        assert_eq!(frame.values[0], vec![1.25]);
        assert_eq!(frame.values[1], vec![2.5]);
    }

    /// A column the header lacks is a `KeyError` naming that column.
    #[test]
    fn a_missing_column_is_a_key_error_naming_it() {
        let path = write("missing.cache", "a\n1.0\n");
        let refusal = read_csv(&path, &["a", "Pressure"], None).expect_err("the column is missing");
        remove(&path);
        assert_eq!(refusal.class_name, "KeyError");
        assert!(refusal.message.contains("Pressure"), "{}", refusal.message);
    }

    /// A field that is not a number names the file, the line and the field, as a `ValueError`.
    #[test]
    fn a_bad_number_names_the_file_the_line_and_the_field() {
        let path = write("bad_number.cache", "a,b\n1.0,2.0\n3.0,1.2.3\n");
        let refusal = read_csv(&path, &["a", "b"], None).expect_err("the field is not a number");
        remove(&path);
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains(&path), "{}", refusal.message);
        assert!(refusal.message.contains("line 3"), "{}", refusal.message);
        assert!(refusal.message.contains("1.2.3"), "{}", refusal.message);
    }

    /// A file that cannot be read is a `ValueError` naming the file, the line and the field.
    #[test]
    fn an_unreadable_file_names_the_file_the_line_and_the_field() {
        let path = format!("{}/hisim-cache-no-such-file.cache", std::env::temp_dir().display());
        let refusal = read_csv(&path, &["a"], None).expect_err("the file is missing");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains(&path), "{}", refusal.message);
        assert!(refusal.message.contains("line 1"), "{}", refusal.message);
        assert!(refusal.message.contains("field 1"), "{}", refusal.message);
    }

    /// A one-column file writes a NaN as `""`, which pandas reads as NaN and so does this reader.
    #[test]
    fn a_quoted_empty_field_is_nan() {
        let path = write("quoted.cache", "solar_gain_through_windows\n\"\"\n-0.0\ninf\n");
        let frame = read_csv(&path, &["solar_gain_through_windows"], None).expect("the file reads");
        remove(&path);
        assert_eq!(frame.values[0][0].to_bits(), f64::NAN.to_bits());
        assert_eq!(frame.values[0][1].to_bits(), (-0.0f64).to_bits());
        assert_eq!(frame.values[0][2], f64::INFINITY);
    }

    /// A label's date and time are read as a naive standard-time instant, one per row.
    #[test]
    fn the_weather_index_column_becomes_labels() {
        let path = write("labels.cache", "standard_time,a\n2021-01-01,1.0\n2021-01-02 00:00:00,2.0\n");
        let frame = read_csv(&path, &["a"], Some("standard_time")).expect("the file reads");
        remove(&path);
        assert_eq!(frame.labels.len(), 2);
        assert_eq!(frame.labels[0], frame.labels[1].plus_seconds(-86_400).expect("a day earlier"));
        assert!(!frame.labels_have_time_zone);
        assert_eq!(frame.values[0], vec![1.0, 2.0]);
    }

    /// A quoted empty field in a row of several columns stays NaN without shifting the next field.
    #[test]
    fn a_quoted_empty_field_between_columns_does_not_shift_them() {
        let path = write(
            "quoted_between.cache",
            "a,b,c
1.0,\"\",3.0\n",
        );
        let frame = read_csv(&path, &["a", "b", "c"], None).expect("the file reads");
        remove(&path);
        assert_eq!(frame.values[0][0].to_bits(), 1.0f64.to_bits());
        assert_eq!(frame.values[1][0].to_bits(), f64::NAN.to_bits());
        assert_eq!(frame.values[2][0].to_bits(), 3.0f64.to_bits());
    }

    /// A row with a quoted comma keeps its fields aligned with the header.
    #[test]
    fn a_quoted_field_with_a_comma_does_not_shift_columns() {
        let path = write("quoted_comma.cache", "a,b\n\"1,5\",2.0\n");
        let refusal = read_csv(&path, &["a", "b"], None).expect_err("a quoted comma is not a number");
        remove(&path);
        assert!(refusal.message.contains("1,5"), "{}", refusal.message);
        assert!(refusal.message.contains("line 2"), "{}", refusal.message);
    }

    /// A semicolon-separated LPG column keeps pandas' one dtype: all integer fields give `int64`.
    #[test]
    fn an_all_integer_lpg_column_stays_an_integer_column() {
        let path = write("lpg_integers.cache", "Timestep;Time;Sum [L]\n0;01.01.2021 00:00;0\n1;01.01.2021 00:01;2\n");
        let column = read_lpg_column(&path, "Sum [L]").expect("the semicolon column reads");
        remove(&path);
        let NumberSeries::Integers(values) = column else {
            panic!("pandas gives an all-integer column the int64 dtype");
        };
        assert_eq!(values, [0, 2]);
    }

    /// One float, a missing field or a decimal point promotes the entire LPG column to `float64`.
    #[test]
    fn a_float_promotes_the_whole_lpg_column() {
        let path = write("lpg_floats.cache", "Timestep;Time;Sum [kWh]\n0;01.01.2021 00:00;1\n1;01.01.2021 00:01;2.5\n");
        let column = read_lpg_column(&path, "Sum [kWh]").expect("the semicolon column reads");
        remove(&path);
        let NumberSeries::Floats(values) = column else {
            panic!("one float makes the whole pandas column float64");
        };
        assert_eq!(values, [1.0, 2.5]);
    }
}
