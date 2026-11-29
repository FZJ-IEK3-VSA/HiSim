//! `hisim/energy_system/channels.py`: one aggregator feed of a file, and the names its tags are written with.
//!
//! The file writes a component type and flow tags as plain member names; matching works on the two tag
//! enumerations, so `TagDecoder` turns them into qualified [`ConnectionTag`]s. `FeedRequest` is the decoded feed,
//! whose [`FeedRequest::effective_tags`] recombines the kind and the flow tags, component type first.

use std::collections::BTreeSet;

pub use crate::config_channels::{ConnectionTag, DispatchRule, DynamicConnectionChannel, MONITORED_ONLY_WEIGHT};
use crate::energy_system_errors::{EnergySystemErrorId, WiringRefusal};

/// `lt.ComponentType`: the member names `TagDecoder.component_type` accepts, from `hisim/loadtypes.py`.
pub const COMPONENT_TYPE_NAMES: &[&str] = &[
    "PV",
    "WINDTURBINE",
    "SMART_DEVICE",
    "SURPLUS_CONTROLLER",
    "SURPLUS_CONTROLLER_DISTRICT",
    "PREDICTIVE_CONTROLLER",
    "HEAT_PUMP",
    "GAS_HEATER",
    "OIL_HEATER",
    "PELLET_HEATER",
    "WOOD_CHIP_HEATER",
    "HYDROGEN_HEATER",
    "DISTRICT_HEATING",
    "BATTERY",
    "CAR_BATTERY",
    "CAR",
    "FUEL_CELL",
    "ELECTROLYZER",
    "TRANSFORMER_AND_RECTIFIER",
    "CHP",
    "H2_STORAGE",
    "ELECTRIC_VEHICLE",
    "ELECTRIC_HEATER",
    "ELECTRIC_HEATING_SH",
    "ELECTRIC_HEATING_DHW",
    "BOILER",
    "BUFFER",
    "THERMAL_ENERGY_STORAGE",
    "SPACE_HEATING_STORAGE",
    "DOMESTIC_HOT_WATER_STORAGE",
    "HEATERS",
    "RESIDENTS",
    "BUILDINGS",
    "SOLAR_THERMAL_SYSTEM",
    "ELECTRICITY_METER",
    "GAS_METER",
    "ENERGY_MANAGEMENT_SYSTEM",
    "HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING",
    "HEAT_DISTRIBUTION_SYSTEM_RADIATOR",
    "HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR",
    "NO_HDS",
    "WALL_EXTERNAL_INSULATION",
    "WALL_INTERNAL_INSULATION",
    "ROOF_INSULATION_BETWEEN_JOISTS",
    "ROOF_INSULATION_OVER_JOISTS",
    "WARM_ROOF_INSULATION",
    "TOP_CEILING_UPPER_INSULATION",
    "BASEMENT_CEILING_BOTTOM_INSULATION",
    "BASEMENT_WALLS_INTERNAL_INSULATION",
    "GROUND_EXTERNAL_INSULATION",
    "WINDOWS_TRIPLE_GLAZED",
    "EXTERIOR_DOOR",
    "AIR_SEALING",
    "VENTILATION_SYSTEM",
    "HEAT_PUMP_BUILDING",
    "HEAT_PUMP_DHW",
];

/// `lt.InandOutputType`: the member names `TagDecoder.flow_tags` accepts, from `hisim/loadtypes.py`.
pub const FLOW_TAG_NAMES: &[&str] = &[
    "MASS_FLOW",
    "CONTROL_SIGNAL",
    "ELECTRICITY_TARGET",
    "LAST_ACTIVATION",
    "LATEST_ACTIVATION",
    "EARLIEST_ACTIVATION",
    "RECOMMENDED_ACTIVATION",
    "ELECTRICITY_PRODUCTION",
    "ELECTRICITY_INJECTION",
    "ELECTRICITY_CONSUMPTION",
    "ELECTRICITY_CONSUMPTION_EMS_CONTROLLED",
    "ELECTRICITY_CONSUMPTION_UNCONTROLLED",
    "STORAGE_CONTENT",
    "STORED_ENERGY_INCREASE",
    "MAXIMUM_CHARGING_POWER",
    "MINIMUM_CHARGING_POWER",
    "FULL_LOAD_ELECTRICITY",
    "MINIMUM_LOAD_ELECTRICITY",
    "OWN_NEED_ELECTRICITY",
    "OWN_NEED_CHARGE",
    "CHARGE_DISCHARGE",
    "CHARGE",
    "DISCHARGE",
    "GAS_PRODUCTION",
    "GAS_CONSUMPTION_UNCONTROLLED",
    "HEAT_DELIVERED",
    "HEAT_CONSUMPTION",
    "HEAT_TO_BUILDING",
    "HEAT_TO_BUFFER",
    "THERMAL_PRODUCTION",
    "FUEL_CONSUMPTION",
    "WATER_HEATING",
    "HEATING",
];

/// `FeedRequest`: one aggregator feed with its tag names already decoded.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FeedRequest {
    /// The aggregator the feed sits in, by its name in the file.
    pub consumer: String,
    /// The participant, by its name in the file.
    pub source: String,
    /// The dotted half of `from`, or `None` when the aggregator's declaration names the output.
    pub output: Option<String>,
    /// The participant's kind, when the feed carries one.
    pub component_type: Option<ConnectionTag>,
    /// The flow tags, in the order the file or declaration lists them.
    pub flow_tags: Vec<ConnectionTag>,
    /// The feed's rank, or [`MONITORED_ONLY_WEIGHT`].
    pub weight: i64,
    /// The participant input the dispatch output is wired into, when the dispatch block names one.
    pub dispatch_target_input: Option<String>,
    /// Tags a dispatch block wrote explicitly, which must equal the channel's.
    pub dispatch_tags: Option<Vec<ConnectionTag>>,
    /// Whether the feed carries a dispatch block at all.
    pub has_dispatch: bool,
    /// The description of the item the feed came from, carried onto its wires.
    pub origin: String,
}

impl FeedRequest {
    /// `FeedRequest.effective_tags`: the component type followed by the flow tags, as the set matching reads.
    pub fn effective_tags(&self) -> BTreeSet<ConnectionTag> {
        self.tags().into_iter().collect()
    }

    /// `ResolvedDynamicConnection.tags`' order: the component type first, then the flow tags.
    pub fn tags(&self) -> Vec<ConnectionTag> {
        let mut combined = Vec::new();
        if let Some(component_type) = &self.component_type {
            combined.push(component_type.clone());
        }
        combined.extend(self.flow_tags.iter().cloned());
        combined
    }

    /// `FeedRequest.describe`: the one-line rendering of the feed a refusal names it by.
    pub fn describe(&self) -> String {
        let port = self
            .output
            .as_deref()
            .filter(|output| !output.is_empty())
            .map_or_else(String::new, |output| format!(".{output}"));
        format!("feed '{}{}' -> '{}' (weight {})", self.source, port, self.consumer, self.weight)
    }

    /// `FeedRequest.location`: `components.<consumer>.inputs`.
    pub fn location(&self) -> String {
        format!("components.{}.inputs", self.consumer)
    }

    /// `feed.weight == FeedRequest.MONITORED_ONLY_WEIGHT`: the participant is only measured.
    pub fn monitored_only(&self) -> bool {
        self.weight == MONITORED_ONLY_WEIGHT
    }
}

/// `TagDecoder`: turns the member names a file writes into the two tag enumerations' members.
pub struct TagDecoder;

impl TagDecoder {
    /// `TagDecoder.component_type`: decode the optional `component_type`, recording an `EF-2A` refusal for an unknown name.
    pub fn component_type(
        name: Option<&str>,
        location: &str,
        refusals: &mut Vec<WiringRefusal>,
    ) -> Option<ConnectionTag> {
        let name = name?;
        if !COMPONENT_TYPE_NAMES.contains(&name) {
            refusals.push(
                WiringRefusal::new(
                    EnergySystemErrorId::UNKNOWN_TAG,
                    location,
                    format!("'{name}' is not a component type."),
                )
                .with_alternatives(COMPONENT_TYPE_NAMES.iter().copied(), "component types", Some(name)),
            );
            return None;
        }
        Some(ConnectionTag::component_type(name))
    }

    /// `TagDecoder.flow_tags`: decode the known names of `tags`, recording every unknown one as `EF-2A`.
    pub fn flow_tags(names: &[String], location: &str, refusals: &mut Vec<WiringRefusal>) -> Vec<ConnectionTag> {
        let mut decoded = Vec::with_capacity(names.len());
        for name in names {
            if !FLOW_TAG_NAMES.contains(&name.as_str()) {
                let mut refusal = WiringRefusal::new(
                    EnergySystemErrorId::UNKNOWN_TAG,
                    location,
                    format!("'{name}' is not a flow tag."),
                )
                .with_alternatives(FLOW_TAG_NAMES.iter().copied(), "flow tags", Some(name));
                if COMPONENT_TYPE_NAMES.contains(&name.as_str()) {
                    refusal =
                        refusal.with_remedy(format!("'{name}' is a component type; write it under 'component_type'."));
                }
                refusals.push(refusal);
                continue;
            }
            decoded.push(ConnectionTag::flow_tag(name));
        }
        decoded
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A written feed's effective tags put the component type first and keep the flow tags' order.
    #[test]
    fn effective_tags_are_the_component_type_then_the_flow_tags() {
        let feed = FeedRequest {
            consumer: String::from("ems"),
            source: String::from("battery"),
            output: Some(String::from("AcBatteryPowerUsed")),
            component_type: Some(ConnectionTag::component_type("BATTERY")),
            flow_tags: vec![ConnectionTag::flow_tag("ELECTRICITY_CONSUMPTION_EMS_CONTROLLED")],
            weight: 6,
            dispatch_target_input: None,
            dispatch_tags: None,
            has_dispatch: false,
            origin: String::new(),
        };
        assert_eq!(feed.tags(), feed.effective_tags().into_iter().collect::<Vec<_>>());
        assert_eq!(feed.tags()[0].name(), "BATTERY");
        assert_eq!(feed.describe(), "feed 'battery.AcBatteryPowerUsed' -> 'ems' (weight 6)");
    }

    /// A name of the other vocabulary is recorded, not silently read as a tag of this one.
    #[test]
    fn a_component_type_name_is_no_flow_tag() {
        let mut refusals = Vec::new();
        let decoded = TagDecoder::flow_tags(&[String::from("BATTERY")], "components.ems.inputs", &mut refusals);
        assert!(decoded.is_empty());
        assert!(refusals[0].message().contains("'component_type'"), "{}", refusals[0].message());
        assert_eq!(refusals[0].error_id, EnergySystemErrorId::UNKNOWN_TAG);
        assert!(TagDecoder::component_type(Some("BATTERIE"), "components.ems.inputs", &mut refusals).is_none());
        assert_eq!(refusals.len(), 2);
        assert_eq!(TagDecoder::component_type(None, "components.ems.inputs", &mut refusals), None);
    }
}
