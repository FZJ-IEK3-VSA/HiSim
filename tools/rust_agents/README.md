# tools/rust_agents: local coding agents that convert HiSim components to Rust

The tooling of `roadmap/rust_ideas/renovisor_rust_engine_spec.md`: a container image a local model
works in through the Pi agent harness, a runner that gives one agent one conversion task in its own
worktree and container, and the tasks themselves. Python stays the master; an agent writes only
under `rust/` (D4 of the spec), and a task is accepted only when its gate passes.

## Build the image (once per machine, and after a pin changes)

Needs Docker, git and Python 3.9+ on the host; nothing else.

```bash
python tools/rust_agents/build_image.py --smoke --model
```

That builds `hisim-test:local` from the repository's `Dockerfile.test` (HiSim's whole Python
environment and the preinstalled LoadProfileGenerator, as in CI), then `hisim-rust-agent:latest` from
`tools/rust_agents/Dockerfile` on top of it (Rust with clippy, rustfmt, rust-analyzer and
cargo-nextest, maturin, hypothesis, Node, Pi), and runs `hisim-agent-check` in it: every Python
module and tool, `--smoke` a PyO3 module built with maturin and imported, `--model` the model
endpoint. `--skip-base` reuses the base image; `--help` lists the version overrides. The pins live in
the two Dockerfiles, each at least two weeks old when chosen.

The agent user in the image has your uid and gid, so the files an agent writes into a worktree are
yours.

## The model

The entrypoint writes Pi's `models.json` from the environment, so the image works with any
OpenAI-compatible endpoint (vLLM, SGLang, llama.cpp):

| Variable | Default |
|---|---|
| `HISIM_AGENT_MODEL_URL` | `http://host.docker.internal:8000/v1` (the host's port 8000) |
| `HISIM_AGENT_MODEL_ID` | `deepseek-v4.1-flash` |
| `HISIM_AGENT_API_KEY` | `local` |
| `HISIM_AGENT_CONTEXT_WINDOW` | `524288` |
| `HISIM_AGENT_MAX_TOKENS` | `32768` |
| `HISIM_AGENT_THINKING` | `high` |

`run_agent.py` passes the first two and the thinking level from its options.

## Run a task

```bash
python tools/rust_agents/run_agent.py tools/rust_agents/tasks/hydronics --name hydronics-1
python tools/rust_agents/run_agent.py tools/rust_agents/tasks/hydronics --name hyd --repeat 8 --parallel 8
```

Each run goes to `~/hisim-agent-runs/<name>/` (`--runs`): a detached git worktree of the repository at
`--commit`, mounted read-only at `/workspace` except `rust/`; the task at `/task`, read-only, with its
`holdout/` hidden under an empty tmpfs; Pi's JSON event stream in `logs/events.jsonl` and its session
in `logs/session/`. After the session, `logs/summary.json` holds the turns, the tool calls by tool and
how many failed, the tokens, any tool-call markup that leaked into plain text (a tool call the server
did not parse), and any file written outside `rust/`. Then the gate runs in a fresh container that
sees `rust/` read-only and the held-out cases; its log is `logs/gate.log`. `--gate-only` re-runs the
summary and gate of an existing run. Remove a finished run with
deleting its directory: the run's checkout is a one-commit shallow clone of a snapshot, not a git worktree. A task's
`hide.txt` lists repository paths the snapshot leaves out, so no file and no history of them is in the container.

`--seed-rust DIR` starts the worktree's `rust/` with the crates in `DIR` (earlier twins a task builds on). Containers
get 4 CPUs and 16 GB each by default (`--cpus`, `--memory`), the gate 8 CPUs and 48 GB (`--gate-cpus`,
`--gate-memory`), since it runs full-year simulations. A session and a gate each run for at least a day before
they are killed (`--timeout`, `--gate-timeout`): a shorter value is raised to 86400 s, with a note. The Cargo registry and the
HiSim cache are shared named volumes (`hisim-agent-cargo-registry`, `hisim-agent-hisim-cache`), so
crates and weather data are downloaded once.

## A task

A directory with `brief.md` (the agent's message: the contract and how to check it), `check_twin.py`
(the differential check the agent runs, Python against Rust), `gate.sh` (the host's verdict) and
optionally `holdout/` (cases only the gate sees).

The worktree's `rust/` is the repository's Cargo workspace: the shared crates `hisim-component` (the twin trait, the
hand-over, ports, state records, Python's numerics) and `hisim-python-bridge` (the PyO3 macro), one plain crate per twin,
and under `python/` one small crate per twin that makes it the Python module. A conversion writes its twin's crate
only; a gate refuses a change to the shared crates or the workspace manifest, and any crate but the PyO3 ones that
depends on pyo3.

`tasks/hydronics/` was the first (step 1): a Rust twin of `hisim/hydronics.py` as the PyO3 module
`hisim_rust_hydronics`. It records that step and predates the workspace: its brief and gate ask for a standalone
crate with its own PyO3 layer, which the committed `rust/hydronics` and `rust/hydronics/python` now
split in two. Its check is itself checked: a Python stand-in that forwards to `hisim.hydronics` passes
bit-identically, and one with a left-to-right sum instead of `math.fsum` fails on the held-out cancellation cases.
`check_twin.py` still checks the committed module.

`tasks/heat_pump/` converts `MoreAdvancedHeatPumpHPLib` to the PyO3 module `hisim_rust_heat_pump`. Its first run
was the pilot of the spec (D6), whose brief is kept as `brief_pilot.md`; the current `brief.md` asks for the twin on
the shared crate and `system_docs/rust_coding_style.md`, with the committed twin's source hidden (`hide.txt`). Its
traces are generated, not committed: run `tasks/heat_pump/make_traces.sh` once. Its gate builds the workspace, runs
the heat pump's harness (`tests/rust_twins/`) with the visible and the held-out traces, and runs the four heat-pump
golden setups for a full year at 900 s and 60 s in mixed mode on the twin:

```bash
python tools/rust_agents/run_agent.py tools/rust_agents/tasks/heat_pump --name hpt --repeat 4 --parallel 4
```

`tasks/building/` converts `Building` (`hisim/components/building/building.py`, the EN ISO 13790 5R1C zone) to the
PyO3 module `hisim_rust_building`. The committed crate `rust/components/building` is a placeholder that refuses every
hand-over, so the workspace builds; the task hides its source (`hide.txt`) and asks for the twin. The hand-over carries
the run's solar-gain series and the device-heat inputs in their summation order (`building_extra` in
`hisim/rust_engine/twins.py`). Its traces are generated by `tasks/building/make_traces.sh`; its gate runs the
building's harness (`tests/rust_twins/test_building.py`) with the visible and held-out traces and four golden setups
with a building for a full year at 900 s and 60 s in mixed mode.

`tasks/hot_water_storage/` converts `SimpleHotWaterStorage` (the space-heating buffer of
`hisim/components/simple_water_storage.py`) to the PyO3 module `hisim_rust_hot_water_storage`, on the shared crate and
the hydronics twin `rust/hydronics`, which the gate keeps unchanged. The committed crate
`rust/components/simple_water_storage/simple_hot_water_storage` is a placeholder that refuses every hand-over; the task hides its source. The hand-over
adds the temperature input the buffer's installation location picks and where its standby loss goes
(`hot_water_storage_extra` in `hisim/rust_engine/twins.py`). Its traces are generated by
`tasks/hot_water_storage/make_traces.sh`; its gate runs the buffer's harness (`tests/rust_twins/test_hot_water_storage.py`:
the iterated mixed node at 60 s, the start-of-step node at 900 s, the mass-mixing path, three locations, series and
parallel) with the visible and held-out traces and four golden setups with a buffer for a full year at 900 s and 60 s in
mixed mode.

`tasks/ems/` converts the energy manager `L2GenericEnergyManagementSystem`
(`hisim/components/controller_l2_energy_management_system.py`) to the PyO3 module `hisim_rust_ems`, from the
placeholder crate `rust/components/controller_l2_energy_management_system` whose source it hides. The manager's ports are grown by the wiring, so its hand-over
carries what its first step derives from them, by port name: the ranked participants with their component types and
dispatch outputs, the channels' inputs in summation order, the battery-limit and heat-pump inputs, or the wiring's
refusal (`ems_extra` in `hisim/rust_engine/twins.py`); the stand-in grows the dynamic ports again. Its traces are
generated by `tasks/ems/make_traces.sh`, two of them starting after the first step; its gate runs the harness
(`tests/rust_twins/test_ems.py`) with the visible and held-out traces and four golden setups with an energy manager
(heat pump, heat pump with solar thermal, electric heating, `dynamic_components`) for a full year at 900 s and 60 s in
mixed mode.

`tasks/engine_loop/` asks for the timestep loop itself, not a twin: the crates `rust/simulator` (the loop in plain
Rust) and `rust/simulator/python` (the module `hisim_rust_engine`), whose placeholder sources it hides. The
contract is the docstring of `hisim/rust_engine/rust_loop.py`, and `hisim/rust_engine/engine_standin.py` is its
Python reference. Its gate runs `tests/test_rust_loop.py` (the protocol on 400 generated plans, call by call against
the stand-in, and winter days bit for bit against the Python loop), the full-year 900 s goldens of every golden setup
on the loop, and the heat-pump goldens with the heat pump native in it.

`tasks/dhw_storage/` converts `SimpleDHWStorage` (`hisim/components/simple_water_storage.py`, the household's
domestic-hot-water tank: a fully mixed node with two charging coils and a tap valve solved on its own step mean) to the
PyO3 module `hisim_rust_dhw_storage`, on top of the converted `rust/hydronics`. The committed crate
`rust/components/simple_water_storage/simple_dhw_storage` is a placeholder that refuses every hand-over; the task hides its source (`hide.txt`). The
hand-over adds the temperature input the tank's installation location picks (`dhw_storage_extra`). Its traces are
generated by `tasks/dhw_storage/make_traces.sh`; its gate allows changes to the twin's two crates only and runs the
tank's harness (`tests/rust_twins/test_dhw_storage.py`) with the visible and held-out traces and four golden setups
with a hot-water tank (one with a solar coil) for a full year at 900 s and 60 s in mixed mode.

`tasks/electricity_meter/` converts `ElectricityMeter` (`hisim/components/electricity_meter.py`) to the PyO3 module
`hisim_rust_electricity_meter`. The committed crate `rust/components/electricity_meter` is a placeholder that refuses every
hand-over; the task hides its source. The meter's inputs are grown by the wiring and each is read with a factor that
the energy port of its source decides (-1 for the battery's discharging power), so its hand-over carries what its
first step derives, by input name in summation order: the production and consumption readings with their factors, a
district meter's building inputs, or the wiring's refusal (`meter_extra` in `hisim/rust_engine/twins.py`). Its
harness (`tests/rust_twins/test_electricity_meter.py`) gives the fake sources their energy ports (`source_ports` in
`harness.py`) and covers every line and branch of the step code. Its traces are generated by
`tasks/electricity_meter/make_traces.sh`; its gate allows changes to the twin's two crates only and runs the harness
with the visible and held-out traces and four golden setups with a meter (the heat-pump household with and without a
car, `dynamic_components`, `basic_household`) for a full year at 900 s and 60 s in mixed mode.

`tasks/gas_meter/` and `tasks/fuel_meter/` are the first components converted **whole from the start** (D18): their
twins `gas_meter` and `fuel_meter` are registered with no extra, so the hand-over is the interface and the ports as
wired from the beginning, and the placeholder crates `rust/components/gas_meter` and `rust/components/fuel_meter` hide nothing.
The gas meter sorts its grown inputs into four channels (gas burned and produced, each in Wh or as a mass flow in kg/s
converted by the gas's lower heating value) and refuses an input whose own unit is not its channel's, which is why a
grown input's hand-over entry carries its load type and unit. The fuel meter sums its one channel. Their harnesses
(`tests/rust_twins/test_gas_meter.py`, `test_fuel_meter.py`) cover every line and branch of the step code; the traces
are generated by each task's `make_traces.sh`; each gate runs the harness with the visible and held-out traces and four
golden setups with that meter (RenoVisor's gas and hydrogen systems with `dynamic_components`, resp. its oil, pellet,
wood-chip and district-heating systems) for a full year at 900 s and 60 s in mixed mode.

`tasks/district_heating/`, `tasks/district_heating_controller/`, `tasks/electric_heating/` and
`tasks/electric_heating_controller/` convert the two dual-circuit generators without a boiler, `DistrictHeating` and
`ElectricHeating`, and their controllers, whole from the start like the meters (placeholder crates
`rust/components/generic_district_heating/district_heating`, `rust/components/generic_district_heating/district_heating_controller`, `rust/components/generic_electric_heating/electric_heating`,
`rust/components/generic_electric_heating/electric_heating_controller`; twins of the same names, no extra). The two generators keep no state: each
step runs the hot-water circuit (the substation's pump carries its connected load over a fixed 100 K lift, the
electric heater regulates its power by the lift and caps its supply) and the space-heating circuit, from the mode and
lifts their controller publishes, and the physics crates depend on `hisim-hydronics` for the water arithmetic. The two
controllers are the diverter valve of `hisim/components/dual_circuit_system.py`: their one state is the mode, latched
by a running hot-water charge, and their constructor refuses a hysteresis outside (0, 60) K, which their harnesses
check on a hand-over that carries one. A hot-water mode on a generator built without hot-water preparation raises
Python's `AttributeError` (it has no set-temperature input), which the twins refuse alike. Each of the two systems
with these components (`household_district_heating_building_sizer`, `household_electric_heating_building_sizer`)
gives its tasks' traces, six per task, two of them with the controller's parallel option switched off so hot water and
space heating take turns; each gate runs that system's five goldens (full year at 900 s and 60 s, July week at 60 s,
first week at 900 s and 60 s) in mixed mode.

`tasks/weather/` makes the accepted twin of the weather's step the first whole component that reads prepared data
(D19, bead 4fhq.61): from its configuration it reads the data file's station header, hashes the file, computes the key
of the processed series with `hisim-cache` and reads that entry from the cache directories the whole hand-over now
carries (`simulation_parameters.cache_directories`); a missing entry, or one without its metadata, is refused naming
the key until the producer is ported (bead 4fhq.62). Builds and tests need the producer manifest
(`HISIM_PRODUCER_MANIFEST`), which the gate writes in the image; the traces are recorded with the agent's cache volume
as their cache directory, so the component replaying one finds its entry. The harness covers every data source the
repository ships; the gate adds full years of four golden setups (Seville's NSRDB house among them) at 900 s and 60 s
and two July weeks.

`tasks/pv_system/` and `tasks/building/` make the accepted twins of the PV system's and the building's steps whole
components that read prepared data keyed on another component's value (D20, bead 4fhq.61): each declares it reads the
simulation repository entry `weather_series_artifact_key` (`TwinSpec.reads`), the whole hand-over carries it as the run's
weather published it, and the key of the PV series and of the building's solar gains holds it, so a change to the
weather moves both keys. The PV system hashes its module and inverter databases below the inputs directory; the
building derives its envelope from its configuration and the TABULA table and computes its window geometries, which are
key material bit for bit. A missing entry, or one without its metadata, is refused naming the digest until the
producers are ported (beads 4fhq.63, 4fhq.64). Python's preparation of either also reads the weather's run-window
series, which only the producer needs: a stand-in rebuilt from the hand-over reads them from the weather's cache entry
by the digest (`TwinSpec.standin_repository` names `standin.weather_run_window_from_cache`). The harnesses build each component
beside a real weather that shares its repository; the traces are recorded with the cache volume, and each gate runs
four golden setups for a full year at 900 s and 60 s.

`tasks/utsp_connector/` does the same for the occupancy (bead 4fhq.61): in `USE_PREDEFINED_PROFILE` mode, the one every
RenoVisor calculation runs, it reads the shipped CHR01 files below the run's inputs directory, which the whole
hand-over now carries (`simulation_parameters.inputs_directory`); in the generator's modes it finds every request's
entry by the legacy key, the key view written in the configuration's declared field order, and refuses missing entries
naming their digests until Rust runs the generator itself (bead 4fhq.65). It may extend `hisim-cache`'s occupancy
reader, so its gate reruns the cache key and reader harnesses. `basic_household` and `dynamic_components` run the
shipped profile, and the recorder switches three runs of setups on the generator to it, so five of the nine traces and
two of the gate's four golden setups read it; the harness's generator cases use the one cached household and year
(CHR01, 2021) and never run the generator.

`tasks/generic_boiler/` and `tasks/generic_boiler_controller/` convert the last two components of RenoVisor's gas, oil,
pellet, wood-chip and hydrogen systems that had no Rust, `GenericBoiler` and `GenericBoilerController`, whole from the
start (twins `generic_boiler` and `generic_boiler_controller`, placeholder crates `rust/components/generic_boiler/generic_boiler` and
`rust/components/generic_boiler/generic_boiler_controller`, nothing hidden). The boiler derives its combustion efficiency curve (the
sourced test points of its fuel, type and vintage, the size law, the calorific bases, a stated seasonal efficiency),
its burner's power band on the fuel's reported basis, its pump's largest flow and its burner's minimum times from its
configuration and the step length; its memory is the burner's state, lit or out and since when. The controller is an
explicit-state controller (`hisim_component::explicit_state_controller`) whose part-load rules follow from the part-load
threshold and which store inputs are wired. Their harnesses (`tests/rust_twins/test_generic_boiler.py`,
`test_generic_boiler_controller.py`) cover every reachable line and branch of the step code, the construction's
refusals included (the twin built from a valid hand-over carrying the refused configuration); the traces of each task's
`make_traces.sh` add a boiler without hot water (`basic_household_only_heating`) and one on the heat distribution
system's flow (`gas_boiler_household`) to the held-out set; each gate runs the harness with the visible and held-out
traces and the five boiler setups for a full year at 900 s and 60 s in mixed mode.

`tasks/solar_thermal_system/` and `tasks/solar_thermal_system_controller/` convert the last two components of the
systems with a solar thermal collector, `SolarThermalSystem` and `SolarThermalSystemController`, whole from the start
(twins `solar_thermal_system` and `solar_thermal_system_controller`, placeholder crates
`rust/components/solar_thermal_system/solar_thermal_system` and
`rust/components/solar_thermal_system/solar_thermal_system_controller`, nothing hidden). Neither reads the simulation
repository or the cache (D19, D20): the weather's irradiance and sun position reach the collector through its ports.
The collector computes the irradiance on its plane with pvlib's isotropic sky, whose numpy trigonometry Rust may not
match in the last bit, so its harness and its trace replay accept Rust within D7's tolerance; everything after the
irradiance is plain arithmetic. The controller switches the pump with two hysteresis bands and a full-storage stop and
requests a part-load ratio above the threshold. Their harnesses (`tests/rust_twins/test_solar_thermal_system.py`,
`test_solar_thermal_system_controller.py`) cover every line of both steps; each task's `make_traces.sh` records three
visible and three held-out runs of the three setups with a solar thermal system (the gas and the heat-pump building
sizers, the gas household), and each gate runs those three for a full year at 900 s and 60 s in mixed mode.

`tasks/heat_pump_controller_sh/` and `tasks/heat_pump_controller_dhw/` convert the heat pump's two controllers,
`MoreAdvancedHeatPumpHPLibControllerSpaceHeating` and `MoreAdvancedHeatPumpHPLibControllerDHW`, to the PyO3 modules
`hisim_rust_heat_pump_controller_sh` and `hisim_rust_heat_pump_controller_dhw`, from the placeholder crates
`rust/components/more_advanced_heat_pump/controller_space_heating` and `rust/components/more_advanced_heat_pump/controller_dhw` whose sources they hide. Both are
explicit-state controllers (`hisim/explicit_state_controller.py`): their state is one record behind two references,
which the hand-over names by reference (`explicit_state_paths` in `hisim/rust_engine/twins.py`), and each twin mirrors
that base class in its own crate. The space-heating controller also carries the start-of-step part-load rule of
`hisim/part_load.py` and PV mode; the hot-water controller the hot-water priority limit of
`hisim/components/dual_circuit_system.py`. Their traces are generated by each task's `make_traces.sh`; each gate
allows changes to the twin's two crates only and runs its harness (`tests/rust_twins/test_heat_pump_controller_sh.py`,
`test_heat_pump_controller_dhw.py`; branch coverage of the step code 93.5 % and 100 %, the rest unreachable) with the
visible and held-out traces and the four heat-pump golden setups for a full year at 900 s and 60 s in mixed mode.

`tasks/battery/` converts `Battery` (`hisim/components/advanced_battery_bslib.py`, the AC-coupled battery on bslib's
`ACBatMod`) to the PyO3 module `hisim_rust_battery`. The twin mirrors bslib 0.7's equations, as the heat pump's mirrors
hplib's: the hand-over carries the numbers `ACBatMod` computes with after its `__init__`, bslib's release and its
hysteresis flag (`battery_extra`), and the twin refuses another release. The committed crate `rust/components/advanced_battery_bslib` is a
placeholder that refuses every hand-over; the task hides its source. Its traces are generated by
`tasks/battery/make_traces.sh` (`dynamic_components` gives one per battery); its gate allows changes to the twin's two
crates only and runs the harness (`tests/rust_twins/test_battery.py`: SG1 at four sizes and both step lengths, the
Siemens system S2, set points around the minimum and rated power, NaN and infinite ones, a battery charged until full
and one discharged below empty) with the visible and held-out traces and four golden setups with a battery
(`dynamic_components` among them) for a full year at 900 s and 60 s in mixed mode. The harness covers 95.2 % of the
step code's branches, bslib's included.

`tasks/inspect/` is step 1 of the conversion protocol (`roadmap/rust_ideas/conversion_protocol_spec.md`, §4.2), the
inspection a component gets before its conversion, and it changes nothing. `tasks/inspect/make_task.sh NAME CLASS
ENERGY_SYSTEM...` runs the mechanical checks (`python tools/rust_agents/inspection.py`, `tools/rust_agents/inspection.py`)
on a few January days of the energy systems in the agent image: the step code with what the run did not reach, the
trace replayed in recorded and shuffled order, and the static checks over exactly that code. It writes the generated
task `tasks/inspect/NAME/` (not committed) with the brief rendered from `brief_template.md`. The agent reads the step
code against the checklist and writes `/logs/findings.json`; the gate checks its form only (every checklist item
answered, every finding with a file, a line inside it, a class, and for a blocking one the criterion of §4.3). The
snapshot leaves out the beads, the Rust plans, the twins' harnesses and the conversion tasks (`hide.txt`), so an
inspection finds defects instead of copying earlier notes about them.

`tasks/heating_curve/` converts `HeatingCurveController` (`hisim/components/heating_curve.py`, the L2 controller that
sets the space-heating supply temperature and the heating season) to the PyO3 module `hisim_rust_heating_curve`. The
curve holds no state and sets nothing in a forced pass; its hand-over adds nothing to the common one
(`heating_curve_extra`). The committed crate `rust/components/heating_curve` is a placeholder that refuses every hand-over;
the task hides its source. Its traces are generated by `tasks/heating_curve/make_traces.sh`; its gate allows changes to
the twin's two crates only and runs the harness (`tests/rust_twins/test_heating_curve.py`: the three emitter types, the
three thresholds, two design days, a room below the cooling floor, both step lengths; every branch point hit exactly,
both refusals, NaN and infinite inputs; every line and branch of the step code) with the visible and held-out traces
and four golden setups with a heating curve (the heat-pump, gas, electric-heating and only-heating households) for a
full year at 900 s and 60 s in mixed mode.

`tasks/pv_system/` converts `PVSystem` (`hisim/components/generic_pv_system/pv_system.py`) to the PyO3 module
`hisim_rust_pv_system`. Its preparation (pvlib or the cache) stays Python; the hand-over carries the three series of
ratios to the peak power the step indexes by timestep, where the inverter's loss goes, and whether predictive control
publishes a forecast, which the twin refuses (`pv_system_extra`). The committed crate `rust/components/generic_pv_system` is a
placeholder that refuses every hand-over; the task hides its source. Its traces are generated by
`tasks/pv_system/make_traces.sh`; its gate allows changes to the twin's two crates only and runs the harness
(`tests/rust_twins/test_pv_system.py`: three peak powers, the three locations, 60 s, 900 s and 3600 s, NaN, huge and
subnormal ratios, repeated and forced passes, a timestep past the series) with the visible and held-out traces and
four golden setups with a PV system for a full year at 900 s and 60 s in mixed mode.

`tasks/weather/` converts `Weather` (`hisim/components/weather/weather.py`) to the PyO3 module `hisim_rust_weather`.
Its preparation (the weather file, the cache and the producer) stays Python; the hand-over carries the twelve series
over the run's window, so the twin reads row `timestep`, the timestep the step last published, its one state path, and
whether predictive control writes the 24 h forecast into the simulation repository, which the twin refuses
(`weather_extra`). The committed crate `rust/components/weather` is a placeholder that refuses every hand-over; the task
hides its source. Its traces are generated by `tasks/weather/make_traces.sh` (windows from 1 January and from later
rows, 60 s, 900 s and 3600 s); its gate allows changes to the twin's two crates only and runs the harness
(`tests/rust_twins/test_weather.py`: 60 s, 900 s and 3600 s, windows from row 0 and later rows, NaN, huge, subnormal
and negative values, repeated and forced passes, timesteps out of order, a timestep past the window, a forecasting
weather) with the visible and held-out traces and four golden setups for a full year at 900 s and 60 s in mixed mode.

`tasks/heat_distribution/` converts `HeatDistribution` (`hisim/components/heat_distribution_system.py`, the water
circuit between the generator or buffer and the rooms) to the PyO3 module `hisim_rust_heat_distribution`. The
hand-over adds nothing (`heat_distribution_extra`): the attributes hold the position, the design flow, whether cooling
is enabled, the floor area, the water's properties and the state record. The committed crate
`rust/components/heat_distribution_system/heat_distribution` is a placeholder that refuses every hand-over; the task hides its source. Its traces
are generated by `tasks/heat_distribution/make_traces.sh` (behind a buffer and pumping without one, 60 s and 900 s, in
and out of the heating season); its gate allows changes to the twin's two crates only and runs the harness
(`tests/rust_twins/test_heat_distribution.py`: the four positions, cooling enabled or not, 60 s, 900 s and 3600 s,
free convection, zero, negative, subnormal and huge flows, the clamp at the room, an unwired requested ratio, extreme
inputs and the refusals) with the visible and held-out traces and four golden setups with a heat distribution system
(two behind a buffer, two without) for a full year at 900 s and 60 s in mixed mode.

`tasks/utsp_connector/` converts `UtspLpgConnector` (`hisim/components/loadprofilegenerator_utsp_connector.py`, the
occupancy) to the PyO3 module `hisim_rust_utsp_connector`. Building it (the LoadProfileGenerator's profiles from the
shipped file, the cache, the local LPG or a server) stays Python; the hand-over carries the five series the step
indexes by timestep, the constants of its warm-water branch, and whether predictive control writes the 24 h forecast
into the simulation repository, which the twin refuses (`utsp_connector_extra`, removed once the occupancy became whole). The committed crate
`rust/components/loadprofilegenerator_utsp_connector` is a placeholder that refuses every hand-over; the task hides its source. Its traces are
generated by `tasks/utsp_connector/make_traces.sh`; its gate allows changes to the twin's two crates only and runs the
harness (`tests/rust_twins/test_utsp_connector.py`: 60 s, 900 s and 3600 s, NaN, huge, subnormal and negative values,
repeated and forced passes, the warm-water inputs wired, half wired and unwired, a supply at the return's temperature,
refused with ZeroDivisionError, a timestep past the series, a forecasting occupancy) with the visible and held-out
traces and four golden setups with an occupancy for a full year at 900 s and 60 s in mixed mode.

`tasks/heat_distribution_controller/` converts `HeatDistributionController` (`hisim/components/heat_distribution_system.py`,
the L1 controller of the circuit's valve and, behind a buffer above the part-load threshold, of the circuit's fraction by
the floor rule) to the PyO3 module `hisim_rust_heat_distribution_controller`. It is an `ExplicitStateController`: its
state record (the valve's mode and the published state) behind the base's two references is its whole memory, and a
forced pass republishes the last unforced pass's state. The hand-over adds the actual-ratio input's full name, which
its refusal names (`heat_distribution_controller_extra`). The committed crate `rust/components/heat_distribution_system/heat_distribution_controller`
is a placeholder that refuses every hand-over; the task hides its source. Its traces are generated by
`tasks/heat_distribution_controller/make_traces.sh`; its gate allows changes to the twin's two crates only and runs the
harness (`tests/rust_twins/test_heat_distribution_controller.py`: heating only and with cooling, 60 s, 600 s (the
threshold) and 900 s, every valve transition with zeros of both signs and NaN, the floor rule's every case, forced
steps, also from a run's first step, unwired buffer, room and ratio inputs, extreme inputs and the refusal of an actual
ratio outside [0, 1]) with the visible and held-out traces and four golden setups with a heat distribution controller
for a full year at 900 s and 60 s in mixed mode.

`tasks/wiring_loop_plan/` and `tasks/cache_readers/` are the first two layers of the run without Python (spec §4.8),
not twins, and each writes one plain crate behind a PyO3 module that is already written. `wiring_loop_plan` writes
`rust/energy_system`: the loop plan (output slots with Python's skip rule for dynamic outputs, input sources, the
evaluation order with its physics and L2 cycles, the pass limit) from the wired system `tests/rust_references/wired_system.py`
exports; its gate runs `tests/test_rust_wiring.py` (hand-made and ten times the visible number of generated systems,
generated graphs, refusals, and the plans of all 23 golden setups at 900 s and 60 s). `cache_readers` writes
`rust/caching`: the weather's, the PV system's and the building's solar-gain cache CSVs read into what the
components hold, the weather's window looked up as `WindowOffset.resolve` does; its gate runs
`tests/test_rust_cache_readers.py` (files written as the producers write them, with NaN, signed zeros, subnormal and
huge values, the refusals, and the cache files every golden setup at 900 s and 60 s reads). Both references are Python
stand-ins written from the JSON or the file alone (`plan_from_wired_system`, `tests/rust_references/cache_readers.py`),
which the harnesses check against the simulator and the components themselves. The two tasks touch different crates
and run in parallel. Their gates run the tests in a writable copy of the checkout whose default cache
is the warm cache volume: the suite clears `HISIM_CACHE_*`, and a golden build needs a writable cache directory.
`tasks/occupancy_reader/` adds to `rust/caching` the occupancy's cache entries (the LoadProfileGenerator's JSON
minute profiles) read into its five series: the minutes on standard time with the spring hour dropped and the autumn
hour twice, the window, the averaging with Python 3.11's `sum`, the sum over households. Its reference
`occupancy_series` calls the component's own methods; its gate runs the same harness, the earlier readers included.
`tasks/wiring_planner/` adds to `rust/energy_system` the planner of an energy-system file's wires (bare items, explicit
wires, aggregator feeds and the ports they grow) from the constructed system `tests/rust_references/constructed_system.py`
exports, ending in the wired system the loop plan is computed from. Its reference runs Python's real `WiringPlanner`
over proxy components rebuilt from the JSON alone; its gate runs `tests/test_rust_wiring_plan.py` (the 23 golden
setups against the real planner and the connected simulator, systems generated from five committed constructed
systems) and `tests/test_rust_wiring.py`.
`tasks/wiring_rules/` adds the wiring rules of the setup rules (`hisim/setup_rules/wiring.py`): the planner records
its refusals and plans on, and the rules, the registry's order, skips and sort, and every message (the catalogue's
"Did you mean" hint through a port of `difflib`) judge the plan. Its reference runs Python's real planner and rules
over the proxies; its gate runs `tests/test_rust_wiring_rules.py` (the 23 golden setups and a corpus of 45 golden
files broken in one place, each against the real build's findings, and systems generated from the committed
constructed systems), and the planner's and the loop plan's tests.

`tasks/realized_record/` (bead 4fhq.71, spec §4.10) adds to `rust/energy_system` the reading of a realized record and
its `realized.simulation.yaml`: the components with their realized configurations in the form a whole hand-over
carries, their input items, and the run's parameters, the first step of a run without Python. Its reference,
`tests/rust_references/realized_record.py`, runs Python's own stages up to configuring (and refuses a record that left a
field to size, as its re-run would); the config manifest (`tests/rust_references/config_manifest.py`, committed as
`rust/energy_system/config_manifest.json`) gives the reader each configuration class's fields, enum members and paths
and each component class's spellings. Its gate runs `tests/test_rust_realized_record.py` (the 23 golden setups at 900 s
and 60 s, six broken records, the manifest's freshness) and the crate's three wiring harnesses.

**Unit-test conversions (`tasks/unit_tests_<crate>/`, bead 4fhq.68).** The crates converted before
`system_docs/rust_coding_style.md` §7 changed carry unit tests with numbers pasted from Python's output. One task per
crate rewrites them as properties a reader can check; `tasks/_unit_tests_template/` holds the brief, the gate and
`literals.sh`, and `task.env` names the crate, its package, its PyO3 module and its harness. The gate requires the
crate's code byte-identical up to every `#[cfg(test)]`, no float literal with ten or more digits after the point in
the test code unless its line says `// source:`, a clean build, and the component's harness green on Rust with the
traces copied from the component's own task (`traces/`, not committed).

**Weather producer (`tasks/weather_producer/`, bead 4fhq.62).** The first producer task of D19: Rust computes the
weather's full-year frame from the data source's raw file on a cache miss, in the crate
`rust/components/weather/calculation/` (beside the component's crate, as `calculation.py` lies beside `weather.py`),
with Python's `produce_weather_series` as the oracle. Its harness, `tests/rust_producers/test_weather_series.py`
(`HISIM_PRODUCER_IMPLEMENTATIONS`, `HISIM_PRODUCER_REQUIRED`), compares 17 full years over every shipped data source
and a synthetic ERA5 year, the labels and every column exactly except those its `TOLERATED` table names with a reason
(the sun position, which runs numpy's AVX512 `arctan2`, `arcsin` and `tan`, and the direct normal irradiance computed
from it), which agree within D7's tolerance. The gate runs the committed harness, so the table is not the task's to
widen. No traces: the cases are inputs, not runs.

**Declarations (`tasks/declare_<twin>/`, bead 4fhq.72).** A run without Python wires a system from what each component
declares (spec §4.10). One task per whole twin implements `Component::declare` from the realized configuration and the
simulation parameters, equal to `tests/rust_references/declarations.py`'s `declaration_of`.
`python tools/rust_agents/make_declare_tasks.py` writes the tasks from `tasks/_declare_template/` (run it in the
checkout that holds the twins' recorded traces: it copies each twin's into its task's `traces/`). The gate requires
only the crate changed, the declaration of every instance in every golden setup at 900 s and 60 s equal to Python's
(`tests/rust_twins/test_declarations.py`, `HISIM_DECLARATIONS_REQUIRED`), and the component's harness still green on
Rust with its traces.
