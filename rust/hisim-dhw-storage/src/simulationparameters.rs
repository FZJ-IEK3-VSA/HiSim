//! The part of `hisim/simulationparameters.py` a whole hot-water tank needs when it is built: the check of the run's
//! step length.
//!
//! `hisim_twin::SimulationParameters` is the record of the run's parameters the hand-over carries; it does not
//! validate them. Python's `SimulationParameters.validated_window` refuses a step length that is not a positive,
//! finite number before the component is constructed, so the constructor makes that one check here. The other
//! window rules (midnight, whole days, one calendar year, a step length that divides a day) belong to the run, not
//! to the tank, and the shared record already carries the window as text.

use hisim_twin::Refusal;

/// `SimulationParameters.validated_window`: return the run's step length as a float, in s, refusing a
/// non-positive one.
///
/// `simulation_parameters_of` writes the step length as an integer, so the non-finite case of Python's check
/// cannot arise from a hand-over; the check keeps Python's spelling of the condition.
///
/// # Errors
/// A `SimulationWindowError` refusal with the step length Python's message names.
pub fn validated_seconds_per_timestep(seconds_per_timestep: i64) -> Result<f64, Refusal> {
    let seconds = seconds_per_timestep as f64;
    if !(seconds.is_finite() && seconds > 0.0) {
        return Err(Refusal::new(
            "SimulationWindowError",
            format!("seconds_per_timestep must be a positive number of seconds, not {seconds_per_timestep}."),
        ));
    }
    Ok(seconds)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A zero or negative step would make the tank's node step divide by zero; Python refuses it before the build.
    #[test]
    fn a_non_positive_step_length_is_refused_with_simulation_window_error() {
        for seconds in [0, -60] {
            let error = validated_seconds_per_timestep(seconds).expect_err("not positive");
            assert_eq!(error.class_name, "SimulationWindowError");
            assert_eq!(
                error.message,
                format!("seconds_per_timestep must be a positive number of seconds, not {seconds}.")
            );
        }
        assert_eq!(validated_seconds_per_timestep(900).expect("a step length"), 900.0);
        assert_eq!(validated_seconds_per_timestep(60).expect("a step length"), 60.0);
    }
}
