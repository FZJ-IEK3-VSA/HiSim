//! `pvlib/spa.py`: the NREL Solar Position Algorithm as `how='numpy'` evaluates it, here one instant at a time.
//!
//! pvlib's numpy path evaluates the same scalar expressions on whole arrays; each function below is the scalar
//! counterpart of one `jcompile`d function of `pvlib/spa.py`, with Python's operations in Python's order. The
//! coefficient tables are the module's constants verbatim. `solar_position_numpy` walks the instants and writes the
//! six columns `spa_python` builds, of which the producer uses `elevation` (the geometric elevation `e0`),
//! `azimuth` and `apparent_zenith` (the zenith `theta` with refraction).
//!
//! The AVX512 kernels numpy dispatches `arctan2`, `arcsin`, `arctan`, `tan` and `power` to can differ from libm in
//! the last bit, so these columns agree with Python within D7's tolerance rather than bit for bit. `cos`, `sin`,
//! `deg2rad` and `rad2deg` are libm's on this image.

#![allow(clippy::approx_constant)] // the SPA tables publish 3.14 and 3.142 as coefficients, not as approximations of pi

use crate::transcendentals::{asin, atan, atan2, cos, degrees, power, py_mod, rad2deg, radians, sin, tan};

/// `10**8`, the divisor of the heliocentric series.
const HUNDRED_MILLION: f64 = 100_000_000.0;

/// `L0`: 64 rows of (amplitude, phase, frequency), in pvlib's order.
const L0: &[(f64, f64, f64)] = &[
    (175347046.0, 0.0, 0.0),
    (3341656.0, 4.6692568, 6283.07585),
    (34894.0, 4.6261, 12566.1517),
    (3497.0, 2.7441, 5753.3849),
    (3418.0, 2.8289, 3.5231),
    (3136.0, 3.6277, 77713.7715),
    (2676.0, 4.4181, 7860.4194),
    (2343.0, 6.1352, 3930.2097),
    (1324.0, 0.7425, 11506.7698),
    (1273.0, 2.0371, 529.691),
    (1199.0, 1.1096, 1577.3435),
    (990.0, 5.233, 5884.927),
    (902.0, 2.045, 26.298),
    (857.0, 3.508, 398.149),
    (780.0, 1.179, 5223.694),
    (753.0, 2.533, 5507.553),
    (505.0, 4.583, 18849.228),
    (492.0, 4.205, 775.523),
    (357.0, 2.92, 0.067),
    (317.0, 5.849, 11790.629),
    (284.0, 1.899, 796.298),
    (271.0, 0.315, 10977.079),
    (243.0, 0.345, 5486.778),
    (206.0, 4.806, 2544.314),
    (205.0, 1.869, 5573.143),
    (202.0, 2.458, 6069.777),
    (156.0, 0.833, 213.299),
    (132.0, 3.411, 2942.463),
    (126.0, 1.083, 20.775),
    (115.0, 0.645, 0.98),
    (103.0, 0.636, 4694.003),
    (102.0, 0.976, 15720.839),
    (102.0, 4.267, 7.114),
    (99.0, 6.21, 2146.17),
    (98.0, 0.68, 155.42),
    (86.0, 5.98, 161000.69),
    (85.0, 1.3, 6275.96),
    (85.0, 3.67, 71430.7),
    (80.0, 1.81, 17260.15),
    (79.0, 3.04, 12036.46),
    (75.0, 1.76, 5088.63),
    (74.0, 3.5, 3154.69),
    (74.0, 4.68, 801.82),
    (70.0, 0.83, 9437.76),
    (62.0, 3.98, 8827.39),
    (61.0, 1.82, 7084.9),
    (57.0, 2.78, 6286.6),
    (56.0, 4.39, 14143.5),
    (56.0, 3.47, 6279.55),
    (52.0, 0.19, 12139.55),
    (52.0, 1.33, 1748.02),
    (51.0, 0.28, 5856.48),
    (49.0, 0.49, 1194.45),
    (41.0, 5.37, 8429.24),
    (41.0, 2.4, 19651.05),
    (39.0, 6.17, 10447.39),
    (37.0, 6.04, 10213.29),
    (37.0, 2.57, 1059.38),
    (36.0, 1.71, 2352.87),
    (36.0, 1.78, 6812.77),
    (33.0, 0.59, 17789.85),
    (30.0, 0.44, 83996.85),
    (30.0, 2.74, 1349.87),
    (25.0, 3.16, 4690.48),
];

/// `L1`: 34 rows of (amplitude, phase, frequency), in pvlib's order.
const L1: &[(f64, f64, f64)] = &[
    (628331966747.0, 0.0, 0.0),
    (206059.0, 2.678235, 6283.07585),
    (4303.0, 2.6351, 12566.1517),
    (425.0, 1.59, 3.523),
    (119.0, 5.796, 26.298),
    (109.0, 2.966, 1577.344),
    (93.0, 2.59, 18849.23),
    (72.0, 1.14, 529.69),
    (68.0, 1.87, 398.15),
    (67.0, 4.41, 5507.55),
    (59.0, 2.89, 5223.69),
    (56.0, 2.17, 155.42),
    (45.0, 0.4, 796.3),
    (36.0, 0.47, 775.52),
    (29.0, 2.65, 7.11),
    (21.0, 5.34, 0.98),
    (19.0, 1.85, 5486.78),
    (19.0, 4.97, 213.3),
    (17.0, 2.99, 6275.96),
    (16.0, 0.03, 2544.31),
    (16.0, 1.43, 2146.17),
    (15.0, 1.21, 10977.08),
    (12.0, 2.83, 1748.02),
    (12.0, 3.26, 5088.63),
    (12.0, 5.27, 1194.45),
    (12.0, 2.08, 4694.0),
    (11.0, 0.77, 553.57),
    (10.0, 1.3, 6286.6),
    (10.0, 4.24, 1349.87),
    (9.0, 2.7, 242.73),
    (9.0, 5.64, 951.72),
    (8.0, 5.3, 2352.87),
    (6.0, 2.65, 9437.76),
    (6.0, 4.67, 4690.48),
];

/// `L2`: 20 rows of (amplitude, phase, frequency), in pvlib's order.
const L2: &[(f64, f64, f64)] = &[
    (52919.0, 0.0, 0.0),
    (8720.0, 1.0721, 6283.0758),
    (309.0, 0.867, 12566.152),
    (27.0, 0.05, 3.52),
    (16.0, 5.19, 26.3),
    (16.0, 3.68, 155.42),
    (10.0, 0.76, 18849.23),
    (9.0, 2.06, 77713.77),
    (7.0, 0.83, 775.52),
    (5.0, 4.66, 1577.34),
    (4.0, 1.03, 7.11),
    (4.0, 3.44, 5573.14),
    (3.0, 5.14, 796.3),
    (3.0, 6.05, 5507.55),
    (3.0, 1.19, 242.73),
    (3.0, 6.12, 529.69),
    (3.0, 0.31, 398.15),
    (3.0, 2.28, 553.57),
    (2.0, 4.38, 5223.69),
    (2.0, 3.75, 0.98),
];

/// `L3`: 7 rows of (amplitude, phase, frequency), in pvlib's order.
const L3: &[(f64, f64, f64)] = &[
    (289.0, 5.844, 6283.076),
    (35.0, 0.0, 0.0),
    (17.0, 5.49, 12566.15),
    (3.0, 5.2, 155.42),
    (1.0, 4.72, 3.52),
    (1.0, 5.3, 18849.23),
    (1.0, 5.97, 242.73),
];

/// `L4`: 3 rows of (amplitude, phase, frequency), in pvlib's order.
const L4: &[(f64, f64, f64)] = &[(114.0, 3.142, 0.0), (8.0, 4.13, 6283.08), (1.0, 3.84, 12566.15)];

/// `L5`: 1 rows of (amplitude, phase, frequency), in pvlib's order.
const L5: &[(f64, f64, f64)] = &[(1.0, 3.14, 0.0)];

/// `B0`: 5 rows of (amplitude, phase, frequency), in pvlib's order.
const B0: &[(f64, f64, f64)] = &[
    (280.0, 3.199, 84334.662),
    (102.0, 5.422, 5507.553),
    (80.0, 3.88, 5223.69),
    (44.0, 3.7, 2352.87),
    (32.0, 4.0, 1577.34),
];

/// `B1`: 2 rows of (amplitude, phase, frequency), in pvlib's order.
const B1: &[(f64, f64, f64)] = &[(9.0, 3.9, 5507.55), (6.0, 1.73, 5223.69)];

/// `R0`: 40 rows of (amplitude, phase, frequency), in pvlib's order.
const R0: &[(f64, f64, f64)] = &[
    (100013989.0, 0.0, 0.0),
    (1670700.0, 3.0984635, 6283.07585),
    (13956.0, 3.05525, 12566.1517),
    (3084.0, 5.1985, 77713.7715),
    (1628.0, 1.1739, 5753.3849),
    (1576.0, 2.8469, 7860.4194),
    (925.0, 5.453, 11506.77),
    (542.0, 4.564, 3930.21),
    (472.0, 3.661, 5884.927),
    (346.0, 0.964, 5507.553),
    (329.0, 5.9, 5223.694),
    (307.0, 0.299, 5573.143),
    (243.0, 4.273, 11790.629),
    (212.0, 5.847, 1577.344),
    (186.0, 5.022, 10977.079),
    (175.0, 3.012, 18849.228),
    (110.0, 5.055, 5486.778),
    (98.0, 0.89, 6069.78),
    (86.0, 5.69, 15720.84),
    (86.0, 1.27, 161000.69),
    (65.0, 0.27, 17260.15),
    (63.0, 0.92, 529.69),
    (57.0, 2.01, 83996.85),
    (56.0, 5.24, 71430.7),
    (49.0, 3.25, 2544.31),
    (47.0, 2.58, 775.52),
    (45.0, 5.54, 9437.76),
    (43.0, 6.01, 6275.96),
    (39.0, 5.36, 4694.0),
    (38.0, 2.39, 8827.39),
    (37.0, 0.83, 19651.05),
    (37.0, 4.9, 12139.55),
    (36.0, 1.67, 12036.46),
    (35.0, 1.84, 2942.46),
    (33.0, 0.24, 7084.9),
    (32.0, 0.18, 5088.63),
    (32.0, 1.78, 398.15),
    (28.0, 1.21, 6286.6),
    (28.0, 1.9, 6279.55),
    (26.0, 4.59, 10447.39),
];

/// `R1`: 10 rows of (amplitude, phase, frequency), in pvlib's order.
const R1: &[(f64, f64, f64)] = &[
    (103019.0, 1.10749, 6283.07585),
    (1721.0, 1.0644, 12566.1517),
    (702.0, 3.142, 0.0),
    (32.0, 1.02, 18849.23),
    (31.0, 2.84, 5507.55),
    (25.0, 1.32, 5223.69),
    (18.0, 1.42, 1577.34),
    (10.0, 5.91, 10977.08),
    (9.0, 1.42, 6275.96),
    (9.0, 0.27, 5486.78),
];

/// `R2`: 6 rows of (amplitude, phase, frequency), in pvlib's order.
const R2: &[(f64, f64, f64)] = &[
    (4359.0, 5.7846, 6283.0758),
    (124.0, 5.579, 12566.152),
    (12.0, 3.14, 0.0),
    (9.0, 3.63, 77713.77),
    (6.0, 1.87, 5573.14),
    (3.0, 5.47, 18849.23),
];

/// `R3`: 2 rows of (amplitude, phase, frequency), in pvlib's order.
const R3: &[(f64, f64, f64)] = &[(145.0, 4.273, 6283.076), (7.0, 3.92, 12566.15)];

/// `R4`: 1 rows of (amplitude, phase, frequency), in pvlib's order.
const R4: &[(f64, f64, f64)] = &[(4.0, 2.56, 6283.08)];

/// `NUTATION_ABCD_ARRAY`: the coefficients of the longitude and obliquity nutation series.
const NUTATION_ABCD_ARRAY: &[(f64, f64, f64, f64)] = &[
    (-171996.0, -174.2, 92025.0, 8.9),
    (-13187.0, -1.6, 5736.0, -3.1),
    (-2274.0, -0.2, 977.0, -0.5),
    (2062.0, 0.2, -895.0, 0.5),
    (1426.0, -3.4, 54.0, -0.1),
    (712.0, 0.1, -7.0, 0.0),
    (-517.0, 1.2, 224.0, -0.6),
    (-386.0, -0.4, 200.0, 0.0),
    (-301.0, 0.0, 129.0, -0.1),
    (217.0, -0.5, -95.0, 0.3),
    (-158.0, 0.0, 0.0, 0.0),
    (129.0, 0.1, -70.0, 0.0),
    (123.0, 0.0, -53.0, 0.0),
    (63.0, 0.0, 0.0, 0.0),
    (63.0, 0.1, -33.0, 0.0),
    (-59.0, 0.0, 26.0, 0.0),
    (-58.0, -0.1, 32.0, 0.0),
    (-51.0, 0.0, 27.0, 0.0),
    (48.0, 0.0, 0.0, 0.0),
    (46.0, 0.0, -24.0, 0.0),
    (-38.0, 0.0, 16.0, 0.0),
    (-31.0, 0.0, 13.0, 0.0),
    (29.0, 0.0, 0.0, 0.0),
    (29.0, 0.0, -12.0, 0.0),
    (26.0, 0.0, 0.0, 0.0),
    (-22.0, 0.0, 0.0, 0.0),
    (21.0, 0.0, -10.0, 0.0),
    (17.0, -0.1, 0.0, 0.0),
    (16.0, 0.0, -8.0, 0.0),
    (-16.0, 0.1, 7.0, 0.0),
    (-15.0, 0.0, 9.0, 0.0),
    (-13.0, 0.0, 7.0, 0.0),
    (-12.0, 0.0, 6.0, 0.0),
    (11.0, 0.0, 0.0, 0.0),
    (-10.0, 0.0, 5.0, 0.0),
    (-8.0, 0.0, 3.0, 0.0),
    (7.0, 0.0, -3.0, 0.0),
    (-7.0, 0.0, 0.0, 0.0),
    (-7.0, 0.0, 3.0, 0.0),
    (-7.0, 0.0, 3.0, 0.0),
    (6.0, 0.0, 0.0, 0.0),
    (6.0, 0.0, -3.0, 0.0),
    (6.0, 0.0, -3.0, 0.0),
    (-6.0, 0.0, 3.0, 0.0),
    (-6.0, 0.0, 3.0, 0.0),
    (5.0, 0.0, 0.0, 0.0),
    (-5.0, 0.0, 3.0, 0.0),
    (-5.0, 0.0, 3.0, 0.0),
    (-5.0, 0.0, 3.0, 0.0),
    (4.0, 0.0, 0.0, 0.0),
    (4.0, 0.0, 0.0, 0.0),
    (4.0, 0.0, 0.0, 0.0),
    (-4.0, 0.0, 0.0, 0.0),
    (-4.0, 0.0, 0.0, 0.0),
    (-4.0, 0.0, 0.0, 0.0),
    (3.0, 0.0, 0.0, 0.0),
    (-3.0, 0.0, 0.0, 0.0),
    (-3.0, 0.0, 0.0, 0.0),
    (-3.0, 0.0, 0.0, 0.0),
    (-3.0, 0.0, 0.0, 0.0),
    (-3.0, 0.0, 0.0, 0.0),
    (-3.0, 0.0, 0.0, 0.0),
    (-3.0, 0.0, 0.0, 0.0),
];

/// `NUTATION_YTERM_ARRAY`: the five integer multipliers of the nutation arguments.
const NUTATION_YTERM_ARRAY: &[(i32, i32, i32, i32, i32)] = &[
    (0, 0, 0, 0, 1),
    (-2, 0, 0, 2, 2),
    (0, 0, 0, 2, 2),
    (0, 0, 0, 0, 2),
    (0, 1, 0, 0, 0),
    (0, 0, 1, 0, 0),
    (-2, 1, 0, 2, 2),
    (0, 0, 0, 2, 1),
    (0, 0, 1, 2, 2),
    (-2, -1, 0, 2, 2),
    (-2, 0, 1, 0, 0),
    (-2, 0, 0, 2, 1),
    (0, 0, -1, 2, 2),
    (2, 0, 0, 0, 0),
    (0, 0, 1, 0, 1),
    (2, 0, -1, 2, 2),
    (0, 0, -1, 0, 1),
    (0, 0, 1, 2, 1),
    (-2, 0, 2, 0, 0),
    (0, 0, -2, 2, 1),
    (2, 0, 0, 2, 2),
    (0, 0, 2, 2, 2),
    (0, 0, 2, 0, 0),
    (-2, 0, 1, 2, 2),
    (0, 0, 0, 2, 0),
    (-2, 0, 0, 2, 0),
    (0, 0, -1, 2, 1),
    (0, 2, 0, 0, 0),
    (2, 0, -1, 0, 1),
    (-2, 2, 0, 2, 2),
    (0, 1, 0, 0, 1),
    (-2, 0, 1, 0, 1),
    (0, -1, 0, 0, 1),
    (0, 0, 2, -2, 0),
    (2, 0, -1, 2, 1),
    (2, 0, 1, 2, 2),
    (0, 1, 0, 2, 2),
    (-2, 1, 1, 0, 0),
    (0, -1, 0, 2, 2),
    (2, 0, 0, 2, 1),
    (2, 0, 1, 0, 0),
    (-2, 0, 2, 2, 2),
    (-2, 0, 1, 2, 1),
    (2, 0, -2, 0, 1),
    (2, 0, 0, 0, 1),
    (0, -1, 1, 0, 0),
    (-2, -1, 0, 2, 1),
    (-2, 0, 0, 0, 1),
    (0, 0, 2, 2, 1),
    (-2, 0, 2, 0, 1),
    (-2, 1, 0, 2, 1),
    (0, 0, 1, -2, 0),
    (-1, 0, 1, 0, 0),
    (-2, 1, 0, 0, 0),
    (1, 0, 0, 0, 0),
    (0, 0, 1, 2, 0),
    (0, 0, -2, 2, 2),
    (-1, -1, 1, 0, 0),
    (0, 1, 1, 0, 0),
    (0, -1, 1, 2, 2),
    (2, -1, -1, 2, 2),
    (0, 0, 3, 2, 2),
    (2, -1, 0, 2, 2),
];

/// The six columns `spa_python` builds, in pvlib's order.
#[derive(Debug, Clone, PartialEq)]
pub struct SolarPositionArrays {
    /// The zenith angle with atmospheric refraction, in degrees.
    pub apparent_zenith: Vec<f64>,
    /// The zenith angle without atmospheric refraction, in degrees.
    pub zenith: Vec<f64>,
    /// The elevation with atmospheric refraction, in degrees.
    pub apparent_elevation: Vec<f64>,
    /// The elevation without atmospheric refraction, in degrees (`elevation` in pvlib's frame).
    pub elevation: Vec<f64>,
    /// The azimuth measured clockwise from north, in degrees.
    pub azimuth: Vec<f64>,
    /// The equation of time, in minutes.
    pub equation_of_time: Vec<f64>,
}

impl SolarPositionArrays {
    /// Six empty columns, one per output of `solar_position_numpy`.
    fn with_capacity(rows: usize) -> Self {
        Self {
            apparent_zenith: Vec::with_capacity(rows),
            zenith: Vec::with_capacity(rows),
            apparent_elevation: Vec::with_capacity(rows),
            elevation: Vec::with_capacity(rows),
            azimuth: Vec::with_capacity(rows),
            equation_of_time: Vec::with_capacity(rows),
        }
    }

    /// Append one row's six values, in the order `spa_python` names them.
    fn push(&mut self, row: SolarPositionRow) {
        self.apparent_zenith.push(row.apparent_zenith);
        self.zenith.push(row.zenith);
        self.apparent_elevation.push(row.apparent_elevation);
        self.elevation.push(row.elevation);
        self.azimuth.push(row.azimuth);
        self.equation_of_time.push(row.equation_of_time);
    }
}

/// What `spa_python` fixes for one station and one call, from `get_solarposition`'s defaults.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpaOptions {
    /// The station's latitude in degrees.
    pub latitude: f64,
    /// The station's longitude in degrees.
    pub longitude: f64,
    /// The station's elevation in m.
    pub elevation: f64,
    /// The station's pressure in millibars (101325 Pa / 100).
    pub pressure: f64,
    /// The station's average temperature in degrees C.
    pub temperature: f64,
    /// The difference between terrestrial time and UT1, in s.
    pub delta_t: f64,
    /// The approximate atmospheric refraction at sunrise and sunset, in degrees.
    pub atmos_refract: f64,
}

impl SpaOptions {
    /// The defaults of `pvlib.solarposition.get_solarposition(..., method='nrel_numpy')`.
    pub fn defaults(latitude: f64, longitude: f64) -> Self {
        Self {
            latitude,
            longitude,
            elevation: 0.0,
            pressure: 101_325.0 / 100.0,
            temperature: 12.0,
            delta_t: 67.0,
            atmos_refract: 0.5667,
        }
    }
}

/// The six values one instant's SPA computes.
#[derive(Debug, Clone, Copy, PartialEq)]
struct SolarPositionRow {
    apparent_zenith: f64,
    zenith: f64,
    apparent_elevation: f64,
    elevation: f64,
    azimuth: f64,
    equation_of_time: f64,
}

/// `julian_day(unixtime)`.
pub fn julian_day(unixtime: f64) -> f64 {
    unixtime * 1.0 / 86_400.0 + 2_440_587.5
}

/// `julian_ephemeris_day(julian_day, delta_t)`.
pub fn julian_ephemeris_day(jd: f64, delta_t: f64) -> f64 {
    jd + delta_t * 1.0 / 86_400.0
}

/// `julian_century(julian_day)`.
pub fn julian_century(jd: f64) -> f64 {
    (jd - 2_451_545.0) * 1.0 / 36_525.0
}

/// `julian_ephemeris_century(julian_ephemeris_day)`.
pub fn julian_ephemeris_century(jde: f64) -> f64 {
    (jde - 2_451_545.0) * 1.0 / 36_525.0
}

/// `julian_ephemeris_millennium(julian_ephemeris_century)`.
pub fn julian_ephemeris_millennium(jce: f64) -> f64 {
    jce * 1.0 / 10.0
}

/// `sum_mult_cos_add_mult(arr, x)`: one accumulator, the rows of a coefficient table in their order.
pub fn sum_mult_cos_add_mult(arr: &[(f64, f64, f64)], x: f64) -> f64 {
    let mut sum = 0.0;
    for &(amplitude, phase, frequency) in arr {
        sum += amplitude * cos(phase + frequency * x);
    }
    sum
}

/// `heliocentric_longitude(jme)`, in degrees.
pub fn heliocentric_longitude(jme: f64) -> f64 {
    let l0 = sum_mult_cos_add_mult(L0, jme);
    let l1 = sum_mult_cos_add_mult(L1, jme);
    let l2 = sum_mult_cos_add_mult(L2, jme);
    let l3 = sum_mult_cos_add_mult(L3, jme);
    let l4 = sum_mult_cos_add_mult(L4, jme);
    let l5 = sum_mult_cos_add_mult(L5, jme);
    let l_rad = (l0 + l1 * jme + l2 * power(jme, 2) + l3 * power(jme, 3) + l4 * power(jme, 4) + l5 * power(jme, 5))
        / HUNDRED_MILLION;
    py_mod(rad2deg(l_rad), 360.0)
}

/// `heliocentric_latitude(jme)`, in degrees.
pub fn heliocentric_latitude(jme: f64) -> f64 {
    let b0 = sum_mult_cos_add_mult(B0, jme);
    let b1 = sum_mult_cos_add_mult(B1, jme);
    rad2deg((b0 + b1 * jme) / HUNDRED_MILLION)
}

/// `heliocentric_radius_vector(jme)`, in astronomical units.
pub fn heliocentric_radius_vector(jme: f64) -> f64 {
    let r0 = sum_mult_cos_add_mult(R0, jme);
    let r1 = sum_mult_cos_add_mult(R1, jme);
    let r2 = sum_mult_cos_add_mult(R2, jme);
    let r3 = sum_mult_cos_add_mult(R3, jme);
    let r4 = sum_mult_cos_add_mult(R4, jme);
    (r0 + r1 * jme + r2 * power(jme, 2) + r3 * power(jme, 3) + r4 * power(jme, 4)) / HUNDRED_MILLION
}

/// `geocentric_longitude(heliocentric_longitude)`, in degrees.
pub fn geocentric_longitude(longitude: f64) -> f64 {
    py_mod(longitude + 180.0, 360.0)
}

/// `geocentric_latitude(heliocentric_latitude)`, in degrees.
pub fn geocentric_latitude(latitude: f64) -> f64 {
    -latitude
}

/// `mean_elongation(jce)`.
pub fn mean_elongation(jce: f64) -> f64 {
    297.85036 + 445_267.111_480 * jce - 0.0019142 * power(jce, 2) + power(jce, 3) / 189_474.0
}

/// `mean_anomaly_sun(jce)`.
pub fn mean_anomaly_sun(jce: f64) -> f64 {
    357.52772 + 35_999.050_340 * jce - 0.0001603 * power(jce, 2) - power(jce, 3) / 300_000.0
}

/// `mean_anomaly_moon(jce)`.
pub fn mean_anomaly_moon(jce: f64) -> f64 {
    134.96298 + 477_198.867_398 * jce + 0.0086972 * power(jce, 2) + power(jce, 3) / 56_250.0
}

/// `moon_argument_latitude(jce)`.
pub fn moon_argument_latitude(jce: f64) -> f64 {
    93.27191 + 483_202.017_538 * jce - 0.0036825 * power(jce, 2) + power(jce, 3) / 327_270.0
}

/// `moon_ascending_longitude(jce)`.
pub fn moon_ascending_longitude(jce: f64) -> f64 {
    125.04452 - 1_934.136_261 * jce + 0.0020708 * power(jce, 2) + power(jce, 3) / 450_000.0
}

/// `longitude_obliquity_nutation`: the longitude and obliquity nutations, in degrees.
pub fn longitude_obliquity_nutation(jce: f64, x0: f64, x1: f64, x2: f64, x3: f64, x4: f64) -> (f64, f64) {
    let mut delta_psi_sum = 0.0;
    let mut delta_eps_sum = 0.0;
    for (abcd, yterm) in NUTATION_ABCD_ARRAY.iter().zip(NUTATION_YTERM_ARRAY.iter()) {
        let (a, b, c, d) = *abcd;
        let (y0, y1, y2, y3, y4) = *yterm;
        let arg = radians(
            f64::from(y0) * x0 + f64::from(y1) * x1 + f64::from(y2) * x2 + f64::from(y3) * x3 + f64::from(y4) * x4,
        );
        delta_psi_sum += (a + b * jce) * sin(arg);
        delta_eps_sum += (c + d * jce) * cos(arg);
    }
    (delta_psi_sum / 36_000_000.0, delta_eps_sum / 36_000_000.0)
}

/// `mean_ecliptic_obliquity(jme)`, in arcseconds.
pub fn mean_ecliptic_obliquity(jme: f64) -> f64 {
    let u = 1.0 * jme / 10.0;
    84_381.448 - 4_680.93 * u - 1.55 * power(u, 2) + 1_999.25 * power(u, 3)
        - 51.38 * power(u, 4)
        - 249.67 * power(u, 5)
        - 39.05 * power(u, 6)
        + 7.12 * power(u, 7)
        + 27.87 * power(u, 8)
        + 5.79 * power(u, 9)
        + 2.45 * power(u, 10)
}

/// `true_ecliptic_obliquity`, in degrees.
pub fn true_ecliptic_obliquity(mean_obliquity: f64, obliquity_nutation: f64) -> f64 {
    mean_obliquity * 1.0 / 3_600.0 + obliquity_nutation
}

/// `aberration_correction(earth_radius_vector)`, in degrees.
pub fn aberration_correction(earth_radius_vector: f64) -> f64 {
    -20.4898 / (3_600.0 * earth_radius_vector)
}

/// `apparent_sun_longitude`, in degrees.
pub fn apparent_sun_longitude(longitude: f64, longitude_nutation: f64, correction: f64) -> f64 {
    longitude + longitude_nutation + correction
}

/// `mean_sidereal_time(jd, jc)`, in degrees.
pub fn mean_sidereal_time(jd: f64, jc: f64) -> f64 {
    let v0 =
        280.46061837 + 360.98564736629 * (jd - 2_451_545.0) + 0.000387933 * power(jc, 2) - power(jc, 3) / 38_710_000.0;
    py_mod(v0, 360.0)
}

/// `apparent_sidereal_time`, in degrees.
pub fn apparent_sidereal_time(mean_time: f64, longitude_nutation: f64, obliquity: f64) -> f64 {
    mean_time + longitude_nutation * cos(radians(obliquity))
}

/// `geocentric_sun_right_ascension`, in degrees.
pub fn geocentric_sun_right_ascension(sun_longitude: f64, obliquity: f64, latitude: f64) -> f64 {
    let obliquity_rad = radians(obliquity);
    let longitude_rad = radians(sun_longitude);
    let numerator = sin(longitude_rad) * cos(obliquity_rad) - tan(radians(latitude)) * sin(obliquity_rad);
    py_mod(degrees(atan2(numerator, cos(longitude_rad))), 360.0)
}

/// `geocentric_sun_declination`, in degrees.
pub fn geocentric_sun_declination(sun_longitude: f64, obliquity: f64, latitude: f64) -> f64 {
    let latitude_rad = radians(latitude);
    let obliquity_rad = radians(obliquity);
    degrees(asin(
        sin(latitude_rad) * cos(obliquity_rad) + cos(latitude_rad) * sin(obliquity_rad) * sin(radians(sun_longitude)),
    ))
}

/// `local_hour_angle`, in degrees.
pub fn local_hour_angle(sidereal_time: f64, observer_longitude: f64, right_ascension: f64) -> f64 {
    py_mod(sidereal_time + observer_longitude - right_ascension, 360.0)
}

/// `equatorial_horizontal_parallax`, in degrees.
pub fn equatorial_horizontal_parallax(earth_radius_vector: f64) -> f64 {
    8.794 / (3_600.0 * earth_radius_vector)
}

/// `uterm(observer_latitude)`.
pub fn uterm(observer_latitude: f64) -> f64 {
    atan(0.99664719 * tan(radians(observer_latitude)))
}

/// `xterm(u, observer_latitude, observer_elevation)`.
pub fn xterm(u: f64, observer_latitude: f64, observer_elevation: f64) -> f64 {
    cos(u) + observer_elevation / 6_378_140.0 * cos(radians(observer_latitude))
}

/// `yterm(u, observer_latitude, observer_elevation)`.
pub fn yterm(u: f64, observer_latitude: f64, observer_elevation: f64) -> f64 {
    0.99664719 * sin(u) + observer_elevation / 6_378_140.0 * sin(radians(observer_latitude))
}

/// `parallax_sun_right_ascension`, in degrees.
pub fn parallax_sun_right_ascension(x: f64, parallax: f64, hour_angle: f64, declination: f64) -> f64 {
    let parallax_rad = radians(parallax);
    let hour_angle_rad = radians(hour_angle);
    let numerator = -x * sin(parallax_rad) * sin(hour_angle_rad);
    let denominator = cos(radians(declination)) - x * sin(parallax_rad) * cos(hour_angle_rad);
    degrees(atan2(numerator, denominator))
}

/// `topocentric_sun_right_ascension`, in degrees.
pub fn topocentric_sun_right_ascension(right_ascension: f64, parallax: f64) -> f64 {
    right_ascension + parallax
}

/// `topocentric_sun_declination`, in degrees.
pub fn topocentric_sun_declination(
    declination: f64,
    x: f64,
    y: f64,
    parallax: f64,
    right_ascension_parallax: f64,
    hour_angle: f64,
) -> f64 {
    let declination_rad = radians(declination);
    let parallax_rad = radians(parallax);
    let numerator = (sin(declination_rad) - y * sin(parallax_rad)) * cos(radians(right_ascension_parallax));
    let denominator = cos(declination_rad) - x * sin(parallax_rad) * cos(radians(hour_angle));
    degrees(atan2(numerator, denominator))
}

/// `topocentric_local_hour_angle`, in degrees.
pub fn topocentric_local_hour_angle(hour_angle: f64, right_ascension_parallax: f64) -> f64 {
    hour_angle - right_ascension_parallax
}

/// `topocentric_elevation_angle_without_atmosphere`, in degrees.
pub fn topocentric_elevation_angle_without_atmosphere(
    observer_latitude: f64,
    declination: f64,
    hour_angle: f64,
) -> f64 {
    let latitude_rad = radians(observer_latitude);
    let declination_rad = radians(declination);
    degrees(asin(
        sin(latitude_rad) * sin(declination_rad) + cos(latitude_rad) * cos(declination_rad) * cos(radians(hour_angle)),
    ))
}

/// `atmospheric_refraction_correction`, in degrees; the switch is a float 0.0 or 1.0 in numpy.
pub fn atmospheric_refraction_correction(
    pressure: f64,
    temperature: f64,
    elevation_without_atmosphere: f64,
    atmos_refract: f64,
) -> f64 {
    let switch = if elevation_without_atmosphere >= -(0.26667 + atmos_refract) { 1.0 } else { 0.0 };
    (pressure / 1_010.0) * (283.0 / (273.0 + temperature)) * 1.02
        / (60.0 * tan(radians(elevation_without_atmosphere + 10.3 / (elevation_without_atmosphere + 5.11))))
        * switch
}

/// `topocentric_elevation_angle`, in degrees.
pub fn topocentric_elevation_angle(elevation_without_atmosphere: f64, refraction: f64) -> f64 {
    elevation_without_atmosphere + refraction
}

/// `topocentric_zenith_angle`, in degrees.
pub fn topocentric_zenith_angle(elevation: f64) -> f64 {
    90.0 - elevation
}

/// `topocentric_astronomers_azimuth`, in degrees.
pub fn topocentric_astronomers_azimuth(hour_angle: f64, declination: f64, observer_latitude: f64) -> f64 {
    let hour_angle_rad = radians(hour_angle);
    let latitude_rad = radians(observer_latitude);
    let numerator = sin(hour_angle_rad);
    let denominator = cos(hour_angle_rad) * sin(latitude_rad) - tan(radians(declination)) * cos(latitude_rad);
    py_mod(degrees(atan2(numerator, denominator)), 360.0)
}

/// `topocentric_azimuth_angle`, in degrees.
pub fn topocentric_azimuth_angle(astronomers_azimuth: f64) -> f64 {
    py_mod(astronomers_azimuth + 180.0, 360.0)
}

/// `sun_mean_longitude(jme)`, in degrees.
pub fn sun_mean_longitude(jme: f64) -> f64 {
    280.4664567 + 360_007.698_277_9 * jme + 0.03032028 * power(jme, 2) + power(jme, 3) / 49_931.0
        - power(jme, 4) / 15_300.0
        - power(jme, 5) / 2_000_000.0
}

/// `equation_of_time`, in minutes.
pub fn equation_of_time(mean_longitude: f64, right_ascension: f64, longitude_nutation: f64, obliquity: f64) -> f64 {
    let mut eot = mean_longitude - 0.0057183 - right_ascension + longitude_nutation * cos(radians(obliquity));
    eot = py_mod(eot, 360.0) * 4.0;
    if eot > 20.0 {
        eot - 1_440.0
    } else if eot < -20.0 {
        eot + 1_440.0
    } else {
        eot
    }
}

/// One instant of `solar_position_loop`, with the station's fixed arguments.
fn solar_position_row(unixtime: f64, options: &SpaOptions) -> SolarPositionRow {
    let jd = julian_day(unixtime);
    let jde = julian_ephemeris_day(jd, options.delta_t);
    let jc = julian_century(jd);
    let jce = julian_ephemeris_century(jde);
    let jme = julian_ephemeris_millennium(jce);
    let radius = heliocentric_radius_vector(jme);
    let longitude = heliocentric_longitude(jme);
    let latitude = heliocentric_latitude(jme);
    let theta = geocentric_longitude(longitude);
    let beta = geocentric_latitude(latitude);
    let x0 = mean_elongation(jce);
    let x1 = mean_anomaly_sun(jce);
    let x2 = mean_anomaly_moon(jce);
    let x3 = moon_argument_latitude(jce);
    let x4 = moon_ascending_longitude(jce);
    let (delta_psi, delta_epsilon) = longitude_obliquity_nutation(jce, x0, x1, x2, x3, x4);
    let epsilon = true_ecliptic_obliquity(mean_ecliptic_obliquity(jme), delta_epsilon);
    let delta_tau = aberration_correction(radius);
    let lamd = apparent_sun_longitude(theta, delta_psi, delta_tau);
    let v0 = mean_sidereal_time(jd, jc);
    let v = apparent_sidereal_time(v0, delta_psi, epsilon);
    let alpha = geocentric_sun_right_ascension(lamd, epsilon, beta);
    let delta = geocentric_sun_declination(lamd, epsilon, beta);
    let mean_longitude = sun_mean_longitude(jme);
    let eot = equation_of_time(mean_longitude, alpha, delta_psi, epsilon);
    let hour_angle = local_hour_angle(v, options.longitude, alpha);
    let xi = equatorial_horizontal_parallax(radius);
    let u = uterm(options.latitude);
    let x = xterm(u, options.latitude, options.elevation);
    let y = yterm(u, options.latitude, options.elevation);
    let delta_alpha = parallax_sun_right_ascension(x, xi, hour_angle, delta);
    let delta_prime = topocentric_sun_declination(delta, x, y, xi, delta_alpha, hour_angle);
    let hour_angle_prime = topocentric_local_hour_angle(hour_angle, delta_alpha);
    let e0 = topocentric_elevation_angle_without_atmosphere(options.latitude, delta_prime, hour_angle_prime);
    let delta_e = atmospheric_refraction_correction(options.pressure, options.temperature, e0, options.atmos_refract);
    let e = topocentric_elevation_angle(e0, delta_e);
    let gamma = topocentric_astronomers_azimuth(hour_angle_prime, delta_prime, options.latitude);
    SolarPositionRow {
        apparent_zenith: topocentric_zenith_angle(e),
        zenith: topocentric_zenith_angle(e0),
        apparent_elevation: e,
        elevation: e0,
        azimuth: topocentric_azimuth_angle(gamma),
        equation_of_time: eot,
    }
}

/// `solar_position_numpy`: the NREL SPA evaluated with numpy's array operations, here one instant at a time.
pub fn solar_position_numpy(unixtime: &[f64], options: &SpaOptions) -> SolarPositionArrays {
    let mut result = SolarPositionArrays::with_capacity(unixtime.len());
    for &instant in unixtime {
        result.push(solar_position_row(instant, options));
    }
    result
}

/// `spa.solar_position`: without numba installed, pvlib dispatches to `solar_position_numpy`.
pub fn solar_position(unixtime: &[f64], options: &SpaOptions) -> SolarPositionArrays {
    solar_position_numpy(unixtime, options)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::time_index::{local_to_unixtime, LocalTime, Zone};

    /// A station's options must equal pvlib's stated defaults; a twin that defaulted another pressure
    /// or refraction would bend the sun's apparent zenith at every horizon crossing.
    #[test]
    fn the_default_options_are_get_solarpositions() {
        let options = SpaOptions::defaults(50.77, 6.08);
        assert_eq!(options.elevation, 0.0); // source: pvlib.solarposition.get_solarposition(method='nrel_numpy') defaults
        assert_eq!(options.pressure, 1013.25); // source: pvlib's nrel_numpy defaults, 101325 Pa / 100
        assert_eq!(options.temperature, 12.0); // source: pvlib's nrel_numpy defaults
        assert_eq!(options.delta_t, 67.0); // source: pvlib's nrel_numpy defaults
        assert_eq!(options.atmos_refract, 0.5667); // source: pvlib's nrel_numpy defaults
    }

    /// The Julian day of the Unix epoch is the astronomical constant, and a day advances it by one;
    /// an epoch off by half a day would shift every SPA angle by half a turn.
    #[test]
    fn the_julian_day_of_the_epoch_is_its_constant() {
        assert_eq!(julian_day(0.0), 2_440_587.5); // source: Meeus, Astronomical Algorithms: JD of 1970-01-01 00:00 UT
        assert_eq!(julian_day(86_400.0) - julian_day(0.0), 1.0);
        assert_eq!(julian_century(2_451_545.0), 0.0);
        assert_eq!(julian_ephemeris_day(0.0, 0.0), 0.0);
    }

    /// The geocentric longitude is half a turn from the heliocentric one, both reduced to [0, 360).
    #[test]
    fn the_geocentric_longitude_is_the_opposite_point() {
        assert_eq!(geocentric_longitude(10.0), 190.0);
        assert_eq!(geocentric_longitude(200.0), 20.0);
        assert_eq!(heliocentric_latitude(0.0), heliocentric_latitude(0.0));
    }

    /// Below the horizon the refraction switch is off and the correction is zero.
    #[test]
    fn the_refraction_switch_is_off_when_the_sun_is_far_below_the_horizon() {
        // The station's arguments are pvlib's defaults; -10 degrees is far below the switch's floor.
        assert_eq!(atmospheric_refraction_correction(1013.25, 12.0, -10.0, 0.5667), 0.0 * 1.0); // source: pvlib's nrel_numpy defaults
        assert_eq!(topocentric_zenith_angle(10.0), 80.0);
        assert_eq!(topocentric_azimuth_angle(180.0), 0.0);
        assert_eq!(topocentric_azimuth_angle(179.0), 359.0);
    }

    /// The equation of time is folded into +/- 20 minutes after its reduction to [0, 1440).
    #[test]
    fn the_equation_of_time_is_folded_into_twenty_minutes() {
        // The four terms cancel when the mean longitude is the right ascension plus this constant.
        const EOT_CONSTANT: f64 = 0.0057183; // source: pvlib's SPA equation_of_time
        for right_ascension in [0.0, 12.0, 359.0] {
            assert_eq!(equation_of_time(EOT_CONSTANT + right_ascension, right_ascension, 0.0, 23.0), 0.0);
        }
        // A negative argument is first reduced to [0, 360), then folded back below 20 minutes.
        let folded = py_mod(-EOT_CONSTANT, 360.0) * 4.0 - 1_440.0;
        assert_eq!(equation_of_time(0.0, 0.0, 0.0, 0.0), folded);
        assert!(folded.abs() < 20.0);
    }

    /// The sun is below the horizon at local midnight in Aachen in January, and above it at local noon.
    #[test]
    fn the_sun_is_below_the_horizon_at_local_midnight_in_aachen_in_january() {
        let start = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 1, 15, 0, 0, 0)).expect("a valid date");
        let midnight = start - 3600;
        let noon = midnight + 12 * 3600;
        let times = [midnight as f64, noon as f64];
        let position = solar_position(&times, &SpaOptions::defaults(50.77, 6.08));
        assert!(position.elevation[0] < 0.0, "midnight elevation {}", position.elevation[0]);
        assert!(position.elevation[1] > 0.0, "noon elevation {}", position.elevation[1]);
        assert!(position.apparent_zenith[0] > 90.0);
        assert!(position.apparent_zenith[1] < 90.0);
        assert!((position.apparent_zenith[0] + position.apparent_elevation[0] - 90.0).abs() < 1e-12);
        assert!((position.zenith[0] + position.elevation[0] - 90.0).abs() < 1e-12);
        assert!((0.0..360.0).contains(&position.azimuth[0]));
    }

    /// The earth's heliocentric radius is about one astronomical unit and changes by little over a day.
    #[test]
    fn the_heliocentric_radius_is_about_one_astronomical_unit() {
        let jme = julian_ephemeris_millennium(julian_ephemeris_century(julian_ephemeris_day(
            julian_day(local_to_unixtime(Zone::Utc, LocalTime::new(2021, 6, 1, 12, 0, 0)).expect("a valid date") as f64),
            67.0, // source: pvlib's nrel_numpy delta_t default, 67 s
        )));
        let radius = heliocentric_radius_vector(jme);
        assert!((radius - 1.0).abs() < 0.02, "radius {radius}");
    }
}
