# The RenoVisor translation layer, in one page

One **calculation request** in, one directory of results out. A request (schema version 2,
renovisorissues `specs/calculation-request.md`, revision of 2026-12-04) is one home inventory plus one
package of catalogue measures, both in the RenoVisor contract's own form; the baseline is the same
request with `package.measures: []`. There is no variant switch, and nothing in the body identifies
the submission: the body is the cache key.

## The seven commands

```bash
python -m hisim.renovisor run          request.yaml --out DIR [--period full_year|one_day_15min|one_week_15min]
python -m hisim.renovisor translate    request.yaml --out DIR
python -m hisim.renovisor validate     request.yaml
python -m hisim.renovisor capabilities --out capabilities.json [--measures measures.yaml]
python -m hisim.renovisor variants     --out refurbishment_variants.json
python -m hisim.renovisor map          [--out translation_map.html]
python -m hisim.renovisor verify       --out DIR
```

`run` is what the backend calls; `--period` defaults to `full_year`, and the two short periods
exist for the verification harness and the end-to-end tests. `translate` stops after the
energy-system file and the mapping report. `validate` prints the problems JSON and writes
nothing. `capabilities` writes the document the backend serves as `GET /measures` for this
image; where a pair probe (two changes at once) reports a leaf differently from its unconditional
status, the leaf carries a `conditions` entry (measure-capabilities 0.6.0) whose terms are the pair's
other change — an emitter is `not_implemented_yet` where the building heats with `electric_heating`,
which has no water circuit, and the building's emitters stated as `{}` are `not_implemented_yet` beside
`electric_heating` or `electric_storage_heater`. The probe set varies every leaf of the
inventory, including every key of `already_performed_measures` (`none`, null), every option of its
occurrence, and null wherever a field's schema enum declares it (`climate_type`, `attic`,
`roof.shape`, ...), so every declared value is listed with its status. A numeric field or option
publishes HiSim's own bound (`request.Bounds`, the table the validation enforces), or, where that table
has no entry, the bound the schemas declare and steps 1 and 2 enforce (the applicant's household size and
income, the facade's cavity width). What the validation refuses in every request is listed `unsupported` with the
`problem_code` its refusal carries and its sentence as note (0.6.0): a value (`ES`, a house's `micro_chp`,
`warm_air_heating` and the `none` states HiSim has no model for, a planned `micro_chp`), and a combination as a
`conditions` entry (a rated SCOP beside each generator that is no heat pump, on the building and in a plan,
`heating.scop.not_a_heat_pump`; every emitter value of the `heat_distribution_system` measure beside a planned
`electric_heating` or `electric_storage_heater`, `heat_distribution.no_water_circuit`). Every rating option of `heating_system` carries one condition per generator
whose line differs from the generator it was probed on, in status or note, each condition naming that generator
alone, on the building's occurrence and in a plan (`capabilities.ProbeSet.prelude_pairs`, `rating_pairs`).
Some refusals depend on two values together; the document does not announce them, and they come back as
problems: a W55 SCOP or rated output above the W35 one beside it, on the building's generator or a planned one
(`heating.scop.w55_above_w35`, `heating.power.w55_above_w35`), and a room set point not
below the design return of the emitters (`heating.set_point.not_below_emitter_return`: floor heating
returns at 28 °C, so 28 °C is refused beside it and 27 °C passes; every radiator returns warmer). An air conditioner's
cooling point is refused too (`range.exceeded`, below): one that is too small or too efficient only if it is the point nearest
35 °C, which depends on the temperatures of all points, and any point whose efficiency is too low for its temperature. A condition's term
states one value, so neither a field's bound nor a refused pair can say "below the other leaf's value"; a
relational rule in HiSim's capability schema is bead hisim-capability-relational-rules-9ba5. Nor can a term state an
absence: the emitter measure alone in a house that already heats directly with electricity is refused
(`heat_distribution.no_water_circuit`) and not announced, because a condition on the building's generator alone
would also refuse the heat pump that brings the house its first water circuit. The same holds for a planned measure that
states only its condition (`measure.option.missing`, "The measure catalogue" below). A value refused only beside
another leaf's value -- `MFH` on an Irish house, a house without emitters unless direct electric heating needs none --
is listed as accepted, and `problems.json` states the dependency; the build stops on such a refusal until the
value's probe states what it is accepted beside (`capabilities.Refusals.assert_unconditional`). A refused value stays
out of an option's `accepted_values`. Every option says its catalogue `access_level` and whether a request
holding the measure must state it (`required`: what the validation refuses a measure without; a planned
`photovoltaic_system` states its `faces`), and a client checks a request against it. The access levels are
contract `a2dc2f4`'s `basic`, `advanced` and `expert` (measure-capabilities 0.7.0). The document is checked
against the vendored schema with HiSim's changes (`capabilities.CapabilitySchema`) until HiSim's interface bundle
carries them (bead hisim-renovisor-translator-epc.31): the condition terms' pattern spells v2 paths (bead
hisim-capability-term-paths-5d1a), a `problem_code` may carry digits (`heating.scop.w55_above_w35`), and the descriptions of an
option's `conditions` and of a term say that a term may name a sibling option of the same package entry (a planned
rating beside `package.measures[id=heating_system].options.type_of_system`). `variants` writes the
refurbishment-variants document, which the backend serves per image beside the capability document (below). `map`
regenerates `roadmap/renovisor/translation_map.html`. `verify` runs tier 1 of the path verification (below).

## What a retrofit status means: the refurbishment-variants document

`python -m hisim.renovisor variants --out FILE` writes, for every country, typology and band a request
can be placed in, the three values of `building_config.general.retrofit_status` as HiSim simulates
them: the TABULA row (`001`, `002`, `003`; `001` with a `fallback` note where the band lacks `002`), the
U-value the `Building` uses for each element and its origin sentence, the air infiltration rate, the
thermal-bridging surcharge (`hisim_default_for_zero_row` where the row says 0 and HiSim's corrections do not confirm it, every NL row), and what
the refurbished variants did to each part of the envelope as occurrences of `measures.yaml` measures,
with the row's figures as `tabula` provenance, plus the flat `already_performed_measures` object a
frontend can paste. The spec, its schema and a worked example are the interface bundle
`hisim/renovisor/interface/`; the command validates the document against that schema and every
variant's occurrences against the contract's inventory schema, and simulates nothing (seconds).

The TABULA measure codes map onto measures through `hisim/renovisor/tabula_measures.yaml`: one entry
per code a selectable refurbished row uses, naming the measure or the rule that chooses it by the row
(`by_roof_type`: `UC` rolled-out attic insulation, `FR` warm roof, `TR` rafters; `by_cellar_condition`:
`N` basement ceiling, `-` solid ground floor), the `material` where the code names one, and the options
its words fix. Thickness is `d_Insulation_Measure` x 1000, or the code's own `thickness_in_mm` where the
two-decimal column rounds it away, and conductivity is thickness over `R`, so the pair reproduces the
resistance TABULA added. A U-only code (`derive_thickness: true`, `d` = 0, seven `Replace` entries on the
Irish bands `10`) is different: its row's `R` is 1/U of the whole renovated part, so the layer is the one
that, added to the `001` part, gives the row's U-value, (1/U_row - 1/U_001) x 0.035 W/(m K) rounded to
millimetres, at conductivity 0.035. Either way the published layer, added to the unrenovated part by the
contract's DRAFT series rule, gives the row's U-value; the four Irish 70 mm phenolic floors (`Replace`, a
new floor fixed at U 0.5) are the one divergence. `IE.N.SFH.10`'s `003` floor gets no occurrence, because
its row keeps the existing U 0.30. Of the document's 270 insulation entries, 11 are `Replace`. A frontend
that prefills `cavity_wall_insulation` also states `facade.cavity_wall_exists: true` and
`facade.cavity_width_in_mm` = the fill's `tabula.insulation_thickness_in_mm`, since a request with a cavity
fill and no cavity wall is refused. The command fails when a selectable row uses a code without an entry,
when an entry is unused, or when an entry contradicts the catalogue, `materials.yaml` or the row
(`variants.TabulaMeasures.problems`). A Dutch `usual_refurb` door carries the row's unrefurbished
`U_Door_1` (3.5, 1.65 or 2.0 W/(m2 K)) and says so in its origin: the rows state a door area, no door
measure and a refurbished door U-value of 0, so the `Building` takes the door as it is
(hisim-component-physics-4g9.133).

## The files

**In:** one request, JSON or YAML: the wrapper conforms to
`hisim/renovisor/contract/calculation-request.schema.json`, its `home_inventory` to
`homeinventory.resolved.yaml` beside it (see "The request" below). The vendored
`calculation-request.mockup-1.yaml` is a complete worked example.

**Out**, in `--out`:

| File | What it is |
| --- | --- |
| `renovisor_<hash>.energy_system.yaml` | the file that ran; `<hash>` is the first 16 hex of the SHA-256 of the canonical request |
| `mapping_report.json` | what the translator did with every leaf of the request (`fields`, each with the value as sent or the default taken) and every measure, under `writes` where every value the translator wrote into the energy-system file came from (`origin`: `request_direct`, `request_converted`, `request_default` or `translator_choice`; `sources`: the request paths with the values as sent; `rule`: one sentence), and under `economics_stage` the record `python -m hisim.economics staged` reads (below) |
| `realized.energy_system.yaml`, `realized.audit.yaml`, `realized.simulation.yaml`, `component_connections.json` | what HiSim made of it, written before the first timestep |
| `results/` | the simulation's own outputs, including `all_kpis.json` |
| `result.json` | the KPIs and the costs, every value with its provenance |
| `calculation.json` | the success manifest: the translator version, the image digest, the options used, and `simulated_days`, the days the time loop covered (`null` when none ran) |
| `problems.json` | only on exit 2: every fault of the request, by path and code |
| `translator_error.json` | only on exit 3: what the translator could not map |

Nothing is written outside `--out` except the cache directories (`--cache-dir`, or the ordered
list in `HISIM_CACHE_DIRECTORIES`, which every HiSim run reads; `--cache-dir` outranks it), which are
shared state rather than output. Without `--cache-dir` and `HISIM_CACHE_DIRECTORIES` a checkout uses
`.hisim-cache` at its root; an installed HiSim has no such default and refuses the run. `HISIM_CACHE_DIR` and `HISIM_CACHE_SHARED_DIR` are retired: a run
with either set fails and names `HISIM_CACHE_DIRECTORIES` instead. The house is put together from a
site template of `hisim/renovisor/sites/` and assemblies of the library `energy_systems/assemblies/`
of the checkout; an installed HiSim names the library in `HISIM_ASSEMBLY_PATH`.

**The job directory is disposable.** `--out` is the calculation's result directory, and it holds
nothing a later calculation needs: every cache entry -- weather series, occupancy profiles, solar
gains, the LoadProfileGenerator's working copy while it computes -- lives in the cache directories.
The backend copies the artifacts it wants out of `--out` and then deletes the directory whole. Give
every job its own fresh `--out`; a worker process that runs several calculations starts each one
with a fresh result path and a fresh logger (`hisim/calculation_scope.py`), so nothing of the
previous job leaks into the next.

This is enforced, not only promised. Every calculation runs under a write guard
(`hisim/write_guard.py`, an audit hook): a write anywhere but `--out` and the cache directories --
the repository, `hisim/inputs`, the working directory, the home directory, `/tmp`, the installed
packages -- fails the calculation with exit 5, and the one-line error names the path and the line
that wrote it. `HISIM_WRITE_GUARD=collect` lets the run finish and then lists every stray write at
once; there is no switch that turns the guard off. Temporary files a library creates during the
run land in the result directory (`tempfile.tempdir` points there once it exists), and when
`MPLCONFIGDIR` is unset matplotlib's configuration and font cache go to `matplotlib/` in the first
cache directory instead of `~/.config` and `~/.cache`. The LoadProfileGenerator binaries live in the
cache directory too (`pylpg/<release>/` below it, e.g. `pylpg/LPG11.0.0/LPG_linux/`): the first
calculation that needs them downloads them there, so an image that bakes them into its seed or its
cache volume saves that download, and nothing is ever written into the installed `pylpg` package.

## Exit codes

| Exit | Meaning |
| --- | --- |
| 0 | finished |
| 2 | the request is not a valid request; `problems.json` lists every fault at once |
| 3 | a translator error: something the translator cannot map and nobody wrote down |
| 5 | HiSim refused the energy-system file, the simulation raised, or the lifecycle cost engine failed (its error named) |

The last line on standard error for 3 and 5 is one line, which the backend shows as the job's
error message.

## Progress on standard output

`run` and `python -m hisim.economics staged` report their progress on standard output, always --
there is no option and no environment variable. **A line that starts with `RENOVISOR_PROGRESS` is
progress, not log output:** the prefix, one space, and one compact JSON object, then a flush, and
nothing else on that line (`hisim/calculation_progress.py`, progress-spec §1):

```
RENOVISOR_PROGRESS {"phase":"simulating","fraction":0.42,"eta_seconds":35,"simulated_days":153.3,"total_days":365}
```

| `phase` | Covers |
| --- | --- |
| `reading` | parsing and validating the request |
| `preparing` | applying and translating, building the system, weather data, occupancy/LPG profiles |
| `simulating` | the time loop |
| `evaluating` | HiSim's postprocessing, the KPIs, the economic inputs, the result document |
| `writing` | writing `result.json` and `calculation.json` |

`phase` is on every line; the other fields are optional, and a reader ignores fields it does not
know. `fraction` (timesteps done ÷ timesteps) and `eta_seconds` (the time loop's own estimate) come
with `simulating`; `simulated_days` and `total_days` with every line from `simulating` on, and
`simulated_days` never decreases. `run` writes one line on entering each phase, in the order of the
table; during `simulating` at most one more every five seconds, from the time loop's own progress
message; and one with `fraction` 1 when the loop ends, right before `evaluating`. `staged` writes
only `reading`, `evaluating` and `writing`, without days. A line that cannot be written -- standard
output closed or broken -- is dropped, and the calculation ends exactly as it would without it.

The time loop's side is generic: `Simulator.add_progress_callback` (`hisim/simulator.py`) calls a
callable with a `SimulationProgress` at the loop's start, with every progress message and at its
end; the translator registers the one that writes these lines.

## The request

A body has five keys: `schema_version: 2`, `contract`, `home_inventory`, `package` and `applicant`.
`hisim/renovisor/request.py` checks it in four steps and reports every problem of a step at once:

1. **The wrapper** against `calculation-request.schema.json`. A body of any other `schema_version` — a
   v1 body with `house` and `location` — is refused with that one problem, `schema_version.unsupported`.
   Then the `contract` block: the three `sha256:` hashes of `homeinventory.yaml`, `measures.yaml` and
   `materials.yaml` must be the ones this release vendors (`contract/PINNED.yaml`, renovisor-api-contract
   `a2dc2f4`), else `contract.version.unsupported` per differing field, and nothing further is checked.
   A value of `type: integer` written with a decimal point (`2.0`) is `type.invalid`, in the wrapper, the
   inventory and a package option: the contract's rule since `a2dc2f4`, which the P1 engine enforces too.
2. **The inventory** against `homeinventory.resolved.yaml`, which the contract's own resolver
   (`resolve_inventory_measures.py.vendored`) writes from the vendored pair when the copies are refreshed;
   `tests/renovisor/test_contract.py` runs its `--check`. Paths are the request's
   (`home_inventory.already_performed_measures.heating_system.type_of_system`).
3. **The contract's cross-statement rules** (`InventoryRules`): `inventory.contradiction`, naming both
   statements — a cavity fill without a stated cavity wall, an insulation the stated attic contradicts,
   two rating points at one temperature, ... (and `measure.option.missing` for a rating point without its
   temperature, efficiency or capacity). Which generator a combi sits beside is left to the feasibility
   rules since contract `7df3b02`; the translator models every combi as a cylinder its generator heats.
   A **planned** insulation measure has to fit the stated house too (`HouseNeeds`): the insulation of a basement ceiling beside
   `basement: none` is refused at `package.measures[i].id`, and so is the fill of a cavity wall beside `cavity_wall_exists: false`,
   a `wall_type` without a cavity (unless `cavity_wall_exists` is true) or a `cavity_width_in_mm` of 0. A house whose roof is stated as
   flat has no attic, so the insulation of an attic floor is refused there. Where the request says nothing
   about the basement, the attic, the shape of the roof, the kind of ground floor or the cavity wall, or states null, HiSim assumes what
   the measure needs, and the mapping report has a `defaulted` line that names the assumed value and the measure. Unlike for a planned
   fill, silence is not enough for a cavity fill the house already has: its cavity wall has to be stated. Two measures that need
   different houses are both refused, e.g. the insulation of a basement ceiling and `external_foundation_insulation`, which is for a
   house without a basement.
4. **HiSim's own checks** (`SemanticChecks`): its required leaves (the country, the TABULA typology, the
   construction year, the conditioned floor area, the residents and a stated heat generator with its
   `type_of_system`), its bounds
   table (`Bounds`, `range.exceeded`), the country, the states it has no model for
   (`inventory.state.unsupported`: no heat generator, no hot water, no emitters beside a wet generator),
   the generators and emitters it cannot simulate, the package against the catalogue, and a material that
   is no `materials.yaml` row naming its measure (`material.unknown`).

**Route E.** HiSim's house model is built from the inventory (`apply.InventoryHouse`): the blocks outside
`already_performed_measures` field by field, and every occurrence under it by the very measure function a
planned measure of that id runs, flagged as the building's (`Measure.stage_zero`). Where the two differ the
function says so: the building's generator keeps its year and its ratings, a planned one drops what
described the one it replaces and states its own ratings. `none` and null write nothing. The mockup's v2
package and baseline configure every component as the v1 translator did, but for the listed fields
(`tests/renovisor/test_request_v1_to_v2.py`).

**Null and absent say the same**: nobody has said. HiSim fills the default — the TABULA row's, or the
type's — and the mapping report says so with the value used. `none` is a statement: no array, the
plain meter, the house without a collector (`used`), or a value that selects nothing
(`approximated`).

**Inputs the contract lacks.** Nine of the thirteen inputs of spec §5 that the v1 request carried have no
place in contract `7df3b02`, nor in `a2dc2f4` (`inventory.MissingFromContract`: a boiler's seasonal efficiency, the living area,
the dwelling type, ...); the other four got an inventory key when every measure became one
(`temperature_control_system`, `optimize_behaviour_for_self_consumption_of_pv`, `diy_sealing_of_air_leaks`,
`white_appliances`), and a building's occurrence of each is reported like any other listed measure. Every mapping report carries one `defaulted` line per input with `"missing_from_contract": true`,
the input's v1 path, the default simulated and a note naming the contract file and version. A body that
states one is refused (`key.unknown`); bead hisim-route-e-missing-inputs-db0d tracks them.

**The solar arrays.** Every record of `photovoltaic_system.faces` (one per roof face of
`building_config.envelope_details.roof.faces`; `arrays` and `size_in_percent_of_roof_area` are refused with no alias)
is simulated as an array of its own, with its power, azimuth and tilt (`pv_arrays.PvInstallation`). The array and its
cost subject are named by the face, e.g. `pv-azimuth_180_tilt_30-PVSystem`, so an array has the same name in every
stage of a plan. A record naming no face (an installation known only by its kWp) is the array `pv_system`
(`pv_system_renewed` where a plan exchanges it), due south at the tilt of the roof's shape, `defaulted`.

A plan's records are the installation after the measure. Each is compared with the building's record on the same face,
as the contract's note on `faces` says:

| The plan's record | What happens | Name of the array | What is paid |
|---|---|---|---|
| equal to the building's | the array stays | `azimuth_180_tilt_30` | nothing |
| a larger share and a higher power, nothing else | the array stays and gets more modules | `azimuth_180_tilt_30_extension` beside it | the added power |
| any other difference | the modules of the face are exchanged | `azimuth_180_tilt_30_renewed` | the whole new power |
| on a face without modules | a new array | `azimuth_90_tilt_30` | its power |
| none on a face with modules | the array is taken down | | nothing; the report says so |

`installation_year`, `condition` and `remaining_performance_in_percent` are compared like every other field, because the
contract reads a changed or missing figure as new modules. A plan that keeps an array therefore repeats all three as the
building states them.
Example: the building has 3 kWp in bad condition; a plan with 3 kWp in good condition, or with no condition, buys 3 kWp.

The translation compares every stage with the building. `python -m hisim.economics staged` also compares it with the stage
before, by the same rules. Modules bought in one stage and exchanged for others on the same face in a later one are paid
both times, and an array of the building that one stage takes down and a later one states again is bought new. The same
holds for the heat generator and the battery: a ground-source heat pump after an air-source one, or a battery of 5 kWh whose
power changes, is paid in full. A battery that gains capacity and keeps at least its power pays for the added capacity.
A heat generator of the same type in another size is no exchange: more power pays for what is added, less costs nothing.

The measure's `cost` block, in euro per kWp, prices every array that is bought; without one the cost database does. A
reader's quote is for the whole measure, whatever number of arrays it buys. An extension by less than 200 W, about half
a module, is refused (`range.exceeded`).

Every record states its `power_in_watt`, on the building and in a plan: the catalogue requires it only on the record
naming no face, HiSim refuses a record without it (`measure.option.missing` at the record's `power_in_watt`). A plan
states `faces` (`measure.option.missing` without). A record's `used_area_in_percent` has no target (deliberately: the
power is stated), nor has a face's `shading_losses_in_percent` (bead hisim-8ik8). `photovoltaic_system: {}` on the
building is one array sized by HiSim's roof-area law, `approximated`.

**The face checks.** A record names a face by `azimuth_in_degree` and `tilt_in_degree` together; HiSim refuses what
makes that lookup fail, loses an array or leaves a collector's area unknowable (`request.FaceRecords`), on the building's
records and a plan's alike: two roof faces facing one way, a record naming a face the roof does not list, two
photovoltaic records on one face or two that name no face (`inventory.contradiction`), half a face
(`measure.option.missing` at the missing field), an array's azimuth or tilt between 0 and 0.0001 degrees, which its name
cannot hold (`range.exceeded`), and for a collector a share of a face whose area is 0 or a share naming no face. The
other contract refusals on faces -- shares on one face above 100 %, two collector records on one face, the implied module
or collector efficiency, a power above the faces' cap, the decimals -- are the backend's contract validation's
(calculation-request.md §6 step 3 lists each with its reason).

**Nobody lives there.** `residents_count: 0`, which the contract admits since `a2dc2f4`, is `range.exceeded`:
HiSim simulates an occupied dwelling (bound 1-12, which the capability document publishes as the field's minimum
and maximum).

## The envelope

The house is one TABULA row (`hisim/renovisor/tabula.py`): its country, typology and age band
come from `home_inventory.location.country_code`, `building_config.general.tabula_building_type` (taken
verbatim) and `construction_year`, and its refurbishment variant — the code's last three digits — from
`retrofit_status`:
`unrenovated` → `001`, `usual_refurb` → `002`, `advanced_refurb` → `003`, absent → `001`. A band
without the wanted variant (IE SFH and AB band 10, NL band 06 and BE band 05 have no `002`) takes `001`,
reported `approximated` with the missing variant and every band without it named; since a request cannot know
which band it lands in, the capability document announces `usual_refurb` `approximated` everywhere
(not a condition: a construction-year range is no term a condition can state). The
TABULA code cannot be named (the contract has no field for v1's expert override).

Every element's `u_value_in_watt_per_m2_per_kelvin` is optional: the roof's, the facade's and the
floor's in `building_config.envelope_details`, the windows' and the doors' in their occurrences
(`already_performed_measures.windows`, `.external_doors`). An insulation layer the building already has
is not applied: the contract's DRAFT rule, which derives a lower U-value from the stated layers, is not
implemented (bead hisim-route-e-existing-layers-8b5d), so a stated U-value includes the layer, and without
one the variant's stands. A stated one is written to
`Building.config.<element>_u_value_in_watt_per_m2_per_kelvin` and fixes the element's transmission
adjustment factor (floor 0.5, others 1). A missing one leaves that field unset, so the `Building`
keeps the row's area-weighted U-value and adjustment factor (for a row whose door U-value is `0`,
the row's own `U_Door_1` when it states one, otherwise the estimate); the report calls it `defaulted` and names the value and the row. An
insulation measure on such an element starts from the row's U-value (§4.3's `U_existing`), and the
arithmetic note says so; the written U-value then switches the adjustment factor from the row's
`b_Transmission` to the fixed one, and the note names both numbers. The variant is its whole row: the `Building` also reads the row's air
infiltration and thermal-bridge surcharge, so `retrofit_status` changes the house even when every
U-value is stated, and the `retrofit_status` line names both numbers.

The house is sized at its country's outside design temperature, `DesignTemperatures.BY_COUNTRY`
(IE -3 °C, NL -10 °C): the weather's `for_location` constructor carries it, and the recorded
Aachen -7 °C of the site template's config block is removed, so the building, the heating curve and every
generator size at the temperature the `house.building.heating_reference_temperature_in_celsius`
line names.

A country can also have one station and one design temperature per region: `WeatherRegions.BY_COUNTRY`
(`hisim/renovisor/weather_regions.py`) holds them, one row per region, found by `location.region`. It lists the eleven
Spanish provinces between Bilbao and Barcelona by their ISO 3166-2 code (`ES-BI`). In such a country the region
is required: a missing one is refused with `required.missing`, an unknown one with
`location.region.unsupported`, and both list the valid codes under `accepted`. A house stated in another
`climate_zone` than its station's gets a remark on the `location.region` line. Spain itself is still
refused (`location.country.unsupported`) until HiSim simulates closed roller shutters in its summer
(`SemanticChecks.NOT_SERVED_YET`).

Spanish houses are TABULA's Mediterranean ones (`ES.ME.…`), wherever in Spain the dwelling stands: the
`tabula_building_type` and `construction_year` lines are `approximated` and say so. Where HiSim corrects the
TABULA row (`hisim/inputs/housing/tabula_corrections.yaml`) or a value of it is unusual, the
`retrofit_status` line ends with one sentence per case. No Spanish row states a door, so a door the request does
not describe gets TABULA's Irish one (3.0 W/m²K), which the line of its U-value says.

## The emitters and the heat pump's rating

`roadmap/emitters_and_room_temperature_spec.md` D2, D3, D6, D11, D12, §4.5, §4.6 and §4.8.4 (`hisim/renovisor/emitters.py`):

- **A package without `heat_distribution_system.type_of_system` keeps the emitters** of the house before
  any measure. The translator computes that house's heating load through the same building sizing
  as the package and writes it as `HeatDistributionController.config.emitter_design_load_in_watt`.
  An envelope renovation then leaves the radiators oversized, and the heating curve derived from
  them runs cooler. A request without measures is its own base case.
- **A package with it gets new emitters**: the field stays `AUTO`, and its rule sizes them to give
  1.1 × the package's own heating load in rooms at the house's set temperature, a rating stated at
  20 °C (`HeatDistributionControllerConfig.emitter_design_load_for`, which the translator calls to
  report it; T_dd comes from the run's heating curve the same way). So does a package that
  gives a house without a water circuit its first one (a heat pump in a directly electrically heated
  house), with or without the measure (owner decision 2026-12-05).
- **A plan cannot install emitters that no water circuit feeds** (owner decision 2026-12-14, bead
  hisim-renovisor-translator-epc.32): the `heat_distribution_system` measure is refused with
  `heat_distribution.no_water_circuit` (exit 2, at the measure's `type_of_system`) where the house heats
  directly with electricity after the package — a package that installs `electric_heating` or
  `electric_storage_heater`, or a building that states one and a package with no `heating_system`
  measure — for every emitter value, warm air included. The electric-heating twin has no
  `HeatDistributionController`, so such emitters could be neither simulated nor priced; before 6.2.0
  the request ended at exit 3. A package that brings a water circuit instead (a heat pump, a boiler,
  district heating) keeps the measure `used` and priced. The building's own emitters beside direct
  electric heating are no request problem: a stated type, and emitters stated as `{}`, are
  `not_implemented_yet` ("not used because direct electric heating, which HiSim also uses for a storage heater, has no
  water circuit").
- **The emitters' design point follows the generator they were built for** (D11, D12,
  `EmitterDesignPoint`): radiators are 70/55 °C designed for a boiler or district heating and
  55/45 °C for a heat pump; low-temperature radiators are 55/45 °C and 45/35 °C; floor heating is
  35/28 °C under both. Every translated file states the
  class as `HeatDistributionController.config.emitter_design_supply_class` (`CONVENTIONAL` or
  `LOW_TEMPERATURE`). The house's own emitters and new ones take the class of the generator the
  house has after the package; kept emitters keep the class of the house's original generator,
  since the contract states no design temperature. So a gas house's radiators stay 70/55 °C beside a
  planned heat pump, a heat-pump house's stay 55/45 °C beside a new gas boiler, and only the emitter
  measure gives new emitters the new generator's design point. A low-temperature radiator is
  written as itself since translator 6.4.0; before, it was written as floor heating at 35/28 °C.
  It needs a cost row of its own: Ireland has one, and a request of a country without one stops at
  exit 5.
- The mapping report states the rating under the derived path
  `house.heat_distribution.emitter_design_load_in_watt` (`defaulted`, with the rule that gave it, the
  design point and where its class comes from).
- A room set point not below the design return of the emitters that heat the room, in the house as
  stated or after the package, is refused (`heating.set_point.not_below_emitter_return`, exit 2):
  floor heating returns at 28 °C, a low-temperature radiator beside a heat pump at 35 °C.
- **A heat pump is rated at the supply its emitters need on the design day**, T_dd, the heating
  curve at the design temperature: the translator writes T_dd as its `flow_temperature_in_celsius`
  (bead hisim-renovisor-drop-52c-rating-floor-3c7r dropped the former 52 °C floor now that the
  relative-capacity law replaced hplib's capacity surface, so floor-heated houses rate at 35 °C). T_dd
  is reported under `house.heating.design_day_supply_temperature_in_celsius`, with the heat pump's
  field as its target and its note naming the rating written there (a derived line, in v1's
  spelling). A stated
  `heat_distribution_system.design_flow_temperature_in_celsius` is not used, for any generator: on a
  heat pump by design (`deliberate`), on a boiler until bead hisim-component-physics-4g9.4, on district
  heating by design (the substation follows the heating curve) and on direct electric heating because
  it has no water circuit (both `deliberate`).
- **A stated rating reaches the generator** (`apply.GeneratorRatings`, `translate._generator_ratings`), on
  the building's generator and a planned one: `power_in_watt` pins the boiler's, the substation's or the
  electric heater's sized power; a heat pump's `power_w35_in_watt` or `power_w55_in_watt` (of two, the one
  nearer the flow temperature it is rated at) pins `set_thermal_output_power_in_watt`, reported
  `approximated` since the machine is rated at the design temperature, not at -10 °C; the SCOPs
  calibrate the Carnot-efficiency COP law;
  `storage_volume_in_liter` pins the buffer; `electric_backup_heater: false` removes the heat pump's rod.
  An output below the heating load runs and its line says so, the building's and a plan's; so does a heat pump's that
  covers the load but not the margin for defrosting HiSim's own sizing adds. What a generator of
  the stated kind does not take is listed with a condition in `not_implemented_yet.yaml`, and a plan does not
  write it to the house. A rating stated as null is `defaulted` with the value the run uses (the size the
  generator's sizing law gives, the output a rating beside it pinned, the SCOP of the pooled law, or `none` where
  the generator has no such quantity, such as a boiler's W35 output), also beside a plan that replaces the
  generator; a stated one a planned generator replaced is `approximated`, its line naming what the new generator
  runs with. A W55 output or SCOP above the W35 one is refused (`heating.power.w55_above_w35`,
  `heating.scop.w55_above_w35`).
- `result.json` carries two nested KPI fields. `kpis.underheating` holds the Building's
  heating-season KPIs: hours and degree-hours more than 0.5 K below the set temperature, the
  minimum and the 5th percentile of the air temperature. `kpis.generator_reach` holds flag (a):
  T_dd (`design_day_supply_temperature_in_celsius`) against the generator's reachable supply
  (`maximal_supply_temperature_in_celsius`), which is the heat pump's resolved
  `maximal_space_heating_supply_temperature_in_celsius` (75 °C by default for a planned unit
  and for an existing one without an `installation_year`;
  for an existing heat pump whose `installation_year` is stated, the translator infers `refrigerant` —
  `R410A` → 55 °C before 2019, `R32` → 60 °C for 2019–2022, `R290` → 75 °C from 2023 on — and the resolved
  limit follows it) or the boiler's
  `maximal_flow_temperature_in_celsius`, with `cannot_reach_design_day_supply`. Both are read from the
  realized record. The flag is true where the design day needs more than that limit, which is where the
  backup rod has to add lift, up to its rated power. Below it the compressor reaches the supply alone, and the rod runs
  only where the compressor's power falls short for longer than its minimum running time. Between about 70 and 75 °C for
  an R290 unit the supply then stays a few kelvin below the curve, since a charge ends at the latest 2 K below the limit
  so that the heat pump switches off (at 70.5 °C in time steps of more than 10 minutes); (b) counts those hours. Beside
  them it holds
  (b) the hours the supply stayed 2 K below the curve, (c) the hours and energy the emitters fell
  short of the demand, and (d) the backup rod's electricity and its share of the heat pump's heat
  (space heating and hot water together). A generator that cannot reach T_dd runs anyway (D6).
- `result.json` names in `component_addresses` where every component of an imported assembly belongs: for
  `pv-azimuth_180_tilt_30-PVSystem` the import `pv`, its instance `azimuth_180_tilt_30`, the member `PVSystem` and the assembly `pv/array`.
  A component of the site template itself, `Building` for example, is not in it.
- `result.json` states `schema_version: 1` (renovisorissues #145; it stated none before). Every KPI leaf carries
  `partial_reasons`, empty unless the leaf is `PARTIAL`: `short_run` (the period is shorter than a year and the
  figure was extrapolated), `unreviewed_input` (an input is a cost-database value whose author is `ai`, such as
  the Irish emission factors; D18), so the operational CO2 is `PARTIAL` on a full-year run too, and
  `energy_effect_not_simulated` (the package carries out a measure that changes energy use and HiSim does not
  simulate; every figure it could change leaves that effect out and its `source` names the measures: the energy
  demand, the emissions, the self-sufficiency, and the figures of the rooms and their heating unless the measure
  changes the electricity only). The document ends
  with `input_values`, `input_sources` and `value_inputs` in the shape of `economics_result.json`'s
  (`hisim/renovisor/result_inputs.py`): the operational CO2 lists per carrier its emission factor and the energy
  bought, the embodied carbon per layer the material's footprint, the thickness it holds for, the installed thickness
  and the area it covers. Its ids are the
  document's own, 0, 1, 2, ... in order of first citation, because the records come from two ledgers; no input
  names a stage. The spec, schema, name tables and example are `cost-inputs.*` of the interface bundle
  (`hisim/renovisor/interface/`), and the sections are validated against `cost-inputs.schema.json`.
- **A Dutch heat pump builds at -10 °C**: the sourced capacity law rates the pooled air/water
  machine at NL's -10 °C design temperature like any other, so the former "COP too low!" refusal
  is gone (bead hisim-component-physics-4g9.136). A Dutch run is priced from
  HiSim's Dutch cost data; it stops at exit 5 when the house has a device whose class has no Dutch row yet.

## Path verification, tier 1

`verify` answers, for every probe of the capability probe set, whether a setting reaches the right
HiSim field and nothing else — without a simulation (renovisorissues
`specs/path_verification_spec.md`, §9 step 1). Each probe is translated together with its **base**,
the request it is diffed against: the anchor (the vendored mockup with `package.measures: []`) for a
measure, an occurrence or a pair; `measure:<id>` for an option; the anchor with what the field needs
(the occurrence an option lives in, the heat pump a SCOP needs, the cavity wall a fill needs, the
extract ventilation an exhaust-air water heater needs) for an inventory field; and, where the probe sends the value its base
already carries, the sibling probe with another value (one the request validation accepts, where
there is one). Translations are cached by request hash.
Three stages per probe, one matrix column each:

| Column | Stage | ● | ◐ | ○ | ✖ | – |
| --- | --- | --- | --- | --- | --- | --- |
| `req` | the request diff | exactly the probe's change | | | a stray or an empty change | |
| `map` | the mapping report's line for each changed leaf (for a list, the worst of its items' lines) | every changed leaf's line says `used` (a leaf the probe removes or states null is expected to be `defaulted` and is not counted; the anchor, which changes nothing, is ● by definition) | a line `approximated` / `defaulted` / `not_implemented_yet` no worse than the capability document announces; a request a semantic check refuses on purpose (`location.country.unsupported`, `tabula.unresolvable`), with the problem code | | no line, a raise, a request the schema refuses, or a status below the announced one: `approximated`/`defaulted`/`not_implemented_yet` where `used` is announced, `defaulted`/`not_implemented_yet` where `approximated` is, and any translated line where `unsupported` is announced (the document says the validation refuses that request) | the request is identical to its base |
| `sys` | the energy-system (and economic-context) diff, per config field | something changed — shown, not judged | nothing changed, nothing `used` | nothing changed although a leaf is `used` (a finding) | the translation raised, the schema refuses the request, or the base did not translate | the anchor (no base), a request identical to its base, or a request a semantic check refused (nothing translated) |

So a ● in `map` means `used`, never merely "as announced": an `approximated` line the document
announces as `approximated` is ◐, and one it announces as `used` is ✖.

It writes `DIR/report.json` (the same content, machine-readable), `DIR/index.html` (the matrix,
filterable by category and state), `DIR/probes/*.html` (one probe's path: stage 1 and stage 3 as
before-and-after tables, stage 2 as the mapping report's status line for each changed leaf beside
the status the capability document announces — with the refusal's problems or the translation's
full traceback where there is no line; stages 4–5 read "not run (tier 2)") and `DIR/logs/` (HiSim's
own log of the run; the logger buffers what it is told until a directory is named, and this is it).
It exits **4** when the report lists a failure — a settable leaf, enum value, range end, measure or
option value of the request's schemas, HiSim's bounds table or the catalogue that no probe changes (`missing_probe`), a
stage-1 diff that is not the probe's change (`request_diff`), a status below the announced one
(`status_below_announced`; for a pair probe, the status the document's `conditions` announce for its
combination, since the announcement is always read for the probe's own request; a line under an announced
`unsupported` is always below it), a translation that raised (`translation_error`, with
its traceback in `report.json`), a probe the request schema refuses (`probe_refused_by_schema`,
naming the schema's problems) and a base that did not translate (`base_not_translated`: a base that
raised or that the schema refuses, or a base a semantic check refuses under a probe that translates)
— and **0** otherwise; findings never fail it. A finding is a leaf reported `used` whose probe
leaves the energy system unchanged (`no_effect`). The `announced` column of a probe page names the
conditions that gave the status, e.g. `not_implemented_yet (where
home_inventory.already_performed_measures.heating_system.type_of_system = "electric_heating")`.

CI runs it inside the `pytest (renovisor-probes)` job of `tests.yml`: every night on `main` and by hand
(`workflow_dispatch`). A pull request runs the same tests in `tests (pants)`, which uploads no report. The same single
probe pass also builds the capability document and the translation map. The job writes the report
under `results/path-verification-report/` and uploads it as the artifact **`path-verification-report`**.

## The measure catalogue

The translator speaks the measure catalogue of contract `a2dc2f4` (route E, 2026-12-14): 50 measures,
frozen in `request.py` (`CatalogueTable`) and checked against the vendored `measures.yaml` on every
build. Every measure is a key of the inventory's `already_performed_measures`, five of them required
(`windows`, `external_doors`, `facade_surface`, `roof_covering`, `temperature_setpoints`, always an object),
and no option has to be stated on the building: `{}` says only that it has the thing. HiSim still needs
the building's generator type (`required.missing` without it). `electric_vehicle` became `vehicles`, one
array `cars` holding every car of the household, electric or not, on the building and in a plan; HiSim
simulates no car (listed), and a list with more than two `electric` cars is `range.exceeded`. Route E renamed seven ids and two options so that an id names the thing, not the work done on
it (32 ids became 50: seven gone, 25 new, eighteen of them new measures; `windows`, `external_doors`, `temperature_setpoints` with `heating_setpoint_in_celsius`,
`heat_distribution_system`, `white_appliances`, `window_thermal_covers`, ...); an old id is refused as
`measure.unknown`, an old option as `measure.option.unknown`, and there are no aliases.

- **Required options.** A package entry must state the options the translator reads to act
  (`CatalogueTable.required`: the type of a generator, emitters, a hot-water system, a ventilation and a
  heating control, an insulation's `material`, a window's panes, frame and coating, ...); a planned array states its records or its roof share, and
  every record its power (`SemanticChecks`). Two options follow the catalogue's rule for their absence
  instead: an unset `solar_thermal_system.supplies` is read as `dhw_only`, and a `temperature_setpoints`
  entry without `heating_setpoint_in_celsius` keeps the house's setpoint; both lines are `defaulted`.
  The access level (`basic`, `advanced`, `expert` since contract `a2dc2f4`, replacing `everyone` and
  `experts`) does not say what a request must state, but it decides a measure's status (owner decision of
  2026-12-14): a measure is `used` when its `basic` options are mapped, `advanced` and `expert` options never
  change it, and a single value of one, such as
  `warm_air_heating`, carries its own status and leaves the measure's as it is.
- **A condition alone is no measure.** A planned measure that states only its `condition`, with or without an
  `installation_year` or a battery's `state_of_health_in_percent`, is refused (`measure.option.missing` at
  `package.measures[i].options`): it can mean servicing the device or buying a new one, and HiSim does not calculate
  servicing. So is a planned `solar_thermal_system` whose `faces` records state nothing else. State what is
  installed, such as a type or a size, or leave the measure out. `facade_surface` is a repair itself and may state its
  condition alone.
- **The house model's vocabulary.** `apply.py` writes a hot-water `type_of_system` as the house model's
  supply (`HOT_WATER_SUPPLY_BY_TYPE`), `electric_storage_heater` as direct electric heating, and a plan's
  `warm_air_heating` as new emitters of the type the house has; each says so in the report. `micro_chp`
  is refused on the building and in a plan, a building's `warm_air_heating` too.
- **A new door without a stated U-value** takes the table's value for its panes (`constants.OpeningUValues`). In
  Ireland a door with two panes gets 1.4 W/(m²·K) instead of 1.8, the most SEAI's grant allows
  (`grant_thickness.GrantDoor`). Its price does not change with the U-value.
- **Single glazing** (`glazing_panes: 1`). A planned `windows` or `external_doors` measure with one pane
  and no stated U-value writes 4.8 W/(m²·K), the wood/PVC-U value of SEAI DEAP Table 2.28
  (`constants.OpeningUValues`), approximated. That table has no coated single pane, so single-glazed
  windows with `low_emissivity_coating: true` take the same 4.8 as a stand-in, and the coating's line
  says so. For a wood or PVC-U frame that is an upper bound, since a coating only lowers the U-value;
  the frame selects no row yet (bead hisim-hxaj, a metal frame's uncoated value is 5.7). A stated U-value wins. On the
  building's own windows and doors the panes stay provenance: without a stated U-value the variant's
  row stands, whatever the pane count.
- **A collector's area and plane, a battery's state of health, a cavity fill's extent.** On the building and
  in a plan, `solar_thermal_system`'s `faces` records (contract `a2dc2f4`, one per roof face) pin
  `SolarThermalSystem`'s `area_m2` -- the sum over the records of `used_area_in_percent` / 100 × the named face's
  `area_in_m2`, where the face states one -- and its `azimuth` and `tilt`, the face of the largest of them (by that
  area) that names one (degrees clockwise from north, as for PV); several records are `approximated`, a record
  without an area beside others too, and where no record gives an area the twin's law sizes it, where none names
  a face the collector faces south at the roof's tilt (`defaulted`). A record's `power_in_watt` has no target yet,
  nor one collector per face (bead hisim-collector-per-face-0bed). A planned collector without records keeps the
  building's area and orientation. `battery_system.state_of_health_in_percent` is, by the
  catalogue's definition, the usable capacity in percent of the rated one: the translator writes rated
  capacity × share into `Battery`'s capacity, which the capacity line reports as its value, and keeps the
  inverter at the rated battery's 0.5 C. The translator pins both numbers itself, unchanged by the class's
  consumption-and-PV sizing law (`hisim-battery-sizing-plausible-c0e1`), so a run it writes keeps the
  translator's stated or days-based capacity. The battery is priced, and its embodied CO2 counted, at the rated
  capacity, the size bought: the economic context declares it to the engine (`purchased_sizes_by_subject`),
  for a battery the plan installs and for the building's own. A building's battery stating it as null is
  simulated as new, `defaulted` with 100. A planned `cavity_wall_insulation` states no thickness (contract
  `7df3b02`): its layer is the facade's `cavity_width_in_mm` (else the default 100 mm, a full cavity) times
  `fill_extent_in_percent` / 100 (unset: the whole width), rounded to the millimetre and at least 1 mm; the
  width's line is then `used`, and a `thickness_in_mm` is refused as an unknown option. The building's own
  fill, its extent included, stays listed with the other existing layers (§3.3.3).
- **Thermal plaster and a room in the roof.** A planned `internal_thermal_plaster_insulation` is a layer on
  the inside of the facade, as a dry lining is (priced `WallInternalInsulation`); a planned
  `room_in_roof_insulation` is one layer on the whole roof element (priced `RoofInsulationBetweenJoists`, the
  nearest class the cost database has), approximated because the room's gable and knee walls keep the facade's
  U-value. Both require their `material`, and without a `thickness_in_mm` start from 30 mm and 150 mm, the defaults
  §7.7 proposes and marks TO BE REVIEWED, which their line says. The building's own layers stay listed with the
  other existing ones. `external_foundation_insulation` is priced but not simulated: EN ISO 13370 treats edge
  insulation as a correction along the floor's perimeter that needs the insulation's depth or width and the
  perimeter, which neither the request nor the `Building` has. Its `material` and `thickness_in_mm` stay
  `not_implemented_yet`: only its embodied CO2 in the economics reads them, when both are stated.
- **An insulation layer without a `thickness_in_mm`** is as thick as the country's grant needs, and at least the usual
  thickness: in Ireland the U-value SEAI asks for (outer wall 0.27, rafters 0.20, attic floor 0.16, floor 0.36 or 0.15
  beside new floor heating), in the Netherlands the R-value 3.5 of the new layer (the ISDE pays nothing for the two
  basement wall measures), each rounded up to 10 mm or to the board's largest thickness, whichever is thinner. The
  option's line is `defaulted` and states the arithmetic where the grant asks for more than the usual thickness. It
  starts from the U-value of the house as it is, without the package's other layers, so another layer of the package or
  of a later stage does not change it. A material that cannot be built so thick keeps the usual thickness, and the line
  says that the layer alone misses the grant's demand: boards of cork and wood wool have a largest thickness in
  `materials.yaml`, plaster and screed are spread in coats, and no layer is thicker than the 500 mm a request may
  state. Roofs and ceilings take several layers of a board, walls and floors one, whose largest thickness also limits
  the usual one (`hisim/renovisor/grant_thickness.py`). A stated thickness never changes, and a cavity fill is as thick
  as the cavity.
- **A plan in stages keeps its layers.** Every stage is a request of its own. When two of them give the same insulation
  layers of different thermal resistance (thickness divided by conductivity), the staged calculation stops and names
  it, since nobody pays for the difference. That happens when the floor is insulated first and underfloor heating
  follows, for which SEAI asks more of the floor. In a house with underfloor heating it also happens when
  `warm_air_heating` follows, since HiSim then renews the emitters the house has: 100 mm of PIR below the floor become
  130 mm, for example. State `thickness_in_mm` in both stages then.
- **Basement walls**: `basement_internal_insulation` and `basement_external_insulation` are simulated as a layer on
  the floor, since HiSim's building has no basement walls. Their cost and embodied CO2 count an assumed area, because
  the request states no size of the basement: walls 2.2 m high below the house's outer walls, whose length is the one
  that also sizes the foundation insulation (facade, windows and doors divided by storeys and room height). A wall to a
  neighbouring house does not count. Insulation on the inside covers walls and floor, on the outside the walls only. For a
  detached house of 100 m2 with 40 m of outer walls that is 188 and 88 m2. The mapping
  report states the area under `house.building.basement.<measure>_area_in_m2`, as `approximated`.
- **Options whose value is a list of records** (the `faces` of `photovoltaic_system` and
  `solar_thermal_system`, the rating points of `air_conditioners`) are accepted, record by record: the faces
  size the PV and the collector (above), the cooling points the air conditioner (below).
- **Air conditioner** (`air_conditioners`): simulated as one unit that cools the whole house, outside the heating season
  only, to the cooling set point of `temperature_setpoints`. Every cooling point is simulated: between two points the capacity
  and the efficiency follow from both, beyond them the capacity stays and the efficiency follows the Carnot process. Example:
  3500 W with an efficiency of 5.0 at 25 °C has 3.3 at 35 °C. The size of the unit, which decides its price, is the capacity of
  the point nearest 35 °C. A colder point with less capacity than that is a rating at part load, as EU data sheets state it: the
  unit is simulated with its size there. The stated efficiency counts for the stated capacity and is lower at more power. The points are reported `approximated`. So are they when
  another point than the one nearest 35 °C has an efficiency above that of a loss-free refrigerant cycle (19.2 at 20 °C, 14.4 at
  25 °C), which is lowered to it. No request states the smallest power at which the unit runs without stopping. It is the share that is
  typical of 32 split units of 8 makers for the unit's size, for example 26 % for 3.5 kW and 23 % from 7.1 kW on. The efficiency at that
  power is the stated one at full power times a ratio typical of the size, which 5 to 6 of these makers state: 1.19 for 3.5 kW. A multi-split or
  VRF system counts as one outdoor unit with the same shares, although none is among the 32. A unit without
  cooling points, also one that states heating points, is sized for its house and reported `defaulted`: the cooling the
  house needs at its set point on all but the three days of the weather year with the highest load, rounded up to 2.0, 2.5, 3.5, 5.0 or
  7.1 kW, above that to the next 0.5 kW up to 50 kW, with the efficiency at 35 °C that is typical of the size, for example 3.7 for 3.5 kW. Example: a Dutch terraced house of 110 m2 as
  built needs 3887 W at 25 °C and gets 5.0 kW. A planned unit is sized for the house after the package, one the house has
  already for the house before it. The price is that of the
  simulated component, its type and its size, in the house before the package as in the one after it. A unit without a
  type is a split unit in both. A
  planned unit takes nothing over from the unit it replaces. An evaporative cooler is not simulated; it is priced by the capacity
  of its cooling point, and without one it has no price. The occupants of a house with a
  simulated unit keep the windows shut outside the heating season, when the unit cools, and open them in it when it is too warm.
  The cooling point nearest 35 °C is refused
  (`range.exceeded`) below 500 W, and with an efficiency no unit with a refrigerant reaches; the other points are not judged for
  that. A cooling point at any temperature is refused when its efficiency, converted to 35 °C, is below 1. Two points of one mode at the same temperature are refused (`inventory.contradiction`), in the house and in the plan. Every cooling point has to be rated at 15 to 55 °C outdoors, and the cooling set point has to lie between 16 and
  35 °C, both limits included (`range.exceeded`), whatever the type of the unit.
- Every other new measure, option and value of route E is an entry of `not_implemented_yet.yaml`, whose
  `measure:` entries hold for a planned measure and the building's occurrence alike.

## The one rule worth knowing

**Fail loudly, except for what is written down.** An unknown key, an unknown value, a value out
of range — including a `conditioned_floor_area_in_m2` outside the 20–1,000 m² HiSim simulates, for every
typology (`range.exceeded`) —, a heat generator HiSim cannot simulate yet
(`heating.type_of_system.unsupported`: `micro_chp`), a measure named twice, a country with no TABULA
typology, a contradiction between two statements of the inventory, a `package.measures[i].cost` price
band whose cheap end is above its expensive end or whose prices are negative, an emitter measure in a house
no water circuit heats after the package (`heat_distribution.no_water_circuit`): each is a refusal
(exit 2) naming every problem at once. A feature the translator has not implemented is a **note**
in the mapping report and the calculation runs — but only if it is an entry of
`hisim/renovisor/not_implemented_yet.yaml`. Anything the translator cannot map that is not in
that file fails the translator's own build (exit 3), never the user's request — an insulation
build-up position with no cost-database asset class and a building whose archetype or design
temperature the existing generator cannot be sized from are both of that kind.

`biomass_heating` is not refused: it runs on the pellet twin, and its logs are priced and their CO2
counted as wood pellets, which the mapping report notes.

The same two codes hold for `python -m hisim.economics staged`, which prices a plan out of
finished jobs: exit 2 with a `problems.json` for a plan the caller can fix — stage years that run
backwards, a stage directory that carries `economic_inputs.json` but no `mapping_report.json`, a
report without its `economics_stage` record or with a record of another schema version, stages
whose records state different measure tables, any parameter key it does not accept — and exit 3
for an engine failure they cannot. Every exit 2 writes the file but one: an `--out` that is a bare
file name, such as `--out economics_result.json`, names no directory to write it to, so the command
refuses it with exit 2 and a message on standard error only.

A stage directory is a finished job's `economic_inputs.json` (in the directory or its `results/`)
and its `mapping_report.json` (in the directory or its parent) — the two files a backend's worker
copies. The staged command reads one key of the report, `economics_stage`: a plain JSON record that
`run` and `translate` write with every report (`EconomicsStageRecords` in
`hisim/renovisor/economics.py`), whose format belongs to the cost engine
(`hisim/economics/staged_record.py`), so the engine imports nothing from this package:

```json
"economics_stage": {
  "schema_version": 3,
  "measures": ["heating_system"],
  "subjects": {"HeatPump": "heating_system", "GenericBoiler": null},
  "unpriced_subjects": [], "costless_subjects": [], "subject_notes": {},
  "replaces_subjects": {"HeatPump": ["GenericBoiler"]},
  "energy_effect_not_simulated": [],
  "devices": {
    "heating-HeatPump": {"kind": "heat_generator", "type_of_system": "air_source_heat_pump"},
    "battery-battery-Battery": {"kind": "battery", "capacity_in_kwh": 5.0, "power_in_watt": 2500.0},
    "pv-azimuth_180_tilt_30-PVSystem": {"kind": "pv_array", "face": {"azimuth_in_degree": 180, "tilt_in_degree": 30, "power_in_watt": 3000}}
  },
  "catalogue": {
    "measure_ids": ["external_insulation", "...", "heating_system", "..."],
    "costless_measure_ids": ["temperature_setpoints"],
    "main_subjects": {"heating_system": {"rule": "asset_class", "asset_classes": ["HeatPump", "..."]},
                      "external_insulation": {"rule": "named_by_measure"}}
  }
}
```

`measures` are the measures the translation acted on (`used` or `approximated`), in catalogue
order; the five subject keys repeat the report's own; `energy_effect_not_simulated` repeats the
report's list of the measures whose energy effect HiSim does not simulate (each is one of `measures`);
`devices` says which device the heat generator, the battery and every solar array is (the type the request names, the rated
capacity and power, the face record as sent), by which a later stage's device is told from the one before; `catalogue` holds the tables a quote is
checked against (every measure id, the measures that cost nothing, and per measure the rule naming
the subject a quote prices; `"may_buy_several": true` in the rule of `photovoltaic_system` says that one stage
may buy several arrays, of which the first by name carries the quote). A report without `economics_stage`, or with a record of an
older version, is refused; translate that stage again.

Its `--parameters` file is the document's own `parameters` block, so a reader can feed a
document's assumptions back in unchanged:

```json
{
  "horizon_years": 20,
  "interest_rate": 0.03,
  "perspective_id": "brownfield_net",
  "financing": { "kind": "cash" },
  "subsidy_mode": "full"
}
```

Every key is optional: `horizon_years`, `interest_rate`, `country`, `price_basis_year`,
`plan_start_year`, `perspective_id`, `subsidy_mode` (`full` | `none`), `financing` (`{"kind": "cash"}` or
`{"kind": "loan", "financed_share"?, "nominal_interest_rate"?, "term_in_years"?}`), `escalation`
(`{"general"?, "investment"?, "feed_in"?, "energy"?: {<carrier>: rate}}`; a rate for
`ELECTRICITY_FEED_IN` is refused, since the feed-in remuneration never escalates at a carrier
rate), `energy_prices`, `investment_overrides`, and the three that are accepted and ignored because
they describe the run rather than state an assumption, `weather_year`, `subsidy_catalog` and `origins`.

`investment_overrides` carries the reader's quotes, one per measure of a stage, and re-prices the
plan with no new simulation (renovisorissues #53; the document is schema version 6 with it):

```json
"investment_overrides": [
  { "stage": 1, "measure_id": "heating_system", "amount_in_euro": 11800, "source": "installer quote" }
]
```

The quote replaces the year-0 investment of the measure's main subject in that stage (the
generator for `heating_system`); the measure's other subjects there (the buffer) are bought at zero
and keep their lifetimes and their later replacements at database prices. Grants on eligible cost
follow the quote, lump sums do not. A quote is booked exactly as stated in its stage's year, never
escalated, whatever year the stage starts in. A stage the plan does not have, a measure the stage does not carry out,
`temperature_setpoints` (it costs nothing), a measure that buys nothing in the house of that stage (the use of surplus
solar power beside a battery, which brings the energy manager) and a second quote for one measure of one stage are
refused by name (`parameters.investment_overrides.*`, exit 2). The result echoes the quotes and
marks each `by_subject` row's `investment_origin` (`reader_quote`, `included_in_reader_quote`,
`request`, `cost_database`) with its `investment_source`. Every `subsidies[]` row carries
`max_amount_in_euro`, the most the scheme can pay, whatever its status (renovisorissues #54; null
for a soft loan without a repayment grant), and `max_amount_for_measure_in_euro`, that summed over
all of the measure's subjects in the stage (renovisorissues #65; null when one of them is null). A
grant capped at or a share of the measure's cost (lump sum, per unit, tiered, share, bonus share,
tax credit, a soft loan's repayment grant) cannot be stated on an unpriced measure (an envelope
measure without a `cost` block, an overlay row and a quote): its maximum is null with a note saying why, and
a grant the answers would award stays `undetermined`, books nothing, and asks for the measure's
price in `open_questions` (renovisorissues #77); a soft loan without a repayment grant and a per-kWh
payment keep their rules. An unpriced envelope measure books no embodied CO2 either: its carbon is
unknown like its price, booked as zero and said so in the row's `note`, as for a kept element's
renewal (hisim-hq4z); a quote prices its money, not its carbon. The energy-management
controller that comes with a battery is part of the battery system: a subject of its own, costless
(no investment, maintenance or renewal cost), dated and renewed with the battery (no due years of
its own), carrying `battery_system` where the package installs the battery (renovisorissues #77).

An envelope measure (an insulation measure, `windows` or `external_doors`) is priced per square metre of its
element from the measure's `cost` block when the request carries one. Without a block, the translator looks in
HiSim's envelope cost overlay, `hisim/renovisor/envelope_cost_overlay.yaml`: a row of the request's country and the measure naming the layer's material, else the row for any material (`materials:
null`). A row is one measure in one country for a group of materials of one price (`materials: [...]`, as in
`materials.yaml`), with an installed price band in EUR/m2 and a provenance block whose sources resolve against
`hisim/cost_database/sources.json`. The investment priced from a row is recorded in `cost_provenance.json` as a `DATABASE_ENTRY` with
`data_file` `envelope_cost_overlay.yaml#<country>.<measure>[<materials>|any]` and the row's class, author, band
basis and price scope, and its `by_subject` row states `investment_origin` `cost_database`. The materials team's data wins: a request's block is used whenever it is there, and a row that the vendored
`materials.yaml` `measure_costs` covers fails the load (a team row and an overlay row of one country and
measure clash when they share a material, and a row without materials prices every material), so the contract refresh that brings the team's price deletes the row. Rows are refused when
they overlap, name a material the measure does not take, state a scope other than `installed`, a derivation or an
unknown source. Without a block and a row the measure stays unpriced.

The price of an insulation layer follows its thickness. A price per square metre holds for one thickness: a row states
it as `reference_thickness_in_mm`, and the price of the request's block, which names none, is taken to hold for the measure's usual
thickness (the default table). `hisim/renovisor/insulation_price_growth.yaml` states per measure and material a fixed
part and an amount per centimetre. A row's price grows by that amount with the country's VAT, the request's by the share
of the job that grows, so a low price keeps a positive fixed part. The best estimate grows by the amount in euro; the
lower and the upper end are multiplied by their own ratio, which keeps the lower end of a thin layer above zero. Example:
50 to 70 EUR/m2 for EPS on the facade are taken for 100 mm and become 51.0 to 72.3 EUR/m2 at 120 mm, the best estimate
61.4 instead of 60. The subject's `note`, its `override_source` and a line
`house.building.insulation.<measure>_price_in_euro_per_m2` of the mapping report say so, and where the amount comes from:
one without a series of prices behind it is one AI agent's estimate (`from_a_price_series: false`). The price of
`external_foundation_insulation`, which is not simulated, does not depend on its thickness.

The embodied CO2 of an insulation layer is one figure in every document: its material's footprint at the installed
thickness over the area (`layers.LayerCarbon`). The economics book it for the measure's cost subject as
`embodied_co2_override_in_kg`, and `result.json` sums it as `embodied_co2_in_kg`. It counts the insulation material
alone, without render, plasterboard or fixings, and both documents say so: the measure's `note` and the figure's
`source`. For three materials (flax and cellulose blankets, blown hemp-lime) `materials.yaml` states no footprint per
square metre (`co2_footprint_a1_a3_c3_c4_kg_m2`); for them the economics keep the cost class's figure, the subject's
`note` says so, and `result.json` states none. `external_foundation_insulation` is no simulated layer, so
`result.json` does not count it. The economics count it like every other layer when the occurrence states both its
`material` and its `thickness_in_mm`, and else with its cost class's figure per square metre: 100 mm of XPS over 59.3
m2 are 1,306 kg, the Irish class's 13 kg/m2 are 771 kg. The same holds for the strip the house already has, when it is
renewed. The economics leave a layer without a price out of every total, its CO2 too, while `result.json` counts it. A
finish that is a measure of its own counts its own CO2 in full.

A finish beside insulation is paid once. HiSim's own price for the insulation of an outer wall holds new render and the
scaffold, and its price for insulation above the rafters the old tiles laid again. So a `facade_surface` or
`roof_covering` done in the same year costs only what it adds (`hisim/renovisor/covered_finish.py`): cladding its price
less that of render, new render nothing; a covering what new tiles cost over the old ones laid again, plus its price less
that of concrete tiles. The prices compared are HiSim's own; a price the request states for the finish is paid at the share
they give. Every renewal costs the whole price, and so does a finish a plan adds in another year than the
insulation, since it needs a scaffold of its own. The subject's note says so. The finish also keeps its whole price beside
insulation without a price, where HiSim has no price of its own for the finish, and beside insulation the request or the
reader's quote prices, since such a price does not say whether it holds a finish.

Yearly upkeep is booked once too. The upkeep of the tiles, the lead and the gutters is that of the roof covering, a new
`roof_covering` or the one the house keeps (`existing_roof_covering`). Insulation above the rafters books it only where no
covering does, because HiSim has no price for it. The insulation's note says so.

A plan that replaces an oil boiler by a generator that burns no oil and no HVO also pays once for taking the tank away: a
cost subject `heating_system.oil_tank_removal` of the class `OIL_TANK_REMOVAL`. Its price is the mean of Austrian invoices,
1,900 EUR, in every country until the next round of estimates.

The do-nothing reference renews the building's fabric (renovisorissues #59, schema version 7):
every envelope element with an area that no measure replaces is a cost subject `envelope_<element>`
(roof, facade, floor, window, door), kept and renewed like-for-like at the end of the cost database's
service life (the engine's fallback, `service_life_origin: engine_fallback`, where it has none), dated
from its `installation_year` (mid-life when the request states none), on the reference and on every
stage that keeps it. The renewal is unpriced: a cost band reaches the translator only on a measure, and the
envelope cost overlay prices measures only, so the row states the due years and no money.
In a plan, an old part without a price is renewed at the price per m2, kW or piece the plan pays for the part that replaces it
(`hisim/economics/staged_renewal_prices.py`): 12,000 euro for 20 m2 of new windows make the comparison pay 600 euro/m2 when its
old windows wear out, and the row's `note` says so. A reader's quote for the new part wins over its band, as in the plan, and is
brought from the prices of its stage's year to those of year 0. This holds for windows, doors and the parts of the house an
economics-only measure renews, among them external foundation insulation the house already has. It does not hold for the
insulation of a facade, a roof or a floor: a facade without insulation has none to renew. A measure's band is recorded in
`cost_provenance.json` as a `REQUEST` value stating the band's `source`, and each element's area as the request's
where the request states it, as the Building's simulated TABULA area where it does not. A `REQUEST` value read
from one request field carries its JSON Pointer, `request_pointer` (`/package/measures/2/cost` for the band,
`/home_inventory/building_config/envelope_details/facade/area_in_m2` for the facade's area); in a staged plan
`request_stage` names the stage whose request that is. A value the translator computes from several fields (the
battery's rated capacity, a placement, an insulated U-value, the array's peak power, the area of a basement's walls) is its `CONFIG_OVERRIDE`, "the
translator's computation from the calculation request: ...", with no pointer. A kept element's `asset_class` is
the cost class of the like-for-like renewal product that dates those years (a double-glazed window is
`WindowsTripleGlazed`, a pitched roof `WarmRoofInsulation`), not a description of the element the
house has; name such a row by its `subject` (renovisorissues #69). The plan is priced by
the full-cost method: the reference pays every end-of-life renewal, so no stage books an anyway-cost
credit for what it replaces (the modernisation-levy basis still deducts it). A plan row states `replaces_subjects`, the
reference subjects its subject takes over (`external_insulation` -> `envelope_facade`, a new heat pump
-> the reference's boiler), from the mapping report's `replaces_subjects`; a report written before
the field is completed from the stages' stored registers by the same rule.

Every `by_subject` row carries `source` (schema version 8, `roadmap/kpi_address_spec.md`): for a
subject that is a HiSim component, the same object its KPI entries carry in `all_kpis.json`
(`import`, `instance`, `path`, `member`, `assembly`, `name`, `display_name`, `label`; `name` is the subject,
`path` lists the address steps outermost first and is `[]`, with `import` and `instance` null, for today's
flat energy-system files), so a reader joins a cost row
to its component's KPIs on one field set; `null` for every other subject (an envelope element or
measure, a carrier, financing). The increment a later stage buys for a kept component carries that
component's source. A stage directory whose `economic_inputs.json` does not record them (its
`component_sources` is `null`) is refused: re-run that stage.

`comparison.discounted_payback_year` is the range of the three worlds' payback years, taken by value
(renovisorissues #73): `min` the earliest world, `max` the latest (`null` as soon as one world never
pays back within the horizon, `null` reading as later than every year), `best` the central world.
Which world pays back first depends on whether the reference's energy bill or the plan's investment
dominates the uncertainty, so the band is never read off the LOW and HIGH slots by position. A
world's payback year is the first year from which its cumulative discounted difference
(`cumulative_delta[].discounted_in_euro`) stays at or below zero until the horizon (schema version 9,
renovisorissues #102): a difference that rises above zero again moves the year to its last return,
one that ends above zero gives `null`, so a world with a positive `npv_delta_in_euro` never states a
year, and year 0 is a valid value for a plan no dearer than the reference from the start.

A plan that buys a subject with no price -- a `by_subject` row with `unpriced: true` and a
`measure_id`, such as an envelope measure without a cost block or an overlay row, or the hot-water lagging -- has an
unknown investment, not the sum of its priced rows, so the document states `null` in every figure
that investment enters (schema version 11, renovisorissues #87, owner decisions of 2026-11-13 and
2026-11-25): in `plan.totals` the investment, NPV, equivalent annual and monthly cost and year-1 monthly
cost (`sunk_cost_written_off_in_euro` stays, and from schema version 15 so does
`levelized_cost_of_heat_in_euro_per_kwh` unless an unpriced subject is a heat subject); in `by_group` and every
`annual[].by_group` each group but `Energy` and `CO2`; in `by_category` each category of the other
groups; every `by_payer` entry; `annual[].total_*`; the money of `cumulative[]`; the loans' principal
and debt service; and in `comparison` every difference but `lifecycle_co2_delta_in_kg` and
`energy_bill_year1_delta_in_euro`, with every end
of `discounted_payback_year` null. The top-level `unpriced_investment` says why, once for all of them:
`{"code": "unpriced_subjects", "unpriced_subjects": [...], "measure_ids": [...], "note": "..."}`
(version 10 had it as `comparison.discounted_payback_year_null_reason`, for the payback alone). There
is no lower bound. The `by_subject` rows, `energy_year1`, `co2` and `subsidies` stay. A reader's quote
for the measure prices it, and every figure is stated again. A kept envelope element
(`envelope_<element>`, unpriced, no measure) is renewed alike in the reference and the plan and
withholds nothing. Without such a subject `unpriced_investment` is `null`, and a `null` end of the
payback year means that world does not stay repaid within the horizon.

`totals.levelized_cost_of_heat_in_euro_per_kwh` counts heat costs only (schema version 15,
renovisorissues #107, owner decisions of 2026-11-13, 2026-11-25 D1–D3 and 2026-12-26 Option B): the
port-declared heat subjects' own cash flows and, of every bought carrier, the heating devices'
proportional share (`heating_kWh / total_kWh`) of the net bill (electricity after PV
self-consumption) and its standing charge, annualized and divided by the annual heat. A device that
also cools or produces electricity counts with the share of heat in its useful output (cooling as
far as it reaches the rooms); one that can cool, stood still and is not needed for the heating
does not count. Each cash flow counts with the shares of the stage that booked it. Appliance electricity,
EV charging, PV, batteries, feed-in revenue and the building envelope are excluded, so adding PV
visibly lowers heat-pump LCOH while leaving gas-boiler LCOH unchanged. It is `null` when the
annual heat it divides by is zero, the run has no port record, nothing in the house makes heat, or an
unpriced heat subject is bought. When the shares cannot be known, the cost run fails instead: a meter
read another amount of energy than the components declare on their ports; a carrier is billed that
nobody took, and its declared consumers do not agree on one share; or a stored record does not state
what a device with two useful outputs took for its heat.
The rule is written out in `roadmap/cost_spec.md`, §3.7.

`plan.totals.investment_year0_in_euro` is the same money as its split: in each of `min`, `best` and
`max` it equals the sum of the `investment_by_stage` entries of the stages that start in year 0, over
every `by_subject` row of the plan, and it is `null` exactly when the plan buys a subject
`unpriced_investment` names. The document is checked for both before it is written (renovisorissues
#78); a document that breaks them is not written.

`comparison.energy_bill_year1_delta_in_euro` (schema version 12, renovisorissues #95) is the plan's
year-1 energy bill minus the reference's, over every carrier of `energy_year1`, charges minus feed-in
revenue, as a band: each end pairs the same price world of the plan and the reference, and the three
differences are then sorted into `min <= best <= max`, so a price uncertainty both share cancels
instead of widening the band. Combining the two evaluations' own bands gives a wider, wrong range. No
investment enters it, so it is stated when `unpriced_investment` withholds the other differences.

A measure priced in the economics only -- one with no HiSim target (`hisim/renovisor/economics_only.py`) --
states its energy effect, and there is no default: `none` for a measure that changes no energy use (a
facade render, a consumer unit, an assessment), `not_simulated` for one that does without HiSim
simulating it (hydraulic balancing lowers the use, an evaporative cooler raises it). The second kind is priced
like any other while the energy the plan is priced with is simulated without its effect. Its
`by_subject` rows state `energy_effect_not_simulated: true` (every other row `false`), and the
top-level `energy_effect_not_simulated` names the measures once, with the JSON Pointers of the
figures that simulating the effect would change (`figures`) and the marked years of the annual
series (`series`): `{"code": "energy_effect_not_simulated", "measure_ids": [...], "figures": [...],
"series": [{"series": "/plan/annual", "member": "/by_group/Energy", "from_year": 4, "to_year": 20},
...], "note": "..."}`, `null` without such a measure. A figure is marked when it rests on simulated
energy of a year in which the house is run with the measure, so an investment never is, a year-1 figure
only if the measure's stage starts in year 0, and the reference only for a measure of stage 0
(`hisim/economics/staged_energy_effect.py`; the full rule: `interface/cost-inputs.md` §6.1). No
figure is withheld. The measures come from the mapping report's `energy_effect_not_simulated`
through each stage's record; while `not_implemented_yet.yaml` lists every such measure, none is
acted on and the key is `null`.

A measure whose purchase is a component of the simulated house, e.g. a heat pump, is priced as that component
(`hisim/renovisor/simulated_purchases.py`): the translation marks it, and a quote in the request replaces only its price. A measure on
the envelope is priced by the area of its element, and every other occurrence without a mark from the request. The mark belongs to the occurrence and not to the measure: a split unit has one, an evaporative cooler has none. A measure
priced at two places, or at none, fails the translation.

What a measure without a mark buys is its cost subject (`hisim/renovisor/economics_only_costs.py`). Its
`by_subject` row is named by the measure id, and an add-on an option switches on is a row of its own beside it (`roof_covering.reflective_paint`,
`facade_surface.hydrophobic_coating`, `hygrothermal_assessment.includes_mould_growth`, and
`other_electricity_generation.wind` / `.hydro`). Each part has an asset class (one per value of the option
that chooses it, e.g. a roof covering per `type_of_system`; an option nothing states takes the house's own
value, else a default the mapping report calls `approximated`), a size basis and a renewal rule:

- **size**: an element's area as the Building simulates it (facade finish, window covers), an area the
  occurrence states, else the element's (window shading), the roof's covering area (over a cold attic the
  ceiling divided by the cosine of the largest stated roof face's pitch, else of 30 degrees), the conditioned floor
  area (air sealing), a strip of 1 m along the outer walls (foundation insulation: facade, windows and doors divided by
  the storeys and the room height, so a wall to a neighbour does not count), a rated power in kW (an evaporative cooler by
  the capacity of its cooling point nearest 35 °C, a wind or hydro generator), one unit (a consumer unit, a chimney, a
  ventilation system), one home charger per electric car charged at home or mixed beyond those the
  household already charges there (`vehicles`, never the car; an inventory that states no cars counts as
  none, and the row's note says so), or one flat job (an assessment);
- **renewal**: a part every house has (facade finish, roof covering, consumer unit, lamps, household appliances) enters the
  existing-asset register, dated by the inventory's `installation_year` or at mid-life; a part the house may
  lack (ventilation, shading, cooling, generators, foundation insulation) does so only when
  `already_performed_measures` states it, and a wind or hydro generator only when that very power is stated:
  a wind turbine in the house is no old hydro plant. The entry has the type and the size the inventory
  states; where it states none, those of the new part, which the mapping report calls `approximated`. A simulated air conditioner
  the house has is entered as the unit that was simulated instead: a split unit sized for the house where nothing is stated. A new
  addition is renewed at the end of its life; an assessment, a survey, a chimney removal, hydraulic
  balancing and DIY sealing are bought once, never renewed and written down to nothing (`one_off` in
  `economic_inputs.json`).

A part the house has and the calculation's package does not renew is a cost subject too, named
`existing_<subject>` (`existing_roof_covering`) and created by no measure. It costs nothing in year 0 and is
renewed like for like at the end of its service life, so the comparison without renovation pays for a new
roof when the old one wears out. Example: a slate roof of 1990 with a life of 60 years is renewed in 2050 in
the comparison; a plan that lays a new covering in year 4 pays for that one instead, and the new
row's `replaces_subjects` names `existing_roof_covering`. A measure `not_implemented_yet.yaml` lists as a whole
adds no such subject.

The price is the request's per-m2 `cost` band for an area-sized measure that carries one, else the cost
database's row for the class; without either the row is `unpriced` and its note names the missing row. A band
without a row still prices the subject: only its service life is then the engine's fallback, and its maintenance
and embodied CO2 are unknown, which the note says. The `consumer_unit` row prices the whole job, the consumer
unit and the electrical installation behind it, and its note says so. Ireland has rows for five assessments
(hygrothermal, ventilation concept, airtightness test, overheating risk, grid capacity check) and the
mould-growth add-on, AI estimates of batch `2026-12-21_ie_assessments` (two blind estimates per value,
`hisim/cost_database/estimates/`), so these five measures are acted on, and so are, with rows of later batches,
`radiator_reflector_panels`, `temperature_control_system`, `white_appliances`, `vehicles`,
`shallow_air_tightness_measures`, `external_foundation_insulation`, `facade_surface`, `roof_covering`,
`window_shading`, `window_thermal_covers`, `ventilation_system`, `diy_sealing_of_air_leaks`, `dehumidifier`,
`air_conditioners`, `hydraulic_balancing`, `low_energy_lighting`, `other_electricity_generation`,
`chimney_removal`, `consumer_unit` and `wooden_beam_end_survey`. A measure leaves `not_implemented_yet.yaml`
only when Ireland has a row for every class its options can select, since a plan with an unpriced class loses
its totals; until then its rows wait unused. A request from a country without device data fails its costs.

Every `by_subject[]` row also carries `fixed_operation_in_euro` (schema version 13,
`hisim-cost-data-l07.1`) for the subject's `FIXED_OPERATION` NPV (such as metering fees and chimney
sweeps), separate from `maintenance_in_euro`, so a subject's category columns keep summing to
`npv_in_euro`.

Schema version 14 (renovisorissues #145) adds, last, the inputs of every figure:
`value_inputs` maps the JSON Pointer of a figure, or of a row of a series, to the ids of its inputs
(a figure without a pointer of its own takes the list of its longest prefix, e.g.
`/plan/annual/3` for every figure of that row; an empty list beside a zero says nothing was
booked); `input_values` lists every cited record of `cost_provenance.json` under its id, with an
English label, the value, unit, origin and evidence and, for a value read from a calculation
request, `request_pointer` into the request of stage `request_stage`; `input_sources` lists the
sources they cite. No other key changes. `hisim/economics/staged_inputs.py` builds them and refuses
to write a document with a band that has no list.

`plan_start_year` (a calendar year, 1900–2100) is the year the plan starts in, the reader's own
"now". Every `annual[].calendar_year` of the result is `plan_start_year + year`, and `null` when
the block states none: the document never dates a plan from its weather. `weather_year` is the year
of the weather the stages were simulated with, `null` when their `economic_inputs.json` states none
(`simulation_year` up to schema version 4). Version 5
of the document (renovisorissues #57) makes three changes: `simulation_year` is renamed
`weather_year` (the old key is refused), `plan_start_year` is a required key of the block (`null`
when unstated), and `annual[].calendar_year` counts from it alone. A block that states no
`price_basis_year` over stages that state none either is priced at `plan_start_year` — only when
one is stated, and clamped to the earliest year the country's device data covers; `origins` then
says `"price_basis_year": "plan_start_year"`.
The plan's year 0 is `plan_start_year`, else the price basis year: the house's own equipment is aged
at it, and what a stage buys counts as installed in year 0 + the stage's `from_year`. What a stage
replaces has the age it has in the year it is replaced, counted from its last renewal or, if the plan
never renewed it, from its installation year.

A stage is paid for in its `from_year` and saves energy from the year after, for every `from_year`: a
stage of year 0 saves from year 1, one of year 4 from year 5. Until then the energy bill, the running
costs, the CO2 and the heat are those of the stage before, which `annual[].stage` names, while the
purchase is in the totals and the `events` of the start year. What a stage replaces is not renewed in
its start year any more. A stage in the last year of the horizon is paid for and keeps its residual
value, but saves nothing. A landlord's rent increase also begins the year after the purchase, and it
stays when the next stage starts.

`energy_prices` states what the household pays in year 1, per carrier (`ELECTRICITY`,
`NATURAL_GAS`, `LPG`, `HEATING_OIL`, `PELLETS`, `WOOD_CHIPS`, `DISTRICT_HEATING`, `HYDROGEN`, `DIESEL`, and
`ELECTRICITY_FEED_IN` for the feed-in rate):

```json
"energy_prices": {
  "NATURAL_GAS": { "working_price_in_euro_per_kwh": { "min": 0.12, "best": 0.14, "max": 0.17 },
                   "standing_charge_in_euro_per_year": 110 },
  "ELECTRICITY_FEED_IN": { "working_price_in_euro_per_kwh": 0.15 }
}
```

Each value is a number or a band; either field may be left out and keeps the database's value.
The working price is the **all-in** price, carbon included: where the engine books a carbon price
separately (Irish gas, LPG, oil and district heating), it takes the year-1 carbon price off the stated
price, so year 1 costs exactly what was stated and later years follow the working price's
escalation plus the CO2 path; a stated price below that carbon price is refused. The standing
charge replaces the fixed annual charge and escalates with `general`; the feed-in price is the
electricity contract's fixed rate for 20 years (no standing charge for it). Out of bounds (working
price not in (0, 2] EUR/kWh, feed-in not in [0, 1], standing charge not in [0, 5000] EUR/a), an
unknown carrier or a carrier some stage bills under an explicit tariff contract is a refusal
naming the path (`parameters.energy_prices.<CARRIER>…`). The result document's `parameters` block
echoes the rates and the (all-in) prices actually used for every carrier a stage bills or the plan
named, and `origins` says whether each was `stated` or came from the `database`, the
`country_default` escalation file or the `general` rate. **The country and the price basis year come
from the stages** — they are the ones their jobs were priced with, read from a stage's stored
evaluation (`lifecycle_costs.json`) or, for a stage directory that holds only the extract and the
mapping report, from the `country` and `price_basis_year` keys `economic_inputs.json` carries — so
a value here is only checked against theirs and is refused when it differs; stages that state
neither anywhere over a file that states neither is a refusal too, never a silently substituted
`"DE"` and never a basis year re-derived from the simulation year (a stated `plan_start_year` then
anchors the basis year, clamped to the device data). What the file does not name stays what the stages were priced
under. A `--perspective` flag must agree with a `perspective_id` in the file. The subsidy
catalogue needs no flag: `--subsidy-catalog` wins where it is given, and otherwise the shipped
`hisim/subsidy_catalog` directory is used when it holds `<COUNTRY>.json`, exactly as a translated
run resolves it; a country that ships none runs with no catalogue and the document says
`subsidy_catalog: null` with every subsidy row undetermined.

The list is kept honest in both directions by `T-NIY`, which runs the whole probe set and
asserts that every `not_implemented_yet` line has an entry and that every entry is reached by at
least one probe. It can only shrink by someone implementing the item, and it can only grow by
someone writing the sentence users will read.

## What the MVP does not do

Every household is simulated as the precomputed `CHR01 Couple both at Work` profile, because the
image ships no LoadProfileGenerator (decision D-C). The composer
(`hisim/renovisor/composer.py`) builds no night setback,
and no electric vehicle, and a heat pump is all its energy manager can shift, so
`optimize_behaviour_for_self_consumption_of_pv` acts in a house with a heat pump and photovoltaics. So does an energy
management system as heating control (`temperature_control_system`), planned or in place: it is the energy manager. In any
other house a planned one is priced and its missing effect is flagged (`energy_effect_not_simulated`), and one in place is
`not_implemented_yet`: neither simulated nor priced. With a heat pump and no photovoltaics
`optimize_behaviour_for_self_consumption_of_pv` changes nothing and says so, and in a house without a heat pump it is
`not_implemented_yet`. What is `not_implemented_yet` is an entry in the list with a note, and the capability document
announces it before a request is ever submitted. That an energy management system as heating control is simulated beside a
heat pump and photovoltaics stands there in the notes of its value, because no `conditions` term can name photovoltaics.
