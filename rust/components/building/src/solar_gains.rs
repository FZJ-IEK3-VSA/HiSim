//! `hisim/components/building/solar_gains.py`: the DTO and window geometry of the solar-gains producer.
//!
//! The producer itself stays Python's. What a whole building needs is the shape of the DTO whose canonical JSON is
//! key material: the weather's digest (D20), the run's window and the plain numbers of the five windows. The six
//! weather series are `KeyMaterial.PAYLOAD` in Python: they travel with the DTO but [`CanonicalJson`] leaves them
//! out of the key, so this Rust DTO holds only the key-material fields and names the six payload fields for readers.
//!
//! [`CanonicalJson`]: https://github.com/FZJ-IEK3-VSA/HiSim/blob/main/hisim/caching/keys.py

use hisim_component::numbers::py_float_repr;
use hisim_component::Refusal;
use serde_json::{json, Value};

/// `solar_gains.ARTIFACT_KIND`: the producer's name and the prefix of its cache entry's filename.
pub const ARTIFACT_KIND: &str = "building_solar_gains";
/// `solar_gains.SERIES_COLUMN`: the one column of the produced frame and its cached CSV.
pub const SERIES_COLUMN: &str = "solar_gain_through_windows";

/// The six key-material fields of `SolarGainsInputs`, in the dataclass's declaration order.
pub const KEY_MATERIAL_FIELDS: [&str; 6] =
    ["weather_artifact_key", "year", "seconds_per_timestep", "timesteps", "window_start", "windows"];

/// The six payload fields of `SolarGainsInputs`, in the order `weather_series()` returns them.
///
/// Python marks each with `KeyMaterial.PAYLOAD`; a whole Rust building never reads the weather series, because the
/// weather's digest in the hand-over's repository already identifies them (D20).
pub const PAYLOAD_FIELDS: [&str; 6] = [
    "azimuth_in_degrees",
    "direct_normal_irradiance_in_watt_per_square_meter",
    "diffuse_horizontal_irradiance_in_watt_per_square_meter",
    "global_horizontal_irradiance_in_watt_per_square_meter",
    "direct_normal_irradiance_extra_in_watt_per_square_meter",
    "apparent_zenith_in_degrees",
];

/// `WindowGeometry`: one window as the optics and the cache key see it, seven key-material numbers.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WindowGeometry {
    /// Tilt against the horizontal, in degrees: 90 for a facade window, 0 for a roof light.
    pub tilt_angle_in_degrees: f64,
    /// Azimuth in degrees, 180 being south; None for a horizontal window, which has no azimuth.
    pub azimuth_angle_in_degrees: Option<f64>,
    /// The window's area, already scaled to the conditioned floor area, in m².
    pub area_in_m2: f64,
    /// TABULA `F_f`: the fraction of the window area taken up by the frame.
    pub frame_area_fraction_reduction_factor: f64,
    /// TABULA `g_gl_n`: the total solar energy transmittance for perpendicular radiation.
    pub glass_solar_transmittance: f64,
    /// TABULA `F_w`: the correction for radiation that does not arrive perpendicularly.
    pub nonperpendicular_reduction_factor: f64,
    /// TABULA `F_sh_vert`: the correction for external shading of a vertical surface.
    pub external_shading_vertical_reduction_factor: f64,
}

impl WindowGeometry {
    /// `CanonicalJson._render_dataclass` of one window: the seven fields, with Python's float and None kinds.
    ///
    /// `json.dumps` sorts the object's keys later; the declaration order here keeps the mirror readable. A non-finite
    /// float has no canonical JSON form, so it is refused before serde_json could spell it as `null`.
    ///
    /// # Errors
    /// A `CacheKeyError` refusal naming the field and its value, as Python's `CanonicalJson` raises.
    pub fn key_json(&self) -> Result<Value, Refusal> {
        let fields: [(&str, f64); 6] = [
            ("tilt_angle_in_degrees", self.tilt_angle_in_degrees),
            ("area_in_m2", self.area_in_m2),
            ("frame_area_fraction_reduction_factor", self.frame_area_fraction_reduction_factor),
            ("glass_solar_transmittance", self.glass_solar_transmittance),
            ("nonperpendicular_reduction_factor", self.nonperpendicular_reduction_factor),
            ("external_shading_vertical_reduction_factor", self.external_shading_vertical_reduction_factor),
        ];
        for (name, value) in fields {
            check_finite(name, value)?;
        }
        if let Some(azimuth) = self.azimuth_angle_in_degrees {
            check_finite("azimuth_angle_in_degrees", azimuth)?;
        }
        Ok(json!({
            "tilt_angle_in_degrees": self.tilt_angle_in_degrees,
            "azimuth_angle_in_degrees": self.azimuth_angle_in_degrees,
            "area_in_m2": self.area_in_m2,
            "frame_area_fraction_reduction_factor": self.frame_area_fraction_reduction_factor,
            "glass_solar_transmittance": self.glass_solar_transmittance,
            "nonperpendicular_reduction_factor": self.nonperpendicular_reduction_factor,
            "external_shading_vertical_reduction_factor": self.external_shading_vertical_reduction_factor,
        }))
    }
}

/// `SolarGainsInputs`: everything the producer's key depends on, and nothing else.
///
/// The six weather series are payload; they pair with `weather_artifact_key`, the digest of the weather producer's
/// own key. A whole building reads the prepared gains by that digest instead of holding the series.
#[derive(Debug, Clone, PartialEq)]
pub struct SolarGainsInputs {
    /// The weather producer's key digest, published by the weather and carried in the sim repository (D20).
    pub weather_artifact_key: String,
    /// The simulated year.
    pub year: i64,
    /// The simulation's step length, in s.
    pub seconds_per_timestep: i64,
    /// How many values the produced series has.
    pub timesteps: i64,
    /// The run's first instant, ISO 8601 without a time zone.
    pub window_start: String,
    /// The building's windows, in TABULA's direction order.
    pub windows: Vec<WindowGeometry>,
}

impl SolarGainsInputs {
    /// `CanonicalJson.dumps`' input: the six key-material fields as JSON, with the payload fields left out.
    ///
    /// The text is passed to [`hisim_cache::producer_key`], which renders it canonically (sorted keys, Python's
    /// float spellings) and hashes it with the producer's fingerprints from the embedded manifest.
    ///
    /// # Errors
    /// A `CacheKeyError` refusal for a non-finite window number, as Python's `CanonicalJson` raises.
    pub fn key_json(&self) -> Result<String, Refusal> {
        let windows: Result<Vec<Value>, Refusal> = self.windows.iter().map(WindowGeometry::key_json).collect();
        Ok(json!({
            "weather_artifact_key": self.weather_artifact_key,
            "year": self.year,
            "seconds_per_timestep": self.seconds_per_timestep,
            "timesteps": self.timesteps,
            "window_start": self.window_start,
            "windows": windows?,
        })
        .to_string())
    }
}

/// `CanonicalJson._render`'s refusal of one non-finite float, named by its DTO field.
fn check_finite(field: &str, value: f64) -> Result<(), Refusal> {
    if value.is_finite() {
        return Ok(());
    }
    Err(Refusal::new(
        "CacheKeyError",
        format!(
            "DTO field {field:?} holds the non-finite float {}, which has no canonical JSON form.",
            py_float_repr(value)
        ),
    ))
}
