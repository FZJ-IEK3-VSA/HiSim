//! `HotWaterPriorityTimer` and `HotWaterPriorityLimit.decide` of
//! `hisim/components/dual_circuit_system.py`, the hot-water priority limit the DHW controller calls.
//!
//! The other classes of that Python module belong to other components and are not mirrored here. The timer is a
//! frozen dataclass nested in the controller's state record, so its three fields appear in the snapshot under
//! `hot_water_priority_timer.`. `decide` holds no state between calls: it takes the timer at the start of a step and
//! returns whether the charge runs in this step plus the timer at the step's end.

use hisim_twin::numbers::py_max;

hisim_twin::state_record! {
    /// `HotWaterPriorityTimer`: where a hot-water charge stands against its maximum priority time, in s.
    pub struct HotWaterPriorityTimer {
        /// How long the charge has had priority since it started or resumed, in s.
        charge_time_in_seconds: f64,
        /// How much of the space-heating interval after an interruption is left, in s.
        space_heating_interval_left_in_seconds: f64,
        /// Whether a charge waits for its interval to end.
        charge_interrupted: bool,
    }
}

// Python's frozen dataclass is replaced, never changed in place: a decision copies the timer it is given.
impl Copy for HotWaterPriorityTimer {}

impl HotWaterPriorityTimer {
    /// `HotWaterPriorityTimer()`: the idle timer of a controller with no charge running.
    pub fn idle() -> Self {
        Self { charge_time_in_seconds: 0.0, space_heating_interval_left_in_seconds: 0.0, charge_interrupted: false }
    }
}

/// The keyword-only values of `HotWaterPriorityLimit.decide`.
#[derive(Debug, Clone, Copy)]
pub struct PriorityLimitRequest {
    /// The timer at the start of the step.
    pub timer: HotWaterPriorityTimer,
    /// Whether the controller's own charge rule asks for a charge in this step.
    pub charge_requested: bool,
    /// Whether the space-heating circuit asks for heat in this step.
    pub space_heating_requested: bool,
    /// How long a charge has priority before it is interrupted, in s; 0 switches the limit off.
    pub maximum_priority_time_in_seconds: f64,
    /// How long space heating has the heat pump after an interruption, in s.
    pub space_heating_interval_in_seconds: f64,
    /// The step length, in s.
    pub seconds_per_timestep: f64,
}

/// `HotWaterPriorityLimit`: the maximum time a hot-water charge has priority over space heating.
pub struct HotWaterPriorityLimit;

impl HotWaterPriorityLimit {
    /// Return whether the charge runs in this step, and the timer at the step's end.
    ///
    /// The first rule that applies wins: a limit switched off or no charge requested gives the requested decision and
    /// the idle timer; space heating asking while an interval runs or the charge has had its maximum time gives no
    /// charge and the interval less one step; otherwise the charge runs and its priority time grows by one step.
    pub fn decide(request: &PriorityLimitRequest) -> (bool, HotWaterPriorityTimer) {
        let timer = request.timer;
        if request.maximum_priority_time_in_seconds <= 0.0 || !request.charge_requested {
            return (request.charge_requested, HotWaterPriorityTimer::idle());
        }
        if request.space_heating_requested
            && (timer.space_heating_interval_left_in_seconds > 0.0
                || timer.charge_time_in_seconds >= request.maximum_priority_time_in_seconds)
        {
            let interval_left_in_seconds = if timer.space_heating_interval_left_in_seconds > 0.0 {
                timer.space_heating_interval_left_in_seconds
            } else {
                request.space_heating_interval_in_seconds
            };
            return (
                false,
                HotWaterPriorityTimer {
                    charge_time_in_seconds: 0.0,
                    space_heating_interval_left_in_seconds: py_max(
                        interval_left_in_seconds - request.seconds_per_timestep,
                        0.0,
                    ),
                    charge_interrupted: true,
                },
            );
        }
        (
            true,
            HotWaterPriorityTimer {
                charge_time_in_seconds: timer.charge_time_in_seconds + request.seconds_per_timestep,
                space_heating_interval_left_in_seconds: 0.0,
                charge_interrupted: false,
            },
        )
    }
}

#[cfg(test)]
mod tests {
    use hisim_twin::StateRecord;

    use super::*;

    /// The timer of a charge that has had priority for 900 s and an interval that ran for one step.
    fn running_timer() -> HotWaterPriorityTimer {
        HotWaterPriorityTimer {
            charge_time_in_seconds: 900.0,
            space_heating_interval_left_in_seconds: 600.0,
            charge_interrupted: false,
        }
    }

    fn request(
        timer: HotWaterPriorityTimer,
        charge_requested: bool,
        space_heating_requested: bool,
    ) -> PriorityLimitRequest {
        PriorityLimitRequest {
            timer,
            charge_requested,
            space_heating_requested,
            maximum_priority_time_in_seconds: 900.0,
            space_heating_interval_in_seconds: 900.0,
            seconds_per_timestep: 900.0,
        }
    }

    /// A limit switched off, even with a maximum time below zero, leaves the charge its absolute priority.
    #[test]
    fn a_non_positive_maximum_time_switches_the_limit_off() {
        let mut request = request(running_timer(), true, true);
        request.maximum_priority_time_in_seconds = 0.0;
        let (charges, timer) = HotWaterPriorityLimit::decide(&request);
        assert!(charges);
        assert_eq!(timer, HotWaterPriorityTimer::idle());
        request.maximum_priority_time_in_seconds = -1.0;
        assert!(HotWaterPriorityLimit::decide(&request).0);
    }

    /// Without a charge request the priority timer is idle, even while space heating asks for heat.
    #[test]
    fn no_charge_requested_resets_the_timer() {
        let (charges, timer) = HotWaterPriorityLimit::decide(&request(running_timer(), false, true));
        assert!(!charges);
        assert_eq!(timer, HotWaterPriorityTimer::idle());
    }

    /// A running space-heating interval yields the step and counts down; Python's max floors the interval at zero.
    #[test]
    fn an_interval_running_while_space_heating_asks_interrupts_the_charge() {
        let mut request = request(running_timer(), true, true);
        request.timer.charge_time_in_seconds = 0.0;
        let (charges, timer) = HotWaterPriorityLimit::decide(&request);
        assert!(!charges);
        assert_eq!(
            timer,
            HotWaterPriorityTimer {
                charge_time_in_seconds: 0.0,
                space_heating_interval_left_in_seconds: 0.0,
                charge_interrupted: true,
            }
        );
        request.timer.space_heating_interval_left_in_seconds = 1800.0;
        let (_, timer) = HotWaterPriorityLimit::decide(&request);
        assert_eq!(timer.space_heating_interval_left_in_seconds, 900.0);
    }

    /// A charge that has had its maximum time while space heating asks starts a fresh interval.
    #[test]
    fn maximum_priority_time_starts_a_fresh_interval() {
        let mut request = request(running_timer(), true, true);
        request.timer.space_heating_interval_left_in_seconds = 0.0;
        let (charges, timer) = HotWaterPriorityLimit::decide(&request);
        assert!(!charges);
        assert_eq!(
            timer,
            HotWaterPriorityTimer {
                charge_time_in_seconds: 0.0,
                space_heating_interval_left_in_seconds: 0.0,
                charge_interrupted: true,
            }
        );
        request.seconds_per_timestep = 60.0;
        let (_, timer) = HotWaterPriorityLimit::decide(&request);
        assert_eq!(timer.space_heating_interval_left_in_seconds, 840.0);
    }

    /// Without space heating an interval ends early, and a charge runs on with its priority time growing.
    #[test]
    fn otherwise_the_charge_runs_and_the_timer_grows() {
        let mut request = request(running_timer(), true, false);
        let (charges, timer) = HotWaterPriorityLimit::decide(&request);
        assert!(charges);
        assert_eq!(
            timer,
            HotWaterPriorityTimer {
                charge_time_in_seconds: 1800.0,
                space_heating_interval_left_in_seconds: 0.0,
                charge_interrupted: false,
            }
        );
        request.space_heating_requested = true;
        request.timer.charge_time_in_seconds = 0.0;
        request.timer.space_heating_interval_left_in_seconds = 0.0;
        let (charges, timer) = HotWaterPriorityLimit::decide(&request);
        assert!(charges);
        assert_eq!(timer.charge_time_in_seconds, 900.0);
        assert!(!timer.charge_interrupted);
    }

    /// The timer's three fields appear under the nested snapshot paths Python's walk gives them.
    #[test]
    fn the_timer_fields_keep_their_snapshot_paths_and_kinds() {
        let mut entries = Vec::new();
        running_timer().push_entries("state_at_step_start.hot_water_priority_timer.", &mut entries);
        assert_eq!(entries.len(), 3);
        assert_eq!(entries[0].0, "state_at_step_start.hot_water_priority_timer.charge_time_in_seconds");
        assert_eq!(entries[2].0, "state_at_step_start.hot_water_priority_timer.charge_interrupted");
    }
}
