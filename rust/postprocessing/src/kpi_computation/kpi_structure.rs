//! `hisim/postprocessing/kpi_computation/kpi_structure.py`: one KPI entry, its tag and source, and the helpers a
//! component's KPIs are computed with.
//!
//! An entry serializes as `KpiEntry.to_dict` writes it into `all_kpis.json`: camelCase keys for the entry
//! (`nameOfSourceComponent`, `valueMin`), the tag as its value (`"Heat Distribution System"`), and the source with the
//! snake_case keys `KpiSource` pins. A component KPI carries its component's [`KpiSource`]; a derived KPI none.
//!
//! [`KpiTagEnumClass`] is generated from the Python (`python -m tests.rust_references.enum_mirror --write`).

mod members;

use hisim_component::numbers::py_float_repr;
use hisim_component::{numpy_reductions, py_str_repr, Refusal, WireEnum};
use serde::{Deserialize, Deserializer, Serialize, Serializer};

pub use members::KpiTagEnumClass;

/// `KpiAddressStep`: one step of a component's address path, the import it came through and that import's instance.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct KpiAddressStep {
    /// `import_key`, the import's key (JSON `import`); never empty.
    #[serde(rename = "import")]
    pub import_key: String,
    /// The instance key of that import, or `None` if the import has none.
    pub instance: Option<String>,
}

/// `KpiSource`: the structured address of the component a KPI entry is reported for.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct KpiSource {
    /// `import_key`: the key of the import the component came from (JSON `import`); `None` for a component written
    /// directly into the energy system.
    #[serde(rename = "import")]
    pub import_key: Option<String>,
    /// The instance key of that import; `None` if the import has none, and for a site component.
    pub instance: Option<String>,
    /// Every address step from the energy system down to the component, outermost first; empty for a site component.
    pub path: Vec<KpiAddressStep>,
    /// The component's name inside its assembly, or its plain component name (`ComponentID.name`).
    pub member: Option<String>,
    /// The library path of the innermost owning assembly.
    pub assembly: Option<String>,
    /// The runtime name (`Component.component_name`, `ComponentID.key`) the KPI key is qualified with.
    pub name: String,
    /// The English default label.
    pub display_name: Option<String>,
    /// The request's own name for the system; `None` today.
    pub label: Option<String>,
}

impl KpiSource {
    /// `KpiSource.for_component`: the source of a component's KPIs from its identity and its display configuration.
    ///
    /// `key` is `ComponentID.key`, `member` `ComponentID.name`, `path` and `assembly` the identity's address (empty and
    /// `None` for a component written directly into the energy system); the display name is the identity's rendered
    /// one, else `pretty_name`, else the member.
    #[must_use]
    pub fn for_component(
        key: &str,
        member: &str,
        path: Vec<KpiAddressStep>,
        assembly: Option<&str>,
        rendered_display_name: Option<&str>,
        pretty_name: Option<&str>,
    ) -> Self {
        let outermost = path.first().cloned();
        let display_name = [rendered_display_name, pretty_name, Some(member)]
            .into_iter()
            .flatten()
            .find(|name| !name.is_empty())
            .unwrap_or(member);
        Self {
            import_key: outermost.as_ref().map(|step| step.import_key.clone()),
            instance: outermost.and_then(|step| step.instance),
            path,
            member: Some(member.to_string()),
            assembly: assembly.map(str::to_string),
            name: key.to_string(),
            display_name: Some(display_name.to_string()),
            label: None,
        }
    }

    /// `repr(KpiSource)` of Python's frozen dataclass, for a refusal that names two differing sources.
    ///
    /// `keyed_component_entries` writes `{known}` and `{source}` into its message; Python's f-string asks the
    /// dataclass for `repr`, not for its JSON form. The address path is a tuple of `KpiAddressStep` reprs.
    #[must_use]
    pub fn python_repr(&self) -> String {
        format!(
            "KpiSource(import_key={}, instance={}, path={}, member={}, assembly={}, name={}, display_name={}, \
             label={})",
            python_option_string(&self.import_key),
            python_option_string(&self.instance),
            python_path_repr(&self.path),
            python_option_string(&self.member),
            python_option_string(&self.assembly),
            py_str_repr(&self.name),
            python_option_string(&self.display_name),
            python_option_string(&self.label),
        )
    }
}

/// `repr` of an optional string field of a Python dataclass: `None`, or the string's Python `repr`.
fn python_option_string(value: &Option<String>) -> String {
    value.as_ref().map_or_else(|| "None".to_string(), |text| py_str_repr(text))
}

/// `repr` of a tuple of `KpiAddressStep` dataclasses, with Python's comma for a one-element tuple.
fn python_path_repr(path: &[KpiAddressStep]) -> String {
    let steps: Vec<String> = path
        .iter()
        .map(|step| {
            format!(
                "KpiAddressStep(import_key={}, instance={})",
                py_str_repr(&step.import_key),
                python_option_string(&step.instance)
            )
        })
        .collect();
    match steps.len() {
        0 => "()".to_string(),
        1 => format!("({},)", steps[0]),
        _ => format!("({})", steps.join(", ")),
    }
}

/// `KpiEntry.value`: a number or a descriptive string.
///
/// A Python `int` stays an integer on the wire, a `float` a float. A NaN number serializes as `null` here, where
/// Python's `json.dump` writes `NaN`; writing `all_kpis.json` (bead 4fhq.37.6) decides how a NaN KPI is written.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum KpiValue {
    /// A Python `int`, such as a count of starts. It is read first so an integer token stays an integer: a
    /// `f64` visitor would accept `1` and `all_kpis.json` would then write `1.0` where Python wrote `1`.
    Integer(i64),
    /// A Python `float`.
    Number(f64),
    /// A descriptive, non-numeric value.
    Text(String),
}

/// `KpiEntry`: one KPI entry, in the wire format of `all_kpis.json`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct KpiEntry {
    /// The human-readable name of the KPI.
    pub name: String,
    /// The unit of the value (`"kWh"`, `"EUR"`, `"°C"`).
    pub unit: String,
    /// The value, or `None` if it was not computed.
    pub value: Option<KpiValue>,
    /// An optional description; a component writes its runtime name here.
    pub description: Option<String>,
    /// The tag the KPI is grouped under, written as the member's value.
    #[serde(default, serialize_with = "tag_as_value", deserialize_with = "tag_from_value")]
    pub tag: Option<KpiTagEnumClass>,
    /// Deprecated: the runtime name of the component the KPI is reported for, always `source.name`.
    pub name_of_source_component: Option<String>,
    /// The component's address; `None` for a derived KPI.
    pub source: Option<KpiSource>,
    /// The lower end of an uncertainty band (`roadmap/cost_spec.md` §7.3); unset by the legacy KPIs.
    pub value_min: Option<f64>,
    /// The upper end of an uncertainty band; unset by the legacy KPIs.
    pub value_max: Option<f64>,
}

/// The tag as `KpiEntry`'s encoder writes it: the member's value, or `null`.
pub(crate) fn tag_as_value<S: Serializer>(tag: &Option<KpiTagEnumClass>, serializer: S) -> Result<S::Ok, S::Error> {
    match tag {
        Some(tag) => serializer.serialize_str(tag.value()),
        None => serializer.serialize_none(),
    }
}

/// The tag as `KpiEntry.to_dict` wrote it, read back through the Python enum's accepted spellings.
///
/// # Errors
/// A `ValueError`-shaped decode error when the wire holds a tag that names no member.
fn tag_from_value<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Option<KpiTagEnumClass>, D::Error> {
    let written = Option::<String>::deserialize(deserializer)?;
    written
        .map(|tag| {
            KpiTagEnumClass::from_wire(&tag)
                .ok_or_else(|| serde::de::Error::custom(format!("unknown KpiTagEnumClass tag '{tag}'")))
        })
        .transpose()
}

impl KpiEntry {
    /// `KpiEntry(name=..., unit=..., value=..., tag=..., description=...)`, the form a component's KPIs construct:
    /// no source yet (`component_kpi_entries` stamps it) and no uncertainty band.
    #[must_use]
    pub fn new(name: &str, unit: &str, value: Option<KpiValue>, tag: KpiTagEnumClass, description: &str) -> Self {
        Self {
            name: name.to_string(),
            unit: unit.to_string(),
            value,
            description: Some(description.to_string()),
            ..Self::derived(name, unit, None, tag)
        }
    }

    /// `KpiEntry(name=..., unit=..., value=..., tag=...)` of a derived KPI: no description, no source and no
    /// uncertainty band, as `KpiPreparation` constructs the general KPIs.
    #[must_use]
    pub fn derived(name: &str, unit: &str, value: Option<KpiValue>, tag: KpiTagEnumClass) -> Self {
        Self {
            name: name.to_string(),
            unit: unit.to_string(),
            value,
            description: None,
            tag: Some(tag),
            name_of_source_component: None,
            source: None,
            value_min: None,
            value_max: None,
        }
    }

    /// `KpiEntry.require_consistent_source`: fill the deprecated `name_of_source_component` from the source.
    ///
    /// # Errors
    /// Python's `ValueError` when the deprecated field names another component than `source.name`.
    pub fn require_consistent_source(&mut self, place: &str) -> Result<(), Refusal> {
        let Some(source) = &self.source else { return Ok(()) };
        match &self.name_of_source_component {
            Some(named) if *named != source.name => Err(Refusal::value_error(format!(
                "{place}: the KPI entry '{}' names two different sources: source.name '{}' and \
                 nameOfSourceComponent '{named}'. The deprecated field must equal source.name.",
                self.name, source.name
            ))),
            Some(_) => Ok(()),
            None => {
                self.name_of_source_component = Some(source.name.clone());
                Ok(())
            }
        }
    }

    /// The entry as `json.dumps(entry.to_dict())` writes it, keys in `to_dict`'s order.
    ///
    /// # Errors
    /// A `ValueError` refusal if serde cannot write the entry.
    pub fn to_json(&self) -> Result<String, Refusal> {
        serde_json::to_string(self)
            .map_err(|error| Refusal::value_error(format!("The KPI entry '{}' is not writable: {error}.", self.name)))
    }
}

/// `KpiHelperClass`: the helpers a component's KPIs are computed with.
pub struct KpiHelperClass;

impl KpiHelperClass {
    /// `compute_total_energy_from_power_timeseries`: the energy in kWh of a power series in W sampled every
    /// `time_resolution_in_seconds`, `Series.sum() * time_resolution_in_seconds / 3.6e6`; `0.0` for an empty series.
    #[must_use]
    pub fn compute_total_energy_from_power_timeseries(
        power_timeseries_in_watt: &[f64],
        time_resolution_in_seconds: f64,
    ) -> f64 {
        if power_timeseries_in_watt.is_empty() {
            return 0.0;
        }
        numpy_reductions::nansum(power_timeseries_in_watt) * time_resolution_in_seconds / 3.6e6
    }

    /// `compute_storage_losses_in_kilowatt_hour`: what went into a storage, minus what came out, minus what it still
    /// holds more at the end than at the start.
    ///
    /// # Errors
    /// Python's `ValueError` when the charged or the discharged energy is negative: a signed sum passed where a
    /// magnitude belongs.
    pub fn compute_storage_losses_in_kilowatt_hour(
        charged_energy_in_kilowatt_hour: f64,
        discharged_energy_in_kilowatt_hour: f64,
        stored_energy_increase_in_kilowatt_hour: f64,
    ) -> Result<f64, Refusal> {
        if charged_energy_in_kilowatt_hour < 0.0 || discharged_energy_in_kilowatt_hour < 0.0 {
            return Err(Refusal::value_error(format!(
                "The charged and the discharged energy of a storage are magnitudes, at least 0; got {} kWh charged and \
                 {} kWh discharged.",
                py_float_repr(charged_energy_in_kilowatt_hour),
                py_float_repr(discharged_energy_in_kilowatt_hour)
            )));
        }
        Ok(charged_energy_in_kilowatt_hour
            - discharged_energy_in_kilowatt_hour
            - stored_energy_increase_in_kilowatt_hour)
    }

    /// `compute_mean_max_min_values`: `(np.mean, np.max, np.min)` of the values.
    ///
    /// # Errors
    /// numpy's `ValueError` for no values, which `np.max` raises after `np.mean` warned.
    pub fn compute_mean_max_min_values(values: &[f64]) -> Result<(f64, f64, f64), Refusal> {
        Ok((numpy_reductions::mean(values), numpy_reductions::max(values)?, numpy_reductions::min(values)?))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn site_source(name: &str) -> KpiSource {
        KpiSource::for_component(name, name, Vec::new(), None, None, None)
    }

    /// An entry writes the keys of `to_dict` in its order, the tag as its value and the source in snake_case.
    #[test]
    fn an_entry_writes_python_s_keys() {
        let mut entry = KpiEntry::new(
            "Mean flow temperature of heat distribution system",
            "°C",
            Some(KpiValue::Number(31.5)),
            KpiTagEnumClass::HeatDistributionSystem,
            "HeatDistributionSystem",
        );
        entry.source = Some(site_source("HeatDistributionSystem"));
        entry.require_consistent_source("test").unwrap();
        let written: serde_json::Value = serde_json::from_str(&entry.to_json().unwrap()).unwrap();
        let keys: Vec<&String> = written.as_object().unwrap().keys().collect();
        let mut expected = vec![
            "name",
            "unit",
            "value",
            "description",
            "tag",
            "nameOfSourceComponent",
            "source",
            "valueMin",
            "valueMax",
        ];
        expected.sort_unstable();
        assert_eq!(keys, expected);
        assert_eq!(written["tag"], KpiTagEnumClass::HeatDistributionSystem.value());
        assert_eq!(written["nameOfSourceComponent"], "HeatDistributionSystem");
        let source_keys: Vec<&String> = written["source"].as_object().unwrap().keys().collect();
        let mut expected_source =
            vec!["import", "instance", "path", "member", "assembly", "name", "display_name", "label"];
        expected_source.sort_unstable();
        assert_eq!(source_keys, expected_source);
    }

    /// A JSON integer stays an int and a JSON float a float, so `all_kpis.json` writes Python's number kind.
    #[test]
    fn an_entry_reads_python_s_two_number_kinds() {
        let wire = |value: &str| {
            format!(
                r#"{{"name":"x","unit":"-","value":{value},"description":null,"tag":"General",
                    "nameOfSourceComponent":null,"source":null,"valueMin":null,"valueMax":null}}"#
            )
        };
        let integer: KpiEntry = serde_json::from_str(&wire("1")).unwrap();
        assert_eq!(integer.value, Some(KpiValue::Integer(1)));
        let float: KpiEntry = serde_json::from_str(&wire("1.0")).unwrap();
        assert_eq!(float.value, Some(KpiValue::Number(1.0)));
        assert_eq!(serde_json::to_string(&integer.value).unwrap(), "1");
        assert_eq!(serde_json::to_string(&float.value).unwrap(), "1.0");
    }

    /// An entry read back from `to_dict`'s wire form keeps its tag as a value and its optional fields.
    #[test]
    fn an_entry_is_read_from_python_s_wire_form() {
        let wire = r#"{"name":"Battery losses","unit":"kWh","value":1.5,"description":null,
            "tag":"Battery","nameOfSourceComponent":null,"source":null,"valueMin":null,"valueMax":null}"#;
        let entry: KpiEntry = serde_json::from_str(wire).unwrap();
        assert_eq!(entry.tag, Some(KpiTagEnumClass::Battery));
        assert_eq!(entry.value, Some(KpiValue::Number(1.5)));
        assert_eq!(entry.description, None);
        assert_eq!(entry.name, "Battery losses");
        let written: serde_json::Value = serde_json::from_str(&entry.to_json().unwrap()).unwrap();
        assert_eq!(written["tag"], KpiTagEnumClass::Battery.value());
        assert_eq!(written["value"], 1.5);
    }

    /// A site component's source has no import and an empty path; an assembly member's import is its first step.
    #[test]
    fn a_source_s_import_is_its_first_step() {
        let site = site_source("Building");
        assert_eq!((site.import_key.as_deref(), site.instance.as_deref(), site.path.len()), (None, None, 0));
        assert_eq!(site.display_name.as_deref(), Some("Building"));
        let steps = vec![
            KpiAddressStep { import_key: "pv".into(), instance: Some("east".into()) },
            KpiAddressStep { import_key: "inner".into(), instance: None },
        ];
        let member = KpiSource::for_component("pv-east-PVSystem", "PVSystem", steps, Some("lib/pv"), None, Some("PV"));
        assert_eq!(member.import_key.as_deref(), Some("pv"));
        assert_eq!(member.instance.as_deref(), Some("east"));
        assert_eq!(member.display_name.as_deref(), Some("PV"));
        assert_eq!(member.name, "pv-east-PVSystem");
    }

    /// A refusal that quotes a source writes Python's dataclass repr, with a tuple of step reprs for its path.
    #[test]
    fn a_source_s_python_repr_names_every_field() {
        let source = site_source("Car1");
        assert_eq!(
            source.python_repr(),
            "KpiSource(import_key=None, instance=None, path=(), member='Car1', assembly=None, name='Car1', \
             display_name='Car1', label=None)"
        );
        let step = KpiAddressStep { import_key: "pv".into(), instance: Some("east".into()) };
        let member = KpiSource::for_component("pv-east-PV", "PV", vec![step], None, None, None);
        assert!(member.python_repr().contains("path=(KpiAddressStep(import_key='pv', instance='east'),)"));
    }

    /// A deprecated name that differs from the source is refused, one that agrees is kept, and none is filled.
    #[test]
    fn the_deprecated_name_must_be_the_source_s() {
        let mut entry = KpiEntry::new("x", "kWh", None, KpiTagEnumClass::General, "A");
        entry.require_consistent_source("test").unwrap();
        assert_eq!(entry.name_of_source_component, None);
        entry.source = Some(site_source("A"));
        entry.name_of_source_component = Some("B".into());
        assert_eq!(entry.require_consistent_source("test").unwrap_err().class_name, "ValueError");
        entry.name_of_source_component = Some("A".into());
        entry.require_consistent_source("test").unwrap();
    }

    /// The energy of a power series is its sum times the step over 3.6e6, positive power giving positive energy.
    #[test]
    fn energy_is_the_sum_of_power_times_the_step() {
        let power: Vec<f64> = (0..1000).map(|index| 1000.0 + f64::from(index % 7)).collect();
        let energy = KpiHelperClass::compute_total_energy_from_power_timeseries(&power, 900.0);
        assert_eq!(energy, numpy_reductions::sum(&power) * 900.0 / 3.6e6);
        assert!(energy > 1000.0 * 1000.0 * 900.0 / 3.6e6 - 1e-9);
        assert_eq!(KpiHelperClass::compute_total_energy_from_power_timeseries(&[], 60.0), 0.0);
    }

    /// A storage that ends as full as it started lost what went in and did not come out; a negative magnitude is
    /// refused.
    #[test]
    fn storage_losses_balance_in_out_and_held() {
        let lost = KpiHelperClass::compute_storage_losses_in_kilowatt_hour(10.0, 2.0, 7.0).unwrap();
        assert_eq!(lost, 1.0);
        assert_eq!(KpiHelperClass::compute_storage_losses_in_kilowatt_hour(5.0, 5.0, 0.0).unwrap(), 0.0);
        let refusal = KpiHelperClass::compute_storage_losses_in_kilowatt_hour(-1.0, 2.0, 0.0).unwrap_err();
        assert!(refusal.message.contains("-1.0 kWh charged"), "{}", refusal.message);
    }

    /// The mean lies between the extremes, which are values of the series; no values is numpy's ValueError.
    #[test]
    fn mean_max_min_bracket_each_other() {
        let values: Vec<f64> = (0..500).map(|index| 30.0 + 5.0 * f64::from(index).sin()).collect();
        let (mean, max, min) = KpiHelperClass::compute_mean_max_min_values(&values).unwrap();
        assert!(min <= mean && mean <= max);
        assert!(values.contains(&max) && values.contains(&min));
        assert!(KpiHelperClass::compute_mean_max_min_values(&[]).is_err());
    }
}
