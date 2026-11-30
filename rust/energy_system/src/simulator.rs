//! The parts of `hisim/simulator.py` the loop plan reads: the order of kinds, `evaluation_positions`,
//! `evaluation_order_of` and the loop's limits.
//!
//! A pass evaluates the kinds in `EVALUATION_ORDER_OF_KINDS`. Within the L2 and the physics kind the order follows
//! from the wiring (`hisim/evaluation_order.py`); every other kind keeps the order the components were added in.

use std::collections::BTreeSet;

use hisim_component::Refusal;

use crate::component::Kind;
use crate::evaluation_order::{EvaluationOrder, L2Order, PhysicsOrder};

/// `Simulator.MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH`: the passes a 60 s step may take, and the smallest limit.
pub const MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH: i64 = 100;

/// `Simulator.FORCED_CONVERGENCE_AFTER_PASSES`: the pass counter above which every later pass is forced.
pub const FORCED_CONVERGENCE_AFTER_PASSES: i64 = 10;

/// The seconds in the minute `Simulator.maximum_passes_for_step_length` divides the step length by.
const SECONDS_IN_A_MINUTE: f64 = 60.0;

/// `Simulator.EVALUATION_ORDER_OF_KINDS`: data sources, the two controller levels, the devices and the meters.
pub const EVALUATION_ORDER_OF_KINDS: [Kind; 5] = [
    Kind::DataSourceComponent,
    Kind::L2ControllerComponent,
    Kind::L1ControllerComponent,
    Kind::PhysicsComponent,
    Kind::MeterComponent,
];

/// `Simulator.maximum_passes_for_step_length`: 100 passes per 60 s of step length, rounded up, never fewer than 100.
///
/// Python computes `math.ceil(100 * seconds_per_timestep / 60)` and takes `max(100, ...)`; the division is Python's
/// true division, so the product becomes a float before the ceiling is taken.
///
/// # Errors
/// A `ValueError` refusal if the step length overflows the integer or the float the ceiling is taken of, where
/// Python raises `OverflowError`.
pub fn maximum_passes_for_step_length(seconds_per_timestep: i64) -> Result<i64, Refusal> {
    let scaled = i128::from(seconds_per_timestep)
        .checked_mul(i128::from(MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH))
        .ok_or_else(|| overflow(seconds_per_timestep))?;
    let passes_for_step_length = (scaled as f64 / SECONDS_IN_A_MINUTE).ceil();
    if !passes_for_step_length.is_finite() {
        return Err(overflow(seconds_per_timestep));
    }
    let passes = i128::from(MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH).max(passes_for_step_length as i128);
    i64::try_from(passes).map_err(|_| overflow(seconds_per_timestep))
}

/// `Simulator.evaluation_positions`: the positions of all components in the order a pass evaluates them.
///
/// The positions are sorted stably by the rank of their kind, then the L2 positions are replaced, in order, by
/// `L2Order.ordered`'s and the physics positions by `PhysicsOrder.ordered`'s.
///
/// # Errors
/// A `ValueError` refusal if a kind is unknown, `kinds` and `sources` disagree, or a graph cannot be ordered.
pub fn evaluation_positions(kinds: &[Kind], sources: &[BTreeSet<usize>]) -> Result<EvaluationOrder, Refusal> {
    let mut by_kind: Vec<usize> = (0..kinds.len()).collect();
    by_kind.sort_by_key(|&position| rank_of_kind(kinds[position]));
    let EvaluationOrder { positions: ordered_l2, l2_cycles, .. } = L2Order::ordered(kinds, sources)?;
    let EvaluationOrder { positions: reordered_physics, physics_cycles, .. } = PhysicsOrder::ordered(kinds, sources)?;
    let mut l2 = ordered_l2.into_iter();
    let mut physics = reordered_physics.into_iter();
    let mut positions = Vec::with_capacity(kinds.len());
    for position in by_kind {
        match kinds[position] {
            Kind::L2ControllerComponent => positions.push(l2.next().ok_or_else(|| missing_reordered_position("L2"))?),
            Kind::PhysicsComponent => {
                positions.push(physics.next().ok_or_else(|| missing_reordered_position("physics"))?)
            }
            _ => positions.push(position),
        }
    }
    Ok(EvaluationOrder { positions, physics_cycles, l2_cycles })
}

/// `Simulator.evaluation_order_of`: the order from the kinds and the positions of the components whose outputs each
/// component's inputs read. An unconnected input adds no ordering constraint.
///
/// # Errors
/// A `ValueError` refusal if a kind is unknown, `kinds` and `sources` disagree, or a graph cannot be ordered.
pub fn evaluation_order_of(kinds: &[Kind], sources: &[BTreeSet<usize>]) -> Result<EvaluationOrder, Refusal> {
    evaluation_positions(kinds, sources)
}

/// `rank_of_kind` of `Simulator.evaluation_positions`: a kind's rank in `EVALUATION_ORDER_OF_KINDS`.
fn rank_of_kind(kind: Kind) -> usize {
    match kind {
        Kind::DataSourceComponent => 0,
        Kind::L2ControllerComponent => 1,
        Kind::L1ControllerComponent => 2,
        Kind::PhysicsComponent => 3,
        Kind::MeterComponent => 4,
    }
}

/// The refusal for a step length whose pass limit exceeds what the plan can hold.
fn overflow(seconds_per_timestep: i64) -> Refusal {
    Refusal::value_error(format!(
        "The pass limit of a {seconds_per_timestep} s step overflows the plan's integer range."
    ))
}

/// The refusal for a reordered kind with fewer positions than the kind holds.
fn missing_reordered_position(kind: &str) -> Refusal {
    Refusal::value_error(format!("The reordered {kind} positions cover fewer components than the {kind} kind holds."))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `Simulator.maximum_passes_for_step_length`'s docstring examples and the harness's step lengths.
    #[test]
    fn the_pass_limit_is_the_ceiling_of_the_step_length_and_at_least_100() {
        for (seconds, expected) in [
            (1, 100),
            (59, 100),
            (60, 100),
            (61, 102),
            (119, 199),
            (120, 200),
            (600, 1000),
            (900, 1500),
            (3600, 6000),
            (86400, 144000),
            (0, 100),
            (-60, 100),
        ] {
            assert_eq!(maximum_passes_for_step_length(seconds), Ok(expected), "{seconds} s");
        }
    }

    /// `Simulator.evaluation_positions`'s docstring example: kinds without wiring keep their order within a kind.
    #[test]
    fn kinds_are_evaluated_in_their_order_of_kinds() {
        let kinds =
            [Kind::PhysicsComponent, Kind::L1ControllerComponent, Kind::DataSourceComponent, Kind::PhysicsComponent];
        let sources = vec![BTreeSet::new(); kinds.len()];
        let order = evaluation_positions(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![2, 1, 0, 3]);
    }

    /// `Simulator.evaluation_positions`'s docstring example: a commanded device goes before the store its controller reads.
    #[test]
    fn a_commanded_device_is_evaluated_before_the_read_store() {
        let kinds =
            [Kind::PhysicsComponent, Kind::L1ControllerComponent, Kind::DataSourceComponent, Kind::PhysicsComponent];
        let sources = [BTreeSet::new(), BTreeSet::from([0]), BTreeSet::new(), BTreeSet::from([1])];
        let order = evaluation_positions(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![2, 1, 3, 0]);
    }

    /// `Simulator.evaluation_positions`'s docstring example: two L2 controllers, the first reading the second.
    #[test]
    fn the_l2_positions_are_replaced_by_their_reordered_positions() {
        let kinds = [Kind::L2ControllerComponent, Kind::L2ControllerComponent];
        let sources = [BTreeSet::from([1]), BTreeSet::new()];
        let order = evaluation_positions(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![1, 0]);
        assert!(order.physics_cycles.is_empty());
        assert!(order.l2_cycles.is_empty());
    }
}
