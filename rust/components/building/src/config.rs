//! `hisim/components/building/config.py`: the realized `BuildingConfig` a whole component is built from.
//!
//! The reader has decoded the configuration, resolved every sized field and checked the component's identity and the
//! run's window before the hand-over is written. This module therefore reads the fields `BuildingInformation`,
//! `build()` and `i_simulate` need with [`Fields`], and refuses a missing or mistyped one rather than defaulting it.
//! The cost, report and KPI fields stay Python's: no part of the step or of the solar-gains key reads them.

use hisim_component::loadtypes::InstallationLocation;
use hisim_component::{py_str_repr, Fields, Refusal};

/// The realized configuration of `Building`.
#[derive(Debug, Clone, PartialEq)]
pub struct BuildingConfig {
    /// The TABULA/EPISCOPE code of the archetype, such as `DE.N.SFH.05.Gen.ReEx.001.002`.
    pub building_code: String,
    /// The ISO 13790 thermal-mass class, one of `very light` … `very heavy`.
    pub building_heat_capacity_class: String,
    /// The indoor temperature both state temperatures start from, in °C.
    pub initial_internal_temperature_in_celsius: f64,
    /// The conditioned floor area the envelope is scaled to, in m², or None for the TABULA reference's own.
    pub absolute_conditioned_floor_area_in_m2: Option<f64>,
    /// The alternative target area the envelope is scaled to, in m².
    pub total_base_area_in_m2: Option<f64>,
    /// The number of apartments, or None for the TABULA row's own.
    pub number_of_apartments: Option<f64>,
    /// The maximum heating demand, in W, or None to derive it from the conductances.
    pub max_thermal_building_demand_in_watt: Option<f64>,
    /// The floor's configured U-value, in W/(m² K), or None for the row's area-weighted average.
    pub floor_u_value_in_watt_per_m2_per_kelvin: Option<f64>,
    /// The floor's configured area, in m², or None for the row's scaled reference area.
    pub floor_area_in_m2: Option<f64>,
    /// The facade's configured U-value, in W/(m² K).
    pub facade_u_value_in_watt_per_m2_per_kelvin: Option<f64>,
    /// The facade's configured area, in m².
    pub facade_area_in_m2: Option<f64>,
    /// The roof's configured U-value, in W/(m² K).
    pub roof_u_value_in_watt_per_m2_per_kelvin: Option<f64>,
    /// The roof's configured area, in m².
    pub roof_area_in_m2: Option<f64>,
    /// The window's configured U-value, in W/(m² K).
    pub window_u_value_in_watt_per_m2_per_kelvin: Option<f64>,
    /// The window's configured area, in m².
    pub window_area_in_m2: Option<f64>,
    /// The door's configured U-value, in W/(m² K).
    pub door_u_value_in_watt_per_m2_per_kelvin: Option<f64>,
    /// The door's configured area, in m².
    pub door_area_in_m2: Option<f64>,
    /// The heating setpoint, in °C.
    pub set_heating_temperature_in_celsius: f64,
    /// The cooling setpoint, in °C.
    pub set_cooling_temperature_in_celsius: f64,
    /// Whether the occupants may open the windows when the room overheats.
    pub enable_opening_windows: bool,
    /// The outside design temperature, in °C, sized from the weather. A `null` in strict JSON is a NaN.
    pub heating_reference_temperature_in_celsius: f64,
}

impl BuildingConfig {
    /// Read the realized configuration's fields in the dataclass's order, then check `technical_room_location` as
    /// `BuildingConfig.__post_init__` does: the shared enum reader decodes its name or value, and outdoors is refused.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the first field that is missing, is not of its declared kind or is not a number
    /// where the pipeline multiplies with it; an unknown location names the `InstallationLocation` members; an
    /// outdoors technical room is refused with Python's message.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        let config = Self {
            building_code: fields.str("building_code")?.to_string(),
            building_heat_capacity_class: fields.str("building_heat_capacity_class")?.to_string(),
            initial_internal_temperature_in_celsius: fields.f64("initial_internal_temperature_in_celsius")?,
            absolute_conditioned_floor_area_in_m2: fields.optional_f64("absolute_conditioned_floor_area_in_m2")?,
            total_base_area_in_m2: fields.optional_f64("total_base_area_in_m2")?,
            number_of_apartments: fields.optional_f64("number_of_apartments")?,
            max_thermal_building_demand_in_watt: fields.optional_f64("max_thermal_building_demand_in_watt")?,
            floor_u_value_in_watt_per_m2_per_kelvin: fields.optional_f64("floor_u_value_in_watt_per_m2_per_kelvin")?,
            floor_area_in_m2: fields.optional_f64("floor_area_in_m2")?,
            facade_u_value_in_watt_per_m2_per_kelvin: fields
                .optional_f64("facade_u_value_in_watt_per_m2_per_kelvin")?,
            facade_area_in_m2: fields.optional_f64("facade_area_in_m2")?,
            roof_u_value_in_watt_per_m2_per_kelvin: fields.optional_f64("roof_u_value_in_watt_per_m2_per_kelvin")?,
            roof_area_in_m2: fields.optional_f64("roof_area_in_m2")?,
            window_u_value_in_watt_per_m2_per_kelvin: fields
                .optional_f64("window_u_value_in_watt_per_m2_per_kelvin")?,
            window_area_in_m2: fields.optional_f64("window_area_in_m2")?,
            door_u_value_in_watt_per_m2_per_kelvin: fields.optional_f64("door_u_value_in_watt_per_m2_per_kelvin")?,
            door_area_in_m2: fields.optional_f64("door_area_in_m2")?,
            set_heating_temperature_in_celsius: fields.f64("set_heating_temperature_in_celsius")?,
            set_cooling_temperature_in_celsius: fields.f64("set_cooling_temperature_in_celsius")?,
            enable_opening_windows: fields.bool("enable_opening_windows")?,
            heating_reference_temperature_in_celsius: fields.f64_or_nan("heating_reference_temperature_in_celsius")?,
        };
        let technical_room_location = fields.wire_enum::<InstallationLocation>("technical_room_location")?;
        if technical_room_location == InstallationLocation::Outdoors {
            let component_id = fields.fields("component_id")?;
            let name = component_id.str("name")?;
            return Err(Refusal::value_error(format!(
                "The building {} has technical_room_location '{}', but a technical room is under the \
                 house's roof: pin '{}' or '{}', or name '{}' on the device that stands \
                 outside.",
                py_str_repr(name),
                InstallationLocation::Outdoors.value(),
                InstallationLocation::HeatedZone.value(),
                InstallationLocation::UnheatedSpace.value(),
                InstallationLocation::Outdoors.value(),
            )));
        }
        Ok(config)
    }

    /// `getattr(self.buildingconfig, name)` of one of the ten envelope fields Python's element descriptors name.
    ///
    /// # Errors
    /// A `KeyError` refusal for a field name no descriptor declares, as Python's `getattr` raises.
    pub fn configured_field(&self, name: &str) -> Result<Option<f64>, Refusal> {
        let value = match name {
            "floor_u_value_in_watt_per_m2_per_kelvin" => self.floor_u_value_in_watt_per_m2_per_kelvin,
            "floor_area_in_m2" => self.floor_area_in_m2,
            "facade_u_value_in_watt_per_m2_per_kelvin" => self.facade_u_value_in_watt_per_m2_per_kelvin,
            "facade_area_in_m2" => self.facade_area_in_m2,
            "roof_u_value_in_watt_per_m2_per_kelvin" => self.roof_u_value_in_watt_per_m2_per_kelvin,
            "roof_area_in_m2" => self.roof_area_in_m2,
            "window_u_value_in_watt_per_m2_per_kelvin" => self.window_u_value_in_watt_per_m2_per_kelvin,
            "window_area_in_m2" => self.window_area_in_m2,
            "door_u_value_in_watt_per_m2_per_kelvin" => self.door_u_value_in_watt_per_m2_per_kelvin,
            "door_area_in_m2" => self.door_area_in_m2,
            _ => return Err(Refusal::new("KeyError", format!("BuildingConfig has no envelope field {name:?}."))),
        };
        Ok(value)
    }
}
