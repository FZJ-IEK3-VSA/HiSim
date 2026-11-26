//! The SCOP calibration applied to every hplib result, mirroring `ScopCalibration.factor` and
//! `ScopCalibration.apply` of `seasonal_cop.py`.

use hisim_twin::numbers::np_interp_two_points;

use crate::hplib_operation::HplibResult;

/// The SCOP calibration: the factor on the compressor's COP per application, linear between the two anchors.
#[derive(Debug, Clone, Default)]
pub struct ScopCalibration {
    /// The factors stated per application (`W35`, `W55`).
    factors: Vec<(String, f64)>,
}

/// The heat outlet temperatures the W35 and the W55 factor hold at, in degC: the heat-weighted mean outlets.
pub const SCOP_ANCHOR_W35_IN_CELSIUS: f64 = 28.873002526425555;

/// The heat outlet temperatures the W55 factor holds at, in degC.
pub const SCOP_ANCHOR_W55_IN_CELSIUS: f64 = 40.720605558136214;

impl ScopCalibration {
    /// The calibration the hand-over's factors state; empty calibrates nothing.
    pub fn new(factors: Vec<(String, f64)>) -> Self {
        Self { factors }
    }

    /// The factor for one outlet temperature, degC: linear between the anchors, held outside.
    pub fn factor(&self, outlet_temperature: f64) -> f64 {
        if self.factors.is_empty() {
            return 1.0;
        }
        if self.factors.len() == 1 {
            return self.factors[0].1;
        }
        let factor_of = |application: &str| {
            self.factors.iter().find(|(name, _)| name == application).map(|(_, factor)| *factor).unwrap_or(f64::NAN)
        };
        np_interp_two_points(
            outlet_temperature,
            SCOP_ANCHOR_W35_IN_CELSIUS,
            SCOP_ANCHOR_W55_IN_CELSIUS,
            factor_of("W35"),
            factor_of("W55"),
        )
    }

    /// The calibration applied to a machine's results for one call.
    pub fn apply(&self, results: &mut HplibResult, mode: i32) {
        if self.factors.is_empty() || mode != 1 {
            return;
        }
        let factor = self.factor(results.outlet_temperature_in_celsius);
        results.electrical_power_in_watt /= factor;
        results.cop *= factor;
    }
}
