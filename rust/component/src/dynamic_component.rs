//! `hisim/dynamic_component.py` and `hisim/energy_port.py`: a dynamic component's ports as wired, as a whole
//! component's hand-over carries them (`hisim.rust_engine.twins.ports_as_wired`, D18 and §4.9 of the engine spec).
//!
//! A `DynamicComponent`'s inputs and outputs grow with the wiring: the energy manager and the electricity meter get one
//! input per participant or feed, tagged with its role, and the energy manager one dispatch output per participant.
//! Their channels and the energy manager's ranking follow from the grown ports' tags and weights alone
//! (`DynamicComponent.get_dynamic_inputs`, `get_all_dynamic_outputs`); the electricity meter also reads the energy port
//! of the output each input reads (`ElectricityMeter.readings_of_channel`). Those facts belong to the wiring, not to the
//! component's internals, so the hand-over carries them and the component derives the rest itself.

use serde::Deserialize;

/// `hisim/dynamic_component.py`'s `DynamicConnectionInput`, with the input it created: one grown input.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct DynamicInput {
    /// The input's field name, as `input_names` lists it.
    pub field_name: String,
    /// The input's own `LoadTypes` member name (`ComponentInput.load_type`), such as `GAS` or `ANY`.
    pub load_type: String,
    /// The input's own `Units` member name (`ComponentInput.unit`), such as `WATT_HOUR`: what a component compares
    /// with its channel's unit, as the gas meter does.
    pub unit: String,
    /// The component the input reads from (`ComponentInput.src_object_name`).
    pub source_object_name: Option<String>,
    /// The output the input reads (`DynamicConnectionInput.source_component_field_name`).
    pub source_field_name: Option<String>,
    /// `source_weight`: the rank of the participant; `DynamicConnectionChannel.MONITORED_ONLY_WEIGHT` for a feed that
    /// is only read.
    pub weight: i64,
    /// `source_tags`, each as `"<enum class>.<member name>"`, such as `"ComponentType.BATTERY"` or
    /// `"InandOutputType.ELECTRICITY_PRODUCTION"`, in the order the wiring gave them.
    pub tags: Vec<String>,
}

impl DynamicInput {
    /// Whether the input carries a tag, spelled `"<enum class>.<member name>"`.
    pub fn has_tag(&self, tag: &str) -> bool {
        self.tags.iter().any(|own| own == tag)
    }
}

/// `hisim/dynamic_component.py`'s `DynamicConnectionOutput`, with the output it created: one grown output.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct DynamicOutput {
    /// The output's field name, as `output_names` lists it.
    pub field_name: String,
    /// The output's `LoadTypes` member name, such as `ELECTRICITY`.
    pub load_type: String,
    /// The output's `Units` member name, such as `WATT`.
    pub unit: String,
    /// `source_weight`: the rank of the participant the output steers.
    pub weight: i64,
    /// `source_tags`, each as `"<enum class>.<member name>"`, in the order the wiring gave them.
    pub tags: Vec<String>,
    /// `source_component_class`: the class of the participant the output steers, where the wiring names one.
    pub source_component_class: Option<String>,
    /// `source_output_name_prefix`: the prefix the output's name was made from, where the wiring gave one.
    pub name_prefix: Option<String>,
    /// `grown_by_a_default_connection`: whether a default connection, not the energy-system file, grew the output.
    pub grown_by_a_default_connection: bool,
}

impl DynamicOutput {
    /// Whether the output carries a tag, spelled `"<enum class>.<member name>"`.
    pub fn has_tag(&self, tag: &str) -> bool {
        self.tags.iter().any(|own| own == tag)
    }
}

/// `hisim/energy_port.py`'s `EnergyPort` of an output an input reads, by enum member names.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct EnergyPort {
    /// The `EnergyRole` member name: `CONSUMPTION`, `PRODUCTION`, `LOSS`, ...
    pub role: String,
    /// The `EnergyBalanceCarrier` member name: `ELECTRICITY`, ...
    pub carrier: String,
    /// The `EnvironmentNode` member name of a boundary peer, or `None` for a component peer.
    pub environment: Option<String>,
    /// Whether the output is published with the opposite sign of its role (the battery's `DischargingPower`, <= 0).
    pub negated: bool,
}

/// The far end of one input's wire (`hisim.rust_engine.twins.input_sources`), in the order of `input_names`.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct InputSource {
    /// The component the input was wired to (`ComponentInput.src_object_name`), `None` for none.
    pub source_object_name: Option<String>,
    /// The output the input was wired to (`ComponentInput.src_field_name`), `None` for none.
    pub source_field_name: Option<String>,
    /// The `LoadTypes` member name of the output the input reads; `None` for an input that reads none.
    pub load_type: Option<String>,
    /// The `Units` member name of the output the input reads; `None` for an input that reads none.
    pub unit: Option<String>,
    /// The energy port the output declares; `None` when it declares none or the input reads no output.
    pub energy_port: Option<EnergyPort>,
}

/// A whole dynamic component's ports as wired, borrowed from its hand-over ([`crate::Handover::dynamic_ports`]).
#[derive(Debug, Clone, Copy)]
pub struct DynamicPorts<'a> {
    /// The grown inputs, in the order they were created.
    pub inputs: &'a [DynamicInput],
    /// The grown outputs, in the order they were created.
    pub outputs: &'a [DynamicOutput],
    /// What every input reads, in the order of `input_names` (declared and grown inputs alike).
    pub sources: &'a [InputSource],
}
