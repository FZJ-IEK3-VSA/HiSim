//! `hisim/components/generic_pv_system/config.py`: the rooftop power law and the PV peak-power contribution.

use hisim_component::numbers::py_round;
use hisim_component::{concrete_f64, py_str_repr, Fields, Refusal, WireEnum};
use hisim_config::laws::{as_f64, ConfigSizingError};
use hisim_config::{FactValues, OwnFieldsView, RunPaths, SizingContext};
use serde_json::Value;

use crate::calculation::PVLibModuleAndInverterEnum;

/// `PVModule`: the two numbers one rooftop module is sized with.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PVModule {
    /// The module's area, m².
    pub area_in_m2: f64,
    /// The module's rating at standard test conditions, W.
    pub power_in_watt: f64,
}

/// `PVSystemConfig`: the module table and the array's two sizing functions.
pub struct PVSystemConfig;

impl PVSystemConfig {
    /// `MODULES`: area and peak power of the modules this repository carries data for.
    pub const MODULES: [(&'static str, PVLibModuleAndInverterEnum, PVModule); 2] = [
        (
            "Hanwha HSL60P6-PA-4-250T [2013]",
            PVLibModuleAndInverterEnum::SandiaModuleDatabase,
            PVModule { area_in_m2: 1.65, power_in_watt: 250.0 },
        ),
        (
            "Trina Solar TSM-435NE09RC.05",
            PVLibModuleAndInverterEnum::CecModuleDatabase,
            PVModule { area_in_m2: 1.98, power_in_watt: 435.16 },
        ),
    ];

    /// `USABLE_ROOF_FRACTION`: the fraction of a roof an array can cover after shading and walkways.
    pub const USABLE_ROOF_FRACTION: f64 = 0.6;

    /// `size_pv_system`: usable roof area divided by the module's area, times its rating, times the chosen share.
    ///
    /// # Errors
    /// A `ValueError` naming the module and database pair when no row of [`MODULES`](Self::MODULES) carries it.
    pub fn size_pv_system(
        rooftop_area_in_m2: f64,
        share_of_maximum_pv_potential: f64,
        module_name: &str,
        module_database: &str,
    ) -> Result<f64, Refusal> {
        let database = PVLibModuleAndInverterEnum::from_wire(module_database);
        let module = Self::MODULES
            .iter()
            .find(|(name, kind, _)| *name == module_name && Some(*kind) == database)
            .map(|(_, _, module)| *module);
        let Some(module) = module else {
            let known = Self::MODULES
                .iter()
                .map(|(name, kind, _)| format!("({}, {})", py_str_repr(name), kind.name()))
                .collect::<Vec<_>>()
                .join(", ");
            let database_name = database.map_or_else(|| module_database.to_string(), |kind| kind.name().to_string());
            return Err(Refusal::value_error(format!(
                "No area and rating are known for the module ({}, {database_name}), so an array of it cannot be \
                 sized. The module and database pairs this repository carries are: {known}.",
                py_str_repr(module_name)
            )));
        };
        let effective_rooftop_area_in_m2 = rooftop_area_in_m2 * Self::USABLE_ROOF_FRACTION;
        let total_pv_power_in_watt =
            (effective_rooftop_area_in_m2 / module.area_in_m2 * module.power_in_watt) * share_of_maximum_pv_potential;
        Ok(py_round(total_pv_power_in_watt, 2))
    }

    /// The `SIZING_CONTRIBUTIONS` lambda: the resolved array power, whatever pinned or sized it.
    ///
    /// # Errors
    /// A `ConfigSizingError` if the power is still `AUTO`, or a `ValueError` for a missing or mistyped field.
    pub fn peak_power_contribution(
        fields: &Fields,
        _ctx: &SizingContext,
        _paths: &RunPaths,
    ) -> Result<FactValues, Refusal> {
        let power_in_watt = concrete_f64(fields, "power_in_watt")?;
        Ok(vec![(String::from("pv_peak_power_in_watt"), Value::from(power_in_watt))])
    }
}

/// `_rooftop_power_in_watt`: the function law behind `power_in_watt`, reading the roof and the array's own fields.
///
/// # Errors
/// A `ConfigSizingError` for an absent roof area or own-fields view, a `TypeError` for a non-numeric sibling, or a
/// `ValueError` for a module/database pair the table does not carry.
pub fn _rooftop_power_in_watt(
    ctx: &SizingContext,
    own: Option<&dyn OwnFieldsView>,
    _paths: &RunPaths,
) -> Result<Value, Refusal> {
    let roof_area = ctx.one("roof_area_in_m2")?;
    if roof_area.is_null() {
        return Err(ConfigSizingError::new(
            "a rooftop array is sized from 'roof_area_in_m2', which this context does not carry. Resolve the PV \
             configuration against a context a building contributed to, or pin 'power_in_watt' to the array's power.",
        ));
    }
    let rooftop_area_in_m2 = as_f64(&roof_area)?;
    let share = as_f64(own_value(own, "share_of_maximum_pv_potential")?)?;
    let module_name = own_str(own, "module_name")?;
    let module_database = own_str(own, "module_database")?;
    let power = PVSystemConfig::size_pv_system(rooftop_area_in_m2, share, module_name, module_database)?;
    Ok(Value::from(power))
}

/// One sibling value a function law reads through the resolver's own-fields view.
fn own_value<'a>(own: Option<&'a dyn OwnFieldsView>, field_name: &str) -> Result<&'a Value, Refusal> {
    let view = own.ok_or_else(|| {
        ConfigSizingError::new(format!(
            "the law reads the sibling field '{field_name}', which is only available while a config is being \
             resolved; use resolve_config."
        ))
    })?;
    view.value_of(field_name)
}

/// One string sibling a function law reads through the resolver's own-fields view.
fn own_str<'a>(own: Option<&'a dyn OwnFieldsView>, field_name: &str) -> Result<&'a str, Refusal> {
    let value = own_value(own, field_name)?;
    value.as_str().ok_or_else(|| {
        Refusal::new("TypeError", format!("the sibling field '{field_name}' is not a string, got {value}."))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::{BTreeMap, BTreeSet};

    /// The rooftop law applies the usable fraction, the module's power density and the share exactly once.
    #[test]
    fn the_rooftop_law_scales_the_usable_area_by_the_module_and_the_share() {
        let mut ctx = SizingContext::default();
        let roof = 2.0 * PVSystemConfig::MODULES[1].2.area_in_m2;
        ctx.set("roof_area_in_m2", Value::from(roof)).expect("a roof area");
        let own = TestOwn(BTreeMap::from([
            (String::from("share_of_maximum_pv_potential"), Value::from(0.5)),
            (String::from("module_name"), Value::String(String::from(PVSystemConfig::MODULES[1].0))),
            (String::from("module_database"), Value::String(String::from("CEC_MODULE_DATABASE"))),
        ]));
        let power = _rooftop_power_in_watt(&ctx, Some(&own), &test_paths()).expect("a power");
        let module = PVSystemConfig::MODULES[1].2;
        let expected =
            py_round((roof * PVSystemConfig::USABLE_ROOF_FRACTION / module.area_in_m2 * module.power_in_watt) * 0.5, 2);
        assert_eq!(power.as_f64(), Some(expected));
    }

    /// A module whose pair with the database is unknown is refused, naming the pairs the table carries.
    #[test]
    fn an_unknown_module_and_database_pair_is_refused() {
        let refusal = PVSystemConfig::size_pv_system(1.0, 1.0, "unknown", "CEC_MODULE_DATABASE").expect_err("unknown");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("Trina Solar"), "{}", refusal.message);
    }

    fn test_paths() -> RunPaths {
        RunPaths::new("/inputs", "/results", "/inputs/cache", "/work")
    }

    /// A small own-fields view for the function law's test.
    struct TestOwn(BTreeMap<String, Value>);

    impl OwnFieldsView for TestOwn {
        fn value_of(&self, field_name: &str) -> Result<&Value, Refusal> {
            self.0.get(field_name).ok_or_else(|| Refusal::new("KeyError", format!("no {field_name}")))
        }

        fn known_fields(&self) -> BTreeSet<String> {
            self.0.keys().cloned().collect()
        }
    }
}
