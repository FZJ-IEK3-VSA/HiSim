//! `hisim/component.py`'s post-processing half: the KPI entries, operational and capital costs a component reports
//! after its run (bead 4fhq.37.2).
//!
//! Python's `Component` carries `get_component_kpi_entries`, `get_cost_opex` and the static `get_cost_capex` beside its
//! simulation methods, and `component.py` imports `KpiEntry` and `KpiTagEnumClass` from the post-processing for them.
//! The Rust crates cannot import in a circle: `hisim_component::Component` is the step, and [`ComponentKpis`] here is
//! the rest, which every twin implements beside it. `OpexCostDataClass` and `CapexCostDataClass` live here too, since
//! both carry a `KpiTagEnumClass`.
//!
//! The defaults are Python's: a component that declares [`ComponentKpis::MODELS_NO_DEVICE`] has no entries and zero
//! costs, every other one refuses with `NotImplementedError` until it implements the method. Callers go through
//! [`component_kpi_entries`] and [`capital_cost_data`], as Python's callers go through `component_kpi_entries` and
//! `capital_cost_data`, which stamp the component's source on its entries and zero a deviceless component's capex.

use hisim_component::loadtypes::LoadTypes;
use std::cell::{Ref, RefCell, RefMut};

use hisim_component::{Fields, Refusal, SimulationParameters, WireEnum};
use serde::{Deserialize, Deserializer, Serialize, Serializer};

use crate::kpi_computation::kpi_structure::tag_as_value;
use crate::{KpiEntry, KpiSource, KpiTagEnumClass, OutputColumn, Results};

/// `OpexCostDataClass`: what a component's operation cost, emitted and consumed over the simulated period.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OpexCostDataClass {
    /// The energy the component bought, in euro.
    pub opex_energy_cost_in_euro: f64,
    /// Its maintenance over the period, in euro.
    pub opex_maintenance_cost_in_euro: f64,
    /// The CO2 its operation emitted, in kg.
    pub co2_footprint_in_kg: f64,
    /// The energy it consumed, in kWh (litres for diesel).
    pub total_consumption_in_kwh: f64,
    /// The load type of what it consumed, written as the member's value.
    #[serde(serialize_with = "load_type_as_value", deserialize_with = "load_type_from_value")]
    pub loadtype: LoadTypes,
    /// The part of the consumption that heated rooms, in kWh.
    pub consumption_for_space_heating_in_kwh: f64,
    /// The part of the consumption that heated domestic hot water, in kWh.
    pub consumption_for_domestic_hot_water_in_kwh: f64,
    /// The KPI tag the cost is reported under, written as the member's value.
    #[serde(serialize_with = "tag_as_value", deserialize_with = "tag_from_value")]
    pub kpi_tag: Option<KpiTagEnumClass>,
}

impl OpexCostDataClass {
    /// `get_default_opex_cost_data_class`: zero costs of load type `ANY` and no tag, for a component without any.
    #[must_use]
    pub fn get_default_opex_cost_data_class() -> Self {
        Self {
            opex_energy_cost_in_euro: 0.0,
            opex_maintenance_cost_in_euro: 0.0,
            co2_footprint_in_kg: 0.0,
            total_consumption_in_kwh: 0.0,
            loadtype: LoadTypes::Any,
            consumption_for_space_heating_in_kwh: 0.0,
            consumption_for_domestic_hot_water_in_kwh: 0.0,
            kpi_tag: None,
        }
    }
}

/// `CapexCostDataClass`: what a component's device costs to buy and to build, over its life and the simulated period.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CapexCostDataClass {
    /// The device's investment, in euro.
    pub capex_investment_cost_in_euro: f64,
    /// The CO2 its production emitted, in kg.
    pub device_co2_footprint_in_kg: f64,
    /// Its lifetime, in years.
    pub lifetime_in_years: f64,
    /// The share of the investment that falls on the simulated period, in euro.
    pub capex_investment_cost_for_simulated_period_in_euro: f64,
    /// The share of the production's CO2 that falls on the simulated period, in kg.
    pub device_co2_footprint_for_simulated_period_in_kg: f64,
    /// Its maintenance per year, in euro.
    pub maintenance_costs_in_euro_per_year: f64,
    /// Its maintenance over the simulated period, in euro.
    pub maintenance_cost_per_simulated_period_in_euro: f64,
    /// The subsidy, as a percentage of the investment.
    pub subsidy_as_percentage_of_investment_costs: f64,
    /// The KPI tag the cost is reported under, written as the member's value.
    #[serde(serialize_with = "tag_as_value", deserialize_with = "tag_from_value")]
    pub kpi_tag: Option<KpiTagEnumClass>,
}

impl CapexCostDataClass {
    /// `get_default_capex_cost_data_class`: zero costs over a lifetime of one year and no tag.
    #[must_use]
    pub fn get_default_capex_cost_data_class() -> Self {
        Self {
            capex_investment_cost_in_euro: 0.0,
            device_co2_footprint_in_kg: 0.0,
            lifetime_in_years: 1.0,
            capex_investment_cost_for_simulated_period_in_euro: 0.0,
            device_co2_footprint_for_simulated_period_in_kg: 0.0,
            maintenance_costs_in_euro_per_year: 0.0,
            maintenance_cost_per_simulated_period_in_euro: 0.0,
            subsidy_as_percentage_of_investment_costs: 0.0,
            kpi_tag: None,
        }
    }
}

/// The load type as `dataclasses.asdict` leaves it and the oracle writes it: the member's value.
fn load_type_as_value<S: Serializer>(load_type: &LoadTypes, serializer: S) -> Result<S::Ok, S::Error> {
    serializer.serialize_str(load_type.value())
}

/// `dataclasses.asdict`'s member value of a load type back to its Rust member (`"Electricity"` to `LoadTypes::Electricity`).
///
/// # Errors
/// A `serde` error for a spelling that names no member of the Python enum.
fn load_type_from_value<'de, D: Deserializer<'de>>(deserializer: D) -> Result<LoadTypes, D::Error> {
    let value = String::deserialize(deserializer)?;
    LoadTypes::from_wire(&value)
        .ok_or_else(|| <D::Error as serde::de::Error>::custom(format!("unknown LoadTypes member value {value:?}")))
}

/// `dataclasses.asdict`'s member value of a KPI tag back to its Rust member, `null` back to no tag.
///
/// # Errors
/// A `serde` error for a spelling that names no member of the Python enum.
fn tag_from_value<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Option<KpiTagEnumClass>, D::Error> {
    let value = Option::<String>::deserialize(deserializer)?;
    value
        .map(|value| {
            KpiTagEnumClass::from_wire(&value).ok_or_else(|| {
                <D::Error as serde::de::Error>::custom(format!("unknown KpiTagEnumClass member value {value:?}"))
            })
        })
        .transpose()
}

/// What a component's post-processing methods read of the component and its finished run: `self.component_name`,
/// `self.config`, `self.my_simulation_parameters`, and `all_outputs` with `postprocessing_results`, every component's
/// columns among them.
///
/// The configuration is a `RefCell` because Python's is one mutable object: a component's `get_cost_capex` writes its
/// rounded capex into it, and every later capex of the component, `calc_maintenance_cost`'s inside the opex among
/// them, reads it from there.
#[derive(Debug, Clone, Copy)]
pub struct ComponentRun<'a> {
    component_name: &'a str,
    config: &'a RefCell<Fields>,
    simulation_parameters: &'a SimulationParameters,
    results: &'a Results,
}

impl<'a> ComponentRun<'a> {
    /// The finished run as one component reads it.
    #[must_use]
    pub fn new(
        component_name: &'a str,
        config: &'a RefCell<Fields>,
        simulation_parameters: &'a SimulationParameters,
        results: &'a Results,
    ) -> Self {
        Self { component_name, config, simulation_parameters, results }
    }

    /// `self.component_name`.
    #[must_use]
    pub fn component_name(&self) -> &'a str {
        self.component_name
    }

    /// `self.config.component_id.name`: the plain instance name, which some cost methods compare an output's owner
    /// to instead of `self.component_name` (the identity's `key`, which carries the import and path parts too).
    ///
    /// # Errors
    /// Python's `AttributeError` for a configuration without a string `component_id.name`.
    pub fn configured_component_id_name(&self) -> Result<String, Refusal> {
        let config = self.config();
        let identity = config.fields("component_id").map_err(|error| {
            Refusal::new(
                "AttributeError",
                format!("The configuration of {} has no component_id: {error}.", self.component_name),
            )
        })?;
        identity.str("name").map(str::to_owned).map_err(|error| {
            Refusal::new(
                "AttributeError",
                format!("The configuration of {} has no component_id.name: {error}.", self.component_name),
            )
        })
    }

    /// `self.config`: the realized configuration, as the hand-over writes it and capex has overwritten it since.
    ///
    /// # Panics
    /// While a capex of the same component writes it, which no caller holds across a read.
    #[must_use]
    pub fn config(&self) -> Ref<'a, Fields> {
        self.config.borrow()
    }

    /// `self.config` written to: a method that stores a figure in its configuration, as the battery's opex stores its
    /// charge cycles for its capex to read, writes through this.
    ///
    /// # Panics
    /// While the configuration is read or written elsewhere, which no caller holds across this write.
    #[must_use]
    pub fn config_mut(&self) -> RefMut<'a, Fields> {
        self.config.borrow_mut()
    }

    /// `self.capital_cost_data()`: the component's capex, written back into its configuration as Python's is.
    ///
    /// # Errors
    /// The refusal of [`capital_cost_data`].
    ///
    /// # Panics
    /// While a [`ComponentRun::config`] of the same component is held.
    pub fn capital_cost_data<T: ComponentKpis>(&self) -> Result<CapexCostDataClass, Refusal> {
        capital_cost_data::<T>(&mut self.config.borrow_mut(), self.simulation_parameters)
    }

    /// `self.my_simulation_parameters`.
    #[must_use]
    pub fn simulation_parameters(&self) -> &'a SimulationParameters {
        self.simulation_parameters
    }

    /// The whole run's results, for a KPI that reads another component's output.
    #[must_use]
    pub fn results(&self) -> &'a Results {
        self.results
    }

    /// The component's own outputs with their columns, in `all_outputs`' order: `for index, output in
    /// enumerate(all_outputs): if output.component_name == self.component_name`.
    pub fn own_outputs(&self) -> impl Iterator<Item = (&'a OutputColumn, &'a [f64])> {
        self.results.of_component(self.component_name)
    }
}

/// `Component`'s post-processing methods. A twin implements the ones its Python class overrides; the defaults are
/// `Component`'s own.
pub trait ComponentKpis {
    /// `Component.MODELS_NO_DEVICE`: the component stands for no physical device, so it reports no KPIs and costs
    /// nothing.
    const MODELS_NO_DEVICE: bool = false;

    /// `get_component_kpi_entries`: the component's own KPIs, computed from the run's results.
    ///
    /// # Errors
    /// `NotImplementedError` by default for a component that models a device; a component's own refusal otherwise.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        if Self::MODELS_NO_DEVICE {
            return Ok(Vec::new());
        }
        Err(Refusal::new("NotImplementedError", format!("{} has no kpis implemented.", run.component_name())))
    }

    /// `get_cost_opex`: what the component's operation cost over the simulated period.
    ///
    /// # Errors
    /// `NotImplementedError` by default for a component that models a device; a component's own refusal otherwise.
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        if Self::MODELS_NO_DEVICE {
            return Ok(OpexCostDataClass::get_default_opex_cost_data_class());
        }
        Err(Refusal::new("NotImplementedError", format!("{} has no opex costs implemented.", run.component_name())))
    }

    /// `calc_maintenance_cost`: the maintenance over the simulated period, from the component's own capital costs.
    ///
    /// # Errors
    /// The refusal of [`capital_cost_data`].
    fn calc_maintenance_cost(run: &ComponentRun<'_>) -> Result<f64, Refusal>
    where
        Self: Sized,
    {
        Ok(run.capital_cost_data::<Self>()?.maintenance_cost_per_simulated_period_in_euro)
    }

    /// The static `get_cost_capex`: the device's capital cost, from its realized configuration and the run's
    /// simulation parameters. A component that costs itself through `CapexComputationHelperFunctions` writes the
    /// result back with `overwrite_config_values_with_new_capex_values`, as its Python does. Callers go through
    /// [`capital_cost_data`].
    ///
    /// # Errors
    /// `NotImplementedError` by default. Python names the configuration's main class; the default names the Rust
    /// type, the one thing it knows.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal>
    where
        Self: Sized,
    {
        let _ = (config, parameters);
        Err(Refusal::new(
            "NotImplementedError",
            format!("{} has no capex costs implemented.", std::any::type_name::<Self>()),
        ))
    }
}

/// `Component.component_kpi_entries`: the component's entries, each naming the component as its source unless it
/// already names another one.
///
/// # Errors
/// The component's own refusal; a `ValueError` for an entry that names another component by name alone, or names two
/// different sources.
pub fn component_kpi_entries<T: ComponentKpis + ?Sized>(
    component: &T,
    run: &ComponentRun<'_>,
    own_source: &KpiSource,
) -> Result<Vec<KpiEntry>, Refusal> {
    let mut entries = component.get_component_kpi_entries(run)?;
    for entry in &mut entries {
        if entry.source.is_none() {
            if let Some(named) = entry.name_of_source_component.as_ref().filter(|named| **named != own_source.name) {
                return Err(Refusal::value_error(format!(
                    "{} reports the KPI '{}' for '{named}' by name only. An entry reported on behalf of another \
                     component carries that component's KpiSource.",
                    run.component_name(),
                    entry.name
                )));
            }
            entry.source = Some(own_source.clone());
        }
        entry.require_consistent_source(run.component_name())?;
    }
    Ok(entries)
}

/// `Component.capital_cost_data`: zero costs for a component that models no device, its `get_cost_capex` otherwise.
///
/// # Errors
/// The component's own refusal of the configuration.
pub fn capital_cost_data<T: ComponentKpis>(
    config: &mut Fields,
    parameters: &SimulationParameters,
) -> Result<CapexCostDataClass, Refusal> {
    if T::MODELS_NO_DEVICE {
        return Ok(CapexCostDataClass::get_default_capex_cost_data_class());
    }
    T::get_cost_capex(config, parameters)
}

#[cfg(test)]
mod tests {
    use hisim_component::loadtypes::Units;

    use super::*;
    use crate::KpiValue;

    /// A component that models no device.
    struct Deviceless;
    impl ComponentKpis for Deviceless {
        const MODELS_NO_DEVICE: bool = true;
    }

    /// A device whose KPIs and costs nobody wrote yet.
    struct Unwritten;
    impl ComponentKpis for Unwritten {}

    /// A device reporting one entry of its own and one on behalf of the component it names.
    struct Reporter(Option<&'static str>);
    impl ComponentKpis for Reporter {
        fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
            let total: f64 = run.own_outputs().map(|(_, column)| column.iter().sum::<f64>()).sum();
            let mut own =
                KpiEntry::new("Total", "W", Some(KpiValue::Number(total)), KpiTagEnumClass::HeatpumpSpaceHeating, "");
            own.name_of_source_component = self.0.map(str::to_owned);
            Ok(vec![own])
        }
    }

    fn results() -> Results {
        let column = |name: &str| OutputColumn {
            component_name: name.into(),
            building_label: String::new(),
            field_name: "Power".into(),
            load_type: LoadTypes::Electricity.name().into(),
            unit: Units::Watt.name().into(),
            postprocessing_flags: Vec::new(),
        };
        Results::new(vec![column("A"), column("B")], vec![vec![1.0, 2.0], vec![5.0, 5.0]], 900).unwrap()
    }

    fn source(name: &str) -> KpiSource {
        KpiSource {
            import_key: None,
            instance: None,
            path: Vec::new(),
            member: None,
            assembly: None,
            name: name.into(),
            display_name: None,
            label: None,
        }
    }

    fn parameters() -> SimulationParameters {
        serde_json::from_value(serde_json::json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00", "seconds_per_timestep": 900,
            "year": 2021, "timesteps": 96, "country": "DE", "weather_year": null, "part_load_above_seconds": 0.0,
            "surplus_control": false, "multiple_buildings": false
        }))
        .unwrap()
    }

    /// A deviceless component reports nothing and costs nothing, its maintenance included; an unwritten device
    /// refuses, naming itself.
    #[test]
    fn the_defaults_are_python_s() {
        let (results, config, parameters) = (results(), RefCell::new(Fields::default()), parameters());
        let run = ComponentRun::new("A", &config, &parameters, &results);
        assert!(component_kpi_entries(&Deviceless, &run, &source("A")).unwrap().is_empty());
        assert_eq!(Deviceless.get_cost_opex(&run).unwrap(), OpexCostDataClass::get_default_opex_cost_data_class());
        assert_eq!(
            run.capital_cost_data::<Deviceless>().unwrap(),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );
        assert_eq!(Deviceless::calc_maintenance_cost(&run).unwrap(), 0.0);
        let refusal = component_kpi_entries(&Unwritten, &run, &source("A")).unwrap_err();
        assert_eq!(
            (refusal.class_name.as_str(), refusal.message.as_str()),
            ("NotImplementedError", "A has no kpis implemented.")
        );
        assert_eq!(Unwritten.get_cost_opex(&run).unwrap_err().class_name, "NotImplementedError");
        assert_eq!(run.capital_cost_data::<Unwritten>().unwrap_err().class_name, "NotImplementedError");
        assert_eq!(Unwritten::calc_maintenance_cost(&run).unwrap_err().class_name, "NotImplementedError");
    }

    /// An entry without a source gets the component's, and its deprecated name with it; an entry naming another
    /// component by name alone is refused.
    #[test]
    fn an_entry_carries_its_component_s_source() {
        let (results, config, parameters) = (results(), RefCell::new(Fields::default()), parameters());
        let run = ComponentRun::new("A", &config, &parameters, &results);
        let entries = component_kpi_entries(&Reporter(None), &run, &source("A")).unwrap();
        assert_eq!(entries[0].source, Some(source("A")));
        assert_eq!(entries[0].name_of_source_component.as_deref(), Some("A"));
        assert_eq!(entries[0].value, Some(KpiValue::Number(3.0)));
        assert!(component_kpi_entries(&Reporter(Some("A")), &run, &source("A")).is_ok());
        let refusal = component_kpi_entries(&Reporter(Some("B")), &run, &source("A")).unwrap_err();
        assert!(refusal.message.contains("for 'B' by name only"));
    }

    /// The costs serialize as `dataclasses.asdict` lays them out, the load type and tag as their members' values,
    /// and read those member values back as the same Rust members.
    #[test]
    fn the_costs_round_trip_through_member_values() {
        let mut opex = OpexCostDataClass::get_default_opex_cost_data_class();
        opex.loadtype = LoadTypes::Electricity;
        opex.kpi_tag = Some(KpiTagEnumClass::HeatpumpSpaceHeating);
        let json = serde_json::to_value(&opex).unwrap();
        assert_eq!(json["loadtype"], LoadTypes::Electricity.value());
        assert_eq!(json["kpi_tag"], KpiTagEnumClass::HeatpumpSpaceHeating.value());
        let read: OpexCostDataClass = serde_json::from_value(json).unwrap();
        assert_eq!(read, opex);

        let mut capex = CapexCostDataClass::get_default_capex_cost_data_class();
        capex.kpi_tag = Some(KpiTagEnumClass::Battery);
        let json = serde_json::to_value(&capex).unwrap();
        let read: CapexCostDataClass = serde_json::from_value(json.clone()).unwrap();
        assert_eq!(read, capex);
        assert!(
            serde_json::to_value(CapexCostDataClass::get_default_capex_cost_data_class()).unwrap()["kpi_tag"].is_null()
        );
        let untagged: CapexCostDataClass = serde_json::from_value(json_with_null_tag(json)).unwrap();
        assert_eq!(untagged.kpi_tag, None);
    }

    /// One cost answer's JSON with the tag taken away again, as a component without a tag reports it.
    fn json_with_null_tag(mut json: serde_json::Value) -> serde_json::Value {
        json["kpi_tag"] = serde_json::Value::Null;
        json
    }
}
