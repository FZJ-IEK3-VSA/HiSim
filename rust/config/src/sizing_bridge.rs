//! `hisim/energy_system/sizing_bridge.py`: what the sizing kernel is told, and what it did.
//!
//! `configured_json` holds each entry's complete written `config` block; `sources_json` is the bridged
//! `sizing_sources` mapping. [`resolve_sizing`] binds those to the committed manifest's laws, converts each written
//! block into the hand-over form a component crate reads, runs [`SizingFactEngine`] and keeps its report or failure.
//! [`sized_system_json`] writes the answer `tests/rust_twins/test_sized_system.py` compares with Python.

use std::collections::BTreeMap;
use std::fmt;

use hisim_component::Refusal;
use hisim_wiring::path_resolver::PathResolver;
use serde::de::{MapAccess, Visitor};
use serde::ser::SerializeMap;
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use serde_json::Value;

use crate::context::RunPaths;
use crate::contributions::ClassCode;
use crate::engine::{parse_sources, SizingFactEngine, SourceReference};
use crate::report::ResolutionReport;
use crate::sizing::{ClassSpec, ManifestClass, WrittenConfig};

/// One entry of `configured_json`, with its `config` object kept in its written field order.
#[derive(Debug, Clone, Deserialize)]
struct ConfiguredEntry {
    /// The component's name.
    name: String,
    /// The configuration class's dotted path.
    config_class: String,
    /// The written `config` block, before sizing.
    #[serde(deserialize_with = "deserialize_ordered_object")]
    config: Vec<(String, Value)>,
}

/// `sizing_sources_bridge`: the bridged consumer-to-fact-to-reference mapping the kernel reads.
///
/// # Errors
/// A `ValueError` for JSON that is not an object of objects.
pub fn sizing_sources_bridge(
    sources_json: &str,
) -> Result<BTreeMap<String, BTreeMap<String, SourceReference>>, Refusal> {
    parse_sources(sources_json)
}

/// `sized_handover`: one resolved configuration in the hand-over `Fields` shape the planner reads.
///
/// `sized_system_json` writes the *written* `config` block a record carries; a component is instead declared from
/// `config.to_json()`, with its identity, enum values and expanded `${var}` paths. The record reader's codec is the
/// one conversion, applied here to the block `resolve_sizing` gave back, so no realized record is needed in between.
///
/// # Errors
/// An `EnergySystemClassBindingError` for a foreign field, an unknown enum member or a missing field, and `EF-04`
/// for a path variable the roots do not register.
pub fn sized_handover(config: &WrittenConfig, resolver: &PathResolver) -> Result<Value, Refusal> {
    hisim_wiring::realized_config_of_written(&config.written, &config.class.fields, &config.name, resolver)
}

/// `SizingOutcome`: the sized configurations, the report, the component names and the kernel's failure, if any.
#[derive(Debug, Clone)]
pub struct SizingOutcome {
    /// The resolved configurations in input order, empty after a failure.
    pub configs: Vec<WrittenConfig>,
    /// The report as far as the engine got.
    pub report: ResolutionReport,
    /// The component names, in the same order as the configurations.
    pub names: Vec<String>,
    /// The kernel's first failure, `None` when every field resolved.
    pub failure: Option<Refusal>,
}

/// `resolve_sizing`: run the kernel over a configured system and record what it resolved or the failure it stopped at.
///
/// # Errors
/// A `ValueError` for unreadable input JSON or an unknown configuration class, and the registry's
/// `NotImplementedError` for an unported contribution of a class this system needs. A failure of the kernel itself
/// is recorded in [`SizingOutcome::failure`], as Python's bridge records it.
pub fn resolve_sizing(
    configured_json: &str,
    sources_json: &str,
    paths: &RunPaths,
    code: &dyn ClassCode,
) -> Result<SizingOutcome, Refusal> {
    let entries: Vec<ConfiguredEntry> = serde_json::from_str(configured_json)
        .map_err(|problem| Refusal::value_error(format!("the configured system is not readable: {problem}")))?;
    let manifest: BTreeMap<String, ManifestClass> =
        serde_json::from_str(include_str!("../../energy_system/config_manifest.json"))
            .map_err(|problem| Refusal::value_error(format!("the config manifest is not readable: {problem}")))?;
    let mut by_config_class = BTreeMap::new();
    for (_, class) in manifest {
        by_config_class.entry(class.config_class.clone()).or_insert(class);
    }
    let resolver = paths.resolver()?;
    let sources = sizing_sources_bridge(sources_json)?;
    let mut configs = Vec::with_capacity(entries.len());
    let mut names = Vec::with_capacity(entries.len());
    for entry in entries {
        let declaration = by_config_class.get(&entry.config_class).ok_or_else(|| {
            Refusal::new("KeyError", format!("no configuration class {:?} in the config manifest.", entry.config_class))
        })?;
        let class = ClassSpec::from_manifest(declaration, code)?;
        configs.push(WrittenConfig::from_written(&entry.name, &entry.config_class, &entry.config, class, &resolver)?);
        names.push(entry.name);
    }
    let mut engine = SizingFactEngine::new(None, sources, paths.clone(), code);
    match engine.resolve_all(configs) {
        Ok(resolved) => Ok(SizingOutcome { configs: resolved, report: engine.report.clone(), names, failure: None }),
        Err(error) => {
            Ok(SizingOutcome { configs: Vec::new(), report: engine.report.clone(), names, failure: Some(error) })
        }
    }
}

/// The answer of `hisim_rust_engine.sized_system`: entries, lookups and a failure, as JSON text.
///
/// Every configuration is written back in the class's field order, with an enum by its member's name. A kernel
/// failure empties the entries and writes `"<class>: <message>"`, as the Python bridge's outcome does.
#[must_use]
pub fn sized_system_json(configured_json: &str, sources_json: &str, paths: &RunPaths, code: &dyn ClassCode) -> String {
    let outcome = match resolve_sizing(configured_json, sources_json, paths, code) {
        Ok(outcome) => outcome,
        Err(error) => return failure_json(&error),
    };
    let entries = if outcome.failure.is_none() {
        outcome
            .configs
            .iter()
            .map(|config| EntryOut { name: config.name.clone(), config: OrderedObject(config.written.clone()) })
            .collect()
    } else {
        Vec::new()
    };
    let response = SizedSystemResponse {
        entries,
        lookups: outcome.report.lookups_json(),
        failure: outcome.failure.map(|error| error.python_message()),
    };
    serde_json::to_string(&response).unwrap_or_else(|problem| {
        failure_json(&Refusal::value_error(format!("the sized system is not writable: {problem}")))
    })
}

/// The answer when the kernel or its input fails before any configuration can be returned.
#[must_use]
pub fn failure_json(failure: &Refusal) -> String {
    let text = serde_json::to_string(&failure.python_message()).unwrap_or_else(|_| String::from("\"ValueError\""));
    format!("{{\"entries\":[],\"lookups\":[],\"failure\":{text}}}")
}

/// One configuration as the response's `{"name", "config"}` entry.
#[derive(Debug, Serialize)]
struct EntryOut {
    /// The component's name.
    name: String,
    /// The written `config` block, in the class's field order.
    config: OrderedObject,
}

/// The whole response, with `failure: null` on a successful run.
#[derive(Debug, Serialize)]
struct SizedSystemResponse {
    /// Every resolved configuration, or an empty list after a failure.
    entries: Vec<EntryOut>,
    /// `ResolutionReport.to_dict`'s lookups.
    lookups: Vec<Value>,
    /// `"<class>: <message>"`, or `null`.
    failure: Option<String>,
}

/// A JSON object whose entries are serialized in their written order, whatever `serde_json::Map` does internally.
#[derive(Debug)]
struct OrderedObject(Vec<(String, Value)>);

impl Serialize for OrderedObject {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: Serializer,
    {
        let mut map = serializer.serialize_map(Some(self.0.len()))?;
        for (key, value) in &self.0 {
            map.serialize_entry(key, value)?;
        }
        map.end()
    }
}

/// Read a JSON object into an ordered vector, so a written `config` block keeps the class's field order.
fn deserialize_ordered_object<'de, D>(deserializer: D) -> Result<Vec<(String, Value)>, D::Error>
where
    D: Deserializer<'de>,
{
    struct OrderedObjectVisitor;

    impl<'de> Visitor<'de> for OrderedObjectVisitor {
        type Value = Vec<(String, serde_json::Value)>;

        fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
            formatter.write_str("a JSON object of written configuration fields")
        }

        fn visit_map<A>(self, mut map: A) -> Result<Self::Value, A::Error>
        where
            A: MapAccess<'de>,
        {
            let mut entries = Vec::new();
            while let Some((key, value)) = map.next_entry::<String, serde_json::Value>()? {
                entries.push((key, value));
            }
            Ok(entries)
        }
    }

    deserializer.deserialize_map(OrderedObjectVisitor)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::contributions::Contribution;
    use crate::laws::FunctionLaw;

    /// The written field order survives parsing, which a `BTreeMap` of the object would not.
    #[test]
    fn a_written_config_keeps_its_field_order() {
        let text = r#"{"name":"x","config_class":"C","config":{"second":2,"first":1}}"#;
        let entry: ConfiguredEntry = serde_json::from_str(text).expect("an entry");
        assert_eq!(entry.config.iter().map(|(key, _)| key.as_str()).collect::<Vec<_>>(), ["second", "first"]);
    }

    /// A failing run's answer keeps the Python exception class and message in one string.
    #[test]
    fn a_failure_names_its_python_class_and_message() {
        let answer: Value =
            serde_json::from_str(&failure_json(&Refusal::new("ConfigSizingError", "no provider"))).expect("an answer");
        assert_eq!(answer["entries"], serde_json::json!([]));
        assert_eq!(answer["lookups"], serde_json::json!([]));
        assert_eq!(answer["failure"], Value::String(String::from("ConfigSizingError: no provider")));
    }

    /// The bridged sources keep a scalar reference and a list of references apart.
    #[test]
    fn a_sources_bridge_keeps_scalar_and_many_references() {
        let sources = sizing_sources_bridge(r#"{"battery":{"pv_peak_power_in_watt":["pv.pv_peak_power_in_watt"]},"building":{"weather_identity":"Weather.weather_identity"}}"#)
            .expect("sources");
        assert_eq!(
            sources["building"]["weather_identity"],
            SourceReference::One(String::from("Weather.weather_identity"))
        );
        assert!(matches!(sources["battery"]["pv_peak_power_in_watt"], SourceReference::Many(_)));
    }

    /// A field the authored file left `AUTO` reaches the planner as its resolved value, not as the sentinel.
    #[test]
    fn a_sized_field_reaches_the_hand_over_concrete() {
        let resolver = PathResolver::parse("{}").expect("no roots");
        let field = |name: &str, default: Value| hisim_wiring::classes::FieldSpec {
            name: String::from(name),
            enum_members: None,
            path: false,
            admits: None,
            items: None,
            has_default: true,
            default,
        };
        let config_class = String::from("example.Config");
        let class = ClassSpec {
            config_class: config_class.clone(),
            fields: vec![field("component_id", Value::Null), field("power", Value::String(String::from("AUTO")))],
            laws: Vec::new(),
            optional: std::collections::BTreeSet::new(),
            contributions: Vec::new(),
            declared: Vec::new(),
            sized_together: Vec::new(),
        };
        let written = vec![(String::from("power"), Value::String(String::from("AUTO")))];
        let config = WrittenConfig::from_written("unit", &config_class, &written, class, &resolver)
            .expect("a written configuration");
        let resolved = 5;
        let sized = config
            .with_resolved(
                &BTreeMap::from([(String::from("power"), serde_json::json!(resolved))]),
                &BTreeMap::new(),
                Vec::new(),
                &test_paths(),
            )
            .expect("a sized configuration");
        let handover = sized_handover(&sized, &resolver).expect("a hand-over");
        assert_eq!(handover["power"], serde_json::json!(resolved));
        assert_ne!(handover["power"], Value::String(String::from("AUTO")));
        assert_eq!(handover["component_id"]["name"], Value::String(String::from("unit")));
    }

    /// A class with no sized fields or contributions passes through with its written fields in the class's order.
    #[test]
    fn a_config_with_no_laws_is_returned_in_the_class_s_order() {
        let configured = r#"[{"name":"Meter","config_class":"hisim.components.electricity_meter.ElectricityMeterConfig","config":{"device_co2_footprint_in_kg":null,"investment_costs_in_euro":null,"lifetime_in_years":null,"maintenance_costs_in_euro_per_year":null,"subsidy_as_percentage_of_investment_costs":null}}]"#;
        let text = sized_system_json(configured, "{}", &test_paths(), &NoCode);
        let answer: Value = serde_json::from_str(&text).expect("an answer");
        assert_eq!(answer["failure"], Value::Null);
        assert_eq!(answer["entries"][0]["name"], Value::String(String::from("Meter")));
        let first = text.find("device_co2_footprint_in_kg").expect("the first field");
        let second = text.find("investment_costs_in_euro").expect("the second field");
        assert!(first < second, "the class's field order was lost: {text}");
    }

    fn test_paths() -> RunPaths {
        RunPaths::new("/inputs", "/out", "/inputs/cache", "/work")
    }

    /// A registry with no class code, for the input-parsing tests.
    struct NoCode;

    impl ClassCode for NoCode {
        fn function_law(&self, _class: &str, _field: &str, name: &str) -> Result<FunctionLaw, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }

        fn contribution(&self, _class: &str, _position: usize, name: &str) -> Result<Contribution, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }
    }
}
