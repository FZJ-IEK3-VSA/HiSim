//! `hisim/simulation_day.py`: the one exact number of timesteps in a day, which the daily average uses as its block
//! width.

use hisim_component::Refusal;

/// The length of a day of a run, in seconds (`SimulationDay.SECONDS_PER_DAY`).
pub const SECONDS_PER_DAY: i64 = 86_400;

/// `SimulationDay.timesteps_per_day`: the number of whole timesteps of this length in a day.
///
/// # Errors
/// A `ValueError` if the step does not divide a day, as `SimulationDay.divides_a_day` refuses it.
pub fn timesteps_per_day(seconds_per_timestep: i64) -> Result<usize, Refusal> {
    if seconds_per_timestep <= 0 || SECONDS_PER_DAY % seconds_per_timestep != 0 {
        return Err(Refusal::value_error(format!(
            "A timestep of {seconds_per_timestep} s does not divide the {SECONDS_PER_DAY} s of a day, so a day of the \
             run is not a whole number of timesteps; use a step length that divides {SECONDS_PER_DAY} s."
        )));
    }
    Ok((SECONDS_PER_DAY / seconds_per_timestep) as usize)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The number of steps in a day is the day's seconds over the step's, at every resolution the producer serves.
    #[test]
    fn a_day_is_a_whole_number_of_timesteps() {
        assert_eq!(timesteps_per_day(60).expect("a whole number"), 1440);
        assert_eq!(timesteps_per_day(600).expect("a whole number"), 144);
        assert_eq!(timesteps_per_day(900).expect("a whole number"), 96);
        assert_eq!(timesteps_per_day(3600).expect("a whole number"), 24);
        assert_eq!(timesteps_per_day(SECONDS_PER_DAY).expect("a whole number"), 1);
    }

    /// A step that leaves a remainder, a step longer than a day and a non-positive step are refused as
    /// ValueError naming the step, so a caller can correct its run's resolution rather than guess.
    #[test]
    fn a_step_that_does_not_divide_a_day_is_refused() {
        for step in [0, -60, 7, 57_600, 2 * SECONDS_PER_DAY] {
            let refusal = timesteps_per_day(step).expect_err("a refusal");
            assert_eq!(refusal.class_name, "ValueError", "step {step}: {refusal}");
            assert!(refusal.message.contains(&format!("{step} s")), "step {step}: {refusal}");
        }
    }
}
