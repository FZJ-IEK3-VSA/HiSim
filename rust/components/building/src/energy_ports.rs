//! `hisim/energy_port.py`: the constant energy ports `Building.__init__` and `Building.CHANNELS` declare.
//!
//! A port is stated with the shared crate's enum members, never with a crate's own member names.
//! [`EnergyPortSpec::declaration`] builds the shared [`EnergyPortDeclaration`] with its constructor, so a role,
//! carrier, environment node or sign of a port is spelled exactly once, in `hisim_component::loadtypes`.

use hisim_component::loadtypes::{EnergyBalanceCarrier, EnergyRole, EnvironmentNode};
use hisim_component::EnergyPortDeclaration;

/// `EnergyPort(role, carrier, environment, negated)`, as `Building.__init__` and `Building.CHANNELS` construct it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EnergyPortSpec {
    /// The port's role in the balance.
    pub role: EnergyRole,
    /// The port's carrier.
    pub carrier: EnergyBalanceCarrier,
    /// A boundary peer the port names, or `None` for a component peer.
    pub environment: Option<EnvironmentNode>,
    /// Whether the port publishes with the opposite sign of its role.
    pub negated: bool,
}

impl EnergyPortSpec {
    /// One of the building's energy ports, none of which publishes a negated value.
    #[must_use]
    pub const fn new(role: EnergyRole, carrier: EnergyBalanceCarrier, environment: Option<EnvironmentNode>) -> Self {
        Self { role, carrier, environment, negated: false }
    }

    /// The port as `energy_port_entry` writes it in a declaration, through the shared constructor and methods.
    #[must_use]
    pub fn declaration(self) -> EnergyPortDeclaration {
        let mut declaration = EnergyPortDeclaration::new(self.role, self.carrier);
        if let Some(environment) = self.environment {
            declaration = declaration.with_environment(environment);
        }
        if self.negated {
            declaration = declaration.negated();
        }
        declaration
    }
}

/// `EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE`: the port a device's output declares when it heats the zone.
pub const HEAT_RELEASED_INTO_THE_HEATED_ZONE: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat, None);
/// The sun's heat through the windows: a consumption from the `SOLAR` environment node.
pub const SOLAR_GAIN_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::Consumption, EnergyBalanceCarrier::Solar, Some(EnvironmentNode::Solar));
/// One of the heated zone's four losses to the outside, all of `ROOM_HEAT`.
pub const ROOM_HEAT_LOSS_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::Loss, EnergyBalanceCarrier::RoomHeat, None);
/// The increase of the heat the thermal mass holds over a step.
pub const STORED_ROOM_HEAT_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::StoredChange, EnergyBalanceCarrier::RoomHeat, None);
/// `Building.CHANNELS`: the building's half of the heat transfer, a consumption of `ROOM_HEAT`.
pub const CHANNEL_ENERGY_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::Consumption, EnergyBalanceCarrier::RoomHeat, None);
