# Spec: every HiSim run prepares its fixed input series in one phase before sizing

Status: built, in the pull requests of §9, except PR 20; PR 10 (CI on the service) is not merged yet.
D1 to D21 (owner, 2026-12-21) and D22 to D25 with the amendments of the same day (owner, 2026-12-22) are decided; D25
was amended once more on 2026-12-24. §1 describes HiSim before the epic, with the names of that time. What §4 marks as
proposed was not decided by the owner one by one; it was built that way, and "as built" marks where the code differs
from the proposal. Owner: Noah Pflugradt.
Epic: `hisim-preparation-phase-de29` under `hisim-caching-hi1` (§9).
Builds on: `roadmap/cache_service_spec.md` (producer keys, §3 and §12), the UTSP removal (#1552), renovisorissues #146
(the backend's pylpg service).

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

*Amendments (owner, 2026-12-21):* no wind step is built (D13), and a Python setup prepares when its run starts, after
its own sizing, unless it calls `Simulator.prepare_series` earlier (D14).

**D2 — The hplib heat-pump memo and the solar-thermal precalculation are not part of the phase** (owner,
2026-12-21). Both depend on values of the convergence loop (the return temperature, the collector inlet
temperature), so they are not functions of fixed inputs.

**D3 — The LPG is batched** (owner, 2026-12-21). Every configuration states its LPG job descriptions (calcspecs);
duplicates are removed and what is cached is taken (`PreparedDiskCache`), all the rest is submitted at once and
waited for. Failures are reported together, before sizing.

**D4 — The LPG connector is split by proposal B** (owner, 2026-12-21): a service layer `hisim/lpg/` that is not a
component (the calcspec record, one source class per source, the result reader, a store keyed by calcspec, the
conversion to run series); the household connector stays a data source; each car gets a new data source
`CarDriving`. Consequence: the SimRepository route for car profiles goes, and a car needs no occupancy component
beside it.

**D5 — The LPG service address is a `SimulationParameters` field** (owner, 2026-12-21). Its default is the backend's
fixed HTTPS URL, `https://its11205.its.kfa-juelich.de/renoapi` (#146); a `unix://` address is accepted. Only the key
comes from the environment, as `RENOVISOR_LPG_KEY`. Reason: it is one fixed server, and a switch belongs at the call
site, not in a side channel.

**D6 — CI caps the LPG profiles it newly computes per run** (owner, 2026-12-21). The store counts them in the
preparation phase; CI fails above a small cap and names the jobs. Reason: a change that alters many calcspecs must
stop at review.

*Amendment (owner, 2026-12-22):* withdrawn by D25.

*Amendment (owner, 2026-12-24):* in force again as a one-time alarm; see the amendment of D25.

**D7 — HiSim keeps no archive of LPG profiles** (owner, 2026-12-21). The LPG is deterministic: the same pylpg
version and the same seed reproduce a profile. The caches (HiSim's and the service's) are an optimisation only.

D8 to D21 are the owner's answers of 2026-12-21 to the questions Q1 to Q11 and Q13 to Q15 of this spec's drafts
(§8).

**D8 — Every name that says "UTSP" is renamed, in two names-only PRs** (owner, 2026-12-21). First the class
`UtspLpgConnector` and its module; then the instance name `UTSPConnector`, with a golden update that a script
proves value-equal. As built (PR 18): `hisim.components.lpg_household.LpgHousehold` with `LpgHouseholdConfig`, and the mode
`USE_COMPUTED_PROFILE` for `USE_LOCAL_LPG`, beside `USE_PREDEFINED_PROFILE`. As built (PR 19): the instance is named
`Household`; an energy manager's port names and KPIs that contain the name follow it. The path variable `${utsp_results}` and the field `result_dir_path` are deleted. Both PRs stay
apart from the pylpg 0.2.0 re-bless, so that renamed keys and moved numbers can be told apart.

**D9 — `SimulationParameters` says how a household is computed; the component states only which household**
(owner, 2026-12-21). A field `lpg_source` (`LOCAL_PYLPG` or `PYLPG_SERVICE`) replaces the computing half of
`data_acquisition_mode`. The component still says "the shipped profile" or "this household"; moving the shipped
profile into the parameters waits on bead `hisim-household-consumption-two-profiles-0657`. Consequence: the source
is not key material, and CI switches every file to the service without editing one.

**D10 — A household list is summed inside the one household component for now** (owner, 2026-12-21). The
multi-zone building comes in about two months with one occupancy profile per unit
(`hisim-declarative-systems-b3b.29`). Consequence: nothing in the store, the household step or the seeds may
assume one household component per system (§4.7).

**D11 — The Rust engine reads the minute profiles and repeats the conversion to run series itself** (owner,
2026-12-21). The prepare manifest lists the minute-profile entries. Consequence: the household's run series are
not filed in the cache, and the layout of a minute-profile entry is an interface between the two engines.

*Amendment (owner, 2026-12-22):* there is no prepare manifest (D24). The Rust engine finds an entry by computing its
key itself, from the producers' code fingerprints embedded in its binary when it is built.

**D12 — Flexible appliances** (owner, 2026-12-21).

- The dead leftovers are deleted: the forecast in the SimRepository, the flexibility dictionary, the two unread
  warm-water inputs.
- The LPG's flexibility events stay in the LPG result, as typed records.
- A controllable-device component (washing machine, dryer, dishwasher) that the energy manager incentivises and that
  runs the LPG's flexibility events gets a bead (§9).
- The household chooses its electricity profile through sizing, so that no appliance is counted twice: the device
  component contributes a sizing fact naming the appliances it books; the household reads it as a sized field and
  publishes the profile without those appliances when the fact is present, the profile with them otherwise. The
  flag `profile_with_washing_machine_and_dishwasher` leaves the files.

**D13 — No wind step is built** (owner, 2026-12-21). `generic_windturbine` was retired in #680; a wind component
that returns declares its step then. This narrows D1's list.

**D14 — For a Python setup the simulator prepares at the start of the run** (owner, 2026-12-21). A setup calls
`Simulator.prepare_series` earlier only when its sizing reads a prepared result; one setup is edited.

*Amendment (owner, 2026-12-22):* eleven setups are edited, not one: every `household_*_building_sizer.py` sizes its
battery from the household's yearly electricity. The owner confirmed the decision with the corrected number.

**D15 — A component may request another component's data, and the request must be unambiguous** (owner,
2026-12-21, reworded 2026-12-23). Either there is only one component that provides the data, or the request identifies
the component by its name or path. Anything ambiguous fails: several providers without a name, a name nobody has, no
provider. No `prepared_sources` block is added to the file format; a configuration states the name in a field of its
own (`PreparationStep.provider_name_of`), as `CarDriving` does for the occupancy its car belongs to.

**D16 — The LPG result's key is the calcspec plus the automatic code fingerprint** (owner, 2026-12-21), as for
every other producer; no hand-raised version. This does not bring back the recomputation of 2026-12-20: a local
miss after a code change is answered by the service's cache, which is keyed by the calcspec alone, so it is a
download.

**D17 — LPG seeds count upwards within a calculation** (owner, 2026-12-21): the first profile gets seed 1, the
second 2, and so on, so every profile of a calculation is unique. Consequence: every LPG-driven golden changes
once; the seed rule of bead `hisim-lpg-service-mode-r6b2` (a seed derived from the occupancy's identity) and the
module `lpg_duplicate_seeding.py` are superseded. What is counted and in which order is §4.7.

*Amendment (owner, 2026-12-21):* the owner accepts that a profile then depends on its position in the calculation:
moving a household entry before another one changes both profiles (§4.7, §10).

**D18 — The CI cap is one cap per workflow run, summed over its jobs** (owner, 2026-12-21).

*Amendment (owner, 2026-12-22):* withdrawn by D25.

*Amendment (owner, 2026-12-24):* in force again as a one-time alarm; see the amendment of D25.

**D19 — The controllable device publishes its own heat release; the household's heat must not contain it a second
time** (owner, 2026-12-21). The device component's spec first checks whether the LPG can write a heat-gain file
without the flexible appliances. If it can, the household reads that file beside the electricity
without them. If it cannot, the household subtracts the heat the device component publishes from its own device
heat. Consequence: this blocks the device component's bead, not this epic.

*Amendment (2026-12-22):* the fallback of the last sentence but one is withdrawn. The household is a data source, and a
data source reads nothing from other components (`system_docs/component_design_principles.md`, section A). It is not
needed either: PR 16 found that every calculation writes the device heat without the flexible appliances as
`SumProfiles.NoFlex.HH1.Inner Device Heat Gains.csv`. The shipped CHR01 folder does not hold this file; the device
component's spec says what a run on the shipped profile does. `LpgHouseholdResult` does not carry
this series: its flexibility events hold the same heat minute by minute (§7), so the device component can also take it from
there without moving the LPG's cache key.

**D20 — The fact `household_electricity_consumption_in_kwh_per_year` always sums the profile with the flexible
appliances** (owner, 2026-12-21). It means the household's whole electricity, whoever books it.

**D21 — In CI exactly one test computes one profile with the local pylpg; every other profile of the whole CI run
comes from the service** (owner, 2026-12-21). The one test is a smoke test that local computation works. The test
session's parameters set the service as the source, and a local computation outside that test fails the run. The
`local-lpg` job shrinks to that test.

**D22 — The phase is a package of its own, and a step reads no sized field** (owner, 2026-12-22). The package is
`hisim/preparation/` (§4.1). A step reads only values the file or the preset states, because sizing runs later (§4.4).

**D23 — One store per calculation holds the prepared series, and the SimRepository is deleted** (owner, 2026-12-22).
`PreparedSeriesStore` replaces the SimRepository instead of standing beside it. A component reads only its own results,
under its own name; in the SimRepository any component can read and overwrite any entry, so a second weather overwrites
the series of the first. A result nobody prepared stops the run and names the component. Equal requests, such as two PV
arrays of one orientation, share one series. Once the cars read their driving series from the store (PR 17), no
production code reads the SimRepository, and PR 20 deletes the class.

**D24 — No command runs the phase alone** (owner, 2026-12-22). `hisim energy-system prepare` and its manifest are
dropped. A run prepares inline what is missing, in the backend's containers and on the cluster alike. When many jobs
need the same new household, the service computes it once; without the service, one ordinary run fills the shared cache.

**D25 — CI has no cap on newly computed LPG profiles** (owner, 2026-12-22). D6 and D18 are withdrawn. The LPG is
deterministic and its seeds are fixed (D7, D17), so a CI run computes a profile only when a request changed: a new
household, another period or mobility, another position in the file, a new LPG release. An empty CI cache or an edit to
the reader is answered from the service's cache. A cap checked after the run prevents no computation. CI lists the newly
computed households in the workflow run's summary and does not fail for them.

*Amendment (owner, 2026-12-24):* the limit stays, as a one-time alarm: a workflow run fails when more than 5 households
were computed anew for it, summed over its jobs (D18), 10 in the nightly runs. It prevents no computation. The service keeps
what it computed, so a repeated run is green. D6 and D18 hold again in this sense.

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

What D1 to D25 fix is marked with their numbers; the rest of §4 is proposed.

### 4.1 Where the phase sits (D22)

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
  sizes: the eleven building sizers with a home battery, the car's also to learn which cars its household has (D14).
- **RenoVisor.** No change in `hisim/renovisor/run.py`: the run goes through the executor. `translate.py` runs
  the household's two steps for CHR01's daily electricity instead of constructing a connector.
- **`CalculationScope` and the write guard.** The phase runs inside the calculation's scope like the rest of the
  run. It writes only into the cache directories, which the registry already allows: cache entries through
  `hisim.caching`, their lock files (`hisim/preparation/disk_cache.py`), the count of computed households, the pylpg
  working directories and the unpacked service zips below the first writable cache directory. It never uses the default temporary directory, because the result directory may not exist yet.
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
            requests_of=PvSeriesStep.requests_of,
            produce_missing=PvSeriesStep.produce_missing,
            key_module=calculation,
            read_entry=PvSeriesStep.read_entry,
            write_entry=PvSeriesStep.write_entry,
        ),
    )
```

- `kind`: a member of the enum `PreparedKind`. It names the result and is the artifact kind of its cache key.
- `reads`: the kinds whose results the step needs. This is the whole dependency declaration.
- `requests_of(config, simulation_parameters, upstream)`: returns the step's requests, usually one. `config` is
  the unsized view of §4.4; `upstream` maps each kind in `reads` to the provider's key and result. A household
  list returns one calcspec per household.
- `produce_missing(requests, simulation_parameters)`: computes the results of all requests of this kind that neither the store nor the
  cache holds, in one call. For the weather this is a loop; for the LPG it is "submit all, then wait" (D3). The
  phase has no LPG-specific code.
- `number_requests(requests)`, optional: receives all requests of the kind in plan order (§4.3) before their keys
  are computed, and returns them completed. The LPG kind uses it to give the calcspecs their seeds (D17), which
  depend on a calcspec's position in the calculation and so cannot come from one configuration alone.
- `key_module`: the module whose code fingerprint is part of the key (§4.5).
- `read_entry(path, request)` and `write_entry(path, result)`, optional, both or neither: the format of the step's cache
  entries. A step without them keeps its results in memory only. `is_cached(request)`, optional: which requests are kept
  on disk; the LPG step leaves the shipped profiles out.
- `provider_name_of(config)`, optional: the component whose results the step reads, where the configuration names it
  (§4.3).

A class without the constant has no preparation work. `hisim energy-system describe <class>` prints the steps
beside the presets and sizing laws.

The steps this spec builds:

| Kind | Declared by | Reads | Request | Result |
|---|---|---|---|---|
| `LPG_HOUSEHOLD_RESULT` | the household's configuration | – | one `LpgCalcSpec` per household, numbered (D17); for the shipped profile its name and the content hash of its files | `LpgHouseholdResult`: the minute profile of the calendar year with the electricity in both variants (with and without the flexible appliances), the cars and the flexibility events as typed records |
| `HOUSEHOLD_RUN_SERIES` | the same configuration | its own LPG results | their keys in list order, the year, `seconds_per_timestep`, the window's start and end, whether the flexible appliances are included | the run series, summed over the households, with the electricity of the variant asked for, which is always the one with the appliances until the device component comes (§4.10); held in memory, not filed in the cache (D11) |
| `WEATHER_SERIES` | `WeatherConfig` | – | `WeatherSeriesInputs`, unchanged | the year's series |
| `PV_POWER_RATIO_SERIES` | `PVSystemConfig` | weather | `PvSeriesInputs`, unchanged | AC, DC and solar power ratios over the window (dimensionless) |
| `BUILDING_SOLAR_GAIN_SERIES` | `BuildingConfig` | weather | `SolarGainsInputs`, unchanged | the solar gains through windows over the window, in W |
| `CAR_DRIVING_SERIES` | `CarDrivingConfig` (new): the car's name as the LPG writes it, the occupancy's component name (needed only beside several occupancies), the household's position in its list counted from 1 | LPG household result of that occupancy | the LPG result's key, the car's name, the run's window and timestep | location code and driven distance in m per timestep |

The wind turbine has no row (D13): `generic_windturbine` was retired to `obsolete/` in #680 and no component on
main reads a wind series.

### 4.3 Dependencies between steps and their order (proposed)

- **Binding.** A step that reads a kind is bound to the configuration that provides it. Its own configuration is
  taken first (the household's run series read the household's LPG results). Otherwise the system must hold
  exactly one provider of the kind. No provider, or several, fails the plan with an error naming the reader, the
  kind and the candidates. This is the sizing engine's rule for a fact with one provider. No recorded file has two
  weathers or a car beside two occupancies. Several providers are refused unless the reader names one (D15); the
  first such file is expected with the multi-zone building, when a car stands beside one occupancy per unit. Since PR 17
  a car's step is bound to the occupancy its configuration names (`CarDrivingConfig.occupancy_name`), so several
  occupancies are no obstacle for it.
- **Order.** `PreparationPlan` sorts the kinds topologically by `reads`: `LPG_HOUSEHOLD_RESULT` and
  `WEATHER_SERIES` first, then the kinds that read them. Within a kind the configurations keep the order they were
  given: the order of the entries in the expanded energy-system file, or the order of the list a Python setup
  passes. A cycle fails the plan. The order in which components were added to the simulator no longer matters for
  the dependencies; the order of the household configurations decides the LPG seeds (§4.7).
- **Per kind**, the phase collects every configuration's requests, computes their keys, drops duplicates, takes
  what the store and the cache hold, and hands the rest to `produce_missing`: what is kept on disk in one call, what is
  not (shipped profiles) in another. Two PV systems with the
  same module, tilt and azimuth are one request. The cache part is written once, in `PreparedDiskCache`
  (`hisim/preparation/disk_cache.py`): look up in every cache directory, lock each missing entry
  (`<cache>/locks/<kind>_<digest>.lock`), look up again, let the producer compute the rest, and save each result before
  the next one is asked for. So two processes sharing a cache compute an entry once,
  except on Windows, which has no `fcntl` and therefore no locks.
- **Failures.** A producer reports which requests failed and goes on with the others of its kind. The phase stops
  after the first kind with failures and raises one `PreparationError` listing every failed request with its
  configuration's name and the producer's message. In energy-system mode this is a new entry of the error
  catalogue, raised before sizing.

### 4.4 A preparation step reads no sized field (D22)

The rule: `requests_of` reads only fields the file or the preset states, never a sized field. Reason: the phase
runs before sizing, and a result that depended on sizing could not be shared between two systems that differ only
in what the sizing gave them. Example: the PV step reads module, tilt and azimuth and returns ratios; the peak
power `power_in_watt` is a sized field and is multiplied in by the component at each step, as today.

Enforcement, in the run and in a test:

- The phase hands `requests_of` an `UnsizedConfigView` of the configuration. Reading a field declared with
  `sized_field` through it raises `PreparationReadsSizedFieldError`, naming class, field and step. The view is
  used in both modes, so a Python setup that prepares after sizing obeys the same rule.
- One generic test, `tests/test_preparation_declarations.py`, walks every `ConfigBase` subclass that declares
  `PREPARATION_STEPS`, builds each preset, or what its constructor builds, and calls each step's `requests_of` with stub upstream results. It fails
  for a step that raises, for a `reads` entry no class provides, and for a request that is not a frozen dataclass
  with canonical JSON.

Checked on the code: the weather, the household and the car's driving have no sized field; the PV system's are
`power_in_watt` and `installation_location`; the building's are `heating_reference_temperature_in_celsius` and
`technical_room_location`. None of them enters a producer request. The building's windows needed one change for it (PR 14): `BuildingInformation` reads the outside
design temperature for the heating load, so the step asks `BuildingInformation.window_geometries_of`, which runs only
the pipeline's first two steps, the TABULA row and the areas.

### 4.5 Cache keys

- **Producer kinds** (weather, PV, solar gains, car driving): unchanged scheme of the cache
  service spec §3, `sha256(kind : code fingerprint : third-party fingerprint : request JSON)`. A request names
  each upstream result by its key (`weather_artifact_key` today) and carries the upstream series as payload that
  is not hashed. The phase fills both from `upstream`.
- **`LPG_HOUSEHOLD_RESULT`**: the same scheme (D16), with the calcspec as the request. The calcspec holds the
  seed and the LPG release. The fingerprint is taken from the reader's modules (`result_files.py`,
  `household_result.py`), which import neither the sources nor the workspace, so only an edit to the reader moves
  the key. The closure also holds the packages above them, `hisim/__init__.py` and `hisim/lpg/__init__.py`; both
  stay import-free (below). After such an edit every entry misses once. With `lpg_source: PYLPG_SERVICE` the miss is a download,
  because the service caches by the calcspec alone and answers `200` with `cached: true`. With `LOCAL_PYLPG` it is
  one LPG run per household, minutes each.
- **What replaces `weather_identity` and `occupancy_identity`**: nothing. The upstream key inside the request does
  their job. Both fields, both `SizingContext` facts, their `Size` terms and the two `identity_facts`
  contributions are deleted, and the translator's removal of the recorded `weather_identity` with them. As built
  (PR 15) for the weather: an old file that states the field is refused by `EF-17`, and one that names it under
  `sizing_sources`, as every realized file does, by `EF-43`. The occupancy's went in PR 17 and
  is refused in the same way.
- **One-time cache misses.**
  - LPG household results: every entry misses when the key changes from the configuration's JSON to the calcspec
    (PR 4), when the seeds change (PR 7), when the LPG release changes (PR 8) and when the cars and the flexibility
    events become typed records (PR 16). Locally each miss is one LPG run per household and year. The service computes
    every profile once, when it is warmed for PR 10; the miss of PR 16 is a download there, because the calcspec, and
    with it the request, did not change. PR 16 also renamed the record and took out of the three fingerprinted
    files every name that PR 17 to 19 change, so none of them moved this key.
  - Car driving series: missed once already in PR 1, once more in PR 16 (the producer reads the record's location
    codes) and a last time in PR 17 (the request names the LPG result's key). Cheap: seconds per car. The miss of
    PR 1: the producer's code fingerprint hashes the name and source of every module it imports and of the packages above them, and the LPG time conversion moved from
    `hisim/components/shared/lpg_local_time.py` to `hisim/lpg/local_time.py`. For the same reason
    `hisim/lpg/__init__.py` stays import-free and lists no module: every producer that imports a module of
    `hisim/lpg/` fingerprints it, so an edit there moves the keys of the car series and, from PR 4, of every LPG
    household result.
  - Weather, PV and solar gains: no miss expected, because the request classes and producer modules stay as they
    are. Each of the three PRs asserts the key digest of one fixed request before and after. The weather's keys did
    not move (PR 12), and neither did the PV system's (PR 13) or the solar gains' (PR 14).
  - **To correct in the next PR that moves these keys anyway.** A package's `__init__.py` is part of the key of its
    producer, so PR 12 and PR 13 left two of them as they were. The weather's was corrected on 2026-12-22, when the
    correction of the ERA5 reader moved the weather's keys. In
    `hisim/components/generic_pv_system/__init__.py` the docstring still says that `preparation.py` looks the cache up;
    that moved to `hisim/preparation/disk_cache.py`, and the weather's `__init__.py` needs the same correction again
    (bead `hisim-stale-cache-texts-in-keyed-files-c6w2`). The names `read_pv_series`
    and `write_pv_series` still point to `pv_system.py`, which imports them from `preparation.py` only to pass them on.
    `hisim/components/building/solar_gains.py` and `hisim/components/generic_pv_system/calculation.py` still say that the
    weather component publishes the weather's key to the SimRepository for them; the phase hands it to the steps. The
    PV system's `calculation.py` also still names the fact `weather_identity`, which PR 15 removed without moving a key.

### 4.6 How results reach components (D23)

`PreparedSeriesStore` holds the results of one calculation, by prepared key, and remembers which key each
configuration's step got.

- A component reads only its own results: `self.prepared_series.result_for(self.component_name,
  PreparedKind.WEATHER_SERIES)` in `i_prepare_simulation`. The simulator hands the store to every component it
  adds, as it hands over the SimRepository. A missing result raises `SeriesNotPreparedError` naming component and
  kind; nothing is computed as a fallback.
- The weather publishes nothing before the time loop since PR 15: `Weather.RUN_WINDOW_*`, `Weather.SERIES_ARTIFACT_KEY`,
  the weather's location and its effective year had no reader left. The lifecycle costs ask the weather for
  its year after the run (`Component.get_weather_years`). The per-step 24 h temperature forecast, which is written only with
  `WeatherConfig.predictive_control`, goes with that field in bead `hisim-repo-cleanup-o6a.19`.
- A component never reads another component's result. What the PV step needs from the weather it gets in the
  phase, through `upstream`. The SimRepository entries for whole series (`Weather.RUN_WINDOW_*`,
  `SERIES_ARTIFACT_KEY`, `CarProfileHandover`) are deleted, and principle B9 of
  `system_docs/component_design_principles.md` is narrowed in PR 15 to what is left (its last exception went in PR 17)
  and rewritten in PR 20, when the SimRepository is deleted (D23): data that exists before the time loop comes from
  the store.
- Results are numpy arrays marked read-only. A component keeps a reference, not a copy. The weather's result is
  `WeatherYearSeries` (PR 12).
- `hisim/preparation/` may import `hisim.config`, `hisim.caching` and numpy; never `hisim.component`, the
  simulator or a component package. `hisim/lpg/` may import pandas, numpy and pylpg, and the groups the group
  `lpg` of `system_docs/module_graph.yaml` lists: the leaves (`hisim.log`, `hisim.window_offset`, ...), the
  physics constants, the configuration layer and the infrastructure (`hisim.caching`, the write guard); nothing of
  the component model, the components, the simulator or `hisim.renovisor`. Both are groups in
  `system_docs/module_graph.yaml`.

### 4.7 The LPG in the phase: batch, service, CI (proposed, within D3 to D7)

`hisim/lpg/`, by module:

| Module | Content |
|---|---|
| `calcspec.py` | `LpgCalcSpec`, frozen: household name and guid, energy intensity, the three sets, first and last day, `random_seed`, `lpg_release`. Canonical JSON. `LpgCalcSpec.numbered(calcspecs)`, the seed rule of D17. |
| `sources.py` | `ShippedProfileSource`, `LocalPylpgSource`, `PylpgServiceSource`. The shipped profile has no calcspec: `ShippedProfileSource.result_files(name, external directory)` finds its files. The two computing sources take a batch, `result_files_of(calcspecs, cache_directory)`: start all, wait for all, hand over each calcspec's result files (`LpgResultFiles`, the paths, as PR 2 defined the hand-over). `LocalPylpgSource` (PR 4) computes one calcspec after another under the installation's lock, deletes each working directory once its files are read and before the next calculation starts, and answers a failed one with a `FailedRequest`, so the others are computed all the same. |
| `workspace.py` | pylpg working directories and binaries (`pylpg_workspace.py`, moved). |
| `result_files.py` | The result file names HiSim reads, the search for the cars' files, the reader from a folder to `LpgHouseholdResult`. A car's place becomes its code here; a place without a code fails the reading. |
| `household_result.py` | `LpgHouseholdResult`: the minute series with units in their names, the electricity twice (`electricity_per_minute_in_kwh`, `electricity_without_flexible_appliances_per_minute_in_kwh`); `cars`, one `LpgCarRecord` per car (`car_name`, `household_name`, `location_code_per_minute`: 1 at home, 2 at the workplace, 0 elsewhere or driving, `driven_distance_per_minute_in_meter`); `flexibility_events`, one `LpgFlexibilityEvent` per run of a flexible appliance (its name and category, the earliest and the latest start in minutes after the profile's start, the duration in minutes, and the electricity and the heat gains in W and the warm water in l per minute of the run). A household without a car or without events has empty lists. No record holds a guid. |
| `store.py` | `LpgProfileStore.results_of(calcspecs, cache_directory)`: hand the households the disk cache lacks to the source, parse and count each. `produce_household_results`, which also reads the shipped profiles, is the `produce_missing` of `LPG_HOUSEHOLD_RESULT`; `read_entry` and `write_entry` are its entry format. |
| `run_series.py` | Minute profile to run series: standard time, window, averaging. Pure functions; the producer of `HOUSEHOLD_RUN_SERIES`. The Rust engine repeats these functions (D11). |

- **Service source.** `SimulationParameters.lpg_service_address` (D5). `https://`: the key is read from
  `RENOVISOR_LPG_KEY`, and a run that has a miss to submit fails when it is unset. `unix://`: no key. All misses
  are submitted, then polled until a deadline; each zip is checked against the manifest's sha256 and unpacked
  below the cache directory.
  As built in PR 9 (`hisim/lpg/service.py`):
  - **Release.** The version of the channel `prod` must run the release the calcspecs name (`lpg_version` of its
    `/measures`), else the batch is refused before anything is submitted. The manifest of every result must state
    that release and the calcspec's seed.
  - **Failures.** A household whose submission, job or download fails, or whose job did not end within 35 minutes, is
    answered with a `FailedRequest`; the others are delivered and saved all the same, and the phase raises one error that
    lists the failures. Without a usable version (no key, no connection, another release) every household fails with that
    reason. No failed job is submitted again, and nothing is computed locally instead.
  - **Broken connections.** A request whose connection breaks, or which a proxy answers with `502` or `504`, is sent
    again after 5, 20 and 60 s, each time with a warning in the log, but not beyond the deadline of the batch. A submission is
    sent again too: the job id is a hash of the engine, the version and the calcspec, so the same submission gives the
    same job.
  - **Request.** It is the local source's request without `PathToDatabase` and `CalcSpec.OutputDirectory`, built
    without the LPG's binaries, plus `ResultFiles`, the eleven files and patterns the zip shall hold
    (`REQUESTED_RESULT_FILES`; renovisorissues #146). The list is part of the service's job id: changing it has every
    household computed there again. That is why it already names two files HiSim does not read yet, the warm water and
    the heat gains without the flexible appliances. The list stands in `service.py`, since a change of
    `result_files.py` would move HiSim's own LPG keys.
  - **Key.** It is read from the environment for each request, sent only over `https`, stored in no attribute, and
    blanked out of every answer before anything of it reaches an error or a log.
  - **Disk.** Only the files the reader reads are unpacked; one household is on disk at a time.
    None of them lies below `Temporary Files/`, which the service leaves out of its zip.
- **The source (D9).** `SimulationParameters.lpg_source` chooses `LocalPylpgSource` or `PylpgServiceSource` for
  every calcspec of the calculation; the default is `LOCAL_PYLPG`, so a run without a key works as today. The
  shipped profile is read by `ShippedProfileSource` whatever the field says. The component's
  `data_acquisition_mode` keeps two values, the shipped profile and "compute this household"; the recorded
  spelling `USE_LOCAL_LPG` of 35 files became `USE_COMPUTED_PROFILE` with the class (D8, PR 18).
- **Seeds (D17).** `LpgCalcSpec.numbered` gives the calcspecs of one calculation the seeds 1, 2, 3, ... in this
  order: the household configurations in plan order (§4.3: the order of the entries in the expanded energy-system
  file, or of the list a Python setup passes), and within one configuration its `household` list from first to
  last. Every list entry is counted, equal households too. A configuration that reads the shipped profile has no
  calcspec and is not counted. The same file therefore always gives the same seeds, a file with one computed
  household always gives it seed 1 (so such files share cache entries), and moving a household entry before
  another one in a file changes both profiles. Within one calculation no two calcspecs are equal any more, so the
  store's removal of duplicates (D3) only ever finds profiles that are already cached.
  `lpg_duplicate_seeding.py` and its tests are deleted with this rule, and so are the connector's variation of
  request guids for duplicates and its `guid` field, if the PR finds no other reader. (PR 7: the only other
  reader was `identity()`, whose last part, always `-`, goes with it; the two recorded `occupancy_identity` values
  lose it too.) The phase numbers the requests of every step of the kind, also those of a configuration prepared
  by an earlier call with the same store and also when all of them were, and refuses one whose numbers its position
  now changes: a Python setup that prepares a household alone (`Simulator.prepare_series`) must prepare every
  household configuration in that call, in the order of the calculation.
- **Several households and the multi-zone building (D10).** A household list gives one calcspec per entry, and
  `HOUSEHOLD_RUN_SERIES` sums them in list order, the order of today's sum. Nothing assumes one household
  component per system: the store is keyed by calcspec, the phase keeps results per configuration, and the seeds
  count across configurations. A building with one household component per unit, in the order of today's list,
  gets the same seeds and so the same profiles as the list gives; only the sum moves from the component to the
  building's aggregating input (`hisim-declarative-systems-b3b.29`). Two things are then needed that this spec
  does not build: the aggregating input, and choosing the provider of
  `household_electricity_consumption_in_kwh_per_year`, which the sizing engine's `sizing_sources` already does. Naming a
  car's occupancy among several is built (PR 17).
- **Releases.** Read from the packages: pylpg 0.1.1, which HiSim pinned until PR 8, downloads `LPG10.10.0`
  (`loadprofilegenerator.de/setup/LPG10.10.0_linux.zip`); pylpg 0.2.0, pinned since PR 8, downloads LPG 11.0.0
  (GitHub release `v11.0.0`, `LPG11.0.0_linux_simengine.zip`). The backend's service runs pylpg commit `4538014e` with LPG 11.0.0,
  version `pylpg-20261221-1` of `GET /api/v1/pylpg/versions`. The calcspec carries the release, so a service
  parity test means something only once HiSim runs pylpg 0.2.0: the pylpg PR comes before the service PR (§9).
- **Reporting (D25).** The store appends one line per calcspec a source delivered, with the source and the running test's
  id, to `<cache>/lpg/newly_computed/<process id>.jsonl`. Its field `newly_computed` is true for every run of the local
  LPG and for a submission the service answers with `202` (a new job), and false for `200` with `cached: true` (computed
  before; #146's client guide, §2 and §5). Every CI job that runs tests uploads these files as an artifact, and the workflow run lists the
  calcspecs in its summary. The run fails once when more than 5 are newly computed, 10 in the nightly
  runs (D25 as amended). The shared CI cache never keeps these files
  (`.github/actions/hisim-cache`), so a list belongs to the run that wrote it.
- **Tests (D21).** Built in PR 10, whose branch is not below this one.
  - `SimulationParameters.lpg_source` gets its default from a class constant, `LOCAL_PYLPG`, so a plain run
    without a key works as today. `tests/conftest.py` sets the constant to `PYLPG_SERVICE` for the session; no
    test states the source itself, and no environment variable chooses it.
  - A session fixture makes `LocalPylpgSource` refuse to run outside a test marked `local_lpg`, with an error that
    names the test and the calcspec. The scripts that run simulations outside pytest are given the service as
    their source on the command line.
  - The marker `local_lpg` is carried by exactly one new test: CHR01, one household, one year, computed by the
    local pylpg into an empty cache directory, asserting that the six required result files are read. A test of
    the suite itself fails when a second test carries the marker.
  - The six tests that carry the marker today move to the service or go:
    `test_occupancy_scaling_with_local_lpg`, `test_a_single_household_profile_is_bit_identical_to_main` and
    `test_duplicate_household_profiles_differ_and_reproduce_across_processes`
    (`tests/test_lpg_connector_scaling_with_local_lpg.py`) test the duplicate seeding and are replaced by the
    tests of `LpgCalcSpec.numbered` and one service-backed test that two equal households give different
    profiles; the two window tests of `tests/test_lpg_request_days.py` and
    `test_building_sizer_caches_where_the_run_says_and_hits_the_cache_on_the_second_run`
    (`tests/test_system_setups_households_for_building_sizer.py`) keep their assertions and get their profiles
    from the service.
  - The other tests that compute a household (30 test files name the mode of a computed household; the assemblies and nightly tiers)
    are served from the restored inputs cache and, since PR 10, from the service.
  - Without the key (a fork's PR, a Dependabot PR, a developer) a test whose profile is not in the local cache is
    skipped with that reason. In every other CI run a missing key fails the job before its tests start.
  - As built (PR 10): the rules are the pytest plugin `tests/lpg_session.py`, and the tests whose generator is a
    stand-in name `LOCAL_PYLPG`. The session writes its own count with the test's name, beside the store's. The
    golden scripts take `--lpg-source`, as they run outside pytest. The workflows share
    `.github/actions/lpg-households`; a called workflow leaves the closing job to its caller, so the nightly and the
    weekly run are each counted as one.

### 4.8 No command runs only the phase (D24)

The draft of 2026-12-21 had a command `hisim energy-system prepare` that filled the cache and wrote a manifest of the
cache files. It is not built: an ordinary run prepares what it needs.

### 4.9 What sizing may read (proposed)

- **Now.** A sizing contribution may read prepared results of its own configuration. `ContributionContext` gets
  `prepared_series` in place of `simulation_repository`, and a `FactContribution` names the kinds it reads. The one
  user is `household_electricity_consumption_in_kwh_per_year`: it sums the electricity of the household's
  `LPG_HOUSEHOLD_RESULT` over the calendar year, always the profile with the flexible appliances, because the fact
  means the household's whole electricity whoever books it (D20). It stays an on-demand contribution, but it no
  longer loads anything. The executor stops creating the SimRepository before sizing.
- **Later, not built.** Weather design data (a heating reference temperature computed from the year's series
  instead of a stated field) and the PV yield in kWh per kW peak (for a battery or inverter law) can be
  contributions of the same form. Each changes sizes and therefore results, and needs its own decision.

### 4.10 The household's profile is chosen by sizing (D12; the how is proposed)

- **One LPG run gives both profiles.** Checked on the code: the local request asks for
  `HouseholdSumProfilesFromDetailedDats` and `HouseholdSumProfilesCsvNoFlex` in every run, whatever the flag says,
  so `SumProfiles.HH1.Electricity.csv` and `SumProfiles.NoFlex.HH1.Electricity.csv` are both written; the shipped
  CHR01 folder holds both too. The LPG step therefore fetches one result with both electricity series and reads no
  sized field.
- **The choice is made after sizing, from finished series.** The phase will convert both variants to run series; until
  the device component comes it converts the one with the appliances. The
  household component picks one in `i_prepare_simulation` by its sized field. Converting after sizing instead was
  the alternative; it would put a computation back into `i_prepare_simulation`, against D1, to save one averaging
  of one series.
- **The fact and the field.** The controllable-device configuration contributes the fact
  `appliances_booked_by_controllable_devices`, a tuple of appliance names. The household configuration reads it as
  a sized field of the same name that may be absent: absent means the profile with all appliances. The LPG's
  second file leaves out every appliance the LPG's catalogue marks as flexible together (in CHR01 and CHR05 the washing
  machine, the dryer and the dishwasher), so the fact must name exactly these; any other set is refused by name.
- **When it is built.** The flag leaves the files with the connector's dead code (PR 11): no file sets it, and the
  household then always publishes the profile with the appliances, as every file does today. `LpgHouseholdResult`
  holds both electricity series from PR 4 on, so the minute-profile entries Rust reads do not change later. The
  sized field, the fact and the second run series arrive with the controllable-device component, which has its own
  bead and needs its own spec. As built (PR 11): no committed file, setup or translator set the flag, and
  `HouseholdRunSeriesRequest.with_flexible_appliances` stays as the place the sized field will drive. An old file that
  states a removed field is refused by the build rule `EF-17`, which names the component, the field and the valid
  fields; a wire to a removed input is refused by `EF-22`, and `${utsp_results}` by `EF-04`. A realized file of an
  earlier version states all four fields, so it cannot be run again until they are deleted from it. The Rust engine
  mirrors the fields in its connector and follows at its next bump of HiSim.
- **The appliances' heat (D19).** The LPG writes the devices' heat gains with the flexible appliances
  (`SumProfiles.HH1.Inner Device Heat Gains.csv`) and without them (`SumProfiles.NoFlex.HH1.Inner Device Heat Gains.csv`).
  The household publishes the one that fits its electricity series, so its electricity balance
  (`ApplianceElectricityNotReleasedIndoorsInWatt`) stays closed. The shipped CHR01 folder lacks the second file; the
  device component's spec decides what a run on it does.

## 5. What changes and what does not

- **Results.** No simulated number changes through the phase, the service layer, the weather, PV and solar-gains
  steps or the renames. `CarDriving` changes no calculation, but the order of evaluation, which moves the year-long
  results of the car household slightly (§6; accepted by the owner, 2026-12-23). Otherwise numbers change in two PRs only: the seed rule of D17 (every
  profile the LPG computes is a new random realisation, so every LPG-driven golden moves; the goldens on the shipped
  profile do not) and pylpg 0.2.0 (a new LPG release; bead `hisim-pylpg-0-2-pegf`).
- **Public interfaces.**
  - Energy-system files: `weather_identity` leaves the PV and building entries (42 files) and
    `occupancy_identity` the car entries (2 files); the two car files gain one `CarDriving` entry per car and the
    charge controller's location wire moves to it; `cars`, `result_dir_path`, `predictive_control`, `guid` and
    `profile_with_washing_machine_and_dishwasher` leave the connector (D8, D12, D17); the class path and the
    instance name of the connector change in all 45 files that name it (D8). A file that states the old class path is refused
    by `EF-10`, which names the new path and the new mode (`ClassBinder.RENAMED_CLASSES`). The schema is regenerated and the
    twins re-recorded.
  - Goldens: in the five `household_heatpump_car_building_sizer__*` goldens the KPI keys of the driven distance
    move from the car to `CarDriving`, and in the 95 goldens that hold `UTSPConnector` the keys take the new
    instance name (D8). Names only, values equal, proven by a script
    (`scripts/prove_golden_rename.py`; 395 keys in PR 19).
  - Simulation parameters: the new fields `lpg_service_address` (D5) and `lpg_source` (D9) in the parameters
    format and its schema.
  - Cache entries: the layout of a minute-profile entry becomes an interface to the Rust engine (D11).
  - Sizing vocabulary: the facts `weather_identity` and `occupancy_identity` go.
  - Environment: `RENOVISOR_LPG_KEY` is read. No other new variable.
  - RenoVisor: a heads-up on renovisorissues for the new parameter field; bead
    `hisim-renovisor-lpg-service-address-t3h8` covers the backend passing the socket address.
- **Guidelines.** `component_design_principles.md` B9 (§4.6); `CLAUDE.md` and `system_docs/module_graph.md` gain
  the phase and the two packages.
- **Tests.** 30 test files call `i_prepare_simulation()` on a component directly, 51 times on the components
  concerned. Each step's PR moves its component's tests to a helper that runs the phase for the components given.

## 6. Verification

- **Parity of the LPG store.** For CHR01 from the local LPG and from the shipped profile, the series of the new
  path equal today's bit for bit (a test on the lists, before and after the store PR). PR 4 therefore keeps
  today's seeds: an unseeded request carries `RandomSeed` 0, which PR 4 writes into the calcspec (§11); the seeds
  of D17 come in PR 7.
- **Seeds.** Unit tests of `LpgCalcSpec.numbered`: one household gets 1; a list of two equal households gets 1 and
  2; two configurations are counted through; a shipped profile is skipped; the same input gives the same seeds.
- **Parity of the service.** The same calcspec from `LocalPylpgSource` and `PylpgServiceSource` gives the same
  `LpgHouseholdResult` (bead `r6b2`'s acceptance), bit for bit. The guids the LPG draws anew in every run (§7) are no
  exception, because no record holds one (PR 16). `scripts/compare_lpg_profiles.py` compares two cache entries and names
  every difference. The tests of PR 9 run against a local stand-in and prove that both sources send the same request and
  that no value is lost on the way; that the two LPG builds give the same numbers needs one comparison with the real
  service (§11).
- **Goldens.** Every PR marked "no number changes" in §9 passes the golden gate without a re-bless. The
  `CarDriving` PR is verified by a script that compares every value of the renamed keys. As built (PR 17), the results of the
  car household are not equal bit for bit over a whole year, although no calculation changed. The car's location used to be
  an output of the car, which a pass evaluates after the charge controller; as a data source it is there in the first pass.
  The number of passes changes in 109 of 35,040 steps at 900 s, the values of one step by about 1e-15, and a year of
  thermostat decisions makes that visible: 6e-8 of the grid electricity, up to 1e-3 of the other yearly sums (6e-3 of the
  emitters' shortfall). With the location evaluated at its old place,
  every column and every pass count equals the old ones bit for bit. The owner accepted the new order (2026-12-23).
- **The plan.** Unit tests of `PreparationPlan`: order from `reads`, the own configuration before another
  provider, no provider, several providers, a cycle, duplicate requests computed once.
- **The rule of §4.4.** The generic test; a test double whose step reads a sized field must fail it.
- **The batch.** A fake source records the calls: all jobs are submitted before the first wait, two failed jobs
  are both in the one error, and sizing was not called.
- **The list of new households (D25).** The store's counter: a hit and a `200 cached` count nothing, a `202` counts one.
  The summary names a calcspec reported by two jobs once. A run above the limit fails and says that a repeated run has nothing new.
- **Local refusal.** A test not marked `local_lpg` that reaches `LocalPylpgSource` fails with the named error.
- **Keys.** The digest of one fixed weather, PV and solar-gains request is the same before and after its PR.

## 7. Measured results

**What the building's step changes (PR 14).** `basic_household` over the whole of 2021 at 60 s, warm cache, three runs
each, one process at a time:

| | before | after |
|---|---|---|
| Highest memory from the end of the preparation to the 100th timestep | 548 to 553 MB | 443 MB |
| Memory at the 100th timestep | 455 to 460 MB | 443 MB |
| Highest memory of the whole run | 2,495 MB | 2,494 MB |

The building used to copy six weather series into tuples in the first timestep, also when its gains were in the cache.
Now only a miss copies them, in the preparation. The run time does not change.

RenoVisor's `windows` measure changes the windows' U-value only, so all stages of a house share one series of solar gains
today. A stage with other window areas or another solar transmittance gets its own.

**What the PV system's step changes (PR 13).** `basic_household` with six PV systems of five different orientations,
modules or inverters, over the whole of 2021 at 60 s, warm cache, three runs each, one process at a time:

| | before | after |
|---|---|---|
| Memory with everything prepared | 761 to 765 MB | 463 to 467 MB |
| Highest memory of the whole run | 3,745 MB | 3,443 MB |
| Time to the end of the last timestep | 37.6 to 37.7 s | 37.6 to 37.8 s |

A PV system held three lists of Python floats, about 50 MB at 60 s for a year. It now refers to three arrays, 13 MB, and
two of the six share one result. With one PV system the saving is about 40 MB.

**What the weather's step changes (PR 12).** `basic_household` (weather, PV, building, shipped household) over the whole
of 2021 at 60 s, warm cache, three runs each, one process at a time on a shared machine:

| | before | after |
|---|---|---|
| Memory with everything prepared | 702 to 711 MB | 468 to 480 MB |
| Highest memory until the 100th timestep | 731 to 737 MB | 596 to 601 MB |
| Highest memory of the whole run | 2,557 to 2,559 MB | 2,542 to 2,543 MB |
| Time until everything is prepared | 2.3 to 4.5 s | 2.1 to 3.6 s |
| Time to the end of the last timestep | 32.1 to 47.6 s | 32.6 to 39.9 s |

The thirteen series were lists of Python floats, 32 bytes a value, and are arrays of 8 bytes. The building still copies
six of them into tuples for its solar gains in the first timestep and drops them afterwards (PR 14). The highest memory
of the run is the result table, whose rows used to share the weather's float objects, so little of the saving is left
there.

**What LPG 11.0.0 changes (PR 8).** CHR01 of 2021, seed 1, the profile of all 12 setups that compute one; the second
column is the spread between two seeds on 10.10.0 (0 and 1), the yardstick of §9:

| Yearly value | 10.10.0 | seed spread | 11.0.0 | change |
|---|---|---|---|---|
| Electricity | 4,646 kWh | 0.5 % | 3,150 kWh | -32.2 % |
| Electricity without the flexible appliances | 2,615 kWh | 0.8 % | 2,597 kWh | -0.7 % |
| Flexible appliances, from the two sum profiles | 2,031 kWh | 0.2 % | 553 kWh | -72.8 % |
| Flexible appliances, from the flexibility events | 556 kWh | 0.4 % | 553 kWh | -0.5 % |
| Warm water | 87,950 l | 0.4 % | 65,488 l | -25.5 % |
| Device heat gains | 2,882 kWh | 0.4 % | 2,860 kWh | -0.8 % |
| Distance driven | 7,260 km | 0.3 % | 6,923 km | -4.6 % |

- The electricity falls because 10.10.0's sum profile contradicts its own event log: it holds 3.7 times the energy
  the dishwasher's, washing machine's and dryer's events state. In 11.0.0 the two agree, for each appliance.
- The warm water falls because the small draw-offs got smaller (5 l and 10 l became 1, 2 and 5 l); their number
  is the same (7,922 and 7,889).
- A battery sized from the household's electricity shrinks from 25.5 to 17.0 kWh.
- One household's working directory grows from 3.7 to 4.8 GB while it is computed (11.0.0 writes the car's states as
  2 GB of JSON). The run time is the same, about two minutes a household.
- Since bead `hisim-lpg-delete-working-directories-q3vd` the local source keeps one working directory at a time: a
  batch of two households peaks at 4.8 GB instead of 9.6 GB.
- HiSim's request for CHR01 with a car gives 168 MB of zipped results (3.5 GB unpacked), measured on a local run packed
  as the backend's guide describes. The service fails a job above 190 MB. CHR05, a family with three children and two
  cars, gives 204 MB and would fail there. Without `CalcOption.JsonHouseholdSumFiles`, whose files HiSim does not
  read, it is 184 MB, and the series of CHR01 stay the same bit for bit. HiSim still asks for the option.
- Two runs of one calcspec give the same series, car data and flexibility events bit for bit, except for the guids in
  the events' `Device` records (instance, category, class, load type, location), which the LPG draws anew in each run.
- The flexibility events account for the flexible appliances exactly. For CHR01 (492 events) and CHR05 (989 events) in
  2021, the electricity with these appliances minus the electricity without them is, in every minute, the sum of the events
  laid at their earliest starts, to 1e-16 kWh; for CHR05 the same holds for the device heat gains. The flexible appliances are
  the washing machine, the dryer and the dishwasher.
- An event's latest start is a day after its earliest one, or earlier where the run would else overlap the appliance's next
  run. In 3 to 5 events a year of CHR01 and 12 of CHR05 it lies up to 10 minutes before the earliest start, where the LPG itself lets two runs overlap.
- One cached household result shrinks from 76 to 51 MB (CHR01, one car); CHR05 with two cars has 58 MB.

Counted on `lpg/remove-utsp` at `34973bb92` with `wc` and `git grep`: the connector module has 2,080
lines; 42 energy-system files record `weather_identity`, 2 record `occupancy_identity`; 5 goldens belong to the
car twin; 30 test files call `i_prepare_simulation()` directly; `system_setups/` holds 23 Python setups.

## 8. Open questions

None is open. Q1 to Q11 of the first draft and Q13 to Q15 of the second were answered by the owner on 2026-12-21
(Q1 → D8, Q2 → D9, Q3 → D10, Q4 → D11, Q5 → D12, Q6 → D13, Q7 → D14, Q8 → D15, Q9 → D16, Q10 → D17, Q11 → D18,
Q13 → D19, Q14 → D20, Q15 → D21). Their options are in this file's history.

Q12, the name of the command of §4.8, is obsolete: the command is dropped (D24).

## 9. Pull requests and beads

The sequence starts when #1552 is merged. Each PR is one step; "same" means no simulated number and no golden
changes. On GitHub: PR 1 is #1554, 2 #1556, 3 #1558, 4 #1563, 5 #1572, 6 #1573, 7 #1576, 8 #1588, 9 #1592, 10 #1595,
11 #1596, 12 to 19 #1612 to #1619, and this spec #1553. Two small ones came between: #1589 deletes each household's
LPG working directory once its profile is read, and #1593 repeats a dropped connection to the service. The golden updates
are in PR 7 (60 goldens), PR 8 (the same 60) and PR 17 (the car setup's two full-year goldens).

| PR | Content | Numbers |
|---|---|---|
| 1 | Move `pylpg_workspace.py`, `lpg_duplicate_seeding.py`, `shared/lpg_local_time.py` and the records into `hisim/lpg/`; module-graph group | same |
| 2 | `hisim/lpg/result_files.py`: file names and the reader, with direct tests; both electricity files named and required of every run, the record holding the one the configuration asks for until PR 4 adds the second (its cache layout is key material) | same |
| 3 | `hisim/lpg/run_series.py` | same |
| 4 | `LpgCalcSpec`, `ShippedProfileSource`, `LocalPylpgSource`, `LpgProfileStore` with the batch call and the counter; the connector calls the store; the key becomes calcspec plus fingerprint (D16; one-time miss); today's seeds written into the calcspec | same (parity test) |
| 5 | `hisim/preparation/`: step, plan, store, unsized view, the generic test; the phase in `ConfigurationOutcome.attempt` and `Simulator.prepare_calculation`; the household's two steps; the sizing contribution and `translate.py` read prepared results; `electricity_consumption_of` and the SimRepository before sizing go | same |
| 6 | Dropped (D24). What later PRs use of its shared changes moves into the first of them | – |
| 7 | Seeds count upwards (D17): `LpgCalcSpec.numbered`, `number_requests`; `lpg_duplicate_seeding.py`, the guid variation and the `guid` field go; golden update | **change**: every golden on a computed LPG profile |
| 8 | pylpg 0.2.0: bindings, LPG 11.0.0 in the calcspec, `RELEASE_IN_DOWNLOAD_URL`, test image, re-bless (`pegf`) | **change** |
| 9 | `PylpgServiceSource`, `SimulationParameters.lpg_service_address` and `lpg_source` (D5, D9), `RENOVISOR_LPG_KEY` (`r6b2`) | same (parity with local, both on LPG 11.0.0) |
| 10 | CI on the service (D18, D21): the session's source, the local refusal, the one smoke test, the six `local_lpg` tests moved, the list of newly computed households in the run's summary and the alarm above 5, or 10 at night (D25 as amended), the key as the repository secret `RENOVISOR_LPG_KEY`, which must exist before the merge (`w9k4`) | same |
| 11 | The connector's dead code (D12): the forecast, the flexibility dictionary, the two warm-water inputs, `cars`, `result_dir_path`, `${utsp_results}`, the flag `profile_with_washing_machine_and_dishwasher`; twins re-recorded | same |
| 12 | The weather's step; the weather publishes to the SimRepository from the prepared result until PR 15 | same |
| 13 | The PV system's step | same |
| 14 | The building's solar-gains step | same |
| 15 | `weather_identity` and the whole-series SimRepository entries removed; B9 narrowed; 42 twins re-recorded; the translator's removal deleted | same |
| 16 | The cars and the flexibility events as typed records in `LpgHouseholdResult` (the new name of `LpgMinuteProfile`); `GenericCarInformation` reduced to them; every car of a household is read, not only the first by name | same; every LPG and car entry misses once (§4.5) |
| 17 | `CarDriving` with its step and two ports; `Car` reads the port; the charge controller's wire moves; `CarProfileHandover` and `occupancy_identity` go; car twins re-recorded | same calculation, year-long runs differ in the last digits through the order of evaluation (§6), **golden keys renamed** |
| 18 | The class and module `UtspLpgConnector` renamed to `lpg_household.LpgHousehold`, `USE_LOCAL_LPG` to `USE_COMPUTED_PROFILE` (D8); 45 files, schema | same; in a Python run the energy manager's output `ElectricityToOrFromGridOfUtspLpgConnector_1` follows the class name |
| 19 | The instance `UTSPConnector` renamed to `Household` (D8); goldens proven value-equal by `scripts/prove_golden_rename.py`; the golden history follows a renamed component; this spec brought to what was built | same values, **golden keys renamed** in 95 goldens (395 keys) |
| 20 | The SimRepository is deleted (D23), with the forecast entries of the weather and the PV system that nothing reads (`hisim-repo-cleanup-o6a.19`); B9 rewritten | same |

- PRs 1 to 5 come first because everything about the LPG waits on them.
- **pylpg 0.2.0 (PR 8) comes before the service (PR 9).** The service runs LPG 11.0.0, which is what pylpg 0.2.0
  downloads; HiSim's pinned 0.1.1 downloads LPG 10.10.0. Only after PR 8 do the local source and the service run
  the same release, so only then does the parity test of PR 9 compare like with like. In the previous draft the
  service came first.
- **The seeds keep their own PR (7), before pylpg 0.2.0; recommended over merging the two.** The seed PR's golden
  diff shows how far KPIs move between two random realisations of the same households on one LPG release. That is
  the yardstick the drift of PR 8 is read against; merged, a change of the release and a change of the seed cannot
  be told apart. The price is two golden updates of the LPG-driven goldens in a row. Merging them into PR 8 is the
  cheaper alternative and loses only the yardstick.
- PR 7 and PR 8 both land before the service is asked for anything, so it only ever computes the final calcspecs.
- PRs 12 to 15 and 16 to 17 do not depend on PRs 7 to 11 and may be built beside them. PR 20 needs PRs 11, 15 and 17. PRs 18 and 19 come last
  and never in the same golden update as PR 7 or PR 8.
- The earlier draft's PR for refusing the NoFlex flag is gone: the flag leaves the files in PR 11 (D12). There is
  no wind PR (D13).

Beads (created 2026-12-21). Epic: `hisim-preparation-phase-de29`, "Every run prepares its
fixed input series in one phase before sizing", parent `hisim-caching-hi1`, area `components`, P2.

| Bead | Content | PR |
|---|---|---|
| `hisim-lpg-package-move-eopi` (chore, P2) | The LPG helper modules and records live in `hisim/lpg/` under an import rule | 1 |
| `hisim-lpg-result-reader-dmq6` (chore, P2) | The LPG result reader is a module of `hisim/lpg/` with direct tests and reads both electricity files | 2 |
| `hisim-lpg-run-series-7ngj` (chore, P2) | The conversion from minute profile to run series is a module of pure functions | 3 |
| `hisim-lpg-store-calcspec-61bz` (task, P2) | The LPG store answers a batch of calcspecs and the cache is keyed by calcspec plus code fingerprint | 4 |
| `hisim-preparation-phase-household-6rle` (feature, P2) | The preparation phase runs before sizing and prepares the household's series | 5 |
| `hisim-prepare-command-l1l0` (feature, P2) | Closed as dropped (D24) | 6 |
| `hisim-lpg-seeds-count-upwards-7j7o` (task, P2) | LPG seeds count upwards within a calculation; the duplicate seeding is deleted; goldens updated | 7 |
| `hisim-pylpg-0-2-pegf` (existing; now before the service) | pylpg 0.2.0 | 8 |
| `hisim-lpg-service-mode-r6b2` (existing, reparented; its seed rule replaced by D17, its mode by `lpg_source`) | The service source, the address and the source field | 9 |
| `hisim-lpg-ci-new-profile-cap-w9k4` (existing, reparented; D21, D25) | CI on the service, one local smoke test, the list of new households and the alarm above the limit (D25 as amended) | 10 |
| `hisim-connector-dead-code-oact` (chore, P3) | The connector's dead inputs, fields, flexibility leftovers and the washing-machine flag are removed | 11 |
| `hisim-weather-preparation-step-keou` (task, P2) | The weather series is a preparation step | 12 |
| `hisim-pv-preparation-step-jsjg` (task, P2) | The PV power ratios are a preparation step | 13 |
| `hisim-solar-gains-preparation-step-f52q` (task, P2) | The building's solar gains are a preparation step | 14 |
| `hisim-weather-identity-removal-xrsl` (chore, P2) | `weather_identity` and the SimRepository's whole-series entries are gone | 15 |
| `hisim-lpg-typed-car-and-flexibility-records-ty08` (chore, P2) | The LPG result holds the cars and the flexibility events as typed records | 16 |
| `hisim-car-driving-data-source-4ll1` (feature, P2) | `CarDriving` is a data source per car and the car reads its distance from a port | 17 |
| `hisim-household-class-rename-y99g` (chore, P3) | The household class and module no longer say "UTSP" | 18 |
| `hisim-household-instance-rename-de0r` (chore, P3) | The household instance is named `Household` in every file and golden, values proven equal | 19 |
| `hisim-delete-sim-repository-q3vd` (chore, P3) | The SimRepository is deleted; prepared series come from the store | 20 |
| `hisim-controllable-lpg-devices-e8e9` under `hisim-component-physics-4g9`, not a child of this epic (feature, P3, area `components`) | A controllable-device component (washing machine, dryer, dishwasher) that the energy manager incentivises and that runs the LPG's flexibility events. It contributes the fact `appliances_booked_by_controllable_devices`; the household then publishes the profile without those appliances (D12, §4.10). Needs its own spec (D19 as amended) | – |

Existing beads this epic touches: `hisim-renovisor-lpg-service-address-t3h8` (after PR 9),
`hisim-renovisor-rust-engine-4fhq.34` (it reads minute profiles, finds them by their keys and ports `run_series.py`, D11),
`hisim-declarative-systems-b3b.29` (one household component per unit, §4.7; it lifts D15),
`hisim-component-physics-4g9.8` and `hisim-renovisor-translator-epc.6` (unblocked by PR 17),
`hisim-midyear-windows-9g2` (§10), `hisim-caching-hi1.5` (the pylpg lock, to be looked at again once CI uses the
service).

## 10. Risks

- **Memory.** All series exist before the first timestep. That is already so today, in the components. Computed,
  not measured: one series of a year at 60 s has 525,600 values, 4.2 MB as a float64 array and about 17 MB as a
  Python list of floats, which is what the components hold today. A house with weather (about 9 series), PV (3),
  solar gains (1), the household (5, later 6 with the second electricity variant) and one car (2) is about 20
  series, roughly 85 MB as arrays. The risk is a second copy: the store's array and a component's list. §4.6
  forbids the copy; PR 5 and PR 12 each report the peak memory of one full-year 60 s run before and after.
- **Python setups that build components directly.** A component whose configuration never passed the phase fails
  at `i_prepare_simulation` with `SeriesNotPreparedError`. Inside a simulator the catch-all of §4.1 prevents that;
  a test that calls `i_prepare_simulation()` on a bare component needs the helper (30 files). A setup that sizes
  from a prepared result and forgets `prepare_series` gets the sizing engine's "provided by nobody" refusal.
- **Mid-year windows** (`hisim-midyear-windows-9g2`). The weather and the LPG result are keyed per year and cut to
  the window on read; the PV, solar-gains and car series are keyed with the window, so a July week and the full
  year are separate entries, as today. The phase changes none of this. Cutting every series from a year's entry
  would be a later step; it changes keys, not the design.
- **Seeds depend on position** (D17). A household's profile depends on how many computed households stand before
  it in the file. Moving an entry, or inserting a second occupancy before the first, changes the profiles of the
  entries behind it and their goldens, without any household's own configuration changing. The same holds for the
  order in which an assembly import expands its members. The seed is written into the run record's calcspec, so a
  moved profile can be traced; nothing prevents the move.
- **The sum over several households.** Bit-identity through PR 4 depends on adding the households in list order
  and on duplicates getting the seeds they get today. Its parity test needs a case with two equal households,
  which only the local LPG can serve (minutes of run time, marker `local_lpg`). From PR 7 on the seeds are 1, 2,
  ... and the numbers change once.
- **Three times every LPG entry misses.** PR 4 (the key), PR 7 (the seeds) and PR 8 (the LPG release) each change
  every key or calcspec; until PR 10 CI computes them locally, as today. From PR 10 on the service computes a new
  household once for every job.
- **A reader edit recomputes locally** (D16). With `lpg_source: LOCAL_PYLPG`, the default outside the tests, an
  edit to `result_files.py` or `household_result.py` makes every local entry miss, and each miss is an LPG run of
  minutes. A developer with the key avoids it with `PYLPG_SERVICE`; one without it waits. CI is not affected: it
  asks the service, which answers `200 cached`.
- **Tests without the key skip** (D21). A developer without the key, and a fork's PR, run the LPG-backed tests
  only as far as the local cache reaches; a local computation is refused in the test session. The smoke test is
  the only test that tells them the local LPG works.
- **An extra data source per car.** `CarDriving` is evaluated once per pass. Its cost is not measured; the system
  with a car is one twin.
- **The service becomes a dependency of CI.** From PR 10 on every LPG-backed test of every job needs the backend
  to be reachable, not only one job. During an outage a test whose profile is in the inputs cache runs as always, and
  every other one fails after the client's repeats (PR 10): a skip would let a change pass untested.
- **CI downloads results.** A result of CHR01 with a car has 168 MB (measured, 2021 and 2024), and each job of a run
  with a cold cache downloads it itself, as the jobs share no cache before their end. Since the request names its
  files (2026-12-22) it has 38 MB, and CHR05 with two cars 41 MB.
- **The multi-zone building meets D15.** One household component per unit is a system with several providers of the LPG
  result. A car names its occupancy since PR 17; any other step that reads a household's result would have to do the
  same.

## 11. Not verified

- Why CI recomputed LPG profiles on 2026-12-20. Under D16 a code change can again make local entries miss; the
  claim that this is harmless rests on CI using the service (PR 10) and on the service keying by calcspec alone.
- The seed of an unseeded request was read from the source, not from a request file: pylpg 0.1.1's
  `make_default_lpg_settings` builds `JsonCalcSpecification()` and sets no seed, the field's default is
  `RandomSeed: int = 0` (the same in 0.2.0), and HiSim sets the field only for duplicates. So the request carries 0,
  a fixed seed, although the field's docstring speaks of -1. PR 4 confirmed it on a written request: the JSON of
  pylpg 0.1.1's unseeded default settings holds `"RandomSeed": 0` (`tests/lpg/test_calcspec.py`), and CHR01 computed
  afresh with the seed 0 stated gives the series of the unseeded request bit for bit.
- Whether LPG 11.0.0 from pylpg 0.2.0's wheel and from the backend's pylpg commit `4538014e` are the same build, and whether
  the service answers as its guide describes: settled for one household on 2026-12-22, when CHR01 from the service's
  channel `prod` was byte-identical to the local result. CHR05 with two cars failed on the service's limit of 190 MB
  (204 MB). The backend then let the request name its files (`pylpg-20261222-1`); with HiSim's list the zip of CHR05 has
  41 MB, and CHR05 as well as a couple with two cars are byte-identical to the local results.
- Whether the backend wants a progress line for the preparation phase of a RenoVisor run.
- The run time and memory of one `CarDriving` per car.
