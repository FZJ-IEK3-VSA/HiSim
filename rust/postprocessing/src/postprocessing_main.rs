//! `hisim/postprocessing/postprocessing_main.py`: `PostProcessor.write_kpis_to_json_file` and its JSON text.
//!
//! Python writes the tag-sorted KPI collection with `json.dump(kpi_collection_dict, outfile, indent=5)`. With an
//! integer indent, Python's defaults put every object member and array item on its own line, indent five spaces per
//! level, write `": "` between a key and its value and `","` at a line's end; an empty object or list is `{}` or `[]`,
//! and the file ends without a newline. Strings are `ensure_ascii=True` (lower-case `\\uXXXX`, UTF-16 surrogate
//! pairs for astral characters), a float is `float.__repr__`, an int keeps its kind, and `NaN`, `Infinity` and
//! `-Infinity` are bare. `None` is `null`.
//!
//! [`write_kpis_to_json_file`] answers that text; [`write_kpis_to_json_file_in_result_directory`] writes it to
//! `<result directory>/all_kpis.json`. The string encoder is `hisim_component::python_json`'s, the one encoder of
//! the Rust crates, and the float writer is `hisim_component::numbers::py_float_repr`.

use std::fs;
use std::path::Path;

use hisim_component::numbers::py_float_repr;
use hisim_component::python_json::{encode_py_string_ascii, PyString};
use hisim_component::Refusal;

use crate::kpi_computation::compute_kpis::SortedKpiCollection;
use crate::kpi_computation::kpi_address::ALL_KPIS_FILE_NAME;
use crate::{KpiAddressStep, KpiEntry, KpiSource, KpiValue};

/// `json.dump(indent=5)`'s five spaces per nesting level.
const INDENT: &str = "     ";
/// `json.dump`'s default `key_separator` when an indent is given.
const KEY_SEPARATOR: &str = ": ";
/// `json.dump`'s default `item_separator` when an indent is given: a comma at the end of the line.
const ITEM_SEPARATOR: char = ',';

/// One value of `json.dump`'s tree, in an object's member order.
enum JsonValue {
    /// Python's `None`.
    Null,
    /// A Python `str`, encoded by the shared `ensure_ascii` encoder.
    String(String),
    /// A Python `float`, including a non-finite one written as a bare token.
    Float(f64),
    /// A Python `int`.
    Integer(i64),
    /// A Python `list`.
    Array(Vec<JsonValue>),
    /// A Python `dict`, with its keys in insertion order.
    Object(Vec<(String, JsonValue)>),
}

/// `PostProcessor.write_kpis_to_json_file`: the text of `all_kpis.json` for one tag-sorted collection.
///
/// `Some(collection)` stands for Python's `COMPUTE_KPIS` being set and `ppdt.kpi_collection_dict` holding the
/// collection; `None` is the `else` branch, whose `ValueError` names the missing option.
///
/// # Errors
/// Python's `ValueError` when the run did not compute its KPIs.
pub fn write_kpis_to_json_file(kpi_collection_dict: Option<&SortedKpiCollection>) -> Result<String, Refusal> {
    let collection = kpi_collection_dict.ok_or_else(|| {
        Refusal::value_error(
            "Some PostProcessingOptions are not set. Please check if PostProcessingOptions.COMPUTE_KPIS is set in \
             your system setup.",
        )
    })?;
    let mut text = String::new();
    render_value(&collection_value(collection), 0, &mut text);
    Ok(text)
}

/// The sibling of [`write_kpis_to_json_file`] that writes the text to `<result directory>/all_kpis.json`.
///
/// Python builds the path with `os.path.join(result_directory, ALL_KPIS_FILE_NAME)` and opens it in UTF-8 text mode.
///
/// # Errors
/// Python's `ValueError` when the run did not compute its KPIs, or `OSError` when the file cannot be written.
pub fn write_kpis_to_json_file_in_result_directory(
    result_directory: &Path,
    kpi_collection_dict: Option<&SortedKpiCollection>,
) -> Result<(), Refusal> {
    let text = write_kpis_to_json_file(kpi_collection_dict)?;
    let path = result_directory.join(ALL_KPIS_FILE_NAME);
    fs::write(&path, text)
        .map_err(|error| Refusal::new("OSError", format!("Could not write {}: {error}.", path.display())))
}

/// `kpi_collection_dict`: `building -> tag -> key -> KpiEntry.to_dict()`, in the collection's order.
fn collection_value(collection: &SortedKpiCollection) -> JsonValue {
    JsonValue::Object(
        collection
            .buildings
            .iter()
            .map(|building| {
                let tags = JsonValue::Object(
                    building
                        .tags
                        .iter()
                        .map(|tagged| {
                            let entries = JsonValue::Object(
                                tagged
                                    .entries
                                    .iter()
                                    .map(|(key, entry)| (key.clone(), kpi_entry_value(entry)))
                                    .collect(),
                            );
                            (tagged.tag.clone(), entries)
                        })
                        .collect(),
                );
                (building.building.clone(), tags)
            })
            .collect(),
    )
}

/// `KpiEntry.to_dict()`: its fields in the dataclass's order, with the tag as its value and the source's own keys.
fn kpi_entry_value(entry: &KpiEntry) -> JsonValue {
    let value = match &entry.value {
        None => JsonValue::Null,
        Some(KpiValue::Number(value)) => JsonValue::Float(*value),
        Some(KpiValue::Integer(value)) => JsonValue::Integer(*value),
        Some(KpiValue::Text(text)) => JsonValue::String(text.clone()),
    };
    let tag = entry.tag.map_or(JsonValue::Null, |tag| JsonValue::String(tag.value().to_string()));
    let source = entry.source.as_ref().map_or(JsonValue::Null, source_value);
    JsonValue::Object(vec![
        ("name".to_string(), JsonValue::String(entry.name.clone())),
        ("unit".to_string(), JsonValue::String(entry.unit.clone())),
        ("value".to_string(), value),
        ("description".to_string(), option_text(&entry.description)),
        ("tag".to_string(), tag),
        ("nameOfSourceComponent".to_string(), option_text(&entry.name_of_source_component)),
        ("source".to_string(), source),
        ("valueMin".to_string(), option_float(entry.value_min)),
        ("valueMax".to_string(), option_float(entry.value_max)),
    ])
}

/// `KpiSource.to_dict()`: the eight snake_case fields of the structured address, in their order.
fn source_value(source: &KpiSource) -> JsonValue {
    JsonValue::Object(vec![
        ("import".to_string(), option_text(&source.import_key)),
        ("instance".to_string(), option_text(&source.instance)),
        ("path".to_string(), JsonValue::Array(source.path.iter().map(address_step_value).collect())),
        ("member".to_string(), option_text(&source.member)),
        ("assembly".to_string(), option_text(&source.assembly)),
        ("name".to_string(), JsonValue::String(source.name.clone())),
        ("display_name".to_string(), option_text(&source.display_name)),
        ("label".to_string(), option_text(&source.label)),
    ])
}

/// `KpiAddressStep.to_dict()`: its two JSON keys, `import` and `instance`.
fn address_step_value(step: &KpiAddressStep) -> JsonValue {
    JsonValue::Object(vec![
        ("import".to_string(), JsonValue::String(step.import_key.clone())),
        ("instance".to_string(), option_text(&step.instance)),
    ])
}

/// An optional Python `str` field of a KPI entry or source.
fn option_text(value: &Option<String>) -> JsonValue {
    value.as_ref().map_or(JsonValue::Null, |text| JsonValue::String(text.clone()))
}

/// An optional uncertainty-band float, written with the same float rule as an entry's value.
fn option_float(value: Option<f64>) -> JsonValue {
    value.map_or(JsonValue::Null, JsonValue::Float)
}

/// `json.encoder.py_encode_basestring_ascii` of the shared component crate: strings and object keys alike.
fn json_string(value: &str) -> String {
    encode_py_string_ascii(&PyString::from(value))
}

/// `json.encoder._floatstr`: bare non-finite tokens, Python's `float.__repr__` for a finite float.
fn float_text(value: f64) -> String {
    if value.is_nan() {
        return "NaN".to_string();
    }
    if value == f64::INFINITY {
        return "Infinity".to_string();
    }
    if value == f64::NEG_INFINITY {
        return "-Infinity".to_string();
    }
    py_float_repr(value)
}

/// Python's `json.dump(..., indent=5)` of one value, appended to `text` at nesting level `depth`.
fn render_value(value: &JsonValue, depth: usize, text: &mut String) {
    match value {
        JsonValue::Null => text.push_str("null"),
        JsonValue::String(value) => text.push_str(&json_string(value)),
        JsonValue::Float(value) => text.push_str(&float_text(*value)),
        JsonValue::Integer(value) => text.push_str(&value.to_string()),
        JsonValue::Array(items) => {
            if items.is_empty() {
                text.push_str("[]");
                return;
            }
            text.push_str("[\n");
            for (index, item) in items.iter().enumerate() {
                if index > 0 {
                    text.push(ITEM_SEPARATOR);
                    text.push('\n');
                }
                indent(text, depth + 1);
                render_value(item, depth + 1, text);
            }
            text.push('\n');
            indent(text, depth);
            text.push(']');
        }
        JsonValue::Object(members) => {
            if members.is_empty() {
                text.push_str("{}");
                return;
            }
            text.push_str("{\n");
            for (index, (key, member)) in members.iter().enumerate() {
                if index > 0 {
                    text.push(ITEM_SEPARATOR);
                    text.push('\n');
                }
                indent(text, depth + 1);
                text.push_str(&json_string(key));
                text.push_str(KEY_SEPARATOR);
                render_value(member, depth + 1, text);
            }
            text.push('\n');
            indent(text, depth);
            text.push('}');
        }
    }
}

/// `indent=5`: five spaces for each of the value's nesting levels.
fn indent(text: &mut String, depth: usize) {
    for _ in 0..depth {
        text.push_str(INDENT);
    }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::*;
    use crate::kpi_computation::compute_kpis::{SortedBuildingKpis, TaggedKpiEntries};
    use crate::{KpiTagEnumClass, KpiValue};

    /// One building with one tagged entry, the smallest collection that shows every nesting level.
    fn collection_of(entry: KpiEntry) -> SortedKpiCollection {
        SortedKpiCollection {
            buildings: vec![SortedBuildingKpis {
                building: "BUI1".to_string(),
                tags: vec![TaggedKpiEntries {
                    tag: KpiTagEnumClass::General.value().to_string(),
                    entries: vec![("key".to_string(), entry)],
                }],
            }],
        }
    }

    /// A derived KPI with a unit and value the test chooses, and no source to keep the text short.
    fn entry(unit: &str, value: Option<KpiValue>) -> KpiEntry {
        KpiEntry::derived("KPI", unit, value, KpiTagEnumClass::General)
    }

    /// An empty collection is `{}`, not an object with a newline or a trailing newline.
    #[test]
    fn an_empty_collection_writes_an_empty_object() {
        let text = write_kpis_to_json_file(Some(&SortedKpiCollection::default())).unwrap();
        assert_eq!(text, "{}");
    }

    /// Every object level adds five spaces, members end in a comma, and the file ends with its outermost brace.
    #[test]
    fn an_indent_of_five_writes_one_member_per_line() {
        let entry = entry("kWh", Some(KpiValue::Number(1.0)));
        let text = write_kpis_to_json_file(Some(&collection_of(entry))).unwrap();
        assert!(
            text.starts_with("{\n     \"BUI1\": {\n          \"General\": {\n               \"key\": {\n"),
            "{text}"
        );
        assert!(text.contains("\n                    \"name\": \"KPI\",\n"), "{text}");
        assert!(text.contains("\n                    \"value\": 1.0,\n"), "{text}");
        assert!(text.ends_with("\n     }\n}"), "{text}");
        assert!(!text.contains(", \n"), "{text}");
    }

    /// `ensure_ascii=True` escapes a non-ASCII unit as one lower-case BMP escape, not as UTF-8 bytes.
    #[test]
    fn a_non_ascii_unit_is_escaped() {
        let text = write_kpis_to_json_file(Some(&collection_of(entry("°C", None)))).unwrap();
        assert!(text.contains("\"unit\": \"\\u00b0C\""), "{text}");
        assert!(!text.contains('°'), "{text}");
    }

    /// An astral character is a UTF-16 surrogate pair, and a NaN is a bare token rather than a quoted string.
    #[test]
    fn astral_characters_are_paired_and_nan_is_bare() {
        let text =
            write_kpis_to_json_file(Some(&collection_of(entry("😀", Some(KpiValue::Number(f64::NAN)))))).unwrap();
        assert!(text.contains("\"unit\": \"\\ud83d\\ude00\""), "{text}");
        assert!(text.contains("\"value\": NaN"), "{text}");
    }

    /// Python's three non-finite tokens are bare, an int keeps its kind, and `None` is `null`.
    #[test]
    fn python_s_number_kinds_are_written_as_python_writes_them() {
        for (value, written) in [
            (KpiValue::Number(f64::NAN), "NaN"),
            (KpiValue::Number(f64::INFINITY), "Infinity"),
            (KpiValue::Number(f64::NEG_INFINITY), "-Infinity"),
            (KpiValue::Integer(0), "0"),
            (KpiValue::Text("n/a".to_string()), "\"n/a\""),
        ] {
            let text = write_kpis_to_json_file(Some(&collection_of(entry("-", Some(value))))).unwrap();
            assert!(text.contains(&format!("\"value\": {written}")), "{text}");
        }
        let text = write_kpis_to_json_file(Some(&collection_of(entry("-", None)))).unwrap();
        assert!(text.contains("\"value\": null"), "{text}");
    }

    /// A source's empty path is `[]`, and a nonempty path is a five-space-indented array of step objects.
    #[test]
    fn a_source_path_is_an_array_of_step_objects() {
        let mut site = entry("kWh", None);
        site.source = Some(KpiSource::for_component("Car1", "Car", Vec::new(), None, None, None));
        let text = write_kpis_to_json_file(Some(&collection_of(site))).unwrap();
        assert!(text.contains("\"path\": []"), "{text}");
        let step = KpiAddressStep { import_key: "pv".to_string(), instance: Some("east".to_string()) };
        let mut member = entry("kWh", None);
        member.source = Some(KpiSource::for_component("PV", "PVSystem", vec![step], None, None, None));
        let text = write_kpis_to_json_file(Some(&collection_of(member))).unwrap();
        assert!(text.contains("\"path\": [\n                              {\n"), "{text}");
        assert!(text.contains("\"import\": \"pv\""), "{text}");
        assert!(text.contains("\"instance\": \"east\""), "{text}");
    }

    /// Without `COMPUTE_KPIS` Python raises `ValueError`; the writer's `None` names the missing option.
    #[test]
    fn a_run_without_computed_kpis_is_refused() {
        let refusal = write_kpis_to_json_file(None).unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("PostProcessingOptions.COMPUTE_KPIS"), "{}", refusal.message);
    }

    /// The sibling writes the same text under `ALL_KPIS_FILE_NAME` in the given result directory.
    #[test]
    fn the_sibling_writes_the_text_to_all_kpis_json() {
        let directory = std::env::temp_dir().join(format!("hisim_all_kpis_test_{}", std::process::id()));
        fs::create_dir_all(&directory).unwrap();
        let path: PathBuf = directory.join(ALL_KPIS_FILE_NAME);
        let collection = collection_of(entry("kWh", None));
        write_kpis_to_json_file_in_result_directory(&directory, Some(&collection)).unwrap();
        let written = fs::read_to_string(&path).unwrap();
        fs::remove_file(&path).unwrap();
        fs::remove_dir(&directory).unwrap();
        assert_eq!(written, write_kpis_to_json_file(Some(&collection)).unwrap());
    }
}
