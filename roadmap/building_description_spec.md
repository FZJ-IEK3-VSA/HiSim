# Spec: An explicit building computes with the unchanged Building: BuildingModelParameters takes a BuildingDescription, and TABULA is one source of it

Status: draft, design agreed (decided by the author of the spec, 2026-11-26); PR 1 built on branch `building/tabula-derivation`, PR 2 built on
`building/explicit-specification`, which goes to `main` after PR 1 (D9). Author: Nicolai Gölz. Epic:
hisim-building-description-eylt. Builds on: `roadmap/hisim_verification_agent_spec.md` (branch `verification_spec`,
revision 6: FR2; D16 of revision 14 on branch `verification/step6-suite`), branch `verification/step2-building-overrides`
(PR #1253, superseded by this spec).

## 1. Problem

Every building HiSim computes is a TABULA/EPISCOPE row. `BuildingModelParameters` (`hisim/components/building/model_parameters.py`)
reads the row, scales it to the conditioned floor area, weights U-values, estimates the door, builds the windows per
direction and takes C_m, A_m and A_tot from the heat-capacity class table; the flat overrides of `BuildingConfig` (areas,
U-values, floor area, apartments) replace single values of that chain. A building that is not a TABULA row, first the
test cases of the building-model verification suite, later any measured or hand-described house, cannot be stated.

The verification suite's first answer (FR2 of its spec, revision 6, decided 2026-11-02) was a second parameter source,
`explicit_description` in `hisim/components/building/explicit.py`, with κ per element. Its second answer (D16 of
revision 14 on branch `verification/step6-suite`, 2026-11-03, built on branch `verification/step2-building-overrides`)
was eleven more optional overrides on a carrier row plus an origin record that
proves afterwards that nothing of the row was used: about twenty "configured or row" branches in `BuildingModelParameters`,
a test box that is formally a German single-family house of 1958, and bookkeeping that manages the problem instead of
removing it. Neither is kept. This spec is the configuration mechanism alone; the suite adapts to it in its own epic
(hisim-x6c7, branch `verification_spec`), where its spec gets a decision that replaces D16 and a new FR2. The
deviations from FR2 of revision 6 are deliberate: the field is `description` in `description.py`, not `explicit_description` in
`explicit.py`, and the description states C_m, A_m and A_tot in final form; the κ rule of the suite stays in the suite.

Not in scope: a layer-based description from which HiSim derives U-values and capacities (a possible third source
later), partial overrides of the new quantities on a TABULA building (D3), any change to the 5R1C physics.

## 2. Decisions

**D1 — The description is an inline block of the configuration** (decided by the author of the spec, 2026-11-26). A file by path would let the
realized record and the file drift apart; a sizable field would need the engine to carry a dataclass as a value type.
Consequence: `BuildingConfig.description: Optional[BuildingDescription]`, written in full into every realized record.

**D2 — An explicit building pins `technical_room_location`; the law refuses instead of falling back** (decided by the author of the spec,
2026-11-26). The law derives the room from the row's cellar code, and an explicit building has no row. Consequence:
`for_description` takes the location without a default; a file that leaves it `AUTO` is refused naming the two values.

**D3 — No partial overrides of the new quantities on a TABULA building in YAML** (decided by the author of the spec, 2026-11-26). Every such override
would be one more "configured or row" branch. Consequence: in Python,
`dataclasses.replace(TabulaBuildingDerivation(config).description, ...)` is the way; a key of the description written flat
beside `building_code` is an unknown key and refused (R4).

**D4 — `building_heat_capacity_class` becomes `Optional`: mandatory and one of its five names with a code, refused with
a description** (decided by the author of the spec, 2026-11-26). The class only feeds the C_m and A_m of a TABULA building; a stated class beside
explicit C_m and A_m would be ignored silently, and a misspelt class dies today with a bare `KeyError` in
`get_constants`. Consequence: R2 and R3. `for_tabula_code` keeps its argument default `"medium"`, a documented archetype
default. No committed file needs a change: the presets state the class, the building-sizer probes set the code on the
sizer's `ArchetypeConfig` whose setups copy the class only when stated, and the three tests that build `BuildingConfig`
directly state it.

**D5 — `source` is a mandatory text of the description** (decided by the author of the spec, 2026-11-26). Every parameter has a source
(`system_docs/modelling_guide.md` §5); an explicit building names it once. Consequence: a non-empty string, refused when
empty.

*Amendment (decided by the author of the spec, 2026-12-09):* the TABULA building derivation writes the `source` of a TABULA building itself, in one
line: the code, the heat-capacity class and every flat override that acted, with its value, for example
`TABULA DE.N.SFH.05.Gen.ReEx.001.002, heat capacity class medium, absolute_conditioned_floor_area_in_m2 = 150.0`. With
it the realized record tells where its building came from (D15).

**D6 — Exclusivity refuses, nothing is ignored** (decided by the author of the spec, 2026-11-26). A field that has no effect beside the chosen
specification is a wrong configuration. Consequence: R1 and R2; "set" means "not `None`".

**D7 — Computing the model parameters refuses a building unless 0 < H_tr,op < H_tr,ms, for both specifications** (decided by the author of the spec,
2026-11-26). Today `Building.get_thermal_conductance_of_opaque_surfaces_in_watt_per_kelvin` guards only against zero:
H_tr,op > H_tr,ms yields a negative H_tr,em and the simulation runs on with a wrong network, and H_tr,op = 0 leaves the
variable unassigned and crashes by accident. Consequence: R7; a TABULA code that violates the condition changes its
golden entry from numbers to a refusal (D13).

**D8 — The ranges of §4.3 are the validation; every violation names the field and the value** (decided by the author of the spec, 2026-11-26).
Consequence: `__post_init__` of the three classes; one test per rule.

**D9 — Two stacked pull requests, the first without new input and with the golden's numbers unchanged** (decided by the author of the spec,
2026-11-26). The refactor's claim "no behaviour change" is verifiable on its own. Consequence: beads
hisim-building-description-eylt.1 and .3; after the squash merge of PR 1 the second branch is rebased onto `main`
before its PR is retargeted.

*Amendment (decided by the author of the spec, 2026-12-17):* this order holds; the decision of 2026-12-14 to merge PR 2 into PR 1's branch is
withdrawn.

**D10 — Window and door carry no adjustment factor, and the window element's area is stated beside the solar windows**
(decided by the author of the spec, 2026-11-26). HiSim uses b = 1 for both (their descriptors carry no `b_Transmission_*` column), and a TABULA
building multiplies the window conductance by the scaled total area while its solar gains take the areas per direction;
the two do not add up in the catalogue (D12), so summing the solar windows instead would change the window conductance.
Consequence: `ElementDescription` for window and door, `OpaqueElementDescription` for floor, wall and roof.

**D11 — The last bit of H_ve of a TABULA building may move** (decided by the author of the spec, 2026-12-02). Today H_ve = 0.34 · n · h_room · A_f,
left-associated; the model parameters use 0.34 · n · V with V = h_room · A_f from the TABULA building derivation, which
can differ in the last bit and, through the maximum demand, move the sizing fact `heating_load_in_watt` and every power
sized from it, where a catalogue lookup can flip discretely. Keeping the old association would hand h_room and A_f over
beside V, two formulas for one quantity. Consequence: PR 1 regenerates the golden for exactly the moved attributes,
lists the codes and the largest relative difference (§7) and runs the full test suite with the twins and the KPI
goldens; a discrete flip is a visible failure to decide on.

**D12 — The solar windows need not add up to the window element's area** (decided by the author of the spec, 2026-12-02). In the catalogue the
per-direction window areas differ from the reference window area for 630 of the 2974 codes (§7), the default
single-family house among them; a rule that demands the sum would refuse them as TABULA buildings. Whether the
catalogue's two areas should agree is examined apart from this spec. Consequence: no rule in §4.3 ties the two;
`window.area_in_m2` (transmission) and `solar_windows` (solar gains) are two independent statements for both
specifications.

*Amendment (Noah Pflugradt, 2026-12-26):* the two still need not add up, but an explicit description that clearly
contradicts itself is refused at once (R9). The margins are wide enough for every TABULA row.

**D13 — The new refusals apply to TABULA codes too** (decided by the author of the spec, 2026-12-02). A TABULA code that R7 (D7) or the ranges of
§4.2 refuse is refused like a written description, although it has numbers in the golden today. Such a code computed a
silently wrong network or could not build a `Building` at all; an exemption for TABULA buildings would keep a known
wrong result alive. Consequence: no exemption in the model parameters or in §4.3; the golden entry of such a code
changes from numbers to a refusal, three codes in the pre-measurement (§7), and the sweep of PR 1 lists every one.

**D14 — No named second reviewer for §4.5 before PR 2** (decided by the author of the spec, 2026-12-02). The design, the configuration format
included, is presented and discussed in the HiSim Developer Dialogue. Consequence: PR 2 does not wait for a reviewer
to be named.

**D15 — One record per run** (decided by the author of the spec, 2026-12-02). The realized record is the record of the building: an explicit
building in full (D1), a TABULA building by its code, from which the TABULA building derivation takes its numbers. A
file beside the record that states the description of every run would be a second record of one building. Consequence:
this spec plans no such file and gives `building.expanded.yaml` (PR #954, open) no task. Its writer reads
`building_code`, `scaled_window_areas_in_m2` and `WINDOWS_DIRECTIONS`, which an explicit building lacks, so PR #954
cannot merge unchanged beside PR 2.

*Amendment (decided by the author of the spec, 2026-12-09):* the realized record states the description in full for every building, a TABULA
building included. In the record of a TABULA building `building_code`, `building_heat_capacity_class` and the flat
overrides are `null`, and the `source` of the description names the code, the class and the overrides they stood for
(D5). A record states facts and, run again, decides nothing; a code is a lookup that a later catalogue or a later
derivation can answer differently. It stays one record per run with no file beside it, and R1 and R2 stand, since the
record sets the description alone. Consequences: §4.8. A record that is run again is an explicit building and writes no
`tabula_ref_*` KPI, which the first run still writes; RenoVisor's result payload reads the element areas from the
record's description, in PR 2.

**D16 — The TABULA building derivation gives a building at least one apartment** (decided by the author of the spec, 2026-12-09). A TABULA
building with a scaled floor area and no stated apartment count gets A_f / 92.1 m², truncated by `int()`, which is 0
below 92.1 m²: `DE.N.SFH.05.Gen.ReEx.001.002` at 60, 80 and 92 m² has no apartment (measured 2026-12-09). The range of
§4.2 would refuse such a building although its configuration is valid, and today it sizes from zero apartments, for
example a solar-thermal collector of 0 m². The fault is the derivation's, not the input's. Consequence: the TABULA
building derivation returns at least one apartment, a result change for exactly these buildings in its own commit of
PR 1; the characterization golden holds no such entry, and the committed energy systems state 121.2 m² or one
apartment.

**D17 — `BuildingInformation` becomes `BuildingModelParameters`, in a pull request of its own after PR 1** (decided by the author of the spec,
2026-12-11). Beside `BuildingDescription` the name `BuildingInformation` does not tell which of the two is written and
which is computed; the class computes the model parameters of §3 from a description, and its name says so. Model
parameters belong to one model, and the description is the boundary that does not depend on it: a second model or a
split into zones designs, and names, parameters of its own, computed from its description. Consequence: one rename
with no alias, of the class, the module `information.py` → `model_parameters.py`, the attribute
`Building.my_building_information` → `model_parameters` and the characterization golden `building_information.json` →
`building_model_parameters.json`, in a pull request between PR 1 and PR 2 with no result change (bead
hisim-building-description-eylt.7).

*Amendment (decided by the author of the spec, 2026-12-11):* the rename is a commit of its own in PR 1, after R7, instead of a pull request of its
own, so the building description keeps the two pull requests of D9. The commit changes no result and is read apart from
the other commits.

**D18 — The schema export stays as it is** (decided by the author of the spec, 2026-12-14). The schema
pull request (bead hisim-declarative-systems-b3b.37) is closed: the run reads a `description` block and refuses a wrong
one (R5) without it. Consequences: the schema does not describe the fields of `description`, so an editor offers no
completion and no check inside the block; b3b.37 is no dependency of PR 2.

*Superseded:* the export was changed after all (b3b.37, a pull request of its own that merged before this one). The schema
describes every field of `description`, so an editor completes and checks them; the run refuses a wrong block itself (R5).

## 3. Terms

- **Building description**: a `BuildingDescription`, every quantity the model parameters need, in final form, with units
  in the field names; the description for short.
- **TABULA building specification**: the flat fields of the configuration that name a TABULA row and adjust it:
  `building_code`, `building_heat_capacity_class`, the floor area, the apartments and the area and U-value overrides. A
  building specified so is a TABULA building.
- **Explicit building specification**: a `description` block, a building description written in full by hand. A building
  specified so is an explicit building.
- **TABULA building derivation**: `TabulaBuildingDerivation(config)`, which turns a TABULA building specification
  into a building description, its `description`.
- **Model parameters**: what `BuildingModelParameters` computes from a building description, the same for both
  specifications: conductances, capacities, maximum demand.
- **Realized record**: `realized.energy_system.yaml`, the file a run writes about what it built
  (`hisim/energy_system/record.py`); it loads through the reader of every energy-system file and, run again, sizes
  nothing and writes itself.
- **Element**: floor, wall, roof, window, door; area A in m², U-value in W/(m²K), adjustment factor b (ISO 13790,
  dimensionless, 1 for a surface to outdoor air).
- **A_f**: conditioned floor area in m². **V**: conditioned air volume in m³. **C_m** in J/K, **A_m** and **A_tot**
  in m²: the ISO 13790 thermal capacity, effective mass area and total internal surface area.
- **H_tr,op**: opaque transmission conductance in W/K; **H_tr,ms** = h_ms · A_m with h_ms = 9.1 W/(m²K);
  **H_tr,em** = 1 / (1/H_tr,op − 1/H_tr,ms); **H_ve**: ventilation conductance in W/K.

## 4. Design

### 4.1 From a specification to the model parameters

```
TABULA building specification                      explicit building specification
(building_code, class, floor area,                 (a description block, written in full)
 apartments, overrides)                                          │
          │                                                      │
          ▼                                                      │
TABULA building derivation                                       │
TabulaBuildingDerivation(config).description:                    │
row lookup, scaling, U weighting, b rule,                        │
door estimate, windows per direction, class table                │
          │                                                      │
          └────────────────▶ building description ◀──────────────┘
                                      │
                                      ▼
                              model parameters
           (U·A·b, H_ve, sums, constants, windows, maximum demand)
```

- The TABULA building derivation is today's pipeline (`get_building_from_tabula`, `get_building_area_parameters`,
  `get_building_heat_transfer_parameters`, the class table of `get_constants`, `get_number_of_apartments`), in one
  class whose `description` is the `BuildingDescription`. The flat overrides act here and only here. The rule "a configured
  U-value fixes b" with the floor's 0.5, the door estimate for `A_Door_1 = 0`, the thermal-bridging surcharge 0 read as
  0.1, the window rescaling over the reference window area and the apartment count derived from the row, truncated by
  `int()` and at least one (D16), stay here and reach no explicit building.
- The model parameters read the description and the behaviour fields of the configuration (set temperatures, initial
  temperature, the maximum-demand override, the heating reference temperature); nothing else.
- The switch is one line in `BuildingModelParameters.__init__`: the configuration's description, or the TABULA building
  derivation. The constructor signature `BuildingModelParameters(config)` stays, so the five constructions in the package
  (`building.py`, `config.py` `sizing_facts`, `config/context.py`, `renovisor/layers.py`, `renovisor/tabula.py`) and the
  tests are untouched.

  *Amendment (hisim-building-description-eylt.8):* the switch is now in `BuildingConfig.model_parameters()`, which hands
  `BuildingModelParameters` a description, the design temperature, the maximum-demand override, the radiation parameters and,
  for a TABULA building, its `TabulaBuildingFacts`; the class reads no configuration and no TABULA row.
- `BuildingModelParameters.description` is a public attribute, the one object the verification suite reads.

### 4.2 The description

Module `hisim/components/building/description.py`, three frozen `dataclass_json` dataclasses with
`undefined=Undefined.RAISE`. Every field is mandatory; none has a default. Names follow the attributes
`BuildingModelParameters` exposes, with two deliberate exceptions listed in the mapping below.

`ElementDescription` (window, door):

| Field | Unit | Accepted |
|---|---|---|
| `area_in_m2` | m² | ≥ 0 (a building without a door states 0) |
| `u_value_in_watt_per_m2_per_kelvin` | W/(m²K) | ≥ 0; the TABULA catalogue carries 0 beside a positive area (§7), so 0 is accepted for both specifications |

`OpaqueElementDescription` (floor, wall, roof) = `ElementDescription` plus:

| Field | Unit | Accepted |
|---|---|---|
| `adjustment_factor` | – | in [0, 1] |

`WindowDescription`, one per window, the seven numbers of `solar_gains.WindowGeometry`:

| Field | Unit | Accepted and meaning |
|---|---|---|
| `area_in_m2` | m² | ≥ 0 |
| `tilt_angle_in_degrees` | ° | in [0, 90]; 0 horizontal, 90 vertical |
| `azimuth_angle_in_degrees` | ° | `null` if and only if the tilt is 0; else in [0, 360), 180 being south |
| `frame_area_fraction_reduction_factor` | – | in [0, 1]; the share of the area taken by the frame (TABULA `F_f`); the optics multiply by 1 − this value, so 0 is frameless and 0.3 leaves 70 % glass |
| `glass_solar_transmittance` | – | in [0, 1]; `g_gl_n`, perpendicular |
| `nonperpendicular_reduction_factor` | – | in [0, 1]; `F_w` |
| `external_shading_vertical_reduction_factor` | – | in [0, 1]; `F_sh_vert`, 1 means no shading |

`BuildingDescription`:

| Field | Unit | Accepted |
|---|---|---|
| `source` | text | non-empty: where the numbers come from, one statement for the whole description |
| `conditioned_floor_area_in_m2` | m² | > 0; A_f: the sizing fact `conditioned_floor_area_in_m2`, the specific heating load, the KPIs; it does not enter the 5R1C network |
| `floor`, `wall`, `roof` | – | `OpaqueElementDescription` |
| `window`, `door` | – | `ElementDescription`; `window.area_in_m2` is the area the window conductance multiplies |
| `solar_windows` | – | tuple of `WindowDescription`, may be empty; the solar-gains producer's input; its areas need not add up to `window.area_in_m2` (D12) |
| `sky_facing_surfaces` | – | tuple of `SkyFacingSurfaceDescription`, all wall and roof planes, those without sun and sky with the reduction factors 0, so that their areas add up to wall and roof; with their fields and rules in D4 and §4.6 of `roadmap/opaque_solar_and_sky_radiation_spec.md` |
| `use_air_change_rate_per_hour` | 1/h | ≥ 0 |
| `infiltration_air_change_rate_per_hour` | 1/h | ≥ 0 |
| `conditioned_air_volume_in_m3` | m³ | > 0 |
| `thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin` | J/K | > 0; C_m |
| `effective_mass_area_in_m2` | m² | > 0 and at most A_tot; A_m |
| `total_internal_surface_area_in_m2` | m² | > 0; A_tot |
| `number_of_apartments` | – | integer ≥ 1 (today the TABULA building derivation truncates with `int()`; a stated 1.5 would silently become 1, so a float is refused) |
| `thermal_bridging_surcharge_in_watt_per_m2_per_kelvin` | W/(m²K) | ≥ 0; enters the maximum demand only, as today |

Mapping to `BuildingModelParameters` (both specifications set these attributes):

| Description | `BuildingModelParameters` |
|---|---|
| `conditioned_floor_area_in_m2` | `scaled_conditioned_floor_area_in_m2` ("scaled" is the history of the TABULA building derivation) |
| `wall.*` | `facade_area_in_m2`, `facade_u_value_in_watt_per_m2_per_kelvin`, `heat_conductance_facade_in_watt_per_kelvin`; `element_values()["wall"]` already uses this key |
| `floor.*`, `roof.*`, `door.*` | `<element>_area_in_m2`, `<element>_u_value_in_watt_per_m2_per_kelvin`, `heat_conductance_<element>_in_watt_per_kelvin` |
| `window.*`, `solar_windows` | `window_area_in_m2`, `window_u_value_in_watt_per_m2_per_kelvin`, `heat_conductance_window_in_watt_per_kelvin`; `window_geometries()` |
| `use_air_change_rate_per_hour`, `infiltration_air_change_rate_per_hour`, `conditioned_air_volume_in_m3` | `use_air_change_rate_per_hour`, `air_infiltration_rate_per_hour`, `conditioned_air_volume_in_m3` (new) |
| C_m, A_m, A_tot, apartments, surcharge | the attributes of the same name |

### 4.3 Validation

In `__post_init__` of each class, refusing with the field name and the value:

- A number is an `int` or a `float` and finite; `type(value) is bool`, a string and `null` are refused, not
  converted. `number_of_apartments` must be an `int`.
- The ranges of §4.2. `azimuth_angle_in_degrees` is `null` exactly when the tilt is 0.
- The same validation runs on what the TABULA building derivation returns for a TABULA row, so a row outside the ranges
  is refused like a written description; the sweep of PR 1 reports every such code (§7, D13).
- No rule of the class ties `solar_windows[*].area_in_m2` to `window.area_in_m2` (D12); the configuration of an explicit
  building refuses a clear contradiction (R9).
- Every number except `number_of_apartments` is stored as a `float`, so that a record says 1.0 also where the code or a caller gave the integer 1.
- `effective_mass_area_in_m2` must not exceed `total_internal_surface_area_in_m2` (decided by the author of the spec, 2026-12-21). The model
  sends the share A_m / A_tot of the internal and solar gains to the thermal mass and the share
  1 − A_m / A_tot − (share lost through the windows) to the internal surfaces; with A_m above A_tot the second
  is negative. A TABULA building always satisfies it: A_m is at most 3.5 · A_f and A_tot is 4.5 · A_f. The rule
  catches two swapped or mistyped areas of an explicit building.
- Reading a description from a dictionary checks the written values the same way before any class is built; an
  `int` where a float belongs is read as that float.
- Unknown keys are refused by `Undefined.RAISE`: the energy-system codec rebuilds a nested dataclass through
  `from_dict` (`hisim/energy_system/codec.py`, `ConfigValueCodec._rebuild_nested_dataclass`), and dataclasses_json
  drops unknown keys unless the class says otherwise. The general rule for every nested config block is bead
  hisim-declarative-systems-b3b.36; this spec applies it to its own classes.

### 4.4 Model parameters

Exactly today's expressions in today's order of operations, for both specifications:

- conductance per element U · A · b, left-associated; b = 1 for window and door;
- H_tr,w = window + door; H_tr,op = wall + roof + floor as `Building` sums them; the total transmission conductance
  is door + window + facade + floor + roof + thermal bridging, summed in that order; the thermal-bridging conductance is
  the surcharge times (window + floor + door + facade + roof areas, in that order);
- H_ve = 0.34 Wh/(m³K) · (n_use + n_inf) · V (D11 for a TABULA building);
- h_ms = 9.1 and h_is = 3.45 W/(m²K) as class constants; A_m, A_tot and C_m as given; the report's
  `thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin` = C_m / (3600 · A_f) as today;
- `element_values()` for the five elements of both specifications: for an explicit building `u_value_origin` is
  `"description"`, `adjustment_factor` the description's b and `adjustment_factor_from_tabula_row` false;
  `Building.__init__` reads the floor's factor for the cellar temperature, `__str__` reads the door lines;
- the window geometries, one per entry of `solar_windows`;
- maximum demand = (total transmission + H_ve) · (indoor design temperature − heating reference temperature),
  unless `max_thermal_building_demand_in_watt` is configured; the design temperature is the fixed
  `BuildingModelParameters.INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS` (22 °C, formerly the default initial temperature), not
  the run's initial temperature;
- refusal R7 unless 0 < H_tr,op < H_tr,ms, with both numbers in the message (D7).

What only a TABULA building has stays set by the TABULA building derivation: `buildingdata_ref`, `windows_directions`,
`scaled_window_areas_in_m2`, `window_scaling_factor`, `tabula_ref_*`; an explicit building has none of them.
They are the fields of `TabulaBuildingFacts`, the attribute `tabula_facts` of the model parameters.

### 4.5 Configuration

| Field | Today | With this spec |
|---|---|---|
| `building_code` | `str`, mandatory | `Optional[str] = None` |
| `description` | – | `Optional[BuildingDescription] = None` |
| `building_heat_capacity_class` | `str = "medium"` | `Optional[str] = None` (D4) |
| the ten area/U overrides, `absolute_conditioned_floor_area_in_m2`, `total_base_area_in_m2`, `number_of_apartments` | `Optional`, act on the row | unchanged, allowed with `building_code` only |
| `max_thermal_building_demand_in_watt`, `initial_internal_temperature_in_celsius`, `enable_opening_windows`, the cost fields, the three sizable fields | – | unchanged, both specifications |

Constructors: `for_tabula_code` keeps its signature. New:

```python
@constructor(note="a building stated in full by its own description; no TABULA row")
@classmethod
def for_description(
    cls,
    name: str,
    description: BuildingDescription,
    technical_room_location: lt.InstallationLocation,
    initial_internal_temperature_in_celsius: float = 22.0,
    enable_opening_windows: bool = False,
) -> "BuildingConfig"
```

The two defaults are today's field defaults; the location has none (D2). The set temperatures are the room
thermostat's, not the building's. Wire format (D1), numbers illustrative:

```yaml
building:
  class: hisim.components.building.Building
  config:
    building_code: null
    building_heat_capacity_class: null
    description:
      source: "<where the numbers come from>"
      conditioned_floor_area_in_m2: 48.0
      floor: {area_in_m2: 48.0, u_value_in_watt_per_m2_per_kelvin: 0.04, adjustment_factor: 1.0}
      wall:  {area_in_m2: 63.6, u_value_in_watt_per_m2_per_kelvin: 0.5, adjustment_factor: 1.0}
      roof:  {area_in_m2: 48.0, u_value_in_watt_per_m2_per_kelvin: 0.3, adjustment_factor: 1.0}
      window: {area_in_m2: 12.0, u_value_in_watt_per_m2_per_kelvin: 2.1}
      door:   {area_in_m2: 0.0, u_value_in_watt_per_m2_per_kelvin: 1.0}
      solar_windows:
        - {area_in_m2: 6.0, tilt_angle_in_degrees: 90, azimuth_angle_in_degrees: 180,
           frame_area_fraction_reduction_factor: 0.0, glass_solar_transmittance: 0.7,
           nonperpendicular_reduction_factor: 0.9, external_shading_vertical_reduction_factor: 1.0}
        - {area_in_m2: 6.0, tilt_angle_in_degrees: 90, azimuth_angle_in_degrees: 180,
           frame_area_fraction_reduction_factor: 0.0, glass_solar_transmittance: 0.7,
           nonperpendicular_reduction_factor: 0.9, external_shading_vertical_reduction_factor: 1.0}
      sky_facing_surfaces:
        - {area_in_m2: 9.6, u_value_in_watt_per_m2_per_kelvin: 0.5, tilt_angle_in_degrees: 90, azimuth_angle_in_degrees: 180,
           external_shading_reduction_factor: 1.0, sky_view_reduction_factor: 1.0, solar_absorptance: 0.6}
        - {area_in_m2: 16.2, u_value_in_watt_per_m2_per_kelvin: 0.5, tilt_angle_in_degrees: 90, azimuth_angle_in_degrees: 90,
           external_shading_reduction_factor: 1.0, sky_view_reduction_factor: 1.0, solar_absorptance: 0.6}
        - {area_in_m2: 21.6, u_value_in_watt_per_m2_per_kelvin: 0.5, tilt_angle_in_degrees: 90, azimuth_angle_in_degrees: 0,
           external_shading_reduction_factor: 1.0, sky_view_reduction_factor: 1.0, solar_absorptance: 0.6}
        - {area_in_m2: 16.2, u_value_in_watt_per_m2_per_kelvin: 0.5, tilt_angle_in_degrees: 90, azimuth_angle_in_degrees: 270,
           external_shading_reduction_factor: 1.0, sky_view_reduction_factor: 1.0, solar_absorptance: 0.6}
        - {area_in_m2: 48.0, u_value_in_watt_per_m2_per_kelvin: 0.3, tilt_angle_in_degrees: 0, azimuth_angle_in_degrees: null,
           external_shading_reduction_factor: 1.0, sky_view_reduction_factor: 1.0, solar_absorptance: 0.6}
      use_air_change_rate_per_hour: 0.0
      infiltration_air_change_rate_per_hour: 0.5
      conditioned_air_volume_in_m3: 129.6
      thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: 2.0e6
      effective_mass_area_in_m2: 100.0
      total_internal_surface_area_in_m2: 220.0
      number_of_apartments: 1
      thermal_bridging_surcharge_in_watt_per_m2_per_kelvin: 0.0
    technical_room_location: heated_zone
```

### 4.6 Refusals

Every rule names the field and the offending value and, where a closed set exists, lists it. "Set" means "not `None`".

- **R1** `building_code` and `description` both set, or neither: refused in `__post_init__`.
- **R2** Beside a `description`, any of these set: the ten area/U overrides, `absolute_conditioned_floor_area_in_m2`,
  `total_base_area_in_m2`, `number_of_apartments`, `building_heat_capacity_class`.
- **R3** With a `building_code`, `building_heat_capacity_class` `null` or outside the five names of the class table,
  the message listing them; and a `number_of_apartments` override that is not integral, which today the row's
  `int()` truncates silently.
- **R4** A key of the description written flat in `config:` beside `building_code`. The setup rule
  `known-config-field` (`hisim/energy_system/rules/bindings.py`, EF-17) refuses every key of a `config:` block that names no
  field, with or without a preset; it does not look inside a nested block, which is what R5 covers.
- **R5** Inside `description`: a missing field, an unknown key, `null`, `"AUTO"`, a `bool` or a string where a number
  belongs, a non-finite number, a value outside its range, a float for the apartments, an effective mass area
  above the total internal surface area, an azimuth on a horizontal
  window or none on a tilted one.
- **R6** `technical_room_location` left `AUTO` on an explicit building: the law refuses, naming `heated_zone` and
  `unheated_space`; it never falls back.
- **R7** H_tr,op ≤ 0 or H_tr,op ≥ H_tr,ms in the model parameters, both specifications (D7).
- **R8** RenoVisor's `layers.py` already refuses to rebuild a building from a configuration without a `building_code`
  (`SimulatedEnvelope.information`); unchanged, and the translator's configuration always names one. The realized record
  names none (D15), so its reader takes the areas from the description (§4.8).
- **R9** an explicit description that contradicts itself (`BuildingDescription.refuse_contradictions`, called in
  `__post_init__` of the configuration): the window element has an area and `solar_windows` is empty; the solar windows
  add up to more than 2.5 times the window element, and so any solar window beside a window element of 0 m²; the
  areas of the sky-facing surfaces do not add up to 0.95 to 1.05 times those of wall and roof together, or their conductances
  U · A to more than 1.1 times; the air
  volume over the floor area is below 1.8 m or above 6 m. The message names both values. All 2832 TABULA rows a building
  can be derived from pass, since a record states them as descriptions: their solar windows reach 2.0 times the window
  element (108 Swedish rows), their rooms are 2.5 m high, and the 132 rows without an orientation of the windows state
  five solar windows of 0 m². Their sky-facing surfaces are 1.0 times wall and roof in area and conductance, up to
  rounding in the last digit. A `description` that is no `BuildingDescription` is refused by its type.

### 4.7 Consumers at the edges

| Consumer | TABULA building | Explicit building |
|---|---|---|
| sizing facts (`BuildingConfig.sizing_facts`: heating load, apartments, A_f, roof area) | as today | from the description; everything sized from them follows |
| cellar temperature (`Building.__init__`, the floor's b) | as today | the description's floor b |
| `tabula_ref_*` KPI (`Building`, specific heating demand per year) | written | not written; a realized record that is run again is an explicit building (§4.8) |
| `Building` report (`__str__`) | from the description | from the description |
| `technical_room_location` law | the row's cellar code | R6 |
| RenoVisor (`layers.py`, `tabula.py`), building sizer (`ArchetypeConfig`) | unchanged as input; RenoVisor's result payload reads the areas from the record's description (§4.8) | not reached (R8) |
| verification suite `system_builder` | – | builds a `BuildingDescription`; the verification epic's own work (hisim-x6c7), outside this spec |

### 4.8 The building in the realized record

The realized record states the building of every run as a description (D15):

| Field of the record's `config` | TABULA building | Explicit building |
|---|---|---|
| `description` | what the TABULA building derivation returned, its `source` naming the code, the class and the overrides (D5) | as written |
| `building_code`, `building_heat_capacity_class`, the flat overrides | `null` | `null` |
| the behaviour fields, `technical_room_location`, the two fields the weather sizes | as resolved | as resolved |

- The record writer (`RecordRealizer.entry`) asks each configuration for the configuration a record states. `ConfigBase`
  answers with the configuration itself; `BuildingConfig` answers, for a TABULA building, with a copy that carries the
  description of the TABULA building derivation and `None` in the fields of the TABULA building specification. The run
  keeps its own configuration: the first run of a TABULA building has its row and writes its `tabula_ref_*` KPI.
- Run again, the record is an explicit building: R1 and R2 hold, the location is pinned (R6), nothing is sized, no row
  is looked up, and the record it writes is the record it read, which `verify_rerun` checks (EF-61). The model
  parameters come from the same description and equal those of the first run; the `tabula_ref_*` KPI is not written.
- RenoVisor's `result.py` reads the realized record for the element areas of its payload (`ElementAreas.resolve` and
  `SimulatedEnvelope` in `layers.py`), today from the flat area fields or by rebuilding the building from the code. With
  this spec it reads `description.<element>.area_in_m2`, `facade` being `wall`. An area
  the request states keeps the request as its origin. The length of the outer walls, which sizes the basement measures,
  comes from the translator's configuration, and for a building without a code from the description and the request's
  number of storeys. The translator and the economic context
  hold the translator's own configuration, which names the code, and are untouched.
- The files recorded from the Python setups name the preset or the constructor a configuration was built from, not a
  realized configuration, and keep the code.

## 5. What changes and what does not

- **Results**: none intended. A TABULA building computes the same numbers, with three possible exceptions that the
  catalogue sweep of PR 1 measures: the last bit of H_ve where the association changes (D11), codes that D7 now refuses
  (D13; three today, §7), and codes the ranges of §4.2 refuse (none expected after the pre-measurement of §7). One
  intended change: a TABULA building below 92.1 m² without a stated apartment count has one apartment instead of none
  (D16). The 5R1C
  physics, h_ms and h_is, the window geometries of a TABULA building and with them the solar-gains cache key do not
  change.
- **Public interfaces**: `building_code` and `building_heat_capacity_class` become `Optional` with the refusals of §4.6;
  `description` is a new nested block; `for_description` a second constructor; `description.py` a new module;
  `BuildingModelParameters.description`, `conditioned_air_volume_in_m3` new attributes; the schema is regenerated and
  describes the fields of `description`; the `tabula_ref` KPI is absent for an explicit
  building. The eleven override fields, `ConfiguredWindow`, `ValueOrigin` and `value_origins()` of branch
  `verification/step2-building-overrides` never reach `main`. The realized record of a TABULA building states a
  description where it stated the code (D15, §4.8); `ConfigBase` gains the method the record writer asks; RenoVisor's
  `result.py` reads the areas from the description.
- **Goldens and records**: the characterization golden (`tests/goldens/building_model_parameters.json`) leaves out
  the new attribute `description`, from which its other attributes are computed; its numbers stay, except what D11
  and D13 allow, and the PR lists every moved value. The one-day snapshot golden (`tests/goldens/building_one_day.json`)
  moves where D11 moves H_ve (§7). In PR 2 the committed realized record
  (`tests/energy_systems/uc1.realized.energy_system.yaml`) is recorded again and states its building as a description
  (§4.8); the files recorded from the Python setups keep the code. The KPI goldens stay untouched unless D11 moves a
  sized value.

## 6. Verification

- PR 1: the roundtrip test, for every TABULA code of the golden: the TABULA building derivation followed by the model
  parameters equals every attribute of the old pipeline exactly; the characterization golden and the sweep report
  (D11, D13); the window-geometry and cache-key tests taken over from branch
  `verification/step2-building-overrides`; a test per branch of R7.
- PR 2: a hand-written description reaching the conductances, capacities, windows and maximum demand exactly; one test
  per refusal R1 to R6, including an unknown key inside `description` and inside a window, a float for the apartments, a
  `bool` for a number;
  `hisim energy-system describe` of the Building naming both constructors; the realized record of a TABULA building
  stating the description, `null` in the fields of the TABULA building specification and a `source` that names the code,
  the class and an override; that record run again writing itself (EF-61) and computing the first run's building,
  without the `tabula_ref_*` KPI; RenoVisor's payload areas read from the new record equal to those read today.

## 7. Measured results

Pre-measurement on the characterization golden (`tests/goldens/building_information.json` at `main` f8e81b69,
2026-11-26), on the attributes the golden pins, not on a run of the new code:

- D7: three codes have H_tr,op = 0 despite positive areas and U-values, so their row's b factors are 0:
  `AT.N.AB.05.Gen.ReEx.001.001`, `.002` and `.003`. They cannot build a `Building` today (the unassigned variable of
  §4.6 R7). No code has H_tr,op ≥ H_tr,ms. 124 codes are pinned as raising already.
- Ranges: U = 0 beside a positive area occurs in the default variants 88 times for the door (e.g. the placeholder
  codes `##.N.SFH.01…`, with a conductance of 0), 9 for the window, 7 for the roof, 3 for the wall, 2 for the floor;
  hence U ≥ 0 in §4.2. No area, capacity, surface, apartment count, ventilation conductance or surcharge is outside
  its range.
- Window areas (measured 2026-12-02): of the 2850 codes that do not raise, the sum of `scaled_window_areas_in_m2`
  differs from `window_area_in_m2` by more than a relative 1e-9 for 630 and by more than 1 % for 426, e.g.
  `DE.N.SFH.05.Gen.ReEx.001.002` with 25.0 m² against 27.1 m²; hence D12.

Sweep of PR 1 on the new code (2026-12-09), against the committed characterization golden, 2999 entries:

- R7 refuses exactly the three codes of D7, `AT.N.AB.05.Gen.ReEx.001.001`, `.002` and `.003`, with H_tr,op = 0.0 W/K;
  no code has H_tr,op ≥ H_tr,ms. No other entry starts or stops raising, and no raise message changes.
- The ranges of §4.2 refuse no code.
- D11: `heat_conductance_ventilation_in_watt_per_kelvin` and `total_heat_conductance_ventilation`, which equals it, move
  in 792 entries by at most a relative 2.2e-16, the last bit; `max_thermal_building_demand_in_watt` follows in 225
  entries by at most 2.4e-16. Every other attribute is bit-identical; the golden's diff names each entry.
- One-day snapshot: H_ve moves from 61.81200000000002 to 61.81200000000001 W/K in the default variant and from
  127.50000000000001 to 127.5 W/K in the scaled one. The theoretical demand outputs, which subtract nearly equal terms,
  leave the snapshot's 16-ULP platform band in 152 values, by at most a relative 5.7e-14; the golden takes these and
  keeps every value that stays within the band.

## 8. Open questions

None. Q1, Q2 and Q3, as the beads of §9 name them, are decided as D11, D13 and D14.

## 9. Beads

Epic hisim-building-description-eylt.

| Bead | Content | PR |
|---|---|---|
| hisim-building-description-eylt.1 (P2) | PR 1: the TABULA building derivation, `description.py`, the model parameters, the window geometries, R7, the golden, the sweeps | – |
| hisim-building-description-eylt.3 (P2) | PR 2: the configuration of §4.5, R1 to R6, `for_description`, the realized record of §4.8 with RenoVisor's reader, tests; closes PR #1253 as superseded | – |
| hisim-building-description-eylt.4 (P2, the author's question) | Q1, decided as D11 | – |
| hisim-building-description-eylt.5 (P2, the author's question) | Q2, decided as D13 | – |
| hisim-building-description-eylt.6 (P2, the author's question) | Q3, decided as D14 | – |
| hisim-building-description-eylt.7 (P2) | the rename of D17, a commit of its own in PR 1 (amendment of D17) | – |
| hisim-declarative-systems-b3b.36 (P3) | every nested config block refuses unknown keys (the general rule behind R5) | – |
| hisim-declarative-systems-b3b.37 (P2) | the schema export renders nested dataclasses; no dependency of this spec (D18) | – |

hisim-building-description-eylt.2 was a duplicate of .1 and is deleted; the number stays unused.

The verification suite's adaptation (no carrier row, `check_origins` gone, its spec's D16 and FR2 replaced) is a bead
of the verification epic hisim-x6c7, created on branch `verification_spec`.
