# Task: the solar thermal system's collector circuit, `SolarThermalSystem`, as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/solar_thermal_system/solar_thermal_system/`
is a placeholder that refuses every hand-over; write the component there as a **whole component** (D18 of the engine
spec): built from the component's interface alone, its configuration, the run's simulation parameters and its ports as
wired, doing itself what Python's `__init__` and `i_prepare_simulation` do, and then stepping, saving and restoring as
Python's `i_simulate`, `i_save_state` and `i_restore_state` do. Its results must be Python's, bit for bit where the
arithmetic allows (below).

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read, pvlib's source).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `SolarThermalSystemConfig` as realized for the run, every sized field resolved: `azimuth` and `tilt` of
  the collector plane, the efficiency curve (`eta_0`, `a_1_w_m2_k`, `a_2_w_m2_k`), `old_solar_pump`, `area_m2` (sized to
  the apartments), the pump's `pump_target_lift_in_kelvin`, `pump_minimum_mass_flow_in_kg_per_hour_per_m2` and
  `pump_maximum_mass_flow_in_kg_per_hour_per_m2`, and fields only the reports read (costs, footprint, lifetime,
  `source_weight`);
- `simulation_parameters`: the run's window, step length, part-load threshold and the rest
  (`hisim_component::SimulationParameters`, read with `handover.parameters()?`);
- `input_names`, `connected_inputs`, `output_names`: its ports in the order `simulate` receives and answers them, and
  which inputs are wired. The weather reaches it through its ports, every step: the outside temperature, the global and
  diffuse horizontal irradiance, the sun's apparent zenith and azimuth;
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra, and its `repository` is empty: it reads and publishes nothing in the simulation repository (D20) and has no
  prepared data in the cache (D19). A read of any of them fails.

## What the component derives before its first step

Port `SolarThermalSystem.__init__` and `i_prepare_simulation` (`hisim/components/solar_thermal_system.py`) in their
order: the state (`SolarThermalSystemState`, the pump did not run) in both references; the collector area; the
`FlatPlateCollectorCurve` from the configuration's curve; the speed-controlled pump (`FixedLiftPump` of
`hisim/subcomponents/pumps.py`) at the target lift with its minimal and maximal mass flow for the whole field, in kg/s
(the per-m² hourly flows times the area over 3600); the part-load command (`PartLoadCommand` of `hisim/part_load.py`)
on the requested-ratio input; and the empty plane-of-array key `i_prepare_simulation` resets.

## The step

Port `i_simulate` and what it calls, in its order: read the inputs; when the key `(timestep, ghi, dhi, zenith,
azimuth)` differs from the one kept, compute `plane_of_array_irradiance_w_m2` and keep it with its key (the passes of
one step share it); `operating_point` and `collector_operating_point` (the curve's heat at the mean temperature half the
target lift above the inlet, the pump's operating point on it, and, where the pump's flow is clamped, the lift solved
on the curve with `lift_at_mass_flow_in_kelvin`, a lift at or below 0 K giving no flow);
`sensor_temperature_at_start_of_step_in_celsius` (the stagnation temperature after a step without flow, else the
outlet of the operating point from the inlet's start temperature; the saved state chooses); the circuit
(`collector_circuit`, `hydronics.FluidStream`: idle without flow, else carrying); the requested ratio when the pump runs
(`control_signal != 0`), a ratio outside [0, 1] refused with Python's `ValueError` there and only there, and the circuit
at that part load (`FluidStream.at_part_load`); the actual ratio published (validated); the state; the nine outputs in
Python's order, the energy as power times the step length over `JOULES_PER_WATT_HOUR`. Saving copies the state into
the saved one, restoring copies it back.

**The plane-of-array irradiance** is pvlib's: `pvlib.irradiance.dni` and `pvlib.irradiance.get_total_irradiance` with
the isotropic sky, on one-element numpy arrays, a NaN beam counted as none. Port exactly the operations pvlib performs
for these calls (read pvlib's source: `dni`, `get_total_irradiance`, `aoi_projection`, `beam_component`,
`isotropic`, `get_ground_diffuse` with its default albedo), in its order. numpy may compute `cos`, `sin` and the
other transcendental functions with its own vector routines, which can differ from Rust's libm in the last bit, so the
harness and the trace replay accept Rust within D7's tolerance (relative 1e-9, absolute 1e-12). Everything after the
irradiance is plain float arithmetic and must give Python's bits from the same irradiance. State in your report which
outputs you could not make bit-identical and why.

**What not to port.** The configuration is *realized*: Python's reader has decoded it, resolved every sized field and
validated it (`SolarThermalSystemConfig.__post_init__`: the pump's lift and flows) before the hand-over is written, and
the reader is where that belongs. So do not re-implement the configuration's generic decoding and validation: no check
of `component_id`, no `ConfigSizingError`, no `__post_init__` check, no check of the simulation window. Read each field
with `hisim_component::Fields` as the type the configuration class declares. The reports and costs (`get_cost_opex`,
`get_cost_capex`, `get_component_kpi_entries`, `write_to_report`) and the default connections stay Python's.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18, D20 and §4.9: what a whole component is and how
   it is checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item, and §7 for unit tests.
3. `/workspace/rust/component/src/` (`handover.rs`, `simulation_parameters.rs`, `numbers.rs` for Python's `min`/`max`,
   the `Component` trait) and `/workspace/rust/hydronics/` (the accepted Rust of `hisim/hydronics.py`: `FluidStream`,
   water's heat capacity, `JOULES_PER_WATT_HOUR`); depend on it.
4. Accepted components to learn from: `/workspace/rust/components/generic_boiler/generic_boiler/` (`pumps.rs`, a port of
   `hisim/subcomponents/pumps.py`; `part_load.rs`). Copy what you need into your crate; do not depend on them.
5. The Python you port: `/workspace/hisim/components/solar_thermal_system.py` (`plane_of_array_irradiance_w_m2`,
   `flat_plate_collector_heat_w_m2`, `FlatPlateCollectorCurve`, `SolarThermalSystemConfig`, `SolarThermalSystem`,
   `SolarThermalSystemState`), `hisim/subcomponents/pumps.py`, `hisim/part_load.py` (`PartLoadCommand`,
   `PartLoadRule.validated_ratio`) and `hisim/hydronics.py`; pvlib's `irradiance.py` and `tools.py`.
6. `/workspace/tests/rust_twins/test_solar_thermal_system.py` and `harness.py`: the tests your crate must pass. A
   recorded trace is replayed **in order from the run's first timestep** on the component as built
   (`harness.replay_recorded_trace`, `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so
   a wrong constructor shows at the first call it changes.

## What to build

Change only `/workspace/rust/components/solar_thermal_system/solar_thermal_system/` (its `src/` and, if you need them,
dependencies in its `Cargo.toml`: add `hisim-hydronics`) and `Cargo.lock`. The Python module crate in its `python/`
folder is written and stays: it exposes the type `SolarThermalSystemTwin` of your crate's root, so keep that name. Do
not change the shared crates (`hisim-component`, `hisim-python-bridge`, `hisim-hydronics`), another crate,
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`, and do not depend on another component's crate; the gate
refuses it. If a shared crate lacks something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module: `solar_thermal_system.rs` (the configuration, the curve, the state and the
  component), `pvlib_irradiance.rs` (the two pvlib calls), `pumps.rs`, `part_load.rs`, `ports.rs`.
- Unit tests of what the harness does not show, as properties a reader can check (`system_docs/rust_coding_style.md`
  §7: round inputs, expected values that follow from the law the function implements, never a number copied from
  Python's output; agreement with Python is the harness's): the plane-of-array irradiance of a horizontal plane equals
  the global horizontal irradiance, a plane facing the sun at normal incidence receives the beam plus its share of the
  diffuse sky; the curve's heat at zero irradiance is zero and at the ambient temperature is `eta_0` times the
  irradiance; the stagnation temperature is where the curve's heat is zero; the lift solved on the curve gives back the
  curve's heat at the clamped flow (heat = flow × c_p × lift); the pump's flows scale with the area; the energy is power
  times the step length.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/solar_thermal_system/solar_thermal_system/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_solar_thermal_system-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_solar_thermal_system.py

# a full year of a real household in mixed mode against its golden (about two minutes)
HISIM_TWINS=solar_thermal_system python scripts/golden_check.py \
    --pairs household_gas_solar_thermal_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12, full-year runs of the three setups with a solar thermal system (the gas and the heat-pump building
sizers, the gas household) with this component in mixed mode at 900 s and 60 s against their goldens, clippy clean, and
no read of Python's internals.

## When you are done

Finish with a short report: what the component derives at construction, and from which Python it is ported; the last
results of the checks above; which outputs are not bit-identical and why; anything the guidelines, `hisim-component` or
`hisim-hydronics` made hard, missed or got wrong; and the clippy result.
