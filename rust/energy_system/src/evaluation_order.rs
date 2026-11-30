//! `hisim/evaluation_order.py`: the order of the positions within one kind of a pass, the L2 controllers and the
//! physics.
//!
//! The simulator evaluates a pass kind by kind. An L2 controller that reads another's signal gets it in the same
//! pass only if the other is evaluated first (`L2Order`); an L1 controller pairs what its device reports with the
//! answer of a store it reads only if the device is evaluated first (`PhysicsOrder`). Both rules build a graph of
//! ordering constraints and place their cycles the same way (`ConstraintGraph`).

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::Refusal;

use crate::component::Kind;

/// `EvaluationOrder`: the order a pass evaluates positions in, and the positions whose constraints form a cycle.
///
/// A position is a component's index in the order the components were added. The same type holds the order of all
/// components of a pass (`Simulator.evaluation_positions`) and the order of one kind alone.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EvaluationOrder {
    /// The positions the order covers, in the order a pass evaluates them.
    pub positions: Vec<usize>,
    /// Each group of physics positions whose constraints require one another first, in the order added.
    pub physics_cycles: Vec<Vec<usize>>,
    /// Each group of L2 controller positions that read one another in a cycle, in the order added.
    pub l2_cycles: Vec<Vec<usize>>,
}

/// `ConstraintGraph`: the order and the cycles of a graph of ordering constraints, shared by both kind rules.
///
/// A constraint graph gives, for every position, the positions that must be evaluated before it.
pub struct ConstraintGraph;

impl ConstraintGraph {
    /// `ConstraintGraph.cycles`: the strongly connected groups, each in the order added, ordered by first position.
    ///
    /// For example, `{0: {1}, 1: {0}, 2: {0}}` gives `((0, 1),)`.
    ///
    /// # Errors
    /// A `ValueError` refusal if a predecessor is not a position of the graph, where Python raises `KeyError`.
    pub fn cycles(predecessors: &BTreeMap<usize, BTreeSet<usize>>) -> Result<Vec<Vec<usize>>, Refusal> {
        let mut reachable: BTreeMap<usize, BTreeSet<usize>> = BTreeMap::new();
        for &start in predecessors.keys() {
            let mut seen = BTreeSet::new();
            let mut stack: Vec<usize> = predecessors_at(predecessors, start)?.iter().copied().collect();
            while let Some(position) = stack.pop() {
                if seen.insert(position) {
                    stack.extend(predecessors_at(predecessors, position)?.iter().copied());
                }
            }
            reachable.insert(start, seen);
        }
        let mut groups: BTreeSet<Vec<usize>> = BTreeSet::new();
        for (&start, seen) in &reachable {
            if !seen.contains(&start) {
                continue;
            }
            let mut group = BTreeSet::from([start]);
            for &other in seen {
                let others_reachable = reachable.get(&other).ok_or_else(|| missing_position(other))?;
                if others_reachable.contains(&start) {
                    group.insert(other);
                }
            }
            groups.insert(group.into_iter().collect());
        }
        Ok(groups.into_iter().collect())
    }

    /// `ConstraintGraph.ordered`: the positions that keep every constraint outside a cycle, and the cycles.
    ///
    /// Each cycle becomes one block and every other position a block of its own. The next block is the first one,
    /// by its tuple of positions, whose predecessors outside it have all been placed.
    ///
    /// # Errors
    /// A `ValueError` refusal if a predecessor is not a position of the graph, or if no block is ready, where
    /// Python raises `KeyError` or `ValueError` on `min` of an empty sequence.
    pub fn ordered(predecessors: &BTreeMap<usize, BTreeSet<usize>>) -> Result<(Vec<usize>, Vec<Vec<usize>>), Refusal> {
        let cycles = Self::cycles(predecessors)?;
        let mut block_of: BTreeMap<usize, Vec<usize>> =
            predecessors.keys().map(|&position| (position, vec![position])).collect();
        for group in &cycles {
            for &position in group {
                block_of.insert(position, group.clone());
            }
        }
        let blocks: BTreeSet<Vec<usize>> = block_of.values().cloned().collect();
        let mut waiting_for: BTreeMap<Vec<usize>, BTreeSet<Vec<usize>>> = BTreeMap::new();
        for block in &blocks {
            let mut waiting = BTreeSet::new();
            for &position in block {
                for &before in predecessors_at(predecessors, position)? {
                    waiting.insert(block_of.get(&before).ok_or_else(|| missing_position(before))?.clone());
                }
            }
            waiting.remove(block);
            waiting_for.insert(block.clone(), waiting);
        }
        let mut order = Vec::new();
        let mut placed: BTreeSet<Vec<usize>> = BTreeSet::new();
        while placed.len() < blocks.len() {
            let mut next: Option<Vec<usize>> = None;
            for block in &blocks {
                if placed.contains(block) {
                    continue;
                }
                let waiting = waiting_for.get(block).ok_or_else(|| missing_block(block))?;
                if waiting.is_subset(&placed) {
                    next = Some(block.clone());
                    break;
                }
            }
            let block = next.ok_or_else(|| {
                Refusal::value_error("The ordering constraints leave no block whose predecessors have all been placed.")
            })?;
            placed.insert(block.clone());
            order.extend(block);
        }
        Ok((order, cycles))
    }
}

/// `PhysicsOrder`: every device an L1 controller commands goes before the other physics the controller reads.
pub struct PhysicsOrder;

impl PhysicsOrder {
    /// `PhysicsOrder.predecessors`: for every physics position, the devices that must come before it.
    ///
    /// A controller commands a physics component when one of its outputs feeds that component's inputs, and reads
    /// a physics component when that component's outputs feed one of its inputs.
    ///
    /// # Errors
    /// A `ValueError` refusal if `kinds` and `sources` differ in length, or a source set is missing.
    pub fn predecessors(
        kinds: &[Kind],
        sources: &[BTreeSet<usize>],
    ) -> Result<BTreeMap<usize, BTreeSet<usize>>, Refusal> {
        check_lengths(kinds.len(), sources.len())?;
        let physics: Vec<usize> = kinds
            .iter()
            .enumerate()
            .filter(|&(_, kind)| *kind == Kind::PhysicsComponent)
            .map(|(position, _)| position)
            .collect();
        let mut before: BTreeMap<usize, BTreeSet<usize>> =
            physics.iter().map(|&position| (position, BTreeSet::new())).collect();
        for (controller, &kind) in kinds.iter().enumerate() {
            if kind != Kind::L1ControllerComponent {
                continue;
            }
            let mut devices = BTreeSet::new();
            for &position in &physics {
                if sources_at(sources, position)?.contains(&controller) {
                    devices.insert(position);
                }
            }
            let mut read = BTreeSet::new();
            for &position in sources_at(sources, controller)? {
                if before.contains_key(&position) && !devices.contains(&position) {
                    read.insert(position);
                }
            }
            for store in read {
                let store_devices = before.get_mut(&store).ok_or_else(|| missing_position(store))?;
                store_devices.extend(devices.iter().copied());
            }
        }
        Ok(before)
    }

    /// `PhysicsOrder.ordered`: the physics positions in the order the rule gives, and the groups that form a cycle.
    ///
    /// # Errors
    /// A `ValueError` refusal if `kinds` and `sources` differ in length, or the graph cannot be ordered.
    pub fn ordered(kinds: &[Kind], sources: &[BTreeSet<usize>]) -> Result<EvaluationOrder, Refusal> {
        let (positions, cycles) = ConstraintGraph::ordered(&Self::predecessors(kinds, sources)?)?;
        Ok(EvaluationOrder { positions, physics_cycles: cycles, l2_cycles: Vec::new() })
    }
}

/// `L2Order`: every L2 controller comes after the L2 controllers it reads.
pub struct L2Order;

impl L2Order {
    /// `L2Order.ordered`: the L2 positions reordered by their reads, with the groups that read one another in a
    /// cycle as `l2_cycles`.
    ///
    /// Controllers that read one another in a cycle are placed as one block, as the physics rule places its cycles.
    ///
    /// # Errors
    /// A `ValueError` refusal if `kinds` and `sources` differ in length, or the graph cannot be ordered.
    pub fn ordered(kinds: &[Kind], sources: &[BTreeSet<usize>]) -> Result<EvaluationOrder, Refusal> {
        check_lengths(kinds.len(), sources.len())?;
        let l2_positions: BTreeSet<usize> = kinds
            .iter()
            .enumerate()
            .filter(|&(_, kind)| *kind == Kind::L2ControllerComponent)
            .map(|(position, _)| position)
            .collect();
        let mut predecessors = BTreeMap::new();
        for &position in &l2_positions {
            let before: BTreeSet<usize> = sources_at(sources, position)?
                .iter()
                .copied()
                .filter(|&source| l2_positions.contains(&source) && source != position)
                .collect();
            predecessors.insert(position, before);
        }
        let (positions, cycles) = ConstraintGraph::ordered(&predecessors)?;
        Ok(EvaluationOrder { positions, physics_cycles: Vec::new(), l2_cycles: cycles })
    }
}

/// `PhysicsOrder` and `L2Order`'s check that every component has its sources, with Python's message.
fn check_lengths(kinds: usize, sources: usize) -> Result<(), Refusal> {
    if kinds != sources {
        return Err(Refusal::value_error(format!(
            "Every component needs its sources: {kinds} kinds, but {sources} source sets."
        )));
    }
    Ok(())
}

/// `sources[position]` of Python, with a refusal where Python raises `IndexError`.
fn sources_at(sources: &[BTreeSet<usize>], position: usize) -> Result<&BTreeSet<usize>, Refusal> {
    sources.get(position).ok_or_else(|| {
        Refusal::value_error(format!("Every component needs its sources: component {position} has none."))
    })
}

/// `predecessors[position]` of Python, with a refusal where Python raises `KeyError`.
fn predecessors_at(
    predecessors: &BTreeMap<usize, BTreeSet<usize>>,
    position: usize,
) -> Result<&BTreeSet<usize>, Refusal> {
    predecessors.get(&position).ok_or_else(|| missing_position(position))
}

/// The refusal for a constraint graph that names a position it does not hold.
fn missing_position(position: usize) -> Refusal {
    Refusal::value_error(format!("The ordering constraints name position {position}, which the graph does not hold."))
}

/// The refusal for a block with no recorded predecessors.
fn missing_block(block: &[usize]) -> Refusal {
    Refusal::value_error(format!("The ordering constraints have no predecessors recorded for the block {block:?}."))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A graph of positions, from the Python examples' dictionaries of predecessors.
    fn graph(predecessors: &[(usize, &[usize])]) -> BTreeMap<usize, BTreeSet<usize>> {
        predecessors.iter().map(|&(position, before)| (position, before.iter().copied().collect())).collect()
    }

    /// The `ConstraintGraph.cycles` docstring example: 0 and 1 require one another, 2 only waits for 0.
    #[test]
    fn cycles_are_the_groups_that_reach_one_another() {
        let predecessors = graph(&[(0, &[1]), (1, &[0]), (2, &[0])]);
        assert_eq!(ConstraintGraph::cycles(&predecessors), Ok(vec![vec![0, 1]]));
    }

    /// The `ConstraintGraph.ordered` docstring example: 0 waits for 1, and 1 and 2 for each other.
    #[test]
    fn a_block_goes_where_its_first_member_would_go() {
        let predecessors = graph(&[(0, &[1]), (1, &[2]), (2, &[1])]);
        assert_eq!(ConstraintGraph::ordered(&predecessors), Ok((vec![1, 2, 0], vec![vec![1, 2]])));
    }

    /// The `PhysicsOrder.predecessors` docstring example: a tank waits for the boiler its controller commands.
    #[test]
    fn the_devices_of_a_controller_precede_the_store_it_reads() {
        let kinds = [Kind::PhysicsComponent, Kind::PhysicsComponent, Kind::L1ControllerComponent];
        let sources = [BTreeSet::new(), BTreeSet::from([2]), BTreeSet::from([0])];
        assert_eq!(
            PhysicsOrder::predecessors(&kinds, &sources),
            Ok(BTreeMap::from([(0, BTreeSet::from([1])), (1, BTreeSet::new())]))
        );
    }

    /// The `PhysicsOrder.ordered` docstring example: a controller reads the tank and commands the boiler.
    #[test]
    fn the_physics_order_places_the_commanded_device_first() {
        let kinds = [Kind::PhysicsComponent, Kind::L1ControllerComponent, Kind::PhysicsComponent];
        let sources = [BTreeSet::new(), BTreeSet::from([0]), BTreeSet::from([1])];
        let order = PhysicsOrder::ordered(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![2, 0]);
        assert!(order.physics_cycles.is_empty());
        assert!(order.l2_cycles.is_empty());
    }

    /// The `L2Order.ordered` docstring example: 3 reads 7, so 7 is evaluated first.
    #[test]
    fn an_l2_controller_follows_the_one_it_reads() {
        let mut kinds = [Kind::DataSourceComponent; 8];
        kinds[3] = Kind::L2ControllerComponent;
        kinds[7] = Kind::L2ControllerComponent;
        let mut sources = vec![BTreeSet::new(); 8];
        sources[3] = BTreeSet::from([7]);
        let order = L2Order::ordered(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![7, 3]);
        assert!(order.l2_cycles.is_empty());
    }

    /// The `L2Order.ordered` docstring example: two controllers reading each other keep their order and form a cycle.
    #[test]
    fn two_l2_controllers_reading_each_other_stay_one_block() {
        let mut kinds = [Kind::DataSourceComponent; 8];
        kinds[3] = Kind::L2ControllerComponent;
        kinds[7] = Kind::L2ControllerComponent;
        let mut sources = vec![BTreeSet::new(); 8];
        sources[3] = BTreeSet::from([7]);
        sources[7] = BTreeSet::from([3]);
        let order = L2Order::ordered(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![3, 7]);
        assert_eq!(order.l2_cycles, vec![vec![3, 7]]);
    }

    /// The `L2Order.ordered` docstring example: 0 reads 1, and 1 and 2 read each other.
    #[test]
    fn an_l2_controller_reading_into_a_cycle_follows_the_whole_cycle() {
        let kinds = [Kind::L2ControllerComponent; 3];
        let sources = [BTreeSet::from([1]), BTreeSet::from([2]), BTreeSet::from([1])];
        let order = L2Order::ordered(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![1, 2, 0]);
        assert_eq!(order.l2_cycles, vec![vec![1, 2]]);
    }

    /// A component that reads itself orders nothing: Python removes a position listed as its own predecessor.
    #[test]
    fn a_position_reading_itself_has_no_predecessor() {
        let kinds = [Kind::L2ControllerComponent];
        let sources = [BTreeSet::from([0])];
        let order = L2Order::ordered(&kinds, &sources).expect("an order");
        assert_eq!(order.positions, vec![0]);
        assert!(order.l2_cycles.is_empty());
    }

    /// A length mismatch is refused with Python's message, not an index error in the middle of the graph.
    #[test]
    fn kinds_and_sources_of_different_lengths_are_refused() {
        let refusal = PhysicsOrder::predecessors(&[Kind::PhysicsComponent], &[]).expect_err("mismatch");
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(refusal.message, "Every component needs its sources: 1 kinds, but 0 source sets.");
    }
}
