//! Unit tests of the loop with fake callbacks, hooks and a native twin.
//!
//! The fakes log every call, with float values recorded as their bits, so the tests can pin the warm start, the
//! save and evaluation orders, the gathered slots, NaN and -0.0, forced convergence, the pass limit, an error in
//! the middle of a pass and a twin's unset outputs.

use std::cell::RefCell;
use std::fmt;
use std::mem::size_of;
use std::rc::Rc;

use hisim_component::{Component, Handover, OutputPort, Outputs, Refusal, StateValue, Step};
use hisim_postprocessing::ComponentKpis;
use serde_json::{json, Value};

use crate::native::{NativeComponent, TwinObject};
use crate::plan::{parse_plan, ComponentPlan, LoopPlan};
use crate::{CallbackComponent, Loop, LoopError, LoopHooks, LoopOutput, Progress, TwinRegistry};

/// A value the callbacks' own stores start with, so an ungathered slot is visible in a log.
const SENTINEL: f64 = 99.0;

/// The shared log of one test's calls.
type Log = Rc<RefCell<Vec<Event>>>;

/// One call of a fake component or hook; floats are their bits, so NaN and -0.0 compare exactly.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Event {
    /// A `save_state` call.
    Save(&'static str),
    /// A `restore_state` call.
    Restore(&'static str),
    /// A `simulate` call, with the gathered and the whole own value store.
    Simulate {
        /// The component's name.
        name: &'static str,
        /// The time step of the call.
        timestep: i64,
        /// Whether convergence was forced in this pass.
        force_convergence: bool,
        /// The values of the gathered slots, in ascending slot order.
        seen: Vec<u64>,
        /// Every value of the callback's own store.
        own: Vec<u64>,
    },
    /// The pass-limit hook, with copies of the current and previous values.
    PassLimit {
        /// The time step of the call.
        timestep: i64,
        /// The current values.
        current: Vec<u64>,
        /// The previous values.
        previous: Vec<u64>,
    },
    /// The doublecheck hook, with a copy of the converged row.
    Doublecheck {
        /// The time step of the call.
        timestep: i64,
        /// The converged row.
        row: Vec<u64>,
    },
    /// A progress message.
    Progress(Progress),
}

impl Event {
    /// A short label for a call-order assertion.
    fn label(&self) -> String {
        match self {
            Self::Save(name) => format!("save:{name}"),
            Self::Restore(name) => format!("restore:{name}"),
            Self::Simulate { name, .. } => format!("simulate:{name}"),
            Self::PassLimit { .. } => "pass_limit".to_string(),
            Self::Doublecheck { .. } => "doublecheck".to_string(),
            Self::Progress(_) => "progress".to_string(),
        }
    }
}

/// The error a fake callback or hook raises.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum FakeError {
    /// A component or hook was told to fail.
    Failure,
}

impl fmt::Display for FakeError {
    /// Name the fake failure.
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("the fake component failed")
    }
}

/// What a fake component writes to its output slots.
enum Behaviour {
    /// One fixed value per output slot, kept bit for bit.
    Fixed(Vec<f64>),
    /// Alternate until the loop forces convergence, then hold one value.
    Forced,
    /// Alternate for ever, so the pass limit is reached.
    Never,
    /// Raise at the given simulate call, after logging the call.
    FailAt(usize),
}

/// A callback with its own value store, a behaviour and a shared call log.
struct FakeComponent {
    /// The component's name in the log.
    name: &'static str,
    /// The slots the loop writes before a call.
    gathered: Vec<usize>,
    /// The slots the loop reads after a call.
    output_slots: Vec<usize>,
    /// The callback's own value store, with sentinels in slots it never gathers.
    own_values: Vec<f64>,
    /// The shared log.
    log: Log,
    /// The values this component writes.
    behaviour: Behaviour,
    /// The sign of the next alternating value.
    flip: f64,
    /// How many times `simulate` was called.
    calls: usize,
}

impl FakeComponent {
    /// Build a fake for one component of a plan.
    fn new(
        name: &'static str,
        component: &ComponentPlan,
        number_of_values: usize,
        behaviour: Behaviour,
        log: Log,
    ) -> Self {
        Self {
            name,
            gathered: component.gathered_slots(),
            output_slots: component.output_slots.clone(),
            own_values: vec![SENTINEL; number_of_values],
            log,
            behaviour,
            flip: -1.0,
            calls: 0,
        }
    }

    /// The values this call writes, one per output slot.
    fn values_for(&mut self, force_convergence: bool) -> Vec<f64> {
        let fixed = match &self.behaviour {
            Behaviour::Fixed(values) => Some(values.clone()),
            _ => None,
        };
        if let Some(values) = fixed {
            return values;
        }
        self.flip = -self.flip;
        let forced = matches!(&self.behaviour, Behaviour::Forced);
        let value = if force_convergence && forced { 1.0 } else { self.flip };
        vec![value; self.output_slots.len()]
    }
}

impl CallbackComponent<(), FakeError> for FakeComponent {
    fn gather(&mut self, _context: &(), values: &[f64]) -> Result<(), FakeError> {
        for &slot in &self.gathered {
            self.own_values[slot] = values[slot];
        }
        Ok(())
    }

    fn restore_state(&mut self, _context: &()) -> Result<(), FakeError> {
        self.log.borrow_mut().push(Event::Restore(self.name));
        Ok(())
    }

    fn simulate(&mut self, _context: &(), step: Step) -> Result<(), FakeError> {
        self.calls += 1;
        let seen: Vec<f64> = self.gathered.iter().map(|&slot| self.own_values[slot]).collect();
        self.log.borrow_mut().push(Event::Simulate {
            name: self.name,
            timestep: step.timestep,
            force_convergence: step.force_convergence,
            seen: bits(&seen),
            own: bits(&self.own_values),
        });
        if let Behaviour::FailAt(call) = &self.behaviour {
            if *call == self.calls {
                return Err(FakeError::Failure);
            }
        }
        let values = self.values_for(step.force_convergence);
        for (&slot, value) in self.output_slots.iter().zip(values) {
            self.own_values[slot] = value;
        }
        Ok(())
    }

    fn scatter(&mut self, _context: &(), values: &mut [f64]) -> Result<(), FakeError> {
        for &slot in &self.output_slots {
            values[slot] = self.own_values[slot];
        }
        Ok(())
    }

    fn save_state(&mut self, _context: &()) -> Result<(), FakeError> {
        self.log.borrow_mut().push(Event::Save(self.name));
        Ok(())
    }
}

/// Hooks that log their calls and may raise at the pass limit.
struct FakeHooks {
    /// The shared log.
    log: Log,
    /// The error the pass-limit hook raises, or `None` when it returns.
    pass_limit_error: Option<FakeError>,
}

impl LoopHooks<(), FakeError> for FakeHooks {
    fn pass_limit(&mut self, _context: &(), timestep: i64, current: &[f64], previous: &[f64]) -> Result<(), FakeError> {
        self.log.borrow_mut().push(Event::PassLimit { timestep, current: bits(current), previous: bits(previous) });
        match self.pass_limit_error {
            Some(error) => Err(error),
            None => Ok(()),
        }
    }

    fn doublecheck(&mut self, _context: &(), timestep: i64, row: &[f64]) -> Result<(), FakeError> {
        self.log.borrow_mut().push(Event::Doublecheck { timestep, row: bits(row) });
        Ok(())
    }

    fn progress(&mut self, _context: &(), progress: Progress) -> Result<(), FakeError> {
        self.log.borrow_mut().push(Event::Progress(progress));
        Ok(())
    }
}

/// The bits of a slice of floats.
fn bits(values: &[f64]) -> Vec<u64> {
    values.iter().map(|value| value.to_bits()).collect()
}

/// The bits of every row of a result, decoded from native-endian `f64` bytes.
fn rows(output: &LoopOutput, width: usize) -> Vec<Vec<u64>> {
    output
        .data
        .chunks_exact(size_of::<f64>() * width)
        .map(|row| {
            let (values, remainder) = row.as_chunks::<{ size_of::<f64>() }>();
            assert!(remainder.is_empty());
            values.iter().map(|value| u64::from_ne_bytes(*value)).collect()
        })
        .collect()
}

/// A component plan without a native twin.
fn component(name: &str, output_slots: Vec<usize>, input_sources: Vec<Option<usize>>) -> ComponentPlan {
    ComponentPlan {
        name: name.to_string(),
        kind: "PhysicsComponent".to_string(),
        output_slots,
        input_sources,
        native: None,
    }
}

/// A loop plan with the pass limits and evaluation order a test asks for.
fn plan(
    number_of_values: usize,
    timesteps: usize,
    evaluation_order: Vec<usize>,
    maximum_passes: i64,
    forced_after_passes: i64,
    components: Vec<ComponentPlan>,
) -> LoopPlan {
    LoopPlan {
        number_of_values,
        timesteps,
        seconds_per_timestep: 900,
        maximum_passes,
        convergence_threshold: 0.0001,
        forced_after_passes,
        evaluation_order,
        components,
    }
}

/// Fake callbacks for every component of a plan, with one name and behaviour per component.
fn callbacks(plan: &LoopPlan, behaviours: Vec<(&'static str, Behaviour)>, log: &Log) -> Vec<Option<FakeComponent>> {
    plan.components
        .iter()
        .zip(behaviours)
        .map(|(entry, (name, behaviour))| {
            Some(FakeComponent::new(name, entry, plan.number_of_values, behaviour, log.clone()))
        })
        .collect()
}

/// The gathered values a component saw at a time step, or `None` if it never simulated then.
fn seen_at(log: &[Event], name: &'static str, timestep: i64) -> Option<Vec<u64>> {
    log.iter().find_map(|event| match event {
        Event::Simulate { name: candidate, timestep: at, seen, .. } if *candidate == name && *at == timestep => {
            Some(seen.clone())
        }
        _ => None,
    })
}

/// The labels of a log, for a call-order assertion.
fn labels(log: &[Event]) -> Vec<String> {
    log.iter().map(Event::label).collect()
}

/// The refusal of a loop construction that must fail, without requiring the loop type to be `Debug`.
fn construction_error(result: Result<Loop<(), ()>, Refusal>) -> Refusal {
    match result {
        Err(error) => error,
        Ok(_) => panic!("the loop construction should have failed"),
    }
}

/// Step 0 starts at zero everywhere, and every later step from a copy of the row the step before converged to.
#[test]
fn a_later_step_warm_starts_from_the_row_the_step_before_converged_to() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let components = vec![component("A", vec![0], vec![Some(1)]), component("B", vec![1], vec![])];
    let built = plan(2, 2, vec![0, 1], 10, 5, components);
    let callbacks =
        callbacks(&built, vec![("A", Behaviour::Fixed(vec![3.0])), ("B", Behaviour::Fixed(vec![2.0]))], &log);
    let mut engine =
        Loop::new(built, callbacks, FakeHooks { log: log.clone(), pass_limit_error: Some(FakeError::Failure) })
            .expect("a valid plan");
    let output = engine.run::<FakeError, ()>(&()).expect("the run converges");
    assert_eq!(output.pass_counts, vec![2, 1]);
    assert_eq!(rows(&output, 2), vec![bits(&[3.0, 2.0]), bits(&[3.0, 2.0])]);
    assert_eq!(seen_at(&log.borrow(), "A", 0), Some(bits(&[0.0, 0.0])));
    assert_eq!(seen_at(&log.borrow(), "A", 1), Some(bits(&[3.0, 2.0])));
}

/// State is saved in the order added, while a pass follows the plan's evaluation order.
#[test]
fn state_is_saved_in_the_order_added_and_passes_follow_the_evaluation_order() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let components =
        vec![component("A", vec![0], vec![]), component("B", vec![1], vec![]), component("C", vec![2], vec![])];
    let built = plan(3, 1, vec![2, 0, 1], 10, 5, components);
    let behaviours = vec![
        ("A", Behaviour::Fixed(vec![0.0])),
        ("B", Behaviour::Fixed(vec![0.0])),
        ("C", Behaviour::Fixed(vec![0.0])),
    ];
    let mut engine =
        Loop::new(built, callbacks_for(&log, &behaviours, 3), FakeHooks { log: log.clone(), pass_limit_error: None })
            .expect("a valid plan");
    engine.run::<FakeError, ()>(&()).expect("the run converges");
    let expected = vec![
        "save:A",
        "save:B",
        "save:C",
        "restore:C",
        "simulate:C",
        "restore:A",
        "simulate:A",
        "restore:B",
        "simulate:B",
        "doublecheck",
    ];
    assert_eq!(labels(&log.borrow()), expected);
}

/// Gather writes connected inputs and own outputs, leaves other entries alone, and scatter reads only outputs.
#[test]
fn a_callback_gathers_only_its_connected_sources_and_own_outputs() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let components = vec![component("A", vec![2, 0], vec![Some(1), Some(1), None])];
    let built = plan(4, 1, vec![0], 10, 5, components);
    let callbacks = callbacks(&built, vec![("A", Behaviour::Fixed(vec![5.0, 6.0]))], &log);
    let mut engine =
        Loop::new(built, callbacks, FakeHooks { log: log.clone(), pass_limit_error: None }).expect("a valid plan");
    let output = engine.run::<FakeError, ()>(&()).expect("the run converges");
    let events: Vec<Event> =
        log.borrow().iter().filter(|event| matches!(event, Event::Simulate { .. })).cloned().collect();
    assert_eq!(events.len(), 2);
    let Event::Simulate { seen, own, .. } = &events[0] else { panic!("a simulate event") };
    assert_eq!(*seen, bits(&[0.0, 0.0, 0.0]));
    assert_eq!(*own, bits(&[0.0, 0.0, 0.0, SENTINEL]));
    let Event::Simulate { seen, own, .. } = &events[1] else { panic!("a simulate event") };
    assert_eq!(*seen, bits(&[6.0, 0.0, 5.0]));
    assert_eq!(*own, bits(&[6.0, 0.0, 5.0, SENTINEL]));
    assert_eq!(rows(&output, 4), vec![bits(&[6.0, 0.0, 5.0, 0.0])]);
    assert_eq!(output.pass_counts, vec![2]);
}

/// A NaN counts as converged and -0.0 keeps its sign in the result and in the doublecheck hook's copy.
#[test]
fn nan_counts_as_converged_and_negative_zero_keeps_its_bits() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let built = plan(2, 1, vec![0], 10, 5, vec![component("A", vec![0, 1], vec![])]);
    let callbacks = callbacks(&built, vec![("A", Behaviour::Fixed(vec![f64::NAN, -0.0]))], &log);
    let mut engine =
        Loop::new(built, callbacks, FakeHooks { log: log.clone(), pass_limit_error: None }).expect("a valid plan");
    let output = engine.run::<FakeError, ()>(&()).expect("a NaN converges");
    let expected = bits(&[f64::NAN, -0.0]);
    assert_eq!(output.pass_counts, vec![1]);
    assert_eq!(rows(&output, 2), vec![expected.clone()]);
    assert!(log.borrow().iter().any(|event| matches!(event, Event::Doublecheck { row, .. } if *row == expected)));
}

/// The force flag changes after a pass whose counter exceeds `forced_after_passes`, and convergence follows.
#[test]
fn convergence_is_forced_only_from_the_pass_after_the_forced_limit() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let built = plan(1, 1, vec![0], 20, 1, vec![component("A", vec![0], vec![])]);
    let callbacks = callbacks(&built, vec![("A", Behaviour::Forced)], &log);
    let mut engine =
        Loop::new(built, callbacks, FakeHooks { log: log.clone(), pass_limit_error: Some(FakeError::Failure) })
            .expect("a valid plan");
    let output = engine.run::<FakeError, ()>(&()).expect("forced convergence");
    let forces: Vec<bool> = log
        .borrow()
        .iter()
        .filter_map(|event| match event {
            Event::Simulate { force_convergence, .. } => Some(*force_convergence),
            _ => None,
        })
        .collect();
    assert_eq!(forces, vec![false, false, false, true]);
    assert_eq!(output.pass_counts, vec![4]);
    assert_eq!(rows(&output, 1), vec![bits(&[1.0])]);
}

/// The pass-limit hook gets copies of the last pass's values and its error leaves unchanged.
#[test]
fn the_pass_limit_hook_receives_the_current_and_previous_values_and_its_error_propagates() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let built = plan(1, 1, vec![0], 2, 10, vec![component("A", vec![0], vec![])]);
    let callbacks = callbacks(&built, vec![("A", Behaviour::Never)], &log);
    let mut engine =
        Loop::new(built, callbacks, FakeHooks { log: log.clone(), pass_limit_error: Some(FakeError::Failure) })
            .expect("a valid plan");
    let error = engine.run::<FakeError, ()>(&()).expect_err("the pass limit is reached");
    assert_eq!(error, LoopError::Hook(FakeError::Failure));
    assert!(log.borrow().iter().any(|event| matches!(
        event,
        Event::PassLimit { timestep: 0, current, previous }
            if current == &bits(&[-1.0]) && previous == &bits(&[1.0])
    )));
    assert!(!log.borrow().iter().any(|event| matches!(event, Event::Doublecheck { .. })));
}

/// The pass limit is checked also on a converged pass, and a hook that returns is the loop's own error.
#[test]
fn the_pass_limit_is_checked_on_a_converged_pass_and_a_returning_hook_is_an_error() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let built = plan(1, 1, vec![0], -1, 10, vec![component("A", vec![0], vec![])]);
    let callbacks = callbacks(&built, vec![("A", Behaviour::Fixed(vec![0.0]))], &log);
    let mut engine =
        Loop::new(built, callbacks, FakeHooks { log: log.clone(), pass_limit_error: None }).expect("a valid plan");
    let error = engine.run::<FakeError, ()>(&()).expect_err("a negative limit stops a converged pass");
    assert_eq!(error, LoopError::PassLimitReturned(0));
    assert!(log.borrow().iter().any(|event| matches!(event, Event::PassLimit { .. })));
    assert!(!log.borrow().iter().any(|event| matches!(event, Event::Doublecheck { .. })));
}

/// An error in the middle of a pass stops the loop after exactly the calls before it.
#[test]
fn an_error_in_the_middle_of_a_pass_propagates_after_the_same_calls() {
    let log: Log = Rc::new(RefCell::new(Vec::new()));
    let components =
        vec![component("A", vec![0], vec![]), component("B", vec![1], vec![]), component("C", vec![2], vec![])];
    let built = plan(3, 1, vec![2, 0, 1], 10, 5, components);
    let behaviours =
        vec![("A", Behaviour::Fixed(vec![2.0])), ("B", Behaviour::FailAt(2)), ("C", Behaviour::Fixed(vec![1.0]))];
    let mut engine =
        Loop::new(built, callbacks_for(&log, &behaviours, 3), FakeHooks { log: log.clone(), pass_limit_error: None })
            .expect("a valid plan");
    let error = engine.run::<FakeError, ()>(&()).expect_err("the second call of B fails");
    assert_eq!(error, LoopError::Callback(FakeError::Failure));
    let expected = vec![
        "save:A",
        "save:B",
        "save:C",
        "restore:C",
        "simulate:C",
        "restore:A",
        "simulate:A",
        "restore:B",
        "simulate:B",
        "restore:C",
        "simulate:C",
        "restore:A",
        "simulate:A",
        "restore:B",
        "simulate:B",
    ];
    assert_eq!(labels(&log.borrow()), expected);
}

/// A native twin restores, gathers 0.0 for an unconnected input, and leaves unset output slots at their values.
#[test]
fn a_native_twins_unset_outputs_keep_their_slot_values() {
    let handover = Handover::parse(MINIMAL_HANDOVER).expect("a minimal hand-over");
    let twin: FakeNativeTwin = Component::from_handover(&handover).expect("the fake twin binds its output");
    let log = twin.log.clone();
    let boxed: Box<dyn TwinObject> = Box::new(twin);
    let spec = TwinRegistry::standard().spec("weather").expect("a registered specification");
    let mut native = NativeComponent::new(spec, boxed, &handover, vec![Some(2), None], vec![0, 1])
        .expect("a whole hand-over carries parameters and an identity");
    native.save_state();
    let mut values = [3.0, 4.0, 5.0];
    native.call(Step { timestep: 0, force_convergence: false }, &mut values).expect("the twin's call");
    assert_eq!(values, [7.25, 4.0, 5.0]);
    assert_eq!(*log.borrow(), vec!["save", "restore", "simulate:[5.0, 0.0]"]);
}

/// Invalid JSON, a missing field, an out-of-range slot, a bad evaluation order and an unknown twin are refused.
#[test]
fn invalid_plans_are_refused_with_errors_that_name_what_was_wrong() {
    let registry = TwinRegistry::standard();
    assert!(parse_plan("not json").is_err());
    let missing = json!({"number_of_values": 1, "timesteps": 1, "seconds_per_timestep": 900, "maximum_passes": 10,
        "convergence_threshold": 0.0001, "evaluation_order": [0], "components": []});
    assert!(parse_plan(&missing.to_string()).is_err());
    let bad_slot = plan(1, 1, vec![0], 10, 5, vec![component("A", vec![1], vec![])]);
    assert!(bad_slot.validate(&registry).expect_err("a slot outside the plan").message.contains("output slot 1"));
    let bad_order =
        plan(2, 1, vec![0, 0], 10, 5, vec![component("A", vec![0], vec![]), component("B", vec![1], vec![])]);
    assert!(bad_order.validate(&registry).expect_err("a repeated position").message.contains("more than once"));
    let unknown = json!({
        "number_of_values": 1, "timesteps": 1, "seconds_per_timestep": 900, "maximum_passes": 10,
        "convergence_threshold": 0.0001, "forced_after_passes": 5, "evaluation_order": [0],
        "components": [{"name": "A", "kind": "PhysicsComponent", "output_slots": [0], "input_sources": [null],
            "native": {"twin": "unknown", "handover": serde_json::from_str::<Value>(MINIMAL_HANDOVER).expect("JSON")}}]
    });
    let parsed = parse_plan(&unknown.to_string()).expect("the hand-over deserializes");
    let error = construction_error(Loop::<(), ()>::new(parsed, vec![None], ()));
    assert!(error.message.contains("not registered"));
}

/// The callback list must have the plan's length and a callback exactly where the plan calls back.
#[test]
fn a_callback_list_that_does_not_fit_the_plan_is_refused() {
    let built = plan(1, 1, vec![0], 10, 5, vec![component("A", vec![0], vec![])]);
    let error = construction_error(Loop::<(), ()>::new(built.clone(), vec![], ()));
    assert!(error.message.contains("the loop was given 0"));
    let error = construction_error(Loop::<(), ()>::new(built, vec![None], ()));
    assert!(error.message.contains("exactly when the plan"));
}

/// Every twin the engine runs natively, under the name Python registers it by.
#[test]
fn every_twin_is_registered_under_its_python_name() {
    assert_eq!(
        crate::native_twins(),
        vec![
            "battery",
            "building",
            "dhw_storage",
            "electricity_meter",
            "ems",
            "heat_distribution",
            "heat_distribution_controller",
            "heat_pump",
            "heat_pump_controller_dhw",
            "heat_pump_controller_sh",
            "heating_curve",
            "hot_water_storage",
            "pv_system",
            "utsp_connector",
            "weather",
        ]
    );
}

/// A minimal hand-over with two inputs and two outputs, for a fake native twin's ports.
const MINIMAL_HANDOVER: &str = r#"{
    "twin": "fake", "class": "Fake", "component_name": "fake", "config_class": "FakeConfig",
    "config": {"component_id": {"name": "fake", "building": null, "unit": null}},
    "seconds_per_timestep": 900, "input_names": ["First", "Second"],
    "connected_inputs": [true, false], "output_names": ["First", "Second"],
    "simulation_parameters": {
        "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
        "seconds_per_timestep": 900, "year": 2021, "timesteps": 96, "country": "DE",
        "weather_year": null, "part_load_above_seconds": 600.0, "surplus_control": true,
        "multiple_buildings": false
    },
    "attributes": {}, "state_paths": [], "state_types": {}
}"#;

/// A twin that sets only its first output, so the second slot keeps the value it had before the call.
struct FakeNativeTwin {
    /// The order of its state and step calls.
    log: Rc<RefCell<Vec<String>>>,
    /// The output port it sets.
    port: OutputPort,
    /// The state saved by `save_state`.
    saved: f64,
    /// The state restored by `restore_state`.
    state: f64,
}

impl Component for FakeNativeTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        Ok(Self {
            log: Rc::new(RefCell::new(Vec::new())),
            port: OutputPort::bind(handover, "First")?,
            saved: 0.0,
            state: 0.0,
        })
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        self.log.borrow_mut().push(format!("simulate:{inputs:?}"));
        outputs.set(self.port, 1.25 + inputs[0] + self.state);
        Ok(())
    }

    fn save_state(&mut self) {
        self.log.borrow_mut().push("save".to_string());
        self.saved = self.state + 1.0;
    }

    fn restore_state(&mut self) {
        self.log.borrow_mut().push("restore".to_string());
        self.state = self.saved;
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        Vec::new()
    }

    fn set_state(&mut self, _path: &str, _value: &StateValue) -> Result<(), Refusal> {
        Ok(())
    }
}

/// The native loop's test twin reports no KPIs and costs nothing, as a component that models no device does.
impl ComponentKpis for FakeNativeTwin {
    const MODELS_NO_DEVICE: bool = true;
}

/// Build callbacks for components that all have one output slot and no inputs, with the given behaviours.
fn callbacks_for(
    log: &Log,
    behaviours: &[(&'static str, Behaviour)],
    number_of_values: usize,
) -> Vec<Option<FakeComponent>> {
    behaviours
        .iter()
        .enumerate()
        .map(|(position, (name, behaviour))| {
            let entry = component(name, vec![position], vec![]);
            let rebuild = match behaviour {
                Behaviour::Fixed(values) => Behaviour::Fixed(values.clone()),
                Behaviour::Forced => Behaviour::Forced,
                Behaviour::Never => Behaviour::Never,
                Behaviour::FailAt(call) => Behaviour::FailAt(*call),
            };
            Some(FakeComponent::new(name, &entry, number_of_values, rebuild, log.clone()))
        })
        .collect()
}
