//! A component's state between steps, with Python's int and float kinds, and the memento that saves and restores it.
//!
//! Most HiSim components keep their state in one dataclass, `self.state`, and copy it to `self.previous_state` in
//! `i_save_state` and back in `i_restore_state`. A twin declares the dataclass's mirror with
//! [`state_record!`](crate::state_record) and keeps the pair in a [`Memento`]. The record reads itself from the
//! hand-over's attributes and lists itself under the snapshot's dotted paths, each value in the kind Python declares
//! for it, so a snapshot of the twin compares with Python's.

use serde::Deserialize;
use serde_json::Value;

use crate::handover::{integral, Handover};
use crate::refusal::Refusal;

/// The kind of a state value, as the hand-over's `state_types` names it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    /// A Python `bool`.
    Bool,
    /// A Python `int`.
    Int,
    /// A Python `float`.
    Float,
    /// A Python `str`.
    Str,
}

/// One state value as Python holds it.
#[derive(Debug, Clone, PartialEq)]
pub enum StateValue {
    /// A Python `bool`.
    Bool(bool),
    /// A Python `int`.
    Int(i64),
    /// A Python `float`.
    Float(f64),
    /// A Python `str`: the value of a str enum, such as a valve's mode `"heating"`.
    Str(String),
}

impl StateValue {
    /// The kind the hand-over's `state_types` names for this value.
    pub fn kind(&self) -> Kind {
        match self {
            Self::Bool(_) => Kind::Bool,
            Self::Int(_) => Kind::Int,
            Self::Float(_) => Kind::Float,
            Self::Str(_) => Kind::Str,
        }
    }
}

/// A Rust type a state field can have: `bool`, `i64`, `f64`, or a twin's mirror of a Python str enum, which
/// implements this trait itself with [`Kind::Str`] and [`StateValue::Str`].
pub trait StateField: Sized + Copy {
    /// The kind Python declares for such a field.
    const KIND: Kind;

    /// The value as Python holds it.
    fn to_state_value(self) -> StateValue;

    /// The field's value from a state value, as Python's dataclass would hold it after the assignment.
    ///
    /// # Errors
    /// A `ValueError` refusal, naming the path, if the value does not fit the kind (0.5 for an int).
    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal>;

    /// The field's value from the hand-over's JSON.
    ///
    /// # Errors
    /// A `ValueError` refusal, naming the path, if the JSON value does not fit the kind.
    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal>;
}

/// The refusal for a state value of the wrong kind.
fn misfit(path: &str, kind: Kind, value: &dyn std::fmt::Debug) -> Refusal {
    Refusal::value_error(format!("The state value {path} should be {kind:?}, got {value:?}."))
}

impl StateField for bool {
    const KIND: Kind = Kind::Bool;

    fn to_state_value(self) -> StateValue {
        StateValue::Bool(self)
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Bool(flag) => Ok(*flag),
            other => Err(misfit(path, Self::KIND, other)),
        }
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        value.as_bool().ok_or_else(|| misfit(path, Self::KIND, value))
    }
}

impl StateField for i64 {
    const KIND: Kind = Kind::Int;

    fn to_state_value(self) -> StateValue {
        StateValue::Int(self)
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Int(number) => Ok(*number),
            StateValue::Float(number) if number.fract() == 0.0 => Ok(*number as i64),
            other => Err(misfit(path, Self::KIND, other)),
        }
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        integral(value).ok_or_else(|| misfit(path, Self::KIND, value))
    }
}

impl StateField for f64 {
    const KIND: Kind = Kind::Float;

    fn to_state_value(self) -> StateValue {
        StateValue::Float(self)
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Float(number) => Ok(*number),
            // Python's float field may still hold the int it was initialised with; the arithmetic is the same.
            StateValue::Int(number) => Ok(*number as f64),
            other => Err(misfit(path, Self::KIND, other)),
        }
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        match value {
            // Strict JSON writes a NaN as null.
            Value::Null => Ok(f64::NAN),
            other => other.as_f64().ok_or_else(|| misfit(path, Self::KIND, other)),
        }
    }
}

/// A number outside the state dataclass whose Python kind can change during the run: an `int` until a step stores a
/// `float` in it, such as hplib's lift `heatpump.hplib_heat_pump.delta_t`, which starts as the int 5.
///
/// The snapshot shows the value with the kind Python holds at that moment, so the twin keeps the kind with the value.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PythonNumber {
    /// The value, as a float.
    pub value: f64,
    /// Whether Python holds it as an `int`.
    pub is_int: bool,
}

impl PythonNumber {
    /// A value Python holds as an `int`.
    pub fn int(value: i64) -> Self {
        Self { value: value as f64, is_int: true }
    }

    /// A value Python holds as a `float`.
    pub fn float(value: f64) -> Self {
        Self { value, is_int: false }
    }

    /// The value as the snapshot shows it.
    pub fn to_state_value(self) -> StateValue {
        if self.is_int {
            StateValue::Int(self.value as i64)
        } else {
            StateValue::Float(self.value)
        }
    }

    /// The value a snapshot sets, keeping its kind.
    ///
    /// # Errors
    /// A `ValueError` refusal, naming the path, for a boolean.
    pub fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Int(number) => Ok(Self::int(*number)),
            StateValue::Float(number) => Ok(Self::float(*number)),
            StateValue::Bool(_) | StateValue::Str(_) => Err(misfit(path, Kind::Float, value)),
        }
    }

    /// The value the hand-over's attributes hold under a path, keeping its kind (`null` is a NaN float).
    ///
    /// # Errors
    /// A `ValueError` refusal, naming the path, if the path is missing or holds no number.
    pub fn from_attributes(handover: &Handover, path: &str) -> Result<Self, Refusal> {
        let value = handover.attributes.value(path)?;
        match value.as_i64() {
            Some(number) => Ok(Self::int(number)),
            None => f64::from_json(value, path).map(Self::float),
        }
    }
}

/// A state dataclass's mirror: read from the hand-over, listed and set by field name.
///
/// Implemented by [`state_record!`](crate::state_record), not by hand.
pub trait StateRecord: Sized + Clone {
    /// The fields and their kinds, in the dataclass's order.
    const FIELDS: &'static [(&'static str, Kind)];

    /// The record the hand-over's attributes hold under `prefix` (`"state."`), for a twin of the step.
    ///
    /// [`state_record!`](crate::state_record) implements this with a check against the hand-over's `state_types`.
    /// A whole component derives its state from its configuration instead, through
    /// [`Memento::from_initial_state`] or [`crate::ExplicitStateController::from_initial_state`]; the default is a
    /// refusal so that such a component never reads the hand-over's prepared internals.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field that is missing or does not fit its kind, or for a whole component
    /// that has no prepared attributes to read.
    fn from_attributes(_handover: &Handover, prefix: &str) -> Result<Self, Refusal> {
        Err(Refusal::value_error(format!(
            "A whole component derives its state from its configuration; it has no prepared attributes under {prefix}."
        )))
    }

    /// Append every field as `(prefix + name, value)`.
    fn push_entries(&self, prefix: &str, entries: &mut Vec<(String, StateValue)>);

    /// Set a field by name; `Ok(false)` if the record has no such field.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    fn set_field(&mut self, name: &str, value: &StateValue, path: &str) -> Result<bool, Refusal>;
}

/// Declare the mirror of a state dataclass: a struct and its [`StateRecord`] implementation.
///
/// ```
/// hisim_component::state_record! {
///     /// The heat pump's state between steps.
///     pub struct HeatPumpState {
///         /// How long the control track has been heating, in s.
///         time_on_heating: i64,
///         /// The control mode of the step before.
///         on_off_previous: f64,
///     }
/// }
/// ```
#[macro_export]
macro_rules! state_record {
    ($(#[$meta:meta])* $vis:vis struct $name:ident { $($(#[$field_meta:meta])* $field:ident : $ty:ty),* $(,)? }) => {
        $(#[$meta])*
        #[derive(Debug, Clone, PartialEq)]
        $vis struct $name {
            $($(#[$field_meta])* pub $field: $ty,)*
        }

        impl $crate::StateRecord for $name {
            const FIELDS: &'static [(&'static str, $crate::Kind)] =
                &[$((stringify!($field), <$ty as $crate::state::StateField>::KIND),)*];

            fn from_attributes(handover: &$crate::Handover, prefix: &str) -> Result<Self, $crate::Refusal> {
                handover.check_state_kinds(prefix, Self::FIELDS)?;
                Ok(Self {
                    $($field: {
                        let path = format!("{prefix}{}", stringify!($field));
                        <$ty as $crate::state::StateField>::from_json(handover.attributes.value(&path)?, &path)?
                    },)*
                })
            }

            fn push_entries(&self, prefix: &str, entries: &mut Vec<(String, $crate::StateValue)>) {
                $(entries.push((format!("{prefix}{}", stringify!($field)), $crate::state::StateField::to_state_value(self.$field)));)*
            }

            fn set_field(&mut self, name: &str, value: &$crate::StateValue, path: &str) -> Result<bool, $crate::Refusal> {
                match name {
                    $(stringify!($field) => self.$field = <$ty as $crate::state::StateField>::from_state_value(value, path)?,)*
                    _ => return Ok(false),
                }
                Ok(true)
            }
        }
    };
}

/// Python's `state` and `previous_state` pair: the memento pattern of `i_save_state` and `i_restore_state`.
#[derive(Debug, Clone, PartialEq)]
pub struct Memento<S: StateRecord> {
    /// The state the step reads and writes (`self.state`).
    pub current: S,
    /// The state saved at the start of the timestep (`self.previous_state`).
    pub saved: S,
}

impl<S: StateRecord> Memento<S> {
    /// The path prefix of the current state in the snapshot.
    pub const CURRENT_PREFIX: &'static str = "state.";
    /// The path prefix of the saved state in the snapshot.
    pub const SAVED_PREFIX: &'static str = "previous_state.";

    /// The pair the hand-over's attributes hold under `state.` and `previous_state.`, for a twin of the step.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field that is missing or does not fit its kind.
    pub fn from_attributes(handover: &Handover) -> Result<Self, Refusal> {
        Ok(Self {
            current: S::from_attributes(handover, Self::CURRENT_PREFIX)?,
            saved: S::from_attributes(handover, Self::SAVED_PREFIX)?,
        })
    }

    /// A component's `__init__` (`hisim/component.py`'s components, such as
    /// `hisim/components/advanced_battery_bslib.py`'s `Battery.__init__`): both `self.state` and
    /// `self.previous_state` start at the record its values set.
    ///
    /// For example, `HeatDistributionSystemState` starts at 21 °C and 0 W, and `BatteryState` at half charge. A whole
    /// component's hand-over carries no `state_types`, so no prepared snapshot or kind check is involved.
    pub fn from_initial_state(initial_state: S) -> Self {
        Self { current: initial_state.clone(), saved: initial_state }
    }

    /// `i_save_state`: keep a copy of the state at the start of the timestep.
    pub fn save(&mut self) {
        self.saved = self.current.clone();
    }

    /// `i_restore_state`: go back to the state saved at the start of the timestep.
    pub fn restore(&mut self) {
        self.current = self.saved.clone();
    }

    /// Append both states under their snapshot paths.
    pub fn push_entries(&self, entries: &mut Vec<(String, StateValue)>) {
        self.current.push_entries(Self::CURRENT_PREFIX, entries);
        self.saved.push_entries(Self::SAVED_PREFIX, entries);
    }

    /// Set a value under `state.*` or `previous_state.*`; `Ok(false)` for any other path.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    pub fn set(&mut self, path: &str, value: &StateValue) -> Result<bool, Refusal> {
        if let Some(name) = path.strip_prefix(Self::CURRENT_PREFIX) {
            return self.current.set_field(name, value, path);
        }
        if let Some(name) = path.strip_prefix(Self::SAVED_PREFIX) {
            return self.saved.set_field(name, value, path);
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    crate::state_record! {
        /// Three fields of the heat pump's state.
        struct Example {
            /// An int field.
            time_on_heating: i64,
            /// A float field Python initialises with the int 0.
            on_off_previous: f64,
            /// Another float field.
            cumulative_thermal_energy_tot_in_watt_hour: f64,
        }
    }

    fn example() -> Handover {
        Handover::parse(include_str!("../tests/handover_example.json")).expect("parses")
    }

    /// A field read with the wrong kind, or a memento that copies the wrong way, would break every iteration.
    #[test]
    fn the_memento_reads_saves_and_restores_the_pair() {
        let mut memento: Memento<Example> = Memento::from_attributes(&example()).expect("reads");
        memento.current.time_on_heating = 900;
        memento.save();
        memento.current.time_on_heating = 1800;
        memento.restore();
        assert_eq!(memento.current.time_on_heating, 900);
        let mut entries = Vec::new();
        memento.push_entries(&mut entries);
        assert_eq!(entries[0], ("state.time_on_heating".to_string(), StateValue::Int(900)));
        assert_eq!(entries[1], ("state.on_off_previous".to_string(), StateValue::Float(0.0)));
        assert_eq!(entries.len(), 6);
    }

    /// A whole component's initial state is held by both references, without the hand-over's state kinds.
    #[test]
    fn the_initial_state_fills_both_references() {
        let initial =
            Example { time_on_heating: 0, on_off_previous: 0.0, cumulative_thermal_energy_tot_in_watt_hour: 0.0 };
        let mut memento = Memento::from_initial_state(initial.clone());
        assert_eq!(memento.current, initial);
        assert_eq!(memento.saved, initial);
        memento.current.time_on_heating = 900;
        assert_eq!(memento.saved.time_on_heating, 0);
    }

    /// A state record a whole component writes by hand never reads prepared attributes; the macro's reader stays.
    #[test]
    fn a_whole_components_state_record_needs_no_prepared_reader() {
        crate::state_record! {
            /// The initial state of a whole component.
            struct Whole {
                /// One float field.
                temperature_in_celsius: f64,
            }
        }
        let error = Whole::from_attributes(&example(), "state.").expect_err("no prepared attributes");
        assert_eq!(error.class_name, "ValueError");
        assert!(<Example as StateRecord>::from_attributes(&example(), "state.").is_ok(), "the macro keeps its reader");
    }

    /// set_state must follow Python's assignment: an int into a float field is fine, 0.5 into an int is not.
    #[test]
    fn set_follows_the_field_kind_and_ignores_unknown_paths() {
        let mut memento: Memento<Example> = Memento::from_attributes(&example()).expect("reads");
        assert!(memento.set("previous_state.on_off_previous", &StateValue::Int(1)).expect("fits"));
        assert_eq!(memento.saved.on_off_previous, 1.0);
        assert!(memento.set("state.time_on_heating", &StateValue::Float(0.5)).is_err());
        assert!(!memento.set("heatpump.delta_t", &StateValue::Float(5.0)).expect("ignored"));
        assert!(!memento.set("state.no_such_field", &StateValue::Int(1)).expect("ignored"));
    }

    /// hplib's lift starts as Python's int 5 and becomes a float once a step stores one; losing the kind would show
    /// as a different snapshot, and a bool is no number.
    #[test]
    fn a_python_number_keeps_its_kind() {
        let lift = PythonNumber::from_attributes(&example(), "heatpump.hplib_heat_pump.delta_t").expect("a number");
        assert_eq!(lift, PythonNumber::int(5));
        assert_eq!(lift.to_state_value(), StateValue::Int(5));
        let set = PythonNumber::from_state_value(&StateValue::Float(4.5), "lift").expect("a number");
        assert_eq!(set.to_state_value(), StateValue::Float(4.5));
        assert!(PythonNumber::from_state_value(&StateValue::Bool(true), "lift").is_err());
        assert!(PythonNumber::from_attributes(&example(), "no.such.path").is_err());
    }

    /// A str enum's value set into a numeric field would otherwise reach the arithmetic as a number.
    #[test]
    fn a_string_fits_no_numeric_field() {
        let heating = StateValue::Str("heating".to_string());
        assert!(<bool as StateField>::from_state_value(&heating, "state.flag").is_err());
        assert!(<i64 as StateField>::from_state_value(&heating, "state.count").is_err());
        assert!(<f64 as StateField>::from_state_value(&heating, "state.temperature").is_err());
        assert!(PythonNumber::from_state_value(&heating, "lift").is_err());
        assert_eq!(heating.kind(), Kind::Str);
        assert_eq!(StateValue::Int(1).kind(), Kind::Int);
    }

    /// A field whose kind differs from the hand-over's declaration must fail at construction.
    #[test]
    fn a_kind_mismatch_fails_at_construction() {
        crate::state_record! {
            /// time_on_heating declared as float, against Python's int.
            struct Wrong {
                /// The wrong kind.
                time_on_heating: f64,
            }
        }
        assert!(Wrong::from_attributes(&example(), "state.").is_err());
    }
}
