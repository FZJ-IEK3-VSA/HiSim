# Rust coding style

How the Rust under `rust/` is written: the twins that compute a HiSim component's step, or a shared Python module's
arithmetic, bit for bit like the Python. It applies to people and agents alike, and reviews and the conversion gates
check it. Everything in `coding_style.md` holds here too, as far as it is not about Python syntax; this page states
what differs and what Rust adds.

**Terms.** A *twin* is Rust code that reproduces one Python component's `i_simulate`, `i_save_state` and
`i_restore_state` (or the functions of a shared Python module such as `hisim/hydronics.py`), operation by operation.
Python is the *master*: a twin follows it and never the other way round. The *hand-over* is the JSON record Python
gives a twin when it is built: the configuration, the port names, the attributes after `__init__` and the kinds of
the state's fields.

## 1. Layout

- **`rust/` mirrors `hisim/`.** A crate lies where its Python counterpart lies, so a reader finds one from the other:

  | Rust | Python |
  |---|---|
  | `rust/component/` (`hisim-component`): the `Component` trait, ports, hand-over, state records, refusals, Python's number rules | `hisim/component.py` |
  | `rust/python_bridge/` (`hisim-python-bridge`): the PyO3 layer that hands a Rust component to Python's simulator | (none: the bridge) |
  | `rust/hydronics/`, `rust/caching/` | `hisim/hydronics.py`, `hisim/caching/` |
  | `rust/simulator/`: the timestep loop | `hisim/simulator.py` |
  | `rust/energy_system/`: the wiring and the loop plan | `hisim/energy_system/` |
  | `rust/postprocessing/` (`hisim-postprocessing`): the run's result columns, KPI entries, tags and helpers, the KPI and cost half of `Component`, the capex helpers | `hisim/postprocessing/`, the post-processing methods of `hisim/component.py` |
  | `rust/components/configuration/` (`hisim-configuration`): the fuel price and device cost tables, generated | `hisim/components/configuration.py` |
  | `rust/components/<module>/` | `hisim/components/<module>.py` or the package `hisim/components/<module>/` |

  A Python module that holds several components (`generic_boiler.py`: the boiler and its controller) or a package of
  several modules (`more_advanced_heat_pump/`) has one folder per component below its own:
  `rust/components/generic_boiler/generic_boiler_controller/`. Every Rust folder name is its Python name.
- **One plain crate per component, without pyo3.** `rust/components/more_advanced_heat_pump/heat_pump/` holds the heat
  pump's arithmetic and depends on `hisim-component` and other plain crates only. Why: a component that cannot reach
  Python cannot call into it, and the Rust loop links it directly. The gate checks the dependency tree
  (`cargo tree -e normal`), not the source text.
- **One three-line PyO3 crate per component, in the `python/` folder beside it.** It holds only
  `hisim_python_bridge::python_twin!(hisim_heat_pump::HeatPumpTwin, hisim_rust_heat_pump);`, which makes the twin the
  Python module `hisim.rust_engine.twins` registers. Why: the PyO3 layer is the same for every twin and is written
  once.
- **The shared crates are not a conversion's to change.** `hisim-component`, `hisim-python-bridge`, `rust/Cargo.toml`,
  `rust/clippy.toml` and `rust/rustfmt.toml` change by a pull request of their own, with tests; a conversion's gate
  refuses a diff that touches them. Why: every twin depends on them, and a change made for one twin's convenience
  changes all of them. A twin that needs something the shared crate lacks says so in its report.

## 2. Mirror the Python

- **One Rust module per Python module, with the Python names.** `heat_pump.py` becomes `heat_pump.rs`,
  `backup_rod.py` `backup_rod.rs`; `publish_operation` stays `publish_operation`, `HeatPumpOperation` stays
  `HeatPumpOperation`. A class that only holds the component's step becomes the twin struct (`HeatPumpTwin` for
  `MoreAdvancedHeatPumpHPLib`). Why: when the Python changes, the diff points at the Rust module and function to
  change; a twin reorganised by taste must be read whole to find them.
- **Port and state fields keep the Python attribute names**, without a `_channel` suffix:
  `self.outputs.p_th_space_heating` for `self.p_th_space_heating`. Why: the same reason; a reader searches one name.
- **The first doc line states the purpose (`coding_style.md` §1), and names the Python it mirrors when the name
  differs**: `/// The compressor's electricity from hplib's fitted plane, with hplib's floor, in W.` on a method of
  the same name, or `/// \`CarnotCopHeatPump.simulate\`: hplib's thermal power, outlet and flow with the
  Carnot-efficiency COP.`.
- **A module's size follows its Python module.** The limits of §6 hold for every function; a file that mirrors a
  Python module above 750 code lines may be as large as that module requires, and shrinks when the Python module is
  split. Why: splitting only the twin breaks the mirror, and the Python module is on the code-size ratchet anyway.

## 3. Use the shared crate, never re-implement it

`hisim-component` holds what every twin needs. A twin uses it and does not write its own version.

| Need | Use | Not |
|---|---|---|
| Build from the hand-over | `Handover::parse`, then `Fields::f64`, `i64`, `bool`, `str`, `optional_f64` (Python's `None`), `f64_or_nan` (a NaN, written as `null`), `fields` | `serde_json::Value` lookups, `.unwrap_or(default)` |
| Inputs and outputs | `input_ports!` / `output_ports!` in the twin's `ports.rs`; `port.value(inputs)`, `port.is_connected()`, `outputs.set(port, value)` | looking a name up in every call |
| A port the configuration declares only sometimes | a separate port struct, held as `Option<...>` and bound exactly when the Python `__init__` declares those ports | reading a missing port as 0.0 |
| The state dataclass | `state_record!` with the Python fields in their order and kinds, kept in a `Memento` (`state` and `previous_state`) | listing fields by hand in `get_state` and `set_state` |
| A state value outside the dataclass whose Python kind can change (hplib's lift, the int 5 until a step stores a float) | `PythonNumber`: `from_attributes`, `from_state_value`, `to_state_value`, its path handled in the twin's `get_state` / `set_state` | parsing its JSON by hand, dropping it from the snapshot |
| A value the hand-over holds twice (an extra and the attributes) | the attributes: they hold what the Python step computes with after `__init__` | reading both, or the extra |
| Python's `round`, `min`, `max`, `math.floor`, `math.fsum`, builtin `sum`, `np.interp`, float `repr` | `hisim_component::numbers` (`py_sum` is the builtin `sum`, left to right; `Series.sum` is `numpy_reductions`; `np_around` is `np.around` and `round` of a `numpy.float64`, `py_round` that of a Python float; `py_float_repr` is `float.__repr__` digit for digit, the one float writer of a Python-identical CSV or JSON text) | `f64::round`, `f64::max`, `iter().sum()` |
| A sum, mean, maximum or minimum of a result column (`np.sum`, `np.mean`, `Series.sum`, `.mean`, `.max`, `.min`) | `hisim_component::numpy_reductions`: numpy's pairwise order, pandas' NaN skipping | a left-to-right sum, `iter().sum()`, `f64::max` folds |
| A component's KPIs, opex and capex | `impl hisim_postprocessing::ComponentKpis` beside `Component`, reading the `ComponentRun` (`run.own_outputs()`, `run.config()`, `run.simulation_parameters()`); `KpiEntry`, `KpiHelperClass`, `KpiTagEnumClass`, `OpexCostDataClass`, `CapexCostDataClass`, `Self::calc_maintenance_cost(run)`; `output.is(LoadTypes::Heating, Units::Watt)` | a crate's own entry or cost struct, a spelled tag |
| A component's capex, a fuel price or emission factor | `CapexComputationHelperFunctions::compute_capex_costs_and_emissions` and `overwrite_config_values_with_new_capex_values` (on `get_cost_capex`'s `&mut Fields`); `hisim_configuration::EmissionFactorsAndCostsForFuelsConfig::get_values_for_year` | a price or lifetime copied into the crate |
| Raising where Python raises | `Refusal::new("<Python exception class>", message)`, `Refusal::value_error(message)` | a `String` error, `panic!` |
| A member of an enum of `hisim/loadtypes.py` (a load type, unit, energy role, carrier, environment node, tag, location) | `hisim_component::loadtypes`, generated from the Python (`python -m tests.rust_references.enum_mirror --write`): `LoadTypes::Gas.name()`, `Units::Watt.value()`, `ComponentType::Battery.qualified_name()`, `Fields::wire_enum::<InstallationLocation>` | a crate's own mirror, a spelled `"ELECTRICITY"` |
| A channel's dispatch rule (`hisim/config/channels.py`) | `hisim_component::channels::DispatchRule`, generated likewise | a crate's own `DispatchRule` |
| An enum of the component's own Python module | `hisim_component::python_enum!` | a hand-written `WireEnum` implementation |
| An output's `postprocessing_flag` list | `DeclaredOutput::with_postprocessing_flags` over `PostprocessingFlag` members in Python's order, `displayed_in_webtool()` for the trailing `DISPLAY_IN_WEBTOOL` | flag strings spelled in the crate, a dropped flag |
| A declaration's default connections and sizing check | `hisim_component::default_connections` over `DefaultConnectionGroup` constants; `refuse_unresolved_sized_fields` | a crate's own copy, a table checking the crate's constants against each other |
| `concrete(config.<field>)` of a sized float field | `hisim_component::concrete_f64` | a crate's own copy of the assertion |
| `self.config.component_id.name` in a KPI or cost method | `ComponentRun::configured_component_id_name` | a crate's own reader of the configuration's identity |
| A KPI or cost method that assigns to `self.config` | `ComponentRun::config_mut` | a hand-off through a thread-local or a capex call |
| A port's name in the declaration | `field: required "Name" => CONSTANT` in `input_ports!` / `output_ports!`, the declaration naming `CONSTANT`; `DeclaredInput::new`, `DeclaredOutput::new`, `EnergyPortDeclaration::new` | the name spelled a second time, a `DeclaredOutput { .. }` literal |

Why a missing value fails and is not defaulted: a renamed Python configuration field would otherwise give the twin a
plausible default, and the difference would show up as a golden miss months later instead of a refusal at
construction. The same holds inside the twin: `.unwrap_or(1.0)`, `.unwrap_or_default()` and a fallback branch are
defaults too. A twin defaults only where the Python code defaults (`dict.get(key, 1.0)`), and the doc comment names
that Python line; where Python would raise, the twin returns a `Refusal`. Likewise `state_record!` checks every field's kind against the hand-over's `state_types`, so a field
whose annotation changes from `int` to `float` fails at once.

## 4. Getting the same bits

- **Keep Python's operations in Python's order.** `a * b / c` is not `a / c * b`; `x - y + z` is not `x + z - y`.
  Write the expression as Python writes it, with the same intermediate variables where they help a reader map the
  two. Why: floating point is not associative, and the gate compares bit for bit.
- **Python semantics where they differ from Rust's**: `min`/`max` keep the first argument on a tie and do no NaN
  handling; `round(x, n)` rounds the exact binary value; an `int` stays an `int` in the snapshot; integer division
  and `int()` truncate as Python's do. Use `hisim_component::numbers` and the state kinds rather than reasoning it out
  again.
- **Exact float comparisons are allowed where Python compares exactly** (`if on_off == 1.0`), and only there.
- **A comparison keeps Python's spelling, because NaN fails every comparison.** `if not a > b` is `!(a > b)`, not
  `a <= b`, which lets a NaN through; `0.0 <= r <= 1.0` is `0.0 <= r && r <= 1.0`. Clippy objects to both
  (`neg_cmp_op_on_partial_ord`, `manual_range_contains`): allow the lint on that item with the NaN as its reason.
- **Python's float division by zero raises `ZeroDivisionError`; Rust's gives an infinity or a NaN.** Refuse a zero
  divisor of a Python float division with that class. Look at the operands' types, not at the module: `np.pi` is a
  plain Python float, so `np.pi * d * length` is one and dividing by it raises; a division with a numpy scalar on
  either side (`np.exp(...)`, an array element) is IEEE's and returns an infinity or a NaN with a warning.
- **`f64::exp` and the other `libm` functions where Python calls `math.*`.** Where Python calls `np.exp`, numpy's
  result can differ in the last bit; that difference is reported, not hidden.
- **A cache keeps Python's key and lifetime**, including its flaws (a key that leaves a field out), until the Python
  changes. It lives in the twin struct for the run and is not part of the saved state.

## 5. Rust rules translated from `coding_style.md`

- **Units in names** (`thermal_power_in_watt`, `temperature_in_celsius`), as in Python.
- **Keyword-only arguments become a struct with named fields.** Where Python takes several values of one kind
  keyword-only, or more than six arguments, Rust passes a struct, built at the call with its field names:
  `backup_heating_rod_heating(&CircuitRequest { part_load_ratio, mass_flow_in_kg_per_second, ... }, &compressor,
  rated_electrical_power_in_watt)`. Why: Rust has no keyword arguments, and a swapped supply and return must fail
  to compile, not give a quietly wrong result.
- **No magic numbers**: a literal with a physical or technical meaning is a named `const` with its unit and source,
  named as the Python constant (`START_UP_TIME_CONSTANT_IN_SECONDS`).
- **No module state**: no `static mut`, no `lazy_static` caches. A cache lives in the twin struct.
- **Errors, never panics**: no `unwrap()` or `expect()` outside tests (clippy checks it); a failure is a `Refusal`
  that says what was wrong, with which value. Why: a panic crosses the PyO3 boundary as an opaque error and takes
  the run down without naming the value.
- **Doc comments on every item**, written as `coding_style.md` §6 asks: what it is, its units, why where not obvious.
  No spec citations.
- **The size limits are not silenced.** `#[allow(clippy::too_many_lines)]` is never allowed: a function that mirrors a
  long Python function is split into parts that each make sense on their own (the outputs of one circuit, the state
  update), as `coding_style.md` §2 rule 1 asks. `#[allow(clippy::too_many_arguments)]` is allowed only in the PyO3
  `python/` crates, where the Python signature fixes the arguments; a twin passes a struct instead (above).
  The gate refuses both elsewhere.
- **Every other `#[allow(...)]` names its own reason on the same line**, specific to that item:
  `#[allow(<lint>)] // <why this lint is wrong for this item>`. A reason copied from elsewhere is no reason.

## 6. Formatting and checks

- `cargo fmt` with `rust/rustfmt.toml` (width 120, calls use the full width).
- `cargo clippy --workspace --all-targets -- -D warnings` with the workspace lints of `rust/Cargo.toml` and the limits
  of `rust/clippy.toml`: a function at most 100 code lines (aim for 50) and 6 arguments, no `unwrap`/`expect`
  outside tests, `unsafe` forbidden, every public item documented.
- `cargo test --workspace`.

## 7. Tests

- **Agreement with Python is checked live, never by pasted numbers.** Whether a twin gives Python's bits is the
  harness's question (`tests/rust_twins/`: the same cases against Python and the twin, every run, plus the replay of
  recorded traces). A Rust test never holds a value copied from Python's output: such a number explains nothing, keeps
  passing when the Python changes on purpose (it pins the old Python), and has to be regenerated by hand from a
  command nobody recorded. A difference the harness misses is a missing harness case, added there.
- **A unit test states a property a reader can check.** Round inputs, and expected values that follow from the law
  the function implements, worked out in the test or its comment: the delivered power is mass flow × c_p × (inflow −
  outflow); the return temperature never crosses the room's; a demand above what the flow carries is clamped to it;
  zero demand gives zero power; a cumulative total is the sum of its steps. For example, 0.5 kg/s of water
  (c_p 4180 J/(kg K)) cooled from 40 °C to 30 °C delivers 0.5 × 4180 × 10 = 20 900 W. An edge Python defines, such
  as an infinity, a NaN, `-0.0` or a subnormal, is a test of which branch it takes and what that branch's law gives
  (an infinite demand is clamped to what the flow carries), not of a recorded number.
- **What a unit test covers** is what the harness cannot see or does not name: the branch an edge takes, an
  invariant over many inputs, a cache key's structure, a state kind, every refusal with Python's class and the part of
  its message a caller reads. Each test's doc comment names the failure it catches.
- **A fixed external value is the exception**, written once with its source: a sha256 of a known text, a standard's
  table, a constant Python's code states (`3.6e6` J per kWh). A value only a run of Python can produce, such as a
  cache key's digest, is compared by the harness, which computes both sides.
