# Spec: every HiSim run prepares its fixed input series in one phase before sizing

Status: draft. D1 to D7 are decided (owner, 2026-12-21); everything in §4 is proposed and becomes a decision when
the owner agrees; nothing is built. Owner: Noah Pflugradt. Epic: to be created under `hisim-caching-hi1` (§9).
Builds on: `roadmap/cache_service_spec.md` (producer keys, §3 and §12), the UTSP removal (#1552), renovisorissues
#146 (the backend's pylpg service).

## 1. Problem

A run needs several series that depend only on fixed inputs: the household's LoadProfileGenerator result, the
weather, the PV power ratios, the building's solar gains through its windows, the cars' driving profiles. Today
each component fetches or computes its own in `i_prepare_simulation`, after sizing, one component after the other.
Read on `lpg/remove-utsp` at `34973bb92`:

- **The LPG cannot be batched.** `UtspLpgConnector.build` asks for one household, waits, then asks for the next.
  The backend's pylpg service (#146) wants all jobs submitted first and waited for afterwards. A failure of the
  third household is reported after the first two were waited for and after sizing ran.
- **The order is positional.** `Simulator.prepare_calculation` prepares components in the order the setup added
  them. The PV system and the building read the weather's series from the SimRepository, so the weather must be
  added first; the car reads its profile from the SimRepository, so its occupancy must be added first
  (`CarProfileHandover`). Nothing declares these dependencies.
- **Sizing loads a profile on the side.** The battery's capacity law reads
  `household_electricity_consumption_in_kwh_per_year`. Its contribution
  (`UtspLpgConnectorConfig.household_electricity_facts`) constructs a whole connector component to read the
  profile and leaves it in the SimRepository, which the executor creates before sizing for this one purpose
  (`ContributionContext.simulation_repository`). RenoVisor's `translate.py` constructs the component the same way.
- **Chained cache keys travel as sizing facts.** `weather_identity` (PV, building) and `occupancy_identity` (car)
  are sized fields whose only job was to put the upstream into a configuration-hash cache key. The producer keys of
  the weather, PV and solar gains no longer read them; 42 energy-system files still record `weather_identity`, and
  the translator has to delete it (`translate_editor.py`) so a Dublin building is not pinned to Aachen.
- **The LPG cache is keyed on the component's configuration**, not on the LPG's input record. On 2026-12-20 a
  change in HiSim's code made every CI run compute dozens of LPG profiles anew. The cause was not traced.
- **The connector does too much**: 2,080 lines, of which acquisition, caching and file parsing are the larger
  part, and it hands the cars their profiles through the SimRepository instead of a port.

## 2. Decisions

**D1 — Every calculation runs a preparation phase after its configurations are read and before sizing, once, in
both input modes (energy-system file, Python setup) and in the RenoVisor run** (owner, 2026-12-21). The phase
fetches or precomputes every series that depends only on fixed inputs: the LPG household results, the weather
series, the PV power ratios, the building's solar gains through windows, the wind-turbine series (an upgrade from
the per-operating-point memo) and the car driving profiles. Consequence: a component's `i_prepare_simulation` only
looks up finished series.

**D2 — The hplib heat-pump memo and the solar-thermal precalculation are not part of the phase** (owner,
2026-12-21). Both depend on values of the convergence loop (the return temperature, the collector inlet
temperature), so they are not functions of fixed inputs.

**D3 — The LPG is batched** (owner, 2026-12-21). Every configuration states its LPG job descriptions (calcspecs);
the store removes duplicates, takes what is cached, submits all the rest at once and then waits. Failures are
reported together, before sizing.

**D4 — The LPG connector is split by proposal B** (owner, 2026-12-21): a service layer `hisim/lpg/` that is not a
component (the calcspec record, one source class per source, the result reader, a store keyed by calcspec, the
conversion to run series); the household connector stays a data source; each car gets a new data source
`CarDriving`. Consequence: the SimRepository route for car profiles goes, and a car needs no occupancy component
beside it.

**D5 — The LPG service address is a `SimulationParameters` field** (owner, 2026-12-21). Its default is the
backend's fixed HTTPS URL; a `unix://` address is accepted. Only the key comes from the environment, as
`RENOVISOR_LPG_KEY`. Reason: it is one fixed server, and a switch belongs at the call site, not in a side channel.

**D6 — CI caps the LPG profiles it newly computes per run** (owner, 2026-12-21). The store counts them in the
preparation phase; CI fails above a small cap and names the jobs. Reason: a change that alters many calcspecs must
stop at review.

**D7 — HiSim keeps no archive of LPG profiles** (owner, 2026-12-21). The LPG is deterministic: the same pylpg
version and the same seed reproduce a profile. The caches (HiSim's and the service's) are an optimisation only.

## 3. Terms

- **LPG**: the LoadProfileGenerator, the external program that simulates a household's behaviour for a year.
  **pylpg**: the Python package that downloads and runs it.
- **Calcspec**: the LPG's input record for one household run: household, first and last day, energy intensity,
  travel route set, transportation device set, charging station set, random seed, LPG release.
- **Minute profile**: the LPG's series at one value per wall-clock minute of the requested year, before the run's
  window and timestep are applied.
- **Run series**: a series with one value per timestep of the run: cut to the run's window, averaged to its
  timestep.
- **Preparation step**: one declared computation of the phase. It has a kind, a request and a result.
- **Request**: the frozen record a step's result is a pure function of (the "calculation DTO" of the cache service
  spec §3.1). Its canonical JSON is key material.
- **Prepared key**: the digest a step's result is filed under, in memory and in the cache.
- **Sized field**: a configuration field the sizing engine fills from facts of the surrounding system
  (`sized_field(rule=...)`); `AUTO` until sizing ran.
- **Provider**: the configuration whose step produces a result another step reads.

## 4. Design

All of §4 is proposed.

### 4.1 Where the phase sits (proposed)

One class, `PreparationPhase` in a new package `hisim/preparation/`, with one entry
`PreparationPhase.run(configurations, simulation_parameters, prepared_series_store)`. It is called from two places.

| Entry point | Reaches | The phase runs in |
|---|---|---|
| `hisim energy-system run`, `run_energy_system`, `hisim_main` with a YAML file, the golden runner, the RenoVisor run (`EnergySystemSimulationRunner.run`) | `EnergySystemExecutor.construct` → `configure_energy_system` | `ConfigurationOutcome.attempt`, after every entry's configuration is built and before `resolve_sizing` |
| `hisim_main` with a Python setup, a test that builds a `Simulator` | `Simulator.run_all_timesteps` → `Simulator.prepare_calculation` | `Simulator.prepare_calculation`, before the first component's `i_prepare_simulation`; earlier where the setup calls `Simulator.prepare_series(configurations)` itself |

- **Energy-system mode.** `ConfigurationOutcome.attempt` receives the simulation parameters instead of the bare
  year. When an entry was refused, neither the phase nor the sizing runs, as today for the sizing. Without a run
  (`hisim energy-system facts`, a twin configured on its own) there are no parameters and the phase is skipped; a
  sizing fact that needs a prepared result is then refused as provided by nobody, as `simulation_year` is today.
- **Python mode.** A setup function builds and sizes its configurations one by one, so no point "after all
  configurations, before any sizing" exists that the framework could own. The simulator therefore prepares what is
  not yet prepared when the run starts. A step reads no sized field (§4.4), so its result is the same before and
  after sizing. A setup whose sizing reads a prepared result calls `my_sim.prepare_series([...])` before it
  sizes; today that is one setup, `household_heatpump_car_building_sizer.py` (the battery). See Q7.
- **RenoVisor.** No change in `hisim/renovisor/run.py`: the run goes through the executor. `translate.py` asks the
  LPG store for CHR01's yearly electricity instead of constructing a connector.
- **`CalculationScope` and the write guard.** The phase runs inside the calculation's scope like the rest of the
  run. It writes only into the cache directories, which the registry already allows: cache entries through
  `hisim.caching`, the pylpg working directories and the unpacked service zips below the first writable cache
  directory. It never uses the default temporary directory, because the result directory may not exist yet.
- **One store per calculation.** The executor creates the `PreparedSeriesStore` where it creates the SimRepository
  today and hands it to the simulator; a `Simulator` built without one creates its own. It is dropped with the
  simulator at the end of the run.

### 4.2 How a configuration declares its preparation work (proposed)

A configuration class names its steps in a class constant, the way it names its sizing contributions:

```python
class PVSystemConfig(ConfigBase):
    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
        PreparationStep(
            kind=PreparedKind.PV_POWER_RATIO_SERIES,
            reads=(PreparedKind.WEATHER_SERIES,),
            requests_of=calculation.pv_series_requests_of,
            produce_missing=calculation.produce_pv_series_for,
        ),
    )
```

- `kind`: a member of the enum `PreparedKind`. It names the result and is the artifact kind of its cache key.
- `reads`: the kinds whose results the step needs. This is the whole dependency declaration.
- `requests_of(config, simulation_parameters, upstream)`: returns the step's requests, usually one. `config` is
  the unsized view of §4.4; `upstream` maps each kind in `reads` to the provider's key and result. A household
  list returns one calcspec per household.
- `produce_missing(requests)`: computes the results of all requests of this kind that neither the store nor the
  cache holds, in one call. For the weather this is a loop; for the LPG it is "submit all, then wait" (D3). The
  phase has no LPG-specific code.

A class without the constant has no preparation work. `hisim energy-system describe <class>` prints the steps
beside the presets and sizing laws.

The steps this spec builds:

| Kind | Declared by | Reads | Request | Result |
|---|---|---|---|---|
| `LPG_HOUSEHOLD_RESULT` | the household connector's configuration | – | one `LpgCalcSpec` per household; for the shipped profile its name and the content hash of its files | `LpgHouseholdResult`: the minute profile of the calendar year, the cars as typed records |
| `HOUSEHOLD_RUN_SERIES` | the same configuration | its own LPG results | their keys in list order, the year, `seconds_per_timestep`, the window's start, the number of timesteps | the five run series, summed over the households |
| `WEATHER_SERIES` | `WeatherConfig` | – | `WeatherSeriesInputs`, unchanged | the year's series |
| `PV_POWER_RATIO_SERIES` | `PVSystemConfig` | weather | `PvSeriesInputs`, unchanged | AC, DC and solar power ratios over the window (dimensionless) |
| `BUILDING_SOLAR_GAIN_SERIES` | `BuildingConfig` | weather | `SolarGainsInputs`, unchanged | the solar gains through windows over the window, in W |
| `CAR_DRIVING_SERIES` | `CarDrivingConfig` (new) | LPG household result | the LPG result's key, the car's name, the run's window and timestep | location code and driven distance in m per timestep |

The wind turbine has no row: `generic_windturbine` was retired to `obsolete/` in #680 and no component on main
reads a wind series (Q6).

### 4.3 Dependencies between steps and their order (proposed)

- **Binding.** A step that reads a kind is bound to the configuration that provides it. Its own configuration is
  taken first (the household's run series read the household's LPG results). Otherwise the system must hold
  exactly one provider of the kind. No provider, or several, fails the plan with an error naming the reader, the
  kind and the candidates. This is the sizing engine's rule for a fact with one provider. No recorded file has two
  weathers or a car beside two occupancies. Naming one of several providers is Q8.
- **Order.** `PreparationPlan` sorts the kinds topologically by `reads`: `LPG_HOUSEHOLD_RESULT` and
  `WEATHER_SERIES` first, then the kinds that read them. Within a kind the configurations keep the order they were
  given. A cycle fails the plan. The order in which components were added no longer matters.
- **Per kind**, the phase collects every configuration's requests, computes their keys, drops duplicates, takes
  what the store and the cache hold, and hands the rest to `produce_missing` in one call. Two PV systems with the
  same module, tilt and azimuth are one request.
- **Failures.** A producer reports which requests failed and goes on with the others of its kind. The phase stops
  after the first kind with failures and raises one `PreparationError` listing every failed request with its
  configuration's name and the producer's message. In energy-system mode this is a new entry of the error
  catalogue, raised before sizing.

### 4.4 A preparation step reads no sized field (proposed)

The rule: `requests_of` reads only fields the file or the preset states, never a sized field. Reason: the phase
runs before sizing, and a result that depended on sizing could not be shared between two systems that differ only
in what the sizing gave them. Example: the PV step reads module, tilt and azimuth and returns ratios; the peak
power `power_in_watt` is a sized field and is multiplied in by the component at each step, as today.

Enforcement, in the run and in a test:

- The phase hands `requests_of` an `UnsizedConfigView` of the configuration. Reading a field declared with
  `sized_field` through it raises `PreparationReadsSizedFieldError`, naming class, field and step. The view is
  used in both modes, so a Python setup that prepares after sizing obeys the same rule.
- One generic test, `tests/test_preparation_declarations.py`, walks every `ConfigBase` subclass that declares
  `PREPARATION_STEPS`, builds each preset and calls each step's `requests_of` with stub upstream results. It fails
  for a step that raises, for a `reads` entry no class provides, and for a request that is not a frozen dataclass
  with canonical JSON.

Checked on today's code: the weather and the connector have no sized field; the PV system's are `power_in_watt`,
`installation_location` and `weather_identity`; the building's are `heating_reference_temperature_in_celsius`,
`technical_room_location` and `weather_identity`; the car's is `occupancy_identity`. None of them enters today's
producer requests.

### 4.5 Cache keys (proposed)

- **Producer kinds** (weather, PV, solar gains, car driving, household run series): unchanged scheme of the cache
  service spec §3, `sha256(kind : code fingerprint : third-party fingerprint : request JSON)`. A request names
  each upstream result by its key (`weather_artifact_key` today) and carries the upstream series as payload that
  is not hashed. The phase fills both from `upstream`.
- **`LPG_HOUSEHOLD_RESULT`**: `sha256(kind : layout version : canonical JSON of the calcspec)`. The calcspec holds
  the seed and the LPG release. HiSim's code is not in the key, so a HiSim change that leaves the calcspec alone
  recomputes nothing, and the key is the one the service caches by. The layout version is a class constant raised
  by hand when `LpgHouseholdResult` changes shape. This departs from the automatic fingerprint on purpose (Q9).
- **What replaces `weather_identity` and `occupancy_identity`**: nothing. The upstream key inside the request does
  their job. Both fields, both `SizingContext` facts, their `Size` terms and the two `identity_facts`
  contributions are deleted, and the translator's removal of the recorded `weather_identity` with them.
- **One-time cache misses.**
  - LPG household results: every entry misses once, because the key changes from the configuration's JSON to the
    calcspec. Locally this is one LPG run per household and year; from the service it is a download.
  - Car driving series: miss once (the request changes to the typed car record). Cheap.
  - Weather, PV and solar gains: no miss expected, because the request classes and producer modules stay as they
    are. Each of the three PRs asserts the key digest of one fixed request before and after.

### 4.6 How results reach components (proposed)

`PreparedSeriesStore` holds the results of one calculation, by prepared key, and remembers which key each
configuration's step got.

- A component reads only its own results: `self.prepared_series.result_for(self.component_name,
  PreparedKind.WEATHER_SERIES)` in `i_prepare_simulation`. The simulator hands the store to every component it
  adds, as it hands over the SimRepository. A missing result raises `SeriesNotPreparedError` naming component and
  kind; nothing is computed as a fallback.
- A component never reads another component's result. What the PV step needs from the weather it gets in the
  phase, through `upstream`. The SimRepository entries for whole series (`Weather.RUN_WINDOW_*`,
  `SERIES_ARTIFACT_KEY`, `CarProfileHandover`) are deleted, and principle B9 of
  `system_docs/component_design_principles.md` is narrowed to small values that exist before the time loop (the
  weather's location and year). The guideline changes in the PR that removes the last such entry.
- Results are numpy arrays marked read-only. A component keeps a reference, not a copy.
- `hisim/preparation/` may import `hisim.config`, `hisim.caching` and numpy; never `hisim.component`, the
  simulator or a component package. `hisim/lpg/` may also import pandas and pylpg, and nothing of
  `hisim.component`, the simulator or `hisim.renovisor`. Both become groups in `system_docs/module_graph.yaml`.

### 4.7 The LPG in the phase: batch, service, cap (proposed, within D3 to D7)

`hisim/lpg/`, by module:

| Module | Content |
|---|---|
| `calcspec.py` | `LpgCalcSpec`, frozen: household name and guid, energy intensity, the three sets, first and last day, `random_seed`, `lpg_release`. Canonical JSON. The seed rule for duplicate households. |
| `sources.py` | `ShippedProfileSource`, `LocalPylpgSource`, `PylpgServiceSource`, each with `result_folders_of(calcspecs)`: start all, wait for all, return a folder or a failure per calcspec. |
| `workspace.py` | pylpg working directories and binaries (`pylpg_workspace.py`, moved). |
| `result_files.py` | The result file names HiSim reads, the car-file search, the reader from a folder to `LpgHouseholdResult`. |
| `household_result.py` | `LpgHouseholdResult`: the minute series with units in their names; `LpgCarRecord` per car (name, location code per minute, `driven_distance_per_minute_in_meter`). |
| `store.py` | `LpgProfileStore.results_of(calcspecs)`: deduplicate, read cache hits, hand the misses to the source, parse, write, count. It is the `produce_missing` of `LPG_HOUSEHOLD_RESULT`. |
| `run_series.py` | Minute profile to run series: standard time, window, averaging. Pure functions; the producer of `HOUSEHOLD_RUN_SERIES`. |

- **Service source.** `SimulationParameters.lpg_service_address` (D5). `https://`: the key is read from
  `RENOVISOR_LPG_KEY`, and a run that has a miss to submit fails when it is unset. `unix://`: no key. All misses
  are submitted, then polled until a deadline; each zip is checked against the manifest's sha256 and unpacked
  below the cache directory. A 504 is a failed job and is not retried (bead `hisim-lpg-service-mode-r6b2`).
- **Counting (D6).** A profile is newly computed when the local source ran the LPG, or when the service reports
  that it computed the job instead of answering from its cache. The store appends one line per such calcspec to
  `<cache>/lpg/newly_computed/<process id>.jsonl`. A CI step after pytest sums the files of the job and fails
  above the cap, printing the calcspecs. Whether #146's job status states "computed" against "from cache" was not
  verified (§11).
- **Determinism (D7).** The calcspec always states an integer seed. Which seed the first household of a type gets
  is Q10, because it decides whether numbers change.
- **Several households.** A household list gives one calcspec per entry. `HOUSEHOLD_RUN_SERIES` sums them in list
  order, the order of today's sum, so the result stays bit-identical.

### 4.8 A command that runs only the phase (proposed)

`hisim energy-system prepare <energy-system file> <simulation parameters> [--out DIR]`. The verb sits beside
`run`, `facts` and `describe`; a top-level `hisim prepare` is the alternative (Q12).

- It loads, expands and binds the file, builds the configurations, runs the phase and stops. Nothing is sized, no
  simulator is built, no result directory is claimed.
- It runs in a `CalculationScope` and writes only into the cache directories. With `--out DIR` the directory
  becomes the scope's run directory and receives `prepared_series.json`: one line per configuration and kind with
  the prepared key and the cache file that holds the result.
- Exit code 0 when every step has a result, non-zero with the list of failures otherwise.
- Users: the cluster (prepare once, then start 10,000 jobs on a warm cache), CI (warm the cache and apply the cap
  before the test jobs start), the Rust engine (the manifest names the files to read, Q4).

### 4.9 What sizing may read (proposed)

- **Now.** A sizing contribution may read prepared results of its own configuration. `ContributionContext` gets
  `prepared_series` in place of `simulation_repository`, and a `FactContribution` names the kinds it reads. The one
  user is `household_electricity_consumption_in_kwh_per_year`: it sums the electricity of the household's
  `LPG_HOUSEHOLD_RESULT` over the calendar year. It stays an on-demand contribution, but it no longer loads
  anything. The executor stops creating the SimRepository before sizing.
- **Later, not built.** Weather design data (a heating reference temperature computed from the year's series
  instead of a stated field) and the PV yield in kWh per kW peak (for a battery or inverter law) can be
  contributions of the same form. Each changes sizes and therefore results, and needs its own decision.

## 5. What changes and what does not

- **Results.** No simulated number changes through the phase, the service layer, the weather, PV and solar-gains
  steps, or `CarDriving`. Numbers change in two places only: pylpg 0.2.0 (a new LPG release, every LPG-driven
  golden is expected to move; bead `hisim-pylpg-0-2-pegf`) and, if the owner chooses it, the seed rule of Q10.
  The wind turbine would have been a third (a full-series precompute need not equal a per-operating-point memo),
  but there is no wind component (Q6).
- **Public interfaces.**
  - Energy-system files: `weather_identity` leaves the PV and building entries (42 files) and
    `occupancy_identity` the car entries (2 files); the two car files gain one `CarDriving` entry per car and the
    charge controller's location wire moves to it; `cars`, `result_dir_path` and `predictive_control` leave the
    connector if Q5 is agreed. The schema is regenerated and the twins re-recorded.
  - Goldens: in the five `household_heatpump_car_building_sizer__*` goldens the KPI keys of the driven distance
    move from the car to `CarDriving`. Names only, values equal.
  - Simulation parameters: the new field `lpg_service_address` (and `lpg_source`, if Q2 is agreed) in the
    parameters format and its schema.
  - Sizing vocabulary: the facts `weather_identity` and `occupancy_identity` go.
  - Command line: the new verb of §4.8.
  - Environment: `RENOVISOR_LPG_KEY` is read. No other new variable.
  - RenoVisor: a heads-up on renovisorissues for the new parameter field; bead
    `hisim-renovisor-lpg-service-address-t3h8` covers the backend passing the socket address.
- **Guidelines.** `component_design_principles.md` B9 (§4.6); `CLAUDE.md` and `system_docs/module_graph.md` gain
  the phase and the two packages.
- **Tests.** 30 test files call `i_prepare_simulation()` on a component directly, 51 times on the components
  concerned. Each step's PR moves its component's tests to a helper that runs the phase for the components given.

## 6. Verification

- **Parity of the LPG store.** For CHR01 from the local LPG and from the shipped profile, the series of the new
  path equal today's bit for bit (a test on the lists, before and after the store PR).
- **Parity of the service.** The same calcspec from `LocalPylpgSource` and `PylpgServiceSource` gives the same
  `LpgHouseholdResult` (bead `r6b2`'s acceptance).
- **Goldens.** Every PR marked "no number changes" in §9 passes the golden gate without a re-bless. The
  `CarDriving` PR is verified by a script that compares every value of the renamed keys.
- **The plan.** Unit tests of `PreparationPlan`: order from `reads`, the own configuration before another
  provider, no provider, several providers, a cycle, duplicate requests computed once.
- **The rule of §4.4.** The generic test; a test double whose step reads a sized field must fail it.
- **The batch.** A fake source records the calls: all jobs are submitted before the first wait, two failed jobs
  are both in the one error, and sizing was not called.
- **The cap.** The store's counter: a hit counts nothing, a local run counts one, a duplicate calcspec counts once.
- **Keys.** The digest of one fixed weather, PV and solar-gains request is the same before and after its PR.

## 7. Measured results

None yet. Counted on `lpg/remove-utsp` at `34973bb92` with `wc` and `git grep`: the connector module has 2,080
lines; 42 energy-system files record `weather_identity`, 2 record `occupancy_identity`; 5 goldens belong to the
car twin; 30 test files call `i_prepare_simulation()` directly; `system_setups/` holds 23 Python setups.

## 8. Open questions

Each becomes an `owner-decision` bead under the epic when the epic is created.

- **Q1. Names.** Three names still say "UTSP": the class `UtspLpgConnector` with its module (the `class:` line
  of 45 energy-system files, in no golden), the instance name `UTSPConnector` (free per file, in the keys of 95
  goldens), and the path variable `${utsp_results}` (in no energy-system file). Options: (a) rename nothing;
  (b) rename class and module, for example to `hisim.components.lpg_household.LpgHousehold`; (c) also rename the
  instance to `Household`, in a PR that changes names only and compares every golden's values. Recommendation:
  (c), in two PRs, neither together with the pylpg 0.2.0 re-bless, so that renamed keys and moved numbers can be
  told apart; delete the path variable with the unread field `result_dir_path`.
- **Q2. Where the source is chosen.** Today the component's field `data_acquisition_mode` says "shipped profile"
  or "local LPG". Options: (a) keep it there and add the service as a third value; then CI can use the service
  only if the 35 files that say `USE_LOCAL_LPG` are changed, and they no longer run without a key. (b) The
  component says what it wants (the shipped profile, or a household to compute), and a `SimulationParameters`
  field `lpg_source` (`LOCAL_PYLPG` or `PYLPG_SERVICE`) says how a household is computed. The source is not in
  the key, since both give the same result for the same calcspec. (c) Move everything to `SimulationParameters`,
  the shipped profile included. Recommendation: (b). (c) waits for
  `hisim-household-consumption-two-profiles-0657`: the shipped CHR01 has 2,972 kWh a year and the computed one
  4,658, so they are not yet one household from two sources.
- **Q3. Several households in one building.** `household` may be a list, summed inside the one component.
  Options: (a) keep the list and the sum; (b) one instance per household and an adding input at the building.
  Recommendation: (a); (b) belongs to a later indoor split and needs `hisim-declarative-systems-b3b.29`.
- **Q4. What the Rust engine reads** (`hisim-renovisor-rust-engine-4fhq.34`). Rust cannot compute a prepared key,
  because the key contains a fingerprint of Python code. Options: (a) Rust reads the LPG minute profile and repeats
  the conversion to standard time, the window and the averaging; (b) Rust reads only run series: `hisim
  energy-system prepare --out` writes the manifest of §4.8, `HOUSEHOLD_RUN_SERIES` is filed in the cache like the
  other producer kinds, and Rust opens the files the manifest names. Recommendation: (b). It makes the file
  formats of the cache entries an interface between the two engines, which bead `4fhq.34` then has to fix.
- **Q5. The flexibility leftovers.** Three things in the connector have no reader: the 24 h electricity forecast
  written to the SimRepository in every step, the flexibility dictionary, the two warm-water inputs.
  Recommendation: delete all three. The flag `profile_with_washing_machine_and_dishwasher`: `false` selects an LPG
  file without the two appliances, and no component books their electricity. Options: (a) keep; (b) refuse `false`
  until a flexible appliance exists; (c) delete the field. Recommendation: (b); no file sets it. The LPG's
  flexibility events: (a) keep reading and caching them as typed records; (b) stop reading them until a component
  needs them. Recommendation: (b).
- **Q6. The wind turbine.** D1 lists a wind-turbine series, but `generic_windturbine` left `hisim/components` in
  #680 and no setup uses one; `electrolyzer_with_renewables.py` reads its wind power from a CSV file. Options:
  (a) build no wind step now; a wind component that returns declares one; (b) bring the component back with a
  step. Recommendation: (a).
- **Q7. Python setups.** Options: (a) as in §4.1: the simulator prepares at the start of the run, and a setup
  calls `prepare_series` earlier only when its sizing reads a prepared result; (b) every setup must call
  `prepare_series` before it sizes, and the simulator refuses an unprepared component. (b) is D1 to the letter and
  edits all 23 setups; (a) gives the same results, because a step reads no sized field, and edits one.
  Recommendation: (a).
- **Q8. Naming one of several providers.** A system with two weathers, or a car beside two occupancies, cannot be
  bound by §4.3. Options: (a) refuse such a system until a file needs it; (b) add a block `prepared_sources` to
  an entry of the file format, of the form of `sizing_sources`, now. Today the sizing engine can name the car's
  occupancy through `sizing_sources`, and no recorded file does. Recommendation: (a).
- **Q9. The LPG key without a code fingerprint.** Options: (a) calcspec plus a hand-raised layout version (§4.5);
  (b) calcspec plus the automatic fingerprint of the reader's code, as for every other producer. With (b) an edit
  to the reader makes every profile miss; from the service that is a download, locally an LPG run of minutes per
  household. Recommendation: (a); a forgotten version bump is caught by the reader's tests on a stored entry.
- **Q10. The seed of a type's first household.** Today the first household of each type is run without a seed of
  HiSim's, so the calcspec carries the bindings' default (`RandomSeed: int = 0` in pylpg 0.1.1's
  `lpgpythonbindings.py`; the value in the request itself was not checked); only duplicates get a seed derived
  from their guid. The service requires a fixed integer other than -1. Options: (a) write today's default into the
  calcspec explicitly: no number changes; (b) derive every seed from the household's identity, as bead `r6b2`
  words it: every LPG-driven golden moves. Recommendation: (a) after checking the value; if (b) is wanted, in the
  pylpg 0.2.0 PR, which re-blesses anyway.
- **Q11. The cap.** Which number, and whether it applies per CI job or per workflow run. Recommendation: 3 per
  job, counted by the step of §4.7; the nightly tier gets its own, higher cap.
- **Q12. The command's name.** (a) `hisim energy-system prepare`; (b) `hisim prepare`. Recommendation: (a),
  because every other command on an energy-system file is a verb of that noun.

## 9. Pull requests and beads

The sequence starts when #1552 is merged. Each PR is one step; "same" means no simulated number and no golden
changes.

| PR | Content | Numbers |
|---|---|---|
| 1 | Move `pylpg_workspace.py`, `lpg_duplicate_seeding.py`, `shared/lpg_local_time.py` and the records into `hisim/lpg/`; module-graph group | same |
| 2 | `hisim/lpg/result_files.py`: file names and the reader, with direct tests | same |
| 3 | `hisim/lpg/run_series.py` | same |
| 4 | `LpgCalcSpec`, `ShippedProfileSource`, `LocalPylpgSource`, `LpgProfileStore` with the batch call and the counter; the connector calls the store; the key becomes the calcspec (one-time miss) | same (parity test; Q10 (a)) |
| 5 | `hisim/preparation/`: step, plan, store, unsized view, the generic test; the phase in `ConfigurationOutcome.attempt` and `Simulator.prepare_calculation`; the household's two steps; the sizing contribution and `translate.py` read prepared results; `electricity_consumption_of` and the SimRepository before sizing go | same |
| 6 | `hisim energy-system prepare` and the manifest | same |
| 7 | `PylpgServiceSource`, `SimulationParameters.lpg_service_address`, `RENOVISOR_LPG_KEY` (`r6b2`; with Q2 `lpg_source`) | same (parity with local) |
| 8 | The CI cap: the counting step, the key as repository secret, LPG tests through the service (`w9k4`) | same |
| 9 | pylpg 0.2.0: bindings, LPG release in the calcspec, test image, re-bless (`pegf`) | **change** |
| 10 | Dead code of the connector (Q5), `cars` and `result_dir_path` removed, twins re-recorded | same |
| 11 | The weather's step; the weather publishes to the SimRepository from the prepared result until PR 14 | same |
| 12 | The PV system's step | same |
| 13 | The building's solar-gains step | same |
| 14 | `weather_identity` and the whole-series SimRepository entries removed; B9 narrowed; 42 twins re-recorded; the translator's removal deleted | same |
| 15 | Typed car records in `LpgHouseholdResult`; `GenericCarInformation` reduced to them | same |
| 16 | `CarDriving` with its step and two ports; `Car` reads the port; the charge controller's wire moves; `CarProfileHandover` and `occupancy_identity` go; car twins re-recorded | same values, **golden keys renamed** |
| 17 | The refusal of the NoFlex flag and the bead for flexible appliances (Q5) | same |
| 18, 19 | The renames of Q1, if agreed | same values, **golden keys renamed** in 19 |

PRs 1 to 5 come first because the service mode (PR 7) waits on them. PRs 11 to 14 and 15 to 17 do not depend on
PRs 6 to 10 and may be built beside them. There is no wind PR (Q6).

Proposed beads; ids are assigned at creation. Epic: `hisim-preparation-phase-<hash>`, "Every run prepares its
fixed input series in one phase before sizing", parent `hisim-caching-hi1`, area `components`, P2.

| Bead | Content | PR |
|---|---|---|
| child 1 (chore, P2) | The LPG helper modules and records live in `hisim/lpg/` under an import rule | 1 |
| child 2 (chore, P2) | The LPG result reader is a module of `hisim/lpg/` with direct tests | 2 |
| child 3 (chore, P2) | The conversion from minute profile to run series is a module of pure functions | 3 |
| child 4 (task, P2) | The LPG store answers a batch of calcspecs and the cache is keyed by calcspec | 4 |
| child 5 (feature, P2) | The preparation phase runs before sizing and prepares the household's series | 5 |
| child 6 (feature, P2) | `hisim energy-system prepare` runs only the phase and writes a manifest | 6 |
| `hisim-lpg-service-mode-r6b2` (existing, reparented) | The service source and the address field | 7 |
| `hisim-lpg-ci-new-profile-cap-w9k4` (existing, reparented) | The CI cap | 8 |
| `hisim-pylpg-0-2-pegf` (existing) | pylpg 0.2.0 | 9 |
| child 7 (chore, P3) | The connector's dead inputs, fields and flexibility leftovers are removed | 10 |
| child 8 (task, P2) | The weather series is a preparation step | 11 |
| child 9 (task, P2) | The PV power ratios are a preparation step | 12 |
| child 10 (task, P2) | The building's solar gains are a preparation step | 13 |
| child 11 (chore, P2) | `weather_identity` and the SimRepository's whole-series entries are gone | 14 |
| child 12 (chore, P2) | The LPG result holds the cars as typed records | 15 |
| child 13 (feature, P2) | `CarDriving` is a data source per car and the car reads its distance from a port | 16 |
| child 14 (task, P3) | `profile_with_washing_machine_and_dishwasher: false` is refused; flexible appliances get a bead | 17 |
| twelve `question` beads (`owner-decision`) | Q1 to Q12, one each | – |

Existing beads this epic touches: `hisim-renovisor-lpg-service-address-t3h8` (after PR 7),
`hisim-renovisor-rust-engine-4fhq.34` (after PR 6 and Q4), `hisim-component-physics-4g9.8` and
`hisim-renovisor-translator-epc.6` (unblocked by PR 16), `hisim-midyear-windows-9g2` (§10),
`hisim-caching-hi1.5` (the pylpg lock, to be looked at again once CI uses the service).

## 10. Risks

- **Memory.** All series exist before the first timestep. That is already so today, in the components. Computed,
  not measured: one series of a year at 60 s has 525,600 values, 4.2 MB as a float64 array and about 17 MB as a
  Python list of floats, which is what the components hold today. A house with weather (about 9 series), PV (3),
  solar gains (1), the household (5) and one car (2) is about 20 series, roughly 85 MB as arrays. The risk is a
  second copy: the store's array and a component's list. §4.6 forbids the copy; PR 5 and PR 11 each report the
  peak memory of one full-year 60 s run before and after.
- **Python setups that build components directly.** A component whose configuration never passed the phase fails
  at `i_prepare_simulation` with `SeriesNotPreparedError`. Inside a simulator the catch-all of §4.1 prevents that;
  a test that calls `i_prepare_simulation()` on a bare component needs the helper (30 files). A setup that sizes
  from a prepared result and forgets `prepare_series` gets the sizing engine's "provided by nobody" refusal.
- **Mid-year windows** (`hisim-midyear-windows-9g2`). The weather and the LPG result are keyed per year and cut to
  the window on read; the PV, solar-gains and car series are keyed with the window, so a July week and the full
  year are separate entries, as today. The phase changes none of this. Cutting every series from a year's entry
  would be a later step; it changes keys, not the design.
- **The sum over several households.** Bit-identity depends on adding the households in list order and on
  duplicates getting the seeds they get today. Both rules move into `calcspec.py` and `run_series.py`; the parity
  test of PR 4 needs a case with two equal households, which only the local LPG can serve (minutes of run time,
  marker `local_lpg`).
- **The one-time LPG miss and the cap.** PR 4 changes every LPG key. It must merge before the cap of PR 8 is
  switched on, or the cache must be warmed with `hisim energy-system prepare` first.
- **An extra data source per car.** `CarDriving` is evaluated once per pass. Its cost is not measured; the system
  with a car is one twin.
- **The service becomes a dependency of CI.** With the cap, LPG-backed tests need the backend to be reachable. Fork
  PRs without the secret skip them (bead `w9k4`).

## 11. Not verified

- Why CI recomputed LPG profiles on 2026-12-20. The claim that a calcspec key prevents it rests on the key no
  longer containing HiSim's configuration JSON.
- Whether the service's job status says that a result was computed and not taken from its cache (needed for D6
  in service mode), and the default HTTPS URL of D5; both are in #146 and its attachment, which were read only as
  summarised in beads `r6b2`, `w9k4` and `t3h8`.
- The seed value an unseeded local request carries (Q10).
- Whether the backend wants a progress line for the preparation phase of a RenoVisor run.
- No run time or memory was measured for this spec.
