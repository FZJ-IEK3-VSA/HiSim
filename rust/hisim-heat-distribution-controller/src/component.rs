//! `hisim/component.py`: the full name of a `ComponentInput`, the one thing the controller's constructor derives
//! from a port.
//!
//! `ComponentInput.__init__` sets `self.fullname = object_name + " # " + field_name`; `StartOfStepPartLoadControl`
//! uses it to name the actual-ratio input in a refusal. The identifier checks that `__init__` also makes belong to
//! the configuration reader, which validated the component's name and its port names before the hand-over was
//! written, so they are not repeated here.

/// `ComponentInput`: the part of an input's declaration the controller's refusal names.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentInput {
    /// `fullname`: `"<component name> # <field name>"`.
    pub fullname: String,
}

impl ComponentInput {
    /// `ComponentInput.__init__`: join the component's runtime name and the input's field name with `" # "`.
    ///
    /// `object_name` is `Component.get_component_name()` (the configuration identity's key), which the hand-over
    /// carries as `component_name`; `field_name` is the name the port is wired under.
    pub fn new(object_name: &str, field_name: &str) -> Self {
        Self { fullname: format!("{object_name} # {field_name}") }
    }
}
