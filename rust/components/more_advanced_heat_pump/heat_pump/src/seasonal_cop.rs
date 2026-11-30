//! EN 14825's seasonal COP and the calibration of the compressor's COP to a datasheet SCOP, mirroring
//! `seasonal_cop.py`: `StandardizedSeasonalCop`, `ScopCalibration.of`, `ScopCalibration.solve`, `factor` and `apply`.
//!
//! The whole component's constructor solves the calibration where `MoreAdvancedHeatPumpHPLib.calibration_of` does;
//! the step then applies its factors to every hplib result in heating, exactly as Python does.

use hisim_component::numbers::{np_interp_two_points, py_float_repr, py_min};
use hisim_component::Refusal;

use crate::carnot_cop::HeatPump;
use crate::hplib_operation::HplibResult;

/// The heat outlet temperature the W35 factor holds at, in degC: the heat-weighted mean outlet.
pub const SCOP_ANCHOR_W35_IN_CELSIUS: f64 = 28.873002526425555;

/// The heat outlet temperature the W55 factor holds at, in degC.
pub const SCOP_ANCHOR_W55_IN_CELSIUS: f64 = 40.720605558136214;

/// How close the calibrated rating must come to the stated SCOP.
const TOLERANCE: f64 = 1e-5;

/// The lower bound of the factors the solve searches between.
const MINIMUM_FACTOR: f64 = 1e-3;

/// The upper bound of the factors the solve searches between.
const MAXIMUM_FACTOR: f64 = 1e3;

/// The rounds one bracketed Illinois solve may take.
const MAXIMUM_ITERATIONS: usize = 100;

/// Outdoor bin temperature in degC and its hours in the EN 14825 average heating season.
const BINS: [(f64, i64); 26] = [
    (-10.0, 1),
    (-9.0, 25),
    (-8.0, 23),
    (-7.0, 24),
    (-6.0, 27),
    (-5.0, 68),
    (-4.0, 91),
    (-3.0, 89),
    (-2.0, 165),
    (-1.0, 173),
    (0.0, 240),
    (1.0, 280),
    (2.0, 320),
    (3.0, 357),
    (4.0, 356),
    (5.0, 303),
    (6.0, 330),
    (7.0, 326),
    (8.0, 348),
    (9.0, 335),
    (10.0, 315),
    (11.0, 215),
    (12.0, 169),
    (13.0, 151),
    (14.0, 105),
    (15.0, 74),
];

/// Design outdoor temperature of the average climate, in degC.
const DESIGN_TEMPERATURE_IN_CELSIUS: f64 = -10.0;

/// Outdoor temperature at which the heating demand is zero, in degC.
const HEATING_LIMIT_TEMPERATURE_IN_CELSIUS: f64 = 16.0;

/// The rating point the design load is taken from: A-7/W52.
const SIZING_OUTDOOR_TEMPERATURE_IN_CELSIUS: f64 = -7.0;

/// The rating point's outlet temperature, in degC.
const SIZING_FLOW_TEMPERATURE_IN_CELSIUS: f64 = 52.0;

/// Part load at A-7, `(-7 - 16) / (-10 - 16)`: the design load is the A-7 output over it.
const DESIGN_SIZING_PART_LOAD: f64 = (SIZING_OUTDOOR_TEMPERATURE_IN_CELSIUS - HEATING_LIMIT_TEMPERATURE_IN_CELSIUS)
    / (DESIGN_TEMPERATURE_IN_CELSIUS - HEATING_LIMIT_TEMPERATURE_IN_CELSIUS);

/// Brine temperature of every bin for a brine/water machine, in degC.
const BRINE_TEMPERATURE_IN_CELSIUS: f64 = 0.0;

/// hplib's secondary-side temperature rise: the outlet is the inlet plus this, in K.
const SECONDARY_TEMPERATURE_RISE_IN_KELVIN: f64 = 5.0;

/// The two EN 14825 applications a datasheet rates a heat pump's SCOP for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ScopApplication {
    /// The low-temperature W35 application.
    W35,
    /// The medium-temperature W55 application.
    W55,
}

impl ScopApplication {
    /// The application's wire spelling, as the calibration's factor names show it.
    pub fn wire(self) -> &'static str {
        match self {
            ScopApplication::W35 => "W35",
            ScopApplication::W55 => "W55",
        }
    }
}

/// `StandardizedSeasonalCop`: the bin method of EN 14825, average climate, for one application.
#[derive(Debug, Clone, Copy)]
pub struct StandardizedSeasonalCop;

impl StandardizedSeasonalCop {
    /// The name of an hplib group the rating covers, or None for any other group.
    pub fn rated_group_name(hplib_group: f64) -> Option<&'static str> {
        if hplib_group == 1.0 {
            Some("air/water")
        } else if hplib_group == 2.0 {
            Some("brine/water")
        } else {
            None
        }
    }

    /// The application's outlet temperature at one outdoor temperature, in degC.
    pub fn flow_temperature(application: ScopApplication, outdoor_temperature: f64) -> f64 {
        let ((t_1, f_1), (t_2, f_2)) = match application {
            ScopApplication::W35 => ((-7.0, 34.0), (12.0, 24.0)),
            ScopApplication::W55 => ((-7.0, 52.0), (12.0, 30.0)),
        };
        f_1 + (f_2 - f_1) * (outdoor_temperature - t_1) / (t_2 - t_1)
    }

    /// The building's demand at one outdoor temperature as a share of the design load.
    pub fn part_load(outdoor_temperature: f64) -> f64 {
        (outdoor_temperature - HEATING_LIMIT_TEMPERATURE_IN_CELSIUS)
            / (DESIGN_TEMPERATURE_IN_CELSIUS - HEATING_LIMIT_TEMPERATURE_IN_CELSIUS)
    }

    /// The application's outlet temperature averaged over the season, weighted by heat, in degC.
    pub fn mean_outlet_temperature(application: ScopApplication) -> f64 {
        let mut heat_weighted_outlet = 0.0;
        let mut total_weight = 0.0;
        for (outdoor, hours) in BINS {
            let weight = hours as f64 * Self::part_load(outdoor);
            heat_weighted_outlet += weight * Self::flow_temperature(application, outdoor);
            total_weight += weight;
        }
        heat_weighted_outlet / total_weight
    }

    /// The seasonal COP of one heat pump for one application: heat delivered over electricity drawn.
    ///
    /// # Errors
    /// A `ValueError` refusal for an hplib group the bins' source temperature does not define; a
    /// `ZeroDivisionError` where a Python float division by zero would raise.
    pub fn of(
        heatpump: &HeatPump,
        application: ScopApplication,
        calibration: Option<&ScopCalibration>,
    ) -> Result<f64, Refusal> {
        if Self::rated_group_name(heatpump.group_id()).is_none() {
            return Err(Refusal::value_error(format!(
                "the EN 14825 rating here covers air/water (hplib group 1) and brine/water (group 2) machines only, \
                 and this one is hplib group {}.",
                py_float_repr(heatpump.group_id())
            )));
        }
        let (mut design_load, _cop) = Self::run(
            heatpump,
            SIZING_OUTDOOR_TEMPERATURE_IN_CELSIUS,
            SIZING_FLOW_TEMPERATURE_IN_CELSIUS,
            calibration,
        )?;
        design_load /= DESIGN_SIZING_PART_LOAD;
        let mut heat = 0.0;
        let mut electricity = 0.0;
        for (outdoor, hours) in BINS {
            let demand = design_load * Self::part_load(outdoor);
            let flow = Self::flow_temperature(application, outdoor);
            let (output, cop) = Self::run(heatpump, outdoor, flow, calibration)?;
            let by_heat_pump = if cop > 1.0 { py_min(demand, output) } else { 0.0 };
            heat += hours as f64 * demand;
            let compressor_electricity = if by_heat_pump != 0.0 {
                if cop == 0.0 {
                    return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
                }
                by_heat_pump / cop
            } else {
                0.0
            };
            electricity += hours as f64 * (compressor_electricity + demand - by_heat_pump);
        }
        if electricity == 0.0 {
            return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
        }
        Ok(heat / electricity)
    }

    /// One `CarnotCopHeatPump.simulate` call of the rating, with its calibration applied, as thermal power and COP.
    fn run(
        heatpump: &HeatPump,
        outdoor: f64,
        flow: f64,
        calibration: Option<&ScopCalibration>,
    ) -> Result<(f64, f64), Refusal> {
        let source = if heatpump.group_id() == 1.0 { outdoor } else { BRINE_TEMPERATURE_IN_CELSIUS };
        let mut results = heatpump.simulate(source, flow - SECONDARY_TEMPERATURE_RISE_IN_KELVIN, outdoor, 1, 0.0)?;
        if let Some(calibration) = calibration {
            calibration.apply(&mut results, 1);
        }
        Ok((results.thermal_power_in_watt, results.cop))
    }
}

/// The factors a calibration holds: none, one factor everywhere, or the two anchored factors.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
enum Factors {
    /// An empty calibration leaves the machine's COP alone.
    #[default]
    Empty,
    /// One stated rating's factor, held at every outlet temperature.
    Single(f64),
    /// Two stated ratings' factors, linear in the outlet temperature between the anchors.
    Pair {
        /// The W35 factor at its anchor.
        w35: f64,
        /// The W55 factor at its anchor.
        w55: f64,
    },
}

/// The SCOP calibration applied to every hplib result, mirroring `ScopCalibration` of `seasonal_cop.py`.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ScopCalibration {
    /// The factor or factors solved from the configuration's stated SCOPs.
    factors: Factors,
}

/// What one bracketed solve needs besides its rating function and target.
struct SolveContext<'a> {
    /// The machine the ratings simulate.
    heatpump: &'a HeatPump,
    /// The first words of a refusal that a stated rating cannot be met.
    refused: &'a str,
    /// How a refusal names the machine's COP law.
    machine: &'a str,
}

impl ScopCalibration {
    /// A calibration with one factor, held at every outlet temperature.
    fn one(factor: f64) -> Self {
        Self { factors: Factors::Single(factor) }
    }

    /// A calibration with the W35 and W55 factors at their anchors.
    fn pair(w35: f64, w55: f64) -> Self {
        Self { factors: Factors::Pair { w35, w55 } }
    }

    /// `ScopCalibration.of`: the factors that bring the machine's bin-method ratings to the stated SCOPs.
    ///
    /// # Errors
    /// A `ValueError` refusal when no factors in the search interval reach the stated SCOPs; a `RuntimeError`
    /// when a bracketed solve does not converge, as Python's `solve` raises it.
    pub fn of(
        heatpump: &HeatPump,
        scop_w35: Option<f64>,
        scop_w55: Option<f64>,
        machine: &str,
    ) -> Result<Self, Refusal> {
        let mut stated = Vec::new();
        if let Some(value) = scop_w35 {
            stated.push((ScopApplication::W35, value));
        }
        if let Some(value) = scop_w55 {
            stated.push((ScopApplication::W55, value));
        }
        if stated.is_empty() {
            return Ok(Self::default());
        }
        let ratings = stated
            .iter()
            .map(|(application, value)| format!("{} {}", application.wire(), py_float_repr(*value)))
            .collect::<Vec<_>>()
            .join(" and ");
        let plural = if stated.len() > 1 { "s" } else { "" };
        let refused = format!("the stated SCOP{plural} {ratings} cannot be met: ");
        let context = SolveContext { heatpump, refused: &refused, machine };
        if stated.len() == 1 {
            Self::one_stated(&context, stated[0].0, stated[0].1)
        } else {
            Self::two_stated(&context, stated[0].1, stated[1].1)
        }
    }

    /// One stated rating: the root of `rated(factor) = stated`, between the two factor bounds.
    fn one_stated(context: &SolveContext<'_>, application: ScopApplication, target: f64) -> Result<Self, Refusal> {
        let at_lowest = Self::single_rating(context.heatpump, application, MINIMUM_FACTOR)?;
        let at_highest = Self::single_rating(context.heatpump, application, MAXIMUM_FACTOR)?;
        if target <= at_lowest {
            let detail = Self::unreachable(context.machine, application, at_lowest, false, false, None);
            return Err(Refusal::value_error(format!("{}{}", context.refused, detail)));
        }
        if target >= at_highest {
            let detail = Self::unreachable(context.machine, application, at_highest, true, true, None);
            return Err(Refusal::value_error(format!("{}{}", context.refused, detail)));
        }
        let factor =
            Self::solve(|factor| Self::single_rating(context.heatpump, application, factor), target, TOLERANCE / 10.0)?;
        Ok(Self::one(factor))
    }

    /// Two stated ratings: solve W35's factor inside the W55 solve, then rate W55 with that pair.
    fn two_stated(context: &SolveContext<'_>, w35: f64, w55: f64) -> Result<Self, Refusal> {
        let heatpump = context.heatpump;
        let highest_w35 = Self::rated(heatpump, ScopApplication::W35, MAXIMUM_FACTOR, MAXIMUM_FACTOR)?;
        if w35 >= highest_w35 {
            let detail = Self::unreachable(context.machine, ScopApplication::W35, highest_w35, true, true, None);
            return Err(Refusal::value_error(format!("{}{}", context.refused, detail)));
        }
        let inner_tolerance = TOLERANCE / 1000.0;
        let first = Self::solve(
            |factor| Self::rated(heatpump, ScopApplication::W35, MAXIMUM_FACTOR, factor),
            w35,
            inner_tolerance,
        )?;
        let last = Self::solve(
            |factor| Self::rated(heatpump, ScopApplication::W35, MINIMUM_FACTOR, factor),
            w35,
            inner_tolerance,
        )?;
        let condition = format!("with W35 at {}, ", py_float_repr(w35));
        let lowest_w55 = Self::w55_rating(heatpump, first, w35)?;
        if w55 <= lowest_w55 {
            let (anchor, beyond) =
                if first <= MINIMUM_FACTOR { (ScopApplication::W55, false) } else { (ScopApplication::W35, true) };
            let detail =
                Self::unreachable(context.machine, ScopApplication::W55, lowest_w55, false, beyond, Some(anchor));
            return Err(Refusal::value_error(format!("{}{}{}", context.refused, condition, detail)));
        }
        let highest_w55 = Self::w55_rating(heatpump, last, w35)?;
        if w55 >= highest_w55 {
            let (anchor, beyond) =
                if last >= MAXIMUM_FACTOR { (ScopApplication::W55, true) } else { (ScopApplication::W35, false) };
            let detail =
                Self::unreachable(context.machine, ScopApplication::W55, highest_w55, true, beyond, Some(anchor));
            return Err(Refusal::value_error(format!("{}{}{}", context.refused, condition, detail)));
        }
        let factor_w55 = Self::solve(|factor| Self::w55_rating(heatpump, factor, w35), w55, TOLERANCE / 10.0)?;
        let factor_w35 = Self::w35_factor(heatpump, factor_w55, w35)?;
        Ok(Self::pair(factor_w35, factor_w55))
    }

    /// The rating of one application with one factor held everywhere.
    fn single_rating(heatpump: &HeatPump, application: ScopApplication, factor: f64) -> Result<f64, Refusal> {
        let calibration = Self::one(factor);
        StandardizedSeasonalCop::of(heatpump, application, Some(&calibration))
    }

    /// The rating of one application with both anchored factors set.
    fn rated(
        heatpump: &HeatPump,
        application: ScopApplication,
        factor_w35: f64,
        factor_w55: f64,
    ) -> Result<f64, Refusal> {
        let calibration = Self::pair(factor_w35, factor_w55);
        StandardizedSeasonalCop::of(heatpump, application, Some(&calibration))
    }

    /// For one W55 factor, the W35 factor that rates W35 exactly.
    fn w35_factor(heatpump: &HeatPump, factor_w55: f64, w35: f64) -> Result<f64, Refusal> {
        Self::solve(|factor| Self::rated(heatpump, ScopApplication::W35, factor, factor_w55), w35, TOLERANCE / 1000.0)
    }

    /// The W55 rating of a pair whose W35 factor holds the stated W35 rating.
    fn w55_rating(heatpump: &HeatPump, factor_w55: f64, w35: f64) -> Result<f64, Refusal> {
        let factor_w35 = Self::w35_factor(heatpump, factor_w55, w35)?;
        Self::rated(heatpump, ScopApplication::W55, factor_w35, factor_w55)
    }

    /// `ScopCalibration.unreachable`: the sentence that refuses one rating beyond what the fit reaches.
    fn unreachable(
        machine: &str,
        application: ScopApplication,
        limit: f64,
        above: bool,
        factor_above: bool,
        anchor: Option<ScopApplication>,
    ) -> String {
        let bound = if factor_above { format!("above {MAXIMUM_FACTOR}") } else { format!("below {MINIMUM_FACTOR}") };
        let where_at = match anchor {
            None => String::new(),
            Some(ScopApplication::W35) => {
                format!(" at the W35 anchor ({SCOP_ANCHOR_W35_IN_CELSIUS:.1} °C)")
            }
            Some(ScopApplication::W55) => {
                format!(" at the W55 anchor ({SCOP_ANCHOR_W55_IN_CELSIUS:.1} °C)")
            }
        };
        let direction = if above { "above" } else { "below" };
        let change = if above { "higher" } else { "lower" };
        let mut sentence = format!(
            "{machine} cannot rate {direction} {} {limit:.2}; a {change} {} rating would need a factor {bound}{where_at}",
            application.wire(),
            application.wire()
        );
        if above && factor_above && (anchor.is_none() || anchor == Some(application)) {
            sentence += ", and the back-up heater's share of the season, which no factor scales, caps it there";
        }
        sentence + "."
    }

    /// `ScopCalibration.solve`: the Illinois method on the factor's logarithm, with its bracket and tolerance.
    ///
    /// # Errors
    /// A `RuntimeError` refusal after `MAXIMUM_ITERATIONS` rounds without meeting the tolerance.
    pub fn solve<F>(rating: F, target: f64, tolerance: f64) -> Result<f64, Refusal>
    where
        F: Fn(f64) -> Result<f64, Refusal>,
    {
        let mut low = MINIMUM_FACTOR.ln();
        let mut high = MAXIMUM_FACTOR.ln();
        let mut miss_low = rating(MINIMUM_FACTOR)? - target;
        if miss_low >= 0.0 {
            return Ok(MINIMUM_FACTOR);
        }
        let mut miss_high = rating(MAXIMUM_FACTOR)? - target;
        if miss_high <= 0.0 {
            return Ok(MAXIMUM_FACTOR);
        }
        let mut moved = 0;
        #[allow(clippy::manual_range_contains)] // Python's `not low < point < high` lets a NaN point bisect.
        for _round in 0..MAXIMUM_ITERATIONS {
            let mut point = (low * miss_high - high * miss_low) / (miss_high - miss_low);
            if !(low < point && point < high) {
                point = (low + high) / 2.0;
            }
            let miss = rating(point.exp())? - target;
            if miss.abs() < tolerance {
                return Ok(point.exp());
            }
            if miss < 0.0 {
                low = point;
                miss_low = miss;
                if moved < 0 {
                    miss_high /= 2.0;
                }
                moved = -1;
            } else {
                high = point;
                miss_high = miss;
                if moved > 0 {
                    miss_low /= 2.0;
                }
                moved = 1;
            }
        }
        Err(Refusal::new(
            "RuntimeError",
            format!(
                "the SCOP calibration's solve for a rating of {} did not converge in {MAXIMUM_ITERATIONS} rounds \
                 (bracket {} to {}).",
                py_float_repr(target),
                py_float_repr(low.exp()),
                py_float_repr(high.exp())
            ),
        ))
    }

    /// The factor for one outlet temperature, degC: linear between the anchors, held outside.
    pub fn factor(&self, outlet_temperature: f64) -> f64 {
        match self.factors {
            Factors::Empty => 1.0,
            Factors::Single(factor) => factor,
            Factors::Pair { w35, w55 } => np_interp_two_points(
                outlet_temperature,
                SCOP_ANCHOR_W35_IN_CELSIUS,
                SCOP_ANCHOR_W55_IN_CELSIUS,
                w35,
                w55,
            ),
        }
    }

    /// The calibration applied to a machine's results for one call.
    pub fn apply(&self, results: &mut HplibResult, mode: i32) {
        if matches!(self.factors, Factors::Empty) || mode != 1 {
            return;
        }
        let factor = self.factor(results.outlet_temperature_in_celsius);
        results.electrical_power_in_watt /= factor;
        results.cop *= factor;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The two anchors are the heat-weighted mean outlets of the W35 and W55 lines, computed as Python does.
    #[test]
    fn the_anchors_are_the_heat_weighted_mean_outlets() {
        assert_eq!(StandardizedSeasonalCop::mean_outlet_temperature(ScopApplication::W35), SCOP_ANCHOR_W35_IN_CELSIUS);
        assert_eq!(StandardizedSeasonalCop::mean_outlet_temperature(ScopApplication::W55), SCOP_ANCHOR_W55_IN_CELSIUS);
    }

    /// An empty calibration leaves every result alone; one factor divides the electricity and scales the COP.
    #[test]
    fn a_calibration_applies_only_in_heating() {
        let mut results = HplibResult {
            outlet_temperature_in_celsius: 35.0,
            mass_flow_in_kg_per_second: 0.4,
            thermal_power_in_watt: 6000.0,
            electrical_power_in_watt: 2000.0,
            cop: 3.0,
            eer: 0.0,
        };
        ScopCalibration::default().apply(&mut results, 1);
        assert_eq!(results.cop, 3.0);
        let calibration = ScopCalibration::one(0.8);
        calibration.apply(&mut results, 1);
        assert_eq!(results.electrical_power_in_watt, 2500.0);
        assert_eq!(results.cop, 2.4000000000000004);
        calibration.apply(&mut results, 2);
        assert_eq!(results.cop, 2.4000000000000004);
    }

    /// A discontinuous rating whose miss never falls below the tolerance uses the iteration limit and refuses.
    #[test]
    fn a_solve_that_never_converges_raises_runtime_error() {
        let error = ScopCalibration::solve(|factor| Ok(if factor < 1.0 { 0.0 } else { 2.0 }), 1.0, TOLERANCE)
            .expect_err("the rating never comes within the tolerance");
        assert_eq!(error.class_name, "RuntimeError");
    }
}
