//! `hisim/loadtypes.py`'s `ComponentType` and the participant branches the energy manager's step compares it with.
//!
//! The one spelling of a participant's kind is the shared [`ComponentType`], generated from the Python enum; a feed's
//! tag, a channel's tag and a declaration's component type all name a member through it. What is local to this crate
//! is only the step's chain of `if`/`elif` comparisons, stated once as [`ParticipantBranches`]. A participant's kind
//! is an `Option<ComponentType>`: a grown input's first tag is not always a component type (a wiring may tag a feed
//! with an `InandOutputType` alone), and Python then compares that tag with every `ComponentType` member and takes no
//! branch, so `None` takes none either. A member no branch knows writes no signal, leaves the surplus alone and
//! publishes no modifier, exactly as Python does. The hand-over spells a tag as the enum member's qualified name
//! (`ComponentType.BATTERY`).

pub use hisim_component::loadtypes::ComponentType;

use hisim_component::WireEnum;

/// The participant kind a grown input's first tag names: `sort_source_weights_and_components` takes `source_tags[0]`
/// as the participant's component type; `None` for a tag of another enum or no member.
#[must_use]
pub fn participant_of_tag(tag: &str) -> Option<ComponentType> {
    ComponentType::MEMBERS.iter().copied().find(|member| member.qualified_name() == tag)
}

/// The energy manager's comparisons of one ranked participant's kind, as Python's `i_simulate` writes them.
pub trait ParticipantBranches {
    /// Whether Python's first branch offers the participant the surplus before subtracting its draw.
    fn is_offered_the_surplus(&self) -> bool;

    /// Whether Python's consumer branch subtracts the draw and publishes what is left (or minus the draw).
    fn is_consumer(&self) -> bool;

    /// Whether Python's producer branch adds the participant's draw to the surplus.
    fn is_chp(&self) -> bool;

    /// Whether Python's district branch subtracts the draw only from a positive surplus.
    fn is_surplus_controller_district(&self) -> bool;

    /// Whether the participant is the battery whose charging limits the decision surpluses read.
    fn is_battery(&self) -> bool;

    /// Whether the participant's own need replaces its realized draw in the raise's budget.
    fn is_space_heating_heat_pump(&self) -> bool;

    /// Whether the participant leaves the raise's budget unchanged.
    fn is_hot_water_heat_pump(&self) -> bool;

    /// Whether the participant publishes the building's and the space-heating storage's raises.
    fn raises_building_temperatures(&self) -> bool;

    /// Whether the participant publishes the hot-water storage's raise.
    fn raises_hot_water_temperature(&self) -> bool;
}

impl ParticipantBranches for Option<ComponentType> {
    fn is_offered_the_surplus(&self) -> bool {
        matches!(self, Some(ComponentType::Battery | ComponentType::CarBattery))
    }

    fn is_consumer(&self) -> bool {
        matches!(
            self,
            Some(
                ComponentType::Residents
                    | ComponentType::Electrolyzer
                    | ComponentType::SmartDevice
                    | ComponentType::HeatPumpDhw
                    | ComponentType::HeatPump
                    | ComponentType::HeatPumpBuilding
                    | ComponentType::ElectricHeatingSh
                    | ComponentType::ElectricHeatingDhw
                    | ComponentType::SolarThermalSystem
            )
        )
    }

    fn is_chp(&self) -> bool {
        *self == Some(ComponentType::Chp)
    }

    fn is_surplus_controller_district(&self) -> bool {
        *self == Some(ComponentType::SurplusControllerDistrict)
    }

    fn is_battery(&self) -> bool {
        *self == Some(ComponentType::Battery)
    }

    fn is_space_heating_heat_pump(&self) -> bool {
        *self == Some(ComponentType::HeatPumpBuilding)
    }

    fn is_hot_water_heat_pump(&self) -> bool {
        *self == Some(ComponentType::HeatPumpDhw)
    }

    fn raises_building_temperatures(&self) -> bool {
        *self == Some(ComponentType::HeatPumpBuilding)
    }

    fn raises_hot_water_temperature(&self) -> bool {
        matches!(self, Some(ComponentType::HeatPumpDhw | ComponentType::HeatPump))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::loadtypes::InandOutputType;

    /// Only a qualified `ComponentType` tag names a participant kind; any other tag takes no branch, as does a member
    /// no branch compares, such as PV or a fuel cell.
    #[test]
    fn only_component_type_tags_name_a_step_branch() {
        assert_eq!(participant_of_tag(ComponentType::Battery.qualified_name()), Some(ComponentType::Battery));
        assert_eq!(participant_of_tag(InandOutputType::ElectricityTarget.qualified_name()), None);
        assert_eq!(participant_of_tag(&format!("{}.NO_SUCH_MEMBER", ComponentType::PYTHON_NAME)), None);
        for kind in [Some(ComponentType::Pv), Some(ComponentType::FuelCell), None] {
            assert!(!kind.is_consumer() && !kind.is_offered_the_surplus() && !kind.is_chp() && !kind.is_battery());
            assert!(!kind.raises_building_temperatures() && !kind.raises_hot_water_temperature());
        }
        assert!(Some(ComponentType::HeatPumpBuilding).is_space_heating_heat_pump());
        assert!(Some(ComponentType::HeatPumpDhw).is_hot_water_heat_pump());
        assert!(Some(ComponentType::HeatPump).raises_hot_water_temperature());
    }
}
