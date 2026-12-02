//! `controller_space_heating.py`'s post-processing half:
//! `MoreAdvancedHeatPumpHPLibControllerSpaceHeating`'s KPI entries, operational and capital costs (bead 4fhq.37).
//!
//! The Python class overrides all three hooks with the empty and zero answers, and none of them walks `all_outputs`
//! or reads `postprocessing_results`: `get_component_kpi_entries` answers `[]`, `get_cost_opex` answers
//! `OpexCostDataClass.get_default_opex_cost_data_class()` without calling `calc_maintenance_cost`, and the static
//! `get_cost_capex` answers `CapexCostDataClass.get_default_capex_cost_data_class()` without touching the
//! configuration or using `CapexComputationHelperFunctions`. So no KpiEntry, no reduction (neither a builtin `sum`
//! nor a `Series`/numpy one), no price, lifetime or tag, and no figure written back into the configuration belong
//! here. The class declares `cost_relevance = CostRelevance.FREE_OF_COST`, not `Component.MODELS_NO_DEVICE`, so the
//! trait's `false` stays: these three overrides, rather than the deviceless defaults, are what answer.

use hisim_component::{Fields, Refusal, SimulationParameters};
use hisim_postprocessing::{CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, OpexCostDataClass};

use crate::controller_space_heating::HeatPumpControllerShTwin;

/// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating`'s post-processing methods.
impl ComponentKpis for HeatPumpControllerShTwin {
    /// `get_component_kpi_entries`: no entries of its own, whatever the run's outputs hold.
    fn get_component_kpi_entries(&self, _run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        Ok(Vec::new())
    }

    /// `get_cost_opex`: the zero default, with no load type but `ANY` and no KPI tag.
    fn get_cost_opex(&self, _run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        Ok(OpexCostDataClass::get_default_opex_cost_data_class())
    }

    /// `get_cost_capex`: the zero default, whose lifetime is one year. Python's method takes the configuration and
    /// the simulation parameters but reads neither, so the configuration is left as it was.
    fn get_cost_capex(_config: &mut Fields, _parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        Ok(CapexCostDataClass::get_default_capex_cost_data_class())
    }
}

#[cfg(test)]
#[path = "../tests/unit/kpis.rs"]
mod tests;
