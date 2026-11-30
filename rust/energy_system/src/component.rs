//! The parts of `hisim/component.py` the loop plan reads: the five kind base classes and the convergence threshold.
//!
//! A component's *kind* is the one kind base class it inherits (`ComponentKinds`); the simulator evaluates a pass
//! kind by kind in `Simulator.EVALUATION_ORDER_OF_KINDS`. A step counts as converged when no value moved by more
//! than `SingleTimeStepValues.CONVERGENCE_THRESHOLD` in a pass.

use hisim_component::Refusal;
use serde::{Deserialize, Serialize};

/// `SingleTimeStepValues.CONVERGENCE_THRESHOLD`: how far a value may move in a pass and still count as converged.
pub const CONVERGENCE_THRESHOLD: f64 = 0.0001;

/// `ComponentKinds.BASES`: the five kind base classes, named by their Python `__name__`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum Kind {
    /// `DataSourceComponent`: a component that reads nothing from other components.
    DataSourceComponent,
    /// `L2ControllerComponent`: a component that coordinates devices through their L1 controllers.
    L2ControllerComponent,
    /// `L1ControllerComponent`: a component that commands exactly one device.
    L1ControllerComponent,
    /// `PhysicsComponent`: a component that simulates a device and decides nothing.
    PhysicsComponent,
    /// `MeterComponent`: a component that reads port quantities for the reports.
    MeterComponent,
}

impl Kind {
    /// `ComponentKinds.of` by the base class's `__name__`, as the wired system writes it.
    ///
    /// # Errors
    /// A `ValueError` refusal quoting a name that is none of the five kinds (`CB-11`).
    pub fn from_name(name: &str) -> Result<Self, Refusal> {
        match name {
            "DataSourceComponent" => Ok(Self::DataSourceComponent),
            "L2ControllerComponent" => Ok(Self::L2ControllerComponent),
            "L1ControllerComponent" => Ok(Self::L1ControllerComponent),
            "PhysicsComponent" => Ok(Self::PhysicsComponent),
            "MeterComponent" => Ok(Self::MeterComponent),
            unknown => {
                Err(Refusal::value_error(format!("The simulator does not evaluate the kind {}.", python_repr(unknown))))
            }
        }
    }

    /// The base class's `__name__`, as the wired system and the plan write it.
    pub fn name(self) -> &'static str {
        match self {
            Self::DataSourceComponent => "DataSourceComponent",
            Self::L2ControllerComponent => "L2ControllerComponent",
            Self::L1ControllerComponent => "L1ControllerComponent",
            Self::PhysicsComponent => "PhysicsComponent",
            Self::MeterComponent => "MeterComponent",
        }
    }
}

/// Python's `repr` of a string, so a refusal quotes a kind the way Python's message does.
pub(crate) fn python_repr(value: &str) -> String {
    let quote = if value.contains('\'') && !value.contains('"') { '"' } else { '\'' };
    let mut text = String::from(quote);
    for character in value.chars() {
        match character {
            '\\' => text.push_str("\\\\"),
            '\n' => text.push_str("\\n"),
            '\r' => text.push_str("\\r"),
            '\t' => text.push_str("\\t"),
            escaped if escaped == quote => {
                text.push('\\');
                text.push(escaped);
            }
            control if control.is_control() => text.push_str(&format!("\\x{:02x}", control as u32)),
            plain => text.push(plain),
        }
    }
    text.push(quote);
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Python quotes a string with single quotes; Rust's `Debug` would use double quotes and fail a message check.
    #[test]
    fn a_kind_is_quoted_as_python_quotes_it() {
        assert_eq!(python_repr("Component"), "'Component'");
        assert_eq!(python_repr(""), "''");
        assert_eq!(python_repr("it's"), "\"it's\"");
        assert_eq!(python_repr("a\\b"), "'a\\\\b'");
    }

    /// An unknown kind's refusal names it, including the empty name.
    #[test]
    fn an_unknown_kind_is_refused_with_its_name() {
        let refusal = Kind::from_name("physicscomponent").expect_err("unknown kind");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("'physicscomponent'"), "{}", refusal.message);
        assert!(Kind::from_name("").expect_err("empty kind").message.contains("''"));
    }

    /// Every kind's name parses back to the same kind.
    #[test]
    fn the_five_kinds_parse_by_name() {
        for kind in [
            Kind::DataSourceComponent,
            Kind::L2ControllerComponent,
            Kind::L1ControllerComponent,
            Kind::PhysicsComponent,
            Kind::MeterComponent,
        ] {
            assert_eq!(Kind::from_name(kind.name()), Ok(kind));
        }
    }
}
