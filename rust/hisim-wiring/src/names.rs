//! `hisim/config/names.py`: `NameSyntax.port_name_part`, the one rule a derived port name takes from a name.

/// `NameSyntax.ADDRESS_SEPARATOR`: the separator joining an assembly member's runtime name parts.
pub const ADDRESS_SEPARATOR: char = '-';

/// `NameSyntax.port_name_part`: a component name as it enters a derived port name.
///
/// A port name is an identifier, so the address separator becomes an underscore and every other character stays as
/// it is. Python applies this to the participant's name in the file, which is what a resolved connection carries.
pub fn port_name_part(component_name: &str) -> String {
    component_name.replace(ADDRESS_SEPARATOR, "_")
}

#[cfg(test)]
mod tests {
    use super::*;

    /// An assembly member's address becomes an identifier; every other name enters unchanged.
    #[test]
    fn address_separators_become_underscores() {
        assert_eq!(port_name_part("pv-east-PVSystem"), "pv_east_PVSystem");
        assert_eq!(port_name_part("Battery_1"), "Battery_1");
    }
}
