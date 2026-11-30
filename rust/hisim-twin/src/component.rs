//! `hisim/component.py`: the full name `ComponentInput` gives one input when a component declares it.
//!
//! `ComponentInput.__init__` sets `self.fullname = object_name + " # " + field_name`; `hisim/part_load.py`'s
//! `StartOfStepPartLoadControl` uses it to name the actual-ratio input in a refusal. The identifier checks that
//! `__init__` also makes belong to the configuration reader, which validated the component's name and its port
//! names before the hand-over was written, so a whole component does not repeat them.

/// `hisim/component.py`'s `ComponentInput`: the part of an input's declaration its refusals name.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentInput {
    /// `fullname`: `"<component name> # <field name>"`.
    pub fullname: String,
}

impl ComponentInput {
    /// `hisim/component.py`'s `ComponentInput.__init__`: join `Component.get_component_name()` and the input's field
    /// name with `" # "`.
    ///
    /// The component's runtime name is the hand-over's `component_name`; the field name is the one the port is
    /// wired under.
    pub fn new(object_name: &str, field_name: &str) -> Self {
        Self { fullname: format!("{object_name} # {field_name}") }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Python's `ComponentInput.fullname` joins the object and field names with a space, a hash and a space.
    #[test]
    fn fullname_joins_the_component_and_field_names() {
        assert_eq!(
            ComponentInput::new("HeatDistributionController", "ActualPartLoadRatio").fullname,
            "HeatDistributionController # ActualPartLoadRatio"
        );
    }
}
