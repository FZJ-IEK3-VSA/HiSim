//! `pvlib.irradiance` and `pvlib.tools`: the two calls of `plane_of_array_irradiance_w_m2`.
//!
//! Python feeds one-element `float64` arrays to `pvlib.irradiance.dni` and `pvlib.irradiance.get_total_irradiance`
//! with the isotropic sky, and replaces a NaN DNI with 0.0. This module ports exactly the operations those calls
//! perform on that one element, in their order: `dni`, `get_total_irradiance`'s `isotropic`, `get_ground_diffuse`,
//! `aoi` through `aoi_projection`, and `poa_components`. `beam_component` is pvlib's equivalent beam law for other
//! models; `get_total_irradiance` does not call it on the isotropic path, so [`poa_components`] computes the beam from
//! the angle of incidence instead.
//!
//! numpy's `radians` and `rad2deg` are one multiplication each by `pi / 180` and `180 / pi`; numpy's `cos`, `sin` and
//! `arccos` are its own vector routines, which may differ from Rust's libm in the last bit. Everything after this
//! irradiance is plain float arithmetic and keeps Python's operations and order.

use std::f64::consts::PI;

/// `np.radians` (`deg2rad`): degrees times `pi / 180`, as numpy's one-element float64 loop computes it.
const DEGREES_TO_RADIANS: f64 = PI / 180.0;

/// `np.rad2deg`: radians times `180 / pi`, as numpy's one-element float64 loop computes it.
const RADIANS_TO_DEGREES: f64 = 180.0 / PI;

/// `get_total_irradiance`'s and `get_ground_diffuse`'s default albedo.
const DEFAULT_ALBEDO: f64 = 0.25;

/// `dni`'s `zenith_threshold_for_zero_dni` default, in degrees.
const ZENITH_THRESHOLD_FOR_ZERO_DNI: f64 = 88.0;

/// `plane_of_array_irradiance_w_m2`'s six keyword-only arguments, in Python's order.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PlaneOfArrayRequest {
    /// `surface_tilt`: the collector plane's inclination against the horizontal, in degrees.
    pub surface_tilt: f64,
    /// `surface_azimuth`: the direction the plane faces, in degrees clockwise from north.
    pub surface_azimuth: f64,
    /// `apparent_zenith`: the sun's apparent zenith, in degrees.
    pub apparent_zenith: f64,
    /// `solar_azimuth`: the sun's azimuth, in degrees clockwise from north.
    pub solar_azimuth: f64,
    /// `global_horizontal_irradiance_w_m2`: GHI, in W/m².
    pub global_horizontal_irradiance_w_m2: f64,
    /// `diffuse_horizontal_irradiance_w_m2`: DHI, in W/m².
    pub diffuse_horizontal_irradiance_w_m2: f64,
}

/// `get_total_irradiance`'s return dictionary, with the five `poa_*` arrays reduced to their one element.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TotalIrradiance {
    /// `poa_global`: the total irradiance on the collector plane, in W/m².
    pub poa_global: f64,
    /// `poa_direct`: the beam's share of it, in W/m².
    pub poa_direct: f64,
    /// `poa_diffuse`: the sky's and the ground's diffuse share, in W/m².
    pub poa_diffuse: f64,
    /// `poa_sky_diffuse`: the isotropic sky's share, in W/m².
    pub poa_sky_diffuse: f64,
    /// `poa_ground_diffuse`: the ground-reflected share, in W/m².
    pub poa_ground_diffuse: f64,
}

/// `np.radians` of one angle.
fn radians(angle: f64) -> f64 {
    angle * DEGREES_TO_RADIANS
}

/// `np.rad2deg` of one angle.
fn degrees(angle: f64) -> f64 {
    angle * RADIANS_TO_DEGREES
}

/// `pvlib.tools.cosd`: the cosine of an angle in degrees.
fn cosd(angle: f64) -> f64 {
    radians(angle).cos()
}

/// `pvlib.tools.sind`: the sine of an angle in degrees.
fn sind(angle: f64) -> f64 {
    radians(angle).sin()
}

/// `np.maximum` of two float64 values: NaN propagates, and the second argument wins a tie (also `-0.0` against `0.0`).
fn np_maximum(a: f64, b: f64) -> f64 {
    if a.is_nan() {
        a
    } else if b.is_nan() {
        b
    } else if a > b {
        a
    } else {
        b
    }
}

/// `np.clip(projection, -1, 1)` of `aoi_projection`: NaN stays NaN, the two bounds are inclusive.
#[allow(clippy::manual_clamp)] // np.clip keeps a NaN, while f64::clamp turns it into the lower bound.
fn np_clip_projection(projection: f64) -> f64 {
    if projection.is_nan() {
        projection
    } else if projection < -1.0 {
        -1.0
    } else if projection > 1.0 {
        1.0
    } else {
        projection
    }
}

/// `pvlib.irradiance.dni` on one element, with `dni_clear=None`: `(GHI - DHI) / cosd(zenith)` and the two cutoffs.
///
/// A negative DNI, and a non-zero DNI at or beyond 88 degrees of zenith, become NaN. All arithmetic is numpy array
/// arithmetic, so a zero `cosd(zenith)` gives an infinity or a NaN instead of raising `ZeroDivisionError`.
pub fn dni(ghi: f64, dhi: f64, zenith: f64) -> f64 {
    let mut direct_normal_irradiance = (ghi - dhi) / cosd(zenith);
    if direct_normal_irradiance < 0.0 {
        direct_normal_irradiance = f64::NAN;
    }
    if zenith >= ZENITH_THRESHOLD_FOR_ZERO_DNI && direct_normal_irradiance != 0.0 {
        direct_normal_irradiance = f64::NAN;
    }
    direct_normal_irradiance
}

/// `pvlib.irradiance.isotropic`: the share of the diffuse sky a tilted plane sees, `DHI (1 + cos(tilt)) / 2`.
pub fn isotropic(surface_tilt: f64, dhi: f64) -> f64 {
    (dhi * (1.0 + cosd(surface_tilt))) * 0.5
}

/// `pvlib.irradiance.get_ground_diffuse`: `GHI albedo (1 - cos(tilt)) / 2`, with `albedo` as passed.
pub fn get_ground_diffuse(surface_tilt: f64, ghi: f64, albedo: f64) -> f64 {
    ((ghi * albedo) * (1.0 - cosd(surface_tilt))) * 0.5
}

/// `pvlib.irradiance.aoi_projection`: the dot product of the sun's unit vector and the plane's normal, clipped to [-1, 1].
pub fn aoi_projection(surface_tilt: f64, surface_azimuth: f64, solar_zenith: f64, solar_azimuth: f64) -> f64 {
    let projection = cosd(surface_tilt) * cosd(solar_zenith)
        + sind(surface_tilt) * sind(solar_zenith) * cosd(solar_azimuth - surface_azimuth);
    np_clip_projection(projection)
}

/// `pvlib.irradiance.aoi`: the angle of incidence in degrees, from the clipped projection's arccosine.
pub fn aoi(surface_tilt: f64, surface_azimuth: f64, solar_zenith: f64, solar_azimuth: f64) -> f64 {
    degrees(aoi_projection(surface_tilt, surface_azimuth, solar_zenith, solar_azimuth).acos())
}

/// `pvlib.irradiance.beam_component`: the beam on the plane, `max(DNI projection, 0)`.
///
/// The isotropic path of `get_total_irradiance` uses `poa_components` instead, which evaluates the cosine of the
/// angle of incidence rather than the projection itself; the two differ by the round trip through degrees.
pub fn beam_component(surface_tilt: f64, surface_azimuth: f64, solar_zenith: f64, solar_azimuth: f64, dni: f64) -> f64 {
    let beam = dni * aoi_projection(surface_tilt, surface_azimuth, solar_zenith, solar_azimuth);
    np_maximum(beam, 0.0)
}

/// `pvlib.irradiance.poa_components`: the beam, the diffuse sum and the total irradiance on the plane.
pub fn poa_components(aoi_in_degrees: f64, dni: f64, poa_sky_diffuse: f64, poa_ground_diffuse: f64) -> TotalIrradiance {
    let poa_direct = np_maximum(dni * radians(aoi_in_degrees).cos(), 0.0);
    let poa_diffuse = poa_sky_diffuse + poa_ground_diffuse;
    let poa_global = poa_direct + poa_diffuse;
    TotalIrradiance { poa_global, poa_direct, poa_diffuse, poa_sky_diffuse, poa_ground_diffuse }
}

/// `pvlib.irradiance.get_total_irradiance` with the isotropic sky and the default albedo, on one element.
pub fn get_total_irradiance(request: &PlaneOfArrayRequest, direct_normal_irradiance: f64) -> TotalIrradiance {
    let poa_sky_diffuse = isotropic(request.surface_tilt, request.diffuse_horizontal_irradiance_w_m2);
    let poa_ground_diffuse =
        get_ground_diffuse(request.surface_tilt, request.global_horizontal_irradiance_w_m2, DEFAULT_ALBEDO);
    let aoi_in_degrees =
        aoi(request.surface_tilt, request.surface_azimuth, request.apparent_zenith, request.solar_azimuth);
    poa_components(aoi_in_degrees, direct_normal_irradiance, poa_sky_diffuse, poa_ground_diffuse)
}

/// `SolarThermalSystem.plane_of_array_irradiance_w_m2`: the two pvlib calls, a NaN beam counted as none.
///
/// Python's `np.where(np.isnan(dni), 0.0, dni)` keeps a non-NaN beam as it is, including a negative zero.
pub fn plane_of_array_irradiance_w_m2(request: &PlaneOfArrayRequest) -> f64 {
    let direct_normal_irradiance = dni(
        request.global_horizontal_irradiance_w_m2,
        request.diffuse_horizontal_irradiance_w_m2,
        request.apparent_zenith,
    );
    let beam = if direct_normal_irradiance.is_nan() { 0.0 } else { direct_normal_irradiance };
    get_total_irradiance(request, beam).poa_global
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A horizontal plane sees the whole sky and no ground, and its beam is `GHI - DHI`: the total is GHI.
    #[test]
    fn a_horizontal_plane_receives_the_global_horizontal_irradiance() {
        for (ghi, dhi, zenith) in [(800.0, 200.0, 30.0), (400.0, 400.0, 60.0), (0.0, 0.0, 45.0)] {
            let poa = plane_of_array_irradiance_w_m2(&PlaneOfArrayRequest {
                surface_tilt: 0.0,
                surface_azimuth: 180.0,
                apparent_zenith: zenith,
                solar_azimuth: 180.0,
                global_horizontal_irradiance_w_m2: ghi,
                diffuse_horizontal_irradiance_w_m2: dhi,
            });
            assert!((poa - ghi).abs() <= 1e-9 * ghi.max(1.0), "horizontal POA {poa} against GHI {ghi}");
        }
    }

    /// A plane facing the sun at normal incidence receives the beam plus the tilted plane's share of the diffuse
    /// sky and ground: `DNI + DHI (1 + cos(tilt)) / 2 + GHI albedo (1 - cos(tilt)) / 2`.
    #[test]
    fn a_plane_facing_the_sun_receives_the_beam_and_its_share_of_the_diffuse_sky() {
        let zenith: f64 = 30.0;
        let ghi: f64 = 800.0;
        let dhi: f64 = 200.0;
        let direct = (ghi - dhi) / zenith.to_radians().cos();
        let sky = (dhi * (1.0 + zenith.to_radians().cos())) * 0.5;
        let ground = ((ghi * DEFAULT_ALBEDO) * (1.0 - zenith.to_radians().cos())) * 0.5;
        let poa = plane_of_array_irradiance_w_m2(&PlaneOfArrayRequest {
            surface_tilt: zenith,
            surface_azimuth: 180.0,
            apparent_zenith: zenith,
            solar_azimuth: 180.0,
            global_horizontal_irradiance_w_m2: ghi,
            diffuse_horizontal_irradiance_w_m2: dhi,
        });
        assert!((poa - (direct + sky + ground)).abs() <= 1e-9 * poa, "POA {poa}");
        let beam = beam_component(zenith, 180.0, zenith, 180.0, direct);
        assert!((beam - direct).abs() <= 1e-9 * direct, "normal-incidence beam {beam}");
    }

    /// Below 88 degrees of zenith the beam is the horizontal beam over the cosine of the zenith; at or beyond the
    /// threshold a non-zero beam is NaN and the collector counts it as none.
    #[test]
    fn the_dni_cutoffs_leave_only_the_diffuse_sky_near_the_horizon() {
        assert_eq!(dni(800.0, 200.0, 30.0), 600.0 / 30.0_f64.to_radians().cos());
        assert!(dni(100.0, 200.0, 30.0).is_nan(), "a negative beam");
        assert!(dni(800.0, 200.0, 89.99).is_nan(), "a beam near the horizon");
        assert_eq!(dni(200.0, 200.0, 120.0), 0.0, "a zero beam stays zero");
    }
}
