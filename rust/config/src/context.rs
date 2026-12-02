//! `hisim/config/context.py`: the sizing facts and the `Size.*` terms, one per fact.
//!
//! A [`SizingContext`] is the frozen snapshot a law reads. In Rust it is a plain struct of optional JSON values; a
//! many read is an array, which [`SizingContext::one`] refuses. [`RunPaths`] is not a fact: it carries the roots a
//! contribution needs to find the shipped TABULA table and to turn a written `${var}` path into a hand-over path.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use hisim_component::{Fields, Refusal};
use hisim_wiring::path_resolver::PathResolver;
use serde_json::{json, Value};

use crate::laws::{as_f64, py_repr_tuple, ConfigSizingError, FactTerm};

/// The port of `utils.HISIMPATH` a sizing contribution needs, with the process's working directory.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RunPaths {
    /// `HISIMPATH["inputs"]`: the shipped inputs tree.
    inputs: String,
    /// `HISIMPATH["utsp_results"]`: the shipped results tree.
    utsp_results: String,
    /// `HISIMPATH["cache_dir"]`: the inputs cache directory.
    cache: String,
    /// `os.getcwd()`: the process's working directory.
    cwd: String,
}

impl RunPaths {
    /// Build the roots from the four strings a run gives.
    #[must_use]
    pub fn new(
        inputs: impl Into<String>,
        utsp_results: impl Into<String>,
        cache: impl Into<String>,
        cwd: impl Into<String>,
    ) -> Self {
        Self { inputs: inputs.into(), utsp_results: utsp_results.into(), cache: cache.into(), cwd: cwd.into() }
    }

    /// `HISIMPATH` from the `${var}` roots a run without Python is given.
    ///
    /// The authored path sizes and resolves paths against the roots the caller supplies, rather than discovering the
    /// installation's defaults a second time. The four keys are the ones `PathResolver.get_default_roots` writes.
    ///
    /// # Errors
    /// A `ValueError` refusal when the roots are not a JSON object of strings or one of the four keys is absent.
    pub fn from_roots_json(roots_json: &str) -> Result<Self, Refusal> {
        let roots: BTreeMap<String, String> = serde_json::from_str(roots_json).map_err(|problem| {
            Refusal::value_error(format!("the path roots are not a JSON object of strings: {problem}"))
        })?;
        let root = |name: &str| {
            roots.get(name).cloned().ok_or_else(|| {
                Refusal::value_error(format!("the path roots hold no '{name}' directory; got {roots:?}."))
            })
        };
        Ok(Self::new(root("inputs")?, root("utsp_results")?, root("cache")?, root("cwd")?))
    }

    /// `PathResolver.get_default_roots`: find this installation's roots without calling into Python.
    ///
    /// `HISIM_INPUTS_DIRECTORY`, `HISIM_UTSP_RESULTS_DIRECTORY` and `HISIM_CACHE_DIRECTORY` override the packaged
    /// paths; otherwise the shipped tree is looked for from the process's working directory and from the manifest's
    /// compile-time location.
    ///
    /// # Errors
    /// A `ValueError` refusal when the working directory or the shipped inputs tree cannot be found.
    pub fn discover() -> Result<Self, Refusal> {
        let cwd = std::env::current_dir()
            .map_err(|problem| Refusal::value_error(format!("the working directory is unavailable: {problem}")))?;
        let cwd_text = cwd.to_string_lossy().to_string();
        let inputs = match std::env::var("HISIM_INPUTS_DIRECTORY") {
            Ok(path) => path,
            Err(_) => find_inputs_directory(&cwd)?,
        };
        let inputs_path = PathBuf::from(&inputs);
        let parent = inputs_path
            .parent()
            .ok_or_else(|| Refusal::value_error(format!("the inputs directory {inputs:?} has no parent directory.")))?;
        let utsp_results = std::env::var("HISIM_UTSP_RESULTS_DIRECTORY")
            .unwrap_or_else(|_| parent.join("results").to_string_lossy().to_string());
        let cache = std::env::var("HISIM_CACHE_DIRECTORY")
            .unwrap_or_else(|_| inputs_path.join("cache").to_string_lossy().to_string());
        Ok(Self::new(inputs, utsp_results, cache, cwd_text))
    }

    /// `HISIMPATH["inputs"]`.
    #[must_use]
    pub fn inputs_directory(&self) -> &str {
        &self.inputs
    }

    /// `HISIMPATH["utsp_results"]`.
    #[must_use]
    pub fn utsp_results_directory(&self) -> &str {
        &self.utsp_results
    }

    /// `HISIMPATH["cache_dir"]`.
    #[must_use]
    pub fn cache_directory(&self) -> &str {
        &self.cache
    }

    /// `os.getcwd()`.
    #[must_use]
    pub fn working_directory(&self) -> &str {
        &self.cwd
    }

    /// The roots as the JSON object `PathResolver.parse` reads.
    ///
    /// # Errors
    /// A `ValueError` refusal if the object cannot be serialized.
    pub fn roots_json(&self) -> Result<String, Refusal> {
        serde_json::to_string(&json!({
            "inputs": self.inputs,
            "utsp_results": self.utsp_results,
            "cache": self.cache,
            "cwd": self.cwd,
        }))
        .map_err(|problem| Refusal::value_error(format!("the path roots are not writable: {problem}")))
    }

    /// `PathResolver.default()` over these roots, which resolves a `${var}` path and symbolizes an absolute one.
    ///
    /// # Errors
    /// The resolver's refusal for a root it cannot make absolute.
    pub fn resolver(&self) -> Result<PathResolver, Refusal> {
        PathResolver::parse(&self.roots_json()?)
    }
}

/// Find the shipped `hisim/inputs` tree from the working directory or the crate's compile-time location.
fn find_inputs_directory(cwd: &Path) -> Result<String, Refusal> {
    let candidates = [
        cwd.join("hisim/inputs"),
        cwd.join("../hisim/inputs"),
        PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/../../hisim/inputs")),
    ];
    for candidate in &candidates {
        if candidate.exists() {
            return candidate.canonicalize().map(|path| path.to_string_lossy().to_string()).map_err(|problem| {
                Refusal::value_error(format!("{} cannot be resolved: {problem}", candidate.display()))
            });
        }
    }
    Err(Refusal::value_error(format!(
        "the shipped inputs directory was not found below {} or at the crate's compile-time location; set \
         HISIM_INPUTS_DIRECTORY.",
        cwd.display()
    )))
}

/// `SizingContext`: the facts about the surrounding system a sizing law may read.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct SizingContext {
    /// The building's maximum heating demand, W.
    pub heating_load_in_watt: Option<Value>,
    /// The outside design temperature, °C.
    pub heating_reference_temperature_in_celsius: Option<Value>,
    /// The number of dwellings in the building.
    pub number_of_apartments: Option<Value>,
    /// The conditioned floor area, m².
    pub conditioned_floor_area_in_m2: Option<Value>,
    /// The water flow that carries the heating load, kg/s.
    pub water_mass_flow_rate_in_kg_per_second: Option<Value>,
    /// The emitter type of the heat-distribution circuit.
    pub heat_distribution_system_type: Option<Value>,
    /// Whether the circuit may open its valve for cooling.
    pub heat_distribution_cooling_enabled: Option<Value>,
    /// The number of residents.
    pub number_of_residents: Option<Value>,
    /// The generator's maximal thermal power, W.
    pub maximal_thermal_power_in_watt: Option<Value>,
    /// The generator's minimal thermal power, W.
    pub minimal_thermal_power_in_watt: Option<Value>,
    /// The room's heating setpoint, °C.
    pub set_heating_temperature_in_celsius: Option<Value>,
    /// The room's cooling setpoint, °C.
    pub set_cooling_temperature_in_celsius: Option<Value>,
    /// The gross roof area available to an array, m².
    pub roof_area_in_m2: Option<Value>,
    /// One array's peak power, W.
    pub pv_peak_power_in_watt: Option<Value>,
    /// Where the building's technical room stands.
    pub technical_room_location: Option<Value>,
    /// The generator's fuel or energy carrier.
    pub energy_carrier: Option<Value>,
    /// The fuel's heating value, kWh/l.
    pub heating_value_of_fuel_in_kwh_per_liter: Option<Value>,
    /// The fuel's density, kg/m³.
    pub fuel_density_in_kg_per_m3: Option<Value>,
    /// The identity of the weather a computed result depends on.
    pub weather_identity: Option<Value>,
    /// The identity of the occupancy a computed result depends on.
    pub occupancy_identity: Option<Value>,
}

impl SizingContext {
    /// Every fact of `dataclasses.fields(SizingContext)`, in the Python declaration order.
    pub const FACT_NAMES: [&'static str; 20] = [
        "heating_load_in_watt",
        "heating_reference_temperature_in_celsius",
        "number_of_apartments",
        "conditioned_floor_area_in_m2",
        "water_mass_flow_rate_in_kg_per_second",
        "heat_distribution_system_type",
        "heat_distribution_cooling_enabled",
        "number_of_residents",
        "maximal_thermal_power_in_watt",
        "minimal_thermal_power_in_watt",
        "set_heating_temperature_in_celsius",
        "set_cooling_temperature_in_celsius",
        "roof_area_in_m2",
        "pv_peak_power_in_watt",
        "technical_room_location",
        "energy_carrier",
        "heating_value_of_fuel_in_kwh_per_liter",
        "fuel_density_in_kg_per_m3",
        "weather_identity",
        "occupancy_identity",
    ];

    /// `SizingContext.one`: one provider's value of a fact.
    ///
    /// # Errors
    /// A `ConfigSizingError` when the fact carries a many read, or an `AttributeError` for an unknown fact.
    pub fn one(&self, fact: &str) -> Result<Value, Refusal> {
        let value = self.get(fact)?.cloned().unwrap_or(Value::Null);
        if matches!(value, Value::Array(_)) {
            return Err(ConfigSizingError::new(format!(
                "'{fact}' is read from one provider here, but the context carries the many read {} of it; a many \
                 read is read by its sum, Sum(Many(...))",
                py_repr_tuple(&value)
            )));
        }
        Ok(value)
    }

    /// One fact as a Python number, for a function law's arithmetic.
    ///
    /// # Errors
    /// A `TypeError` for a missing or non-numeric fact, or an `AttributeError` for an unknown fact.
    pub fn number(&self, fact: &str) -> Result<f64, Refusal> {
        let value = self.one(fact)?;
        if value.is_null() {
            return Err(Refusal::new(
                "TypeError",
                format!("the fact '{fact}' is None, which cannot take part in arithmetic."),
            ));
        }
        as_f64(&value)
    }

    /// `with_facts`: a copy carrying the given facts added or replaced.
    ///
    /// # Errors
    /// An `AttributeError` if a name is no `SizingContext` field.
    pub fn with_facts(&self, facts: &[(String, Value)]) -> Result<Self, Refusal> {
        let mut copy = self.clone();
        for (fact, value) in facts {
            copy.set(fact, value.clone())?;
        }
        Ok(copy)
    }

    /// A fresh context over exactly the given facts.
    ///
    /// # Errors
    /// An `AttributeError` if a name is no `SizingContext` field.
    pub fn from_facts(facts: &[(String, Value)]) -> Result<Self, Refusal> {
        Self::default().with_facts(facts)
    }

    /// `getattr(ctx, fact)`: the fact's value, or `None` when it is absent.
    ///
    /// # Errors
    /// An `AttributeError` for a name that is no fact.
    pub fn get(&self, fact: &str) -> Result<Option<&Value>, Refusal> {
        Ok(self.slot(fact)?.as_ref())
    }

    /// Add or replace one fact.
    ///
    /// # Errors
    /// An `AttributeError` for a name that is no fact.
    pub fn set(&mut self, fact: &str, value: Value) -> Result<(), Refusal> {
        *self.slot_mut(fact)? = Some(value);
        Ok(())
    }

    /// Every non-null fact, in `FACT_NAMES` order, as a seed context's provider pool needs it.
    #[must_use]
    pub fn fact_values(&self) -> Vec<(String, Value)> {
        Self::FACT_NAMES
            .iter()
            .filter_map(|fact| {
                self.get(fact)
                    .ok()
                    .flatten()
                    .filter(|value| !value.is_null())
                    .map(|value| (fact.to_string(), value.clone()))
            })
            .collect()
    }

    /// `for_building`: derive building-scope facts through the caller's `BuildingInformation` closure.
    ///
    /// The kernel never names a component, so the building physics arrives as a function of the hand-over
    /// configuration and the run's paths; this keeps `SizingContext.for_building` free of a component import.
    ///
    /// # Errors
    /// The building derivation's own refusal.
    pub fn for_building<F>(config: &Fields, paths: &RunPaths, derive: F) -> Result<Self, Refusal>
    where
        F: FnOnce(&Fields, &RunPaths) -> Result<Self, Refusal>,
    {
        derive(config, paths)
    }

    /// One fact's slot.
    fn slot(&self, fact: &str) -> Result<&Option<Value>, Refusal> {
        match fact {
            "heating_load_in_watt" => Ok(&self.heating_load_in_watt),
            "heating_reference_temperature_in_celsius" => Ok(&self.heating_reference_temperature_in_celsius),
            "number_of_apartments" => Ok(&self.number_of_apartments),
            "conditioned_floor_area_in_m2" => Ok(&self.conditioned_floor_area_in_m2),
            "water_mass_flow_rate_in_kg_per_second" => Ok(&self.water_mass_flow_rate_in_kg_per_second),
            "heat_distribution_system_type" => Ok(&self.heat_distribution_system_type),
            "heat_distribution_cooling_enabled" => Ok(&self.heat_distribution_cooling_enabled),
            "number_of_residents" => Ok(&self.number_of_residents),
            "maximal_thermal_power_in_watt" => Ok(&self.maximal_thermal_power_in_watt),
            "minimal_thermal_power_in_watt" => Ok(&self.minimal_thermal_power_in_watt),
            "set_heating_temperature_in_celsius" => Ok(&self.set_heating_temperature_in_celsius),
            "set_cooling_temperature_in_celsius" => Ok(&self.set_cooling_temperature_in_celsius),
            "roof_area_in_m2" => Ok(&self.roof_area_in_m2),
            "pv_peak_power_in_watt" => Ok(&self.pv_peak_power_in_watt),
            "technical_room_location" => Ok(&self.technical_room_location),
            "energy_carrier" => Ok(&self.energy_carrier),
            "heating_value_of_fuel_in_kwh_per_liter" => Ok(&self.heating_value_of_fuel_in_kwh_per_liter),
            "fuel_density_in_kg_per_m3" => Ok(&self.fuel_density_in_kg_per_m3),
            "weather_identity" => Ok(&self.weather_identity),
            "occupancy_identity" => Ok(&self.occupancy_identity),
            _ => Err(Refusal::new("AttributeError", format!("'SizingContext' object has no attribute '{fact}'"))),
        }
    }

    /// One fact's mutable slot.
    fn slot_mut(&mut self, fact: &str) -> Result<&mut Option<Value>, Refusal> {
        match fact {
            "heating_load_in_watt" => Ok(&mut self.heating_load_in_watt),
            "heating_reference_temperature_in_celsius" => Ok(&mut self.heating_reference_temperature_in_celsius),
            "number_of_apartments" => Ok(&mut self.number_of_apartments),
            "conditioned_floor_area_in_m2" => Ok(&mut self.conditioned_floor_area_in_m2),
            "water_mass_flow_rate_in_kg_per_second" => Ok(&mut self.water_mass_flow_rate_in_kg_per_second),
            "heat_distribution_system_type" => Ok(&mut self.heat_distribution_system_type),
            "heat_distribution_cooling_enabled" => Ok(&mut self.heat_distribution_cooling_enabled),
            "number_of_residents" => Ok(&mut self.number_of_residents),
            "maximal_thermal_power_in_watt" => Ok(&mut self.maximal_thermal_power_in_watt),
            "minimal_thermal_power_in_watt" => Ok(&mut self.minimal_thermal_power_in_watt),
            "set_heating_temperature_in_celsius" => Ok(&mut self.set_heating_temperature_in_celsius),
            "set_cooling_temperature_in_celsius" => Ok(&mut self.set_cooling_temperature_in_celsius),
            "roof_area_in_m2" => Ok(&mut self.roof_area_in_m2),
            "pv_peak_power_in_watt" => Ok(&mut self.pv_peak_power_in_watt),
            "technical_room_location" => Ok(&mut self.technical_room_location),
            "energy_carrier" => Ok(&mut self.energy_carrier),
            "heating_value_of_fuel_in_kwh_per_liter" => Ok(&mut self.heating_value_of_fuel_in_kwh_per_liter),
            "fuel_density_in_kg_per_m3" => Ok(&mut self.fuel_density_in_kg_per_m3),
            "weather_identity" => Ok(&mut self.weather_identity),
            "occupancy_identity" => Ok(&mut self.occupancy_identity),
            _ => Err(Refusal::new("AttributeError", format!("'SizingContext' object has no attribute '{fact}'"))),
        }
    }
}

/// `Size`: the expression terms over the `SizingContext` facts, exactly one per field.
pub struct Size;

impl Size {
    /// `Size.HEATING_LOAD_IN_WATT`.
    pub const HEATING_LOAD_IN_WATT: FactTerm = FactTerm::new("heating_load_in_watt");
    /// `Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS`.
    pub const HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS: FactTerm =
        FactTerm::new("heating_reference_temperature_in_celsius");
    /// `Size.NUMBER_OF_APARTMENTS`.
    pub const NUMBER_OF_APARTMENTS: FactTerm = FactTerm::new("number_of_apartments");
    /// `Size.CONDITIONED_FLOOR_AREA_IN_M2`.
    pub const CONDITIONED_FLOOR_AREA_IN_M2: FactTerm = FactTerm::new("conditioned_floor_area_in_m2");
    /// `Size.WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND`.
    pub const WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND: FactTerm = FactTerm::new("water_mass_flow_rate_in_kg_per_second");
    /// `Size.HEAT_DISTRIBUTION_SYSTEM_TYPE`.
    pub const HEAT_DISTRIBUTION_SYSTEM_TYPE: FactTerm = FactTerm::new("heat_distribution_system_type");
    /// `Size.HEAT_DISTRIBUTION_COOLING_ENABLED`.
    pub const HEAT_DISTRIBUTION_COOLING_ENABLED: FactTerm = FactTerm::new("heat_distribution_cooling_enabled");
    /// `Size.NUMBER_OF_RESIDENTS`.
    pub const NUMBER_OF_RESIDENTS: FactTerm = FactTerm::new("number_of_residents");
    /// `Size.MAXIMAL_THERMAL_POWER_IN_WATT`.
    pub const MAXIMAL_THERMAL_POWER_IN_WATT: FactTerm = FactTerm::new("maximal_thermal_power_in_watt");
    /// `Size.MINIMAL_THERMAL_POWER_IN_WATT`.
    pub const MINIMAL_THERMAL_POWER_IN_WATT: FactTerm = FactTerm::new("minimal_thermal_power_in_watt");
    /// `Size.SET_HEATING_TEMPERATURE_IN_CELSIUS`.
    pub const SET_HEATING_TEMPERATURE_IN_CELSIUS: FactTerm = FactTerm::new("set_heating_temperature_in_celsius");
    /// `Size.SET_COOLING_TEMPERATURE_IN_CELSIUS`.
    pub const SET_COOLING_TEMPERATURE_IN_CELSIUS: FactTerm = FactTerm::new("set_cooling_temperature_in_celsius");
    /// `Size.ROOF_AREA_IN_M2`.
    pub const ROOF_AREA_IN_M2: FactTerm = FactTerm::new("roof_area_in_m2");
    /// `Size.PV_PEAK_POWER_IN_WATT`.
    pub const PV_PEAK_POWER_IN_WATT: FactTerm = FactTerm::new("pv_peak_power_in_watt");
    /// `Size.TECHNICAL_ROOM_LOCATION`.
    pub const TECHNICAL_ROOM_LOCATION: FactTerm = FactTerm::new("technical_room_location");
    /// `Size.ENERGY_CARRIER`.
    pub const ENERGY_CARRIER: FactTerm = FactTerm::new("energy_carrier");
    /// `Size.HEATING_VALUE_OF_FUEL_IN_KWH_PER_LITER`.
    pub const HEATING_VALUE_OF_FUEL_IN_KWH_PER_LITER: FactTerm =
        FactTerm::new("heating_value_of_fuel_in_kwh_per_liter");
    /// `Size.FUEL_DENSITY_IN_KG_PER_M3`.
    pub const FUEL_DENSITY_IN_KG_PER_M3: FactTerm = FactTerm::new("fuel_density_in_kg_per_m3");
    /// `Size.WEATHER_IDENTITY`.
    pub const WEATHER_IDENTITY: FactTerm = FactTerm::new("weather_identity");
    /// `Size.OCCUPANCY_IDENTITY`.
    pub const OCCUPANCY_IDENTITY: FactTerm = FactTerm::new("occupancy_identity");

    /// The term of one fact name, or `None` for a name the context does not declare.
    #[must_use]
    pub fn term(fact: &str) -> Option<FactTerm> {
        let name = Self::FACT_NAMES.iter().find(|name| **name == fact).copied()?;
        Some(FactTerm::new(name))
    }

    /// Every term's fact name, in the Python declaration order.
    pub const FACT_NAMES: [&'static str; 20] = SizingContext::FACT_NAMES;
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `one` refuses the tuple of a many read, while a sum reads it through `get`.
    #[test]
    fn a_many_read_is_not_a_one_provider_read() {
        let mut ctx = SizingContext::default();
        ctx.set("pv_peak_power_in_watt", Value::Array(vec![Value::from(1.0), Value::from(2.0)])).expect("a fact");
        let refusal = ctx.one("pv_peak_power_in_watt").expect_err("a many read");
        assert_eq!(refusal.class_name, "ConfigSizingError");
        assert!(refusal.message.contains("Sum(Many(...))"), "{}", refusal.message);
    }

    /// The paths' roots name the four `PathVariable` roots of `PathResolver.get_default_roots`.
    #[test]
    fn the_four_path_variables_have_their_python_names() {
        let paths = RunPaths::new("/in", "/out", "/in/cache", "/work");
        let roots: serde_json::Value =
            serde_json::from_str(&paths.roots_json().expect("roots")).expect("the roots are JSON");
        assert_eq!(roots["inputs"], "/in");
        assert_eq!(roots["utsp_results"], "/out");
        assert_eq!(roots["cache"], "/in/cache");
        assert_eq!(roots["cwd"], "/work");
        assert_eq!(roots.as_object().expect("an object of roots").len(), 4);
    }

    /// The roots a run supplies reach every directory a contribution or a `${var}` path reads.
    #[test]
    fn roots_of_a_run_are_read_back_by_their_python_names() {
        let paths =
            RunPaths::from_roots_json(r#"{"inputs":"/in","utsp_results":"/out","cache":"/in/cache","cwd":"/work"}"#)
                .expect("roots");
        assert_eq!(paths.inputs_directory(), "/in");
        assert_eq!(paths.utsp_results_directory(), "/out");
        assert_eq!(paths.cache_directory(), "/in/cache");
        assert_eq!(paths.working_directory(), "/work");
        assert!(RunPaths::from_roots_json(r#"{"inputs":"/in"}"#).is_err());
    }
}
