//! A Python `str` enum in a realized configuration, as `hisim/loadtypes.py`, `hisim/components/heating_curve.py`
//! and `hisim/components/simple_water_storage.py` declare them, and as `dataclasses_json` and
//! `hisim/config/sizing.py` decode them.
//!
//! Python's reader has decoded the configuration before a whole component sees it. A Rust component therefore maps
//! one wire spelling to its own closed enum; it does not repeat the reader's sizes, `float()` conversions or
//! identity checks. [`Fields::wire_enum`](crate::Fields::wire_enum) is the one reader: it refuses a spelling that
//! names no member with a `ValueError` naming the accepted ones.

/// One member of a Python `str` enum, with the spellings its wire decoder accepts.
///
/// `hisim/loadtypes.py`'s `InstallationLocation` and `hisim/components/heating_curve.py`'s
/// `HeatDistributionSystemType` are two such enums. A Python member has a name (`HEATED_ZONE`) and a value
/// (`"heated_zone"`). Where Python's decoder accepts both, `wire_spellings` holds both; where a member carries its
/// name as its value, it holds that one spelling.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WireEnumMember<E> {
    /// The Python member's name, such as `HEATED_ZONE`.
    pub python_name: &'static str,
    /// The Python member's value, such as `"heated_zone"`.
    pub python_value: &'static str,
    /// Every wire spelling Python's decoder accepts for this member, in the order it names them.
    pub wire_spellings: &'static [&'static str],
    /// The Rust enum's member.
    pub member: E,
}

impl<E> WireEnumMember<E> {
    /// One member of a Rust mirror of a Python `enum.Enum`.
    pub const fn new(
        python_name: &'static str,
        python_value: &'static str,
        wire_spellings: &'static [&'static str],
        member: E,
    ) -> Self {
        Self { python_name, python_value, wire_spellings, member }
    }

    /// Whether a realized configuration's spelling names this Python member.
    pub fn accepts(&self, wire: &str) -> bool {
        self.wire_spellings.contains(&wire)
    }
}

/// A Rust mirror of one Python `enum.Enum` (`hisim/loadtypes.py`, `hisim/components/heating_curve.py` or
/// `hisim/components/simple_water_storage.py`): its wire spellings, member names and their Python values.
///
/// An implementation lists every member once in [`Self::MEMBERS`] and gives each member's data in
/// [`Self::wire_member`]; [`Self::from_wire`] and [`crate::Fields::wire_enum`] then decode every configuration field
/// of that enum in the same way. The Python class's name appears in the refusal of an unknown spelling.
pub trait WireEnum: Sized + Copy + 'static {
    /// The Python enum class's name, as `enum.Enum.__name__` writes it in a decoder's refusal.
    const PYTHON_NAME: &'static str;

    /// Every member, in the order the Python class declares them.
    const MEMBERS: &'static [Self];

    /// The Python name, Python value and accepted wire spellings of one member.
    fn wire_member(self) -> WireEnumMember<Self>;

    /// The Python member's name, as `Enum.name` gives it.
    fn python_name(self) -> &'static str {
        self.wire_member().python_name
    }

    /// The Python member's value, as `Enum.value` and a serialized configuration give it.
    fn python_value(self) -> &'static str {
        self.wire_member().python_value
    }

    /// The member a wire spelling names, or `None` where Python's decoder would raise `ValueError`.
    fn from_wire(wire: &str) -> Option<Self> {
        Self::MEMBERS.iter().copied().find(|member| member.wire_member().accepts(wire))
    }

    /// Every accepted wire spelling, in the Python class's member order, for a decoder's refusal.
    fn accepted_wire_spellings() -> String {
        let mut spellings = Vec::new();
        for member in Self::MEMBERS {
            spellings.extend(member.wire_member().wire_spellings.iter().copied());
        }
        spellings.join(", ")
    }
}

/// Declare a Rust mirror of one Python `str` enum: the enum, its [`WireEnum`] implementation and Python's `.name`,
/// `.value` and qualified name as `const fn`s.
///
/// Each member is written `Variant = ("PYTHON_NAME", "python value", ["spelling", ...])`, in the Python class's
/// member order; the spellings are the words a realized configuration may write the member in. The mirror of
/// `hisim/loadtypes.py` ([`crate::loadtypes`]) is generated with this macro; a component crate uses it for an enum of
/// its own module.
///
/// ```
/// hisim_component::python_enum! {
///     /// `hisim/loadtypes.py`'s `InstallationLocation`.
///     pub enum Location = "InstallationLocation" {
///         HeatedZone = ("HEATED_ZONE", "heated_zone", ["HEATED_ZONE", "heated_zone"]),
///         Outdoors = ("OUTDOORS", "outdoors", ["OUTDOORS", "outdoors"]),
///     }
/// }
/// use hisim_component::WireEnum;
/// assert_eq!(Location::from_wire("heated_zone"), Some(Location::HeatedZone));
/// assert_eq!(Location::Outdoors.name(), "OUTDOORS");
/// assert_eq!(Location::Outdoors.value(), "outdoors");
/// assert_eq!(Location::Outdoors.qualified_name(), "InstallationLocation.OUTDOORS");
/// ```
#[macro_export]
macro_rules! python_enum {
    (
        $(#[$meta:meta])*
        $vis:vis enum $name:ident = $python:literal {
            $($variant:ident = ($member:literal, $value:literal, [$($spelling:literal),+ $(,)?])),+ $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
        $vis enum $name {
            $(
                #[doc = concat!("`", $python, ".", $member, " = \"", $value, "\"`.")]
                $variant,
            )+
        }

        impl $crate::WireEnum for $name {
            const PYTHON_NAME: &'static str = $python;
            const MEMBERS: &'static [Self] = &[$(Self::$variant),+];

            fn wire_member(self) -> $crate::WireEnumMember<Self> {
                match self {
                    $(Self::$variant => $crate::WireEnumMember::new($member, $value, &[$($spelling),+], self),)+
                }
            }
        }

        impl $name {
            /// The Python member's name, as `Enum.name` gives it.
            #[must_use]
            pub const fn name(self) -> &'static str {
                match self {
                    $(Self::$variant => $member,)+
                }
            }

            /// The Python member's value, as `Enum.value` gives it (a unit's symbol, a load type's word).
            #[must_use]
            pub const fn value(self) -> &'static str {
                match self {
                    $(Self::$variant => $value,)+
                }
            }

            /// The member's qualified name, `<Class>.<NAME>`, as a feed's tags and a declaration write it.
            #[must_use]
            pub const fn qualified_name(self) -> &'static str {
                match self {
                    $(Self::$variant => concat!($python, ".", $member),)+
                }
            }
        }
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A mirror of `hisim/loadtypes.py`'s `InstallationLocation`, whose decoder accepts names and values.
    #[derive(Debug, Clone, Copy, PartialEq, Eq)]
    enum ExampleLocation {
        /// `HEATED_ZONE = "heated_zone"`.
        HeatedZone,
        /// `OUTDOORS = "outdoors"`.
        Outdoors,
    }

    impl WireEnum for ExampleLocation {
        const PYTHON_NAME: &'static str = "InstallationLocation";
        const MEMBERS: &'static [Self] = &[Self::HeatedZone, Self::Outdoors];

        fn wire_member(self) -> WireEnumMember<Self> {
            match self {
                Self::HeatedZone => {
                    WireEnumMember::new("HEATED_ZONE", "heated_zone", &["HEATED_ZONE", "heated_zone"], self)
                }
                Self::Outdoors => WireEnumMember::new("OUTDOORS", "outdoors", &["OUTDOORS", "outdoors"], self),
            }
        }
    }

    /// A member's name and its value decode to the same Rust member, and keep Python's spelling.
    #[test]
    fn names_values_and_spellings_follow_the_python_enum() {
        assert_eq!(ExampleLocation::from_wire("HEATED_ZONE"), Some(ExampleLocation::HeatedZone));
        assert_eq!(ExampleLocation::from_wire("heated_zone"), Some(ExampleLocation::HeatedZone));
        assert_eq!(ExampleLocation::from_wire("outdoors"), Some(ExampleLocation::Outdoors));
        assert_eq!(ExampleLocation::from_wire("cellar"), None);
        let heated = ExampleLocation::HeatedZone;
        assert_eq!(heated.python_name(), "HEATED_ZONE");
        assert_eq!(heated.python_value(), "heated_zone");
        assert_eq!(ExampleLocation::accepted_wire_spellings(), "HEATED_ZONE, heated_zone, OUTDOORS, outdoors");
    }
}
