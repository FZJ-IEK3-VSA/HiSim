> Start with `refurbishment-variants.core.md`; this file is the reference, read it by section.

# The refurbishment variants document — `GET /api/v1/hisim/{version}/refurbishment-variants`

**For:** the RenoVisor frontend (reads), the simulation backend (serves), HiSim
(produces) · **Status:** proposal of 2026-12-05, built on the owner decisions of
2026-12-04 and 2026-12-05 · **Lives in:** HiSim's interface bundle
`hisim/renovisor/interface/`, shipped with every image and served by the backend
per version (owner decision of 2026-12-05) · **The schema:**
[`refurbishment-variants.schema.json`](./refurbishment-variants.schema.json)
(JSON Schema 2020-12, strict) · **A worked example:**
[`refurbishment-variants.example.json`](./refurbishment-variants.example.json)

> Where the other documents named here live: `calculation-request.md`,
> `measure-capabilities.md`, `backend-functions.md` and
> `backend-implementation-spec.md` are the shared specs in `specs/` of
> [renovisorissues](https://jugit.fz-juelich.de/iek-3/groups/urbanmodels/renovisorissues);
> `measures.yaml`, `materials.yaml` and `homeinventory.yaml` are the contract
> repository's files, vendored in `hisim/renovisor/contract/`; `tabula.py` and
> `tabula_measures.yaml` are in `hisim/renovisor/`.

> One concern only: **what the two refurbished states a home inventory can
> choose, `usual_refurb` and `advanced_refurb`, mean for each house HiSim can
> simulate**, said in the contract's own vocabulary — occurrences of measures
> of `measures.yaml`, the form `already_performed_measures` takes. Which
> measures a release implements is the capability document
> ([`measure-capabilities.md`](https://jugit.fz-juelich.de/iek-3/groups/urbanmodels/renovisorissues/-/blob/main/specs/measure-capabilities.md)); what the backend as
> a service can do is [`backend-functions.md`](https://jugit.fz-juelich.de/iek-3/groups/urbanmodels/renovisorissues/-/blob/main/specs/backend-functions.md). This
> document is a third thing and mixes with neither.

## 0. Terms

- **TABULA** — the IEE TABULA / EPISCOPE building typology (www.episcope.eu),
  a table of archetype houses per country. HiSim ships it processed as
  `hisim/inputs/housing/data_processed/episcope-tabula.csv` and parameterises
  its `Building` component from one row of it.
- **Typology** — in TABULA, a kind of building: `SFH` single-family house,
  `TH` terraced house, `MFH` multi-family house, `AB` apartment block. The
  inventory states it verbatim as `building_config.general.tabula_building_type`
  (`calculation-request.md` §3.3.2).
- **Band** — a construction-year class of one country and typology, numbered
  `01`, `02`, … in the code; `IE.N.SFH.05` is Irish single-family houses built
  1967–1977. A house is placed in the band whose years contain its
  `construction_year` (`calculation-request.md` §7.3).
- **Variant** — in TABULA, one refurbishment state of a band: `001` the
  existing, unrefurbished state, `002` the "usual refurbishment", `003` the
  "advanced refurbishment". A full code is
  `<CC>.N.<TYPE>.<NN>.Gen.ReEx.001.<VVV>` (`ES.ME.…` in Spain, §5.9), and the inventory's
  `building_config.general.retrofit_status` selects the variant:
  `unrenovated` → `001`, `usual_refurb` → `002`, `advanced_refurb` → `003`
  (`homeinventory.yaml`; `calculation-request.md` §7.3 step 3).
- **Selectable house** — a `(country, typology, band)` HiSim can place a
  request in: a country the request accepts and that has rows of its region
  (`.N.`, `ES.ME` in Spain), a typology that country carries, a band with a
  `001` row. Today that is IE
  (`SFH` 10 bands, `TH` 9, `AB` 6) and NL (`SFH`, `TH`, `MFH`, `AB`, 6 bands
  each): 49 bands. `ES` is accepted by the request schema and refused by HiSim
  (`location.country.unsupported`) until HiSim has Spanish prices; the
  document says so and carries no Spanish entry until then. The Spanish houses
  are ready (`SFH`, `TH`, `MFH`, `AB`, 6 bands each, §5.9).
- **Sub-element** — TABULA breaks each envelope element into up to three
  parts: `Roof_1`/`Roof_2`, `Wall_1`/`Wall_2`/`Wall_3`, `Floor_1`/`Floor_2`,
  `Window_1`/`Window_2`, `Door_1`, each with its own area (`A_Calc_*`),
  U-value (`U_Actual_*`) and, on a refurbished variant, its own measure
  (`Code_Measure_*`). HiSim's `Building` uses the area-weighted average
  U-value of the sub-elements as the element's (`tabula.py`,
  `ArchetypeEnvelope`).
- **TABULA measure code** — the string in `Code_Measure_<sub-element>` that
  names what the variant did to that part: descriptive in Ireland
  (`IE.Roof.Insulation25cm.01`, `IE.Wall.Fill Bead10cm.01`,
  `IE.Window.PVC arg 3G lowE soft c 05, 16 mm gap.01`), generic in the
  Netherlands (`NL.Wall.Ins.01` usual, `NL.Wall.Ins.02` advanced). `0` means
  nothing was done to that part. Beside the code the row carries the measure's
  type (`Code_MeasureType_*`: `Add`, `Replace`, `ReplaceInsulation`; `null` in the document
  where the row states none), the
  insulation thickness `d_Insulation_Measure_*` (m, two decimals), the added
  thermal resistance `R_Measure_*` (m²K/W; on the row of a U-only code, §5.5,
  the resistance of the whole renovated part instead), the refurbished U-value
  `U_Actual_*` and, for windows, the glazing's solar transmittance
  `g_gl_n_Measure_*`.
- **Measure, option, occurrence** — a measure is an entry of the contract's
  `measures.yaml` (`external_insulation`, `windows`, …), its options are the
  values a measure takes (`thickness_in_mm`, `glazing_panes`, …), and an
  occurrence is an object stating a measure's options for one building: the
  value a key of `already_performed_measures` takes in `homeinventory.yaml`
  ("the measure's stage-0 occurrence").
- **Typology default** — what HiSim takes for a key of the inventory that
  nobody stated, from the row of the house's variant (`calculation-request.md`
  §4). For an insulation key the contract says: "what the TABULA typology
  records for the building's variant. The typology records work on the roof,
  the wall or the floor, not a measure, so the backend assumes one measure for
  each such element … and names it in its report" (`homeinventory.yaml`,
  `already_performed_measures`). **This document is that assumption, written
  out once per house instead of once per report.**

## 1. Rules

1. **HiSim produces the document, static per image.** `python -m
   hisim.renovisor variants --out FILE` writes it; the backend runs the command
   once at version registration, beside `capabilities`, stores the file beside
   `versions.json` and serves it verbatim at
   `GET /api/v1/hisim/{version}/refurbishment-variants` with a strong ETag and
   `Cache-Control: max-age=31536000, immutable`. An image that cannot produce
   it is not registered. Ownership is the capability document's: HiSim
   produces, the backend serves, the frontend reads (owner decision of
   2026-12-04).
2. **The document is a function of the image alone**: the HiSim commit, the
   vendored contract files and the TABULA table. Two builds of one commit are
   byte-identical; it carries no timestamp.
3. **Every variant is expressed as occurrences** of `measures.yaml` measures,
   in the form `already_performed_measures` takes, and in nothing else. The
   measure ids, option names and option values are the vendored catalogue's,
   so the frontend shows them with the words it already has. Two quantities
   of a variant have no contract measure a building can state — the air
   infiltration rate and the thermal-bridging surcharge (renovisorissues #127
   item 12) — and are properties of the variant, not occurrences (§6).
4. **The mapping from TABULA measure codes to measures lives in one file in
   HiSim**, `hisim/renovisor/tabula_measures.yaml` (§5.7): one entry per code,
   or per code with a rule. HiSim's build fails when a selectable refurbished
   row uses a code the file does not map, and when the file maps a code no
   selectable row uses. The rows of a country HiSim still refuses are checked too.
5. **What the document says an element's U-value is, the simulation uses**:
   the value `ArchetypeEnvelope` reads off the `Building`'s own
   `BuildingModelParameters` for that code (`tabula.py`), bit for bit the value a
   request that leaves the element unstated is simulated with. A test holds
   the document to it.
6. **The document agrees with `calculation-request.md` §4 and §7.6.** An
   inventory that states `retrofit_status` and leaves an insulation key null
   is simulated with the variant's row value for that element (§4, "the
   variant's row U-value"). An inventory that also states the occurrence this
   document gives for the element is, under the contract's DRAFT rule, the
   same house: the rule lowers the unrenovated value by the stated layer with
   the series formula of §7.6, and every published layer is the one that
   formula turns into the row's refurbished value. For an added layer
   (measure types `Add` and `ReplaceInsulation`, 259 of the 270 insulation
   entries) that is the layer TABULA added, since TABULA computed the row the
   same way; for a U-only code (seven `Replace` entries, §5.5) it is the layer
   HiSim derives to reach the row's U-value. So the two agree to the rounding
   of the row (§2.2). The four other `Replace` entries — the Irish 70 mm
   phenolic floor, a new floor construction whose U-value TABULA fixes at 0.5
   — are the exception, and §2.2 says what it means. One U-only part gets no
   occurrence: `IE.N.SFH.10`'s `003` floor, whose code says `Floor U=0.15`
   while the row keeps the existing 0.30, so the variant leaves the floor as
   it is and no layer reproduces that (§5.5). Until HiSim
   implements that rule (`calculation-request.md` §3.3.3,
   "[HiSim: not implemented]") the row value stands either way and the stated
   layer is reported `not_implemented_yet`.
7. **A band without the wanted variant falls back to `001`.** HiSim simulates
   `usual_refurb` as the existing state for IE `SFH` and `AB` band `10` and
   every NL band `06` (`tabula.py`, `BuildingCodeSelector._variant`); the
   document says so on that band's `usual_refurb` entry and carries the `001`
   values under it, so a consumer reading `usual_refurb` always finds what a
   run uses.
8. **The schema is strict.** Every key HiSim always writes is required, no
   undeclared key is admitted, and HiSim validates its output against
   `refurbishment-variants.schema.json` before writing it, as it does the
   capability document against its OpenAPI file. The occurrences are also
   validated against the contract's expanded inventory schema
   (`resolve_inventory_measures.py`), one synthetic inventory per variant, so
   the document cannot state an option the contract refuses.

## 2. What the document is for

### 2.1 The question it answers

A homeowner is asked for `retrofit_status`: unrenovated, usual refurbishment,
advanced refurbishment. Today the frontend can only show the three words. What
they mean is in TABULA — as the usual refurbishment, a 250 mm loft roll, a
bead-filled cavity and PVC double glazing for an Irish 1970s house; 90 mm on
the walls and the floor, 150 mm on the roof and double glazing for a Dutch
one — and HiSim is the only
party that reads TABULA. This document lets the frontend show, beside the
radio button, what each answer makes of the user's house: which measures the
house is then taken to have, with what thickness, and what the envelope's
U-values and air tightness become.

### 2.2 Its place beside the inventory and the request

The inventory holds two ways of saying what a house's envelope is: the variant
(`retrofit_status`, a coarse statement covering every element at once) and the
occurrences under `already_performed_measures` plus the element blocks' stated
U-values (a fine statement per element). `calculation-request.md` §4 fixes
how HiSim combines them: a stated U-value is used verbatim; an element with
neither a U-value nor an insulation occurrence takes the variant's row value;
an element with an insulation occurrence and no U-value is, once the DRAFT
rule is implemented, the unrenovated row value lowered by the stated layer.

This document is the bridge between the two statements. For every selectable
house and each of the two refurbished variants it says which occurrence per
element the variant stands for. Three consequences the frontend can rely on:

- **Showing.** The occurrences are what a run with that `retrofit_status`
  simulates, so the display is honest: no "typical" figures from a second
  source.
- **Prefilling.** The frontend may copy a variant's `already_performed_measures`
  object into an inventory, as the starting point a user then corrects
  ("yes, but the attic got 300 mm, not 250"). The copied occurrences name the
  same measures the contract's DRAFT rule says the backend assumes for the
  variant, so stating them settles the elements without changing the house,
  and a corrected thickness changes it by exactly that correction.
- **No double counting.** The row's refurbished U-value already contains the
  layer the occurrence describes. The DRAFT rule starts from the unrenovated
  value, not from the variant's, precisely so that a stated occurrence is not
  applied on top of a row that holds it already; the document's
  `u_value_unrenovated_in_watt_per_m2_per_kelvin` beside each measure entry is
  that starting value. A consumer that adds the occurrence's resistance to the
  variant's U-value counts the layer twice.
- **One known divergence.** Where TABULA replaced a construction rather than
  adding a layer and states the new construction's thickness (the Irish
  advanced refurbishment's 70 mm phenolic floor, `measure_type` `Replace`, four
  bands), the row's U-value is the new construction's, 0.5, and the series
  formula over the old floor gives 0.33–0.38. A prefilled occurrence is then
  simulated, once the DRAFT rule is implemented, as a slightly better floor
  than the variant; the `tabula.measure_code` says which entries these are.
  The seven U-only `Replace` entries are no divergence: their layer is derived
  so that the series formula gives the row's value (§5.5). For every entry but
  the four phenolic floors the published layer, added to the unrenovated part,
  gives the row's U-value within 0.005 W/(m²K), and within 0.006 on a Spanish
  roof, whose corrected U-value has two decimals only (checked over the whole
  document, T-SER).

The document does not change what HiSim does with a request. It describes it.

### 2.3 What it does not cover

Nothing but the envelope. TABULA's refurbished variants also change the
heating and hot-water system (`Code_SysH_*`, `Code_SysW_*`) and the
ventilation; those are not the `retrofit_status` the inventory asks about — it
is defined as the "envelope refurbishment level" — and HiSim takes the
installations from `already_performed_measures` alone, never from the variant
(`calculation-request.md` §3.3.6). A later revision may add them as a separate
block if the owner wants the frontend to show them; it would be a new section
of the same document, not a change to this one.

## 3. How it is produced

1. Read the TABULA table as `tabula.py` does; take every band of
   `TabulaIndex.bands()` whose country is one the request accepts and HiSim
   serves (`Country` minus the refused `ES`). That is the set of selectable
   houses; the document lists exactly those bands, nothing more.
2. For each band and each of the three `retrofit_status` values, select the
   row as `BuildingCodeSelector` would (`001`, `002`, `003`; `001` with the
   fallback note where the band lacks `002`), and build its
   `ArchetypeEnvelope`: the five element U-values HiSim simulates, with their
   origins, the air infiltration rate and the thermal-bridging surcharge.
3. For each refurbished row, walk the ten sub-elements. A sub-element with
   `Code_Measure_*` = `0` or an area `A_Calc_*` of `0` contributes nothing
   (§5.4). Every other one has a code, and the code has an entry in
   `tabula_measures.yaml` (rule 4); apply the entry (§5) to get the measure id
   and the occurrence, and record the row's figures for that part as the
   entry's `tabula` block.
4. Derive the flat `already_performed_measures` object of the variant from the
   element entries (§4.5).
5. Validate (rule 8) and write.

The command reads nothing but the image: the vendored `measures.yaml` and
`materials.yaml` (`hisim/renovisor/contract/`, pinned in `PINNED.yaml`), the
TABULA table and the mapping file. There is no probe run and no simulation; the
build takes seconds.

## 4. The shape

The schema file is normative; this section says what each part is for. Paths
are spelled as the schema spells them.

### 4.1 Top level

```json
{
  "schema_version": 1,
  "engine": "hisim",
  "engine_version": "hisim-<commit>",
  "translator": {
    "version": "7.10.0",
    "commit": "<commit>",
    "hisim_commit": "<commit>",
    "request_schema_version": 2,
    "contract": {
      "commit": "a2dc2f4f24c969afc6e9334e6cdb999926f87d79",
      "home_inventory_version": "sha256:…",
      "measures_version": "sha256:…",
      "materials_version": "sha256:…"
    },
    "tabula_dataset": {
      "file": "hisim/inputs/housing/data_processed/episcope-tabula.csv",
      "sha256": "…"
    }
  },
  "countries": [ … ],
  "unsupported_countries": [
    {
      "country_code": "ES",
      "problem_code": "location.country.unsupported",
      "note": "a dwelling in 'ES' cannot be calculated yet: HiSim does not simulate closed roller shutters in a Spanish summer yet"
    }
  ]
}
```

`translator` is the mapping report's header (`calculation-request.md` §8):
the contract block names the commit and the three file hashes the occurrences
are written against, which the frontend compares with its own checkout (§7,
item 1). `tabula_dataset` identifies the
table, so that a changed table changes the document visibly. `countries`
holds one entry per served country, `unsupported_countries` one per country
the request schema admits and HiSim refuses, with the problem code a request
would get — the capability document's `unsupported` status, said once per
country rather than once per probe.

### 4.2 Country, typology, band

```json
{
  "country_code": "IE",
  "typologies": [
    {
      "tabula_building_type": "SFH",
      "bands": [
        {
          "band": "05",
          "construction_year_from": 1967,
          "construction_year_to": 1977,
          "tabula_code_stem": "IE.N.SFH.05.Gen.ReEx.001",
          "variants": {
            "unrenovated": { … },
            "usual_refurb": { … },
            "advanced_refurb": { … }
          }
        }
      ]
    }
  ]
}
```

Bands are in code order; `construction_year_to` is `null` for the open-ended
newest band (TABULA writes `9999`). A consumer finds a house's band the way
HiSim does: the band whose years contain the construction year, else the
nearest (`calculation-request.md` §7.3 step 2). The keys of `variants` are the
three values of `retrofit_status`, so a consumer reads the user's answer off
the object directly; all three are always present.

### 4.3 Variant

```json
{
  "retrofit_status": "usual_refurb",
  "tabula_variant": "002",
  "tabula_code": "IE.N.SFH.05.Gen.ReEx.001.002",
  "fallback": null,
  "air_infiltration_rate_per_hour": 0.2,
  "thermal_bridging_surcharge_in_watt_per_m2_per_kelvin": 0.15,
  "thermal_bridging_surcharge_origin": "tabula_row",
  "elements": { "roof": { … }, "facade": { … }, "floor": { … }, "window": { … }, "door": { … } },
  "already_performed_measures": { … }
}
```

- `tabula_variant` and `tabula_code` are the row simulated. On a band without
  the wanted variant they are the `001` row's, and `fallback` is
  `{"retrofit_status": "unrenovated", "note": "…"}` with HiSim's own
  sentence (`tabula.py`, `_variant`); elsewhere `fallback` is `null`.
- `air_infiltration_rate_per_hour` is the row's `n_air_infiltration`;
  `thermal_bridging_surcharge_in_watt_per_m2_per_kelvin` is what the
  `Building` uses: the row's `delta_U_ThermalBridging`, or HiSim's constant
  0.1 where the row says `0` and HiSim's corrections do not confirm it
  (`TabulaBuildingDerivation`, `THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_…`), which
  `thermal_bridging_surcharge_origin` says: `tabula_row` or
  `hisim_default_for_zero_row`. Every NL row says `0`, so every NL variant
  carries 0.1 with the second origin. See §6.
- `tabula_row_notes` is there only where HiSim corrects the row or a value of
  it is unusual: one sentence each, for example on a Spanish roof (§5.9).
- `elements` has the five keys of `building_config.envelope_details`, always.
- `already_performed_measures` is the flat, inventory-shaped object (§4.5):
  one key per measure id the variant stands for. On `unrenovated` and on a
  fallback it is `{}`.

### 4.4 Element and measure entry

```json
{
  "u_value_in_watt_per_m2_per_kelvin": 0.32,
  "u_value_origin": "TABULA row, area-weighted U_Actual_Wall_1 / U_Actual_Wall_2 / U_Actual_Wall_3",
  "measures": [
    {
      "id": "cavity_wall_insulation",
      "options": {
        "material": "eps_beads",
        "fill_extent_in_percent": 100,
        "declared_thermal_conductivity_in_w_per_m_k": 0.0391
      },
      "tabula": {
        "sub_element": "Wall_1",
        "measure_code": "IE.Wall.Fill Bead10cm.01",
        "measure_type": "Add",
        "mapping_rule": "code",
        "area_in_m2": 90.3,
        "insulation_thickness_in_mm": 100,
        "thickness_origin": "tabula_row",
        "added_thermal_resistance_in_m2_k_per_w": 2.56,
        "u_value_unrenovated_in_watt_per_m2_per_kelvin": 1.78,
        "u_value_in_watt_per_m2_per_kelvin": 0.32,
        "target_u_value_in_watt_per_m2_per_kelvin": null,
        "g_value": null
      }
    }
  ]
}
```

- `u_value_in_watt_per_m2_per_kelvin` and `u_value_origin` are the element's
  `ElementDefault` (`tabula.py`): the value the `Building` uses for a request
  that leaves the element unstated, and HiSim's sentence saying where it comes
  from. For a door the row does not state (`A_Door_1` = `0`, Irish rows such
  as `IE.N.SFH.05`), the value is HiSim's estimate for a request without a
  door area — the mean door U-value of the country's rows of that variant —
  and the origin says so; a request that states `door.area_in_m2` can get
  another estimate (`calculation-request.md` §3.3.3), which the static
  document cannot know. The transmission adjustment factor is not restated:
  it is the row's for a defaulted floor, facade and roof, and 1 for the
  openings, as §3.3.3 says.
- `measures` lists one entry per sub-element the variant did something to
  (§5.4), in sub-element order; empty on `unrenovated` and on an element the
  variant left alone (the Irish usual refurbishment never touches the floor).
- `id` is the measure, `options` its occurrence, in the exact form the
  inventory's key takes; `installation_year` is never stated, because TABULA
  does not say when (unknown, which the contract distinguishes from the
  construction year).
- `tabula` is provenance: what the row says about that part, so that the
  frontend can show the code's own words ("Ext cladding 90 mm") and the
  verifier can recompute the occurrence. `insulation_thickness_in_mm` is
  `d_Insulation_Measure_*` × 1000 as the row has it (`null` for windows and
  doors), and `thickness_origin` says where the occurrence's
  `thickness_in_mm` comes from: `tabula_row` (that column), `mapping_file`
  (the code's own figure, §5.5) or `derived_from_resistance` (a U-only code,
  §5.5); `null` for windows and doors.
  `added_thermal_resistance_in_m2_k_per_w` is `R_Measure_*` (on a U-only
  code's row the whole renovated part's resistance, not the layer's, §5.5);
  `u_value_unrenovated_…` is the `001` row's `U_Actual_*` of the same
  sub-element, the value the DRAFT rule starts from (§2.2); `g_value` is
  `g_gl_n_Measure_*` for a window and `null` otherwise;
  `target_u_value_…` is the U-value a U-only code names (§5.5) and `null`
  otherwise; `mapping_rule` says how the entry in `tabula_measures.yaml`
  resolved the code: `code` (the entry names the measure), `roof_type`,
  `cellar_condition`.

### 4.5 The flat `already_performed_measures` object

The object the frontend can paste: one key per measure id, each the occurrence
of §4.4. Derived from `elements` by one rule: where a measure id occurs on two
sub-elements of one element (`IE.N.SFH.04` usual: `Wall_1` 100 mm EPS and
`Wall_2` 70 mm cladding, both `external_insulation`), the key takes the
occurrence of the sub-element with the larger area, and the entries under
`elements` keep both. Two different ids on one element (`IE.N.TH.04` usual:
dry lining on `Wall_1`, bead fill on `Wall_2`) are two keys. A measure id
never occurs on two elements (each insulation measure has one
`envelope_element`). HiSim holds the object to the rule with a test.

The object holds only the keys the variant sets: the envelope insulation
measures, `windows` and `external_doors`. It says nothing about the
installations, and nothing about an element the variant left alone — a missing
key is the inventory's "nobody has said", which leaves the variant's row value
in force (§4 of the request spec), exactly what the variant does for that
element.

## 5. The mapping from TABULA codes to measures

Decided by the owner on 2026-12-04 except where marked; the facts behind each
rule are in the table (§5.8).

### 5.1 Roofs

The measure is chosen by what the code says, and by the row's `Code_RoofType`
where the code says nothing but a thickness or a U-value:

| Code says                                | Measure                       | Why                                                                                                                                                                                                                                                                                                                                                                     |
| ---------------------------------------- | ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Flat roof insulation … (rigid urethane)` | `warm_roof_insulation`        | insulation on a flat roof deck; the code names it, whatever the building's roof type (it sits on `Roof_2`, a flat part, of Irish houses whose `Code_RoofType` is `UC`)                                                                                                                                                                                                  |
| `Insulation rafter upgrade … + plasterboard` | `rafter_insulation`           | between and under the rafters, as the code says                                                                                                                                                                                                                                                                                                                         |
| `Insulation<N>cm`, `Roof U=…`, `NL.Roof.Ins.0N` | by `Code_RoofType`            | `UC` (upper ceiling; the thermal envelope is the top-floor ceiling under an unheated attic) → `rolled_out_attic_insulation`; `FR` (flat roof) → `warm_roof_insulation`; `TR` (tilted roof; the envelope is the slope) → `rafter_insulation`                                                                                                                              |

**`UC` → `rolled_out_attic_insulation`, not `top_floor_ceiling_insulation`**
(owner decision of 2026-12-05, on this spec's recommendation). `measures.yaml`
describes
`rolled_out_attic_insulation` as "the ceiling under the attic, insulated from
above"; `homeinventory.yaml` requires an attic that is `unconditioned` for it
and one that is "not `conditioned`" for `top_floor_ceiling_insulation`, which
is the measure for a ceiling with no attic above it to roll anything out in
(boards or blown-in fill from below; its `materials.yaml` products are blown-in
cellulose and boards, the rolled-out measure's are glass-wool rolls). Every
`UC` row among the selectable refurbished rows is Irish and states
`Code_AtticCond` = `N`, an unheated attic (the table as a whole has `UC` rows
of other countries and other attic conditions too), and the Irish codes `Insulation10cm` … `Insulation25cm` are the loft
roll laid between and over the ceiling joists that the national grant schemes
call attic insulation.

### 5.2 Walls

| Code says                      | Measure                           | Options from the code                                                                   |
| ------------------------------ | --------------------------------- | --------------------------------------------------------------------------------------- |
| `Fill Bead <N>cm`              | `cavity_wall_insulation`          | `material: eps_beads`, `fill_extent_in_percent: 100` (owner: the fill is complete)      |
| `EWI - 100mm EPS`              | `external_insulation`             | `material: eps_rigid_board`                                                             |
| `EWI 40 mm vacum boards`       | `external_insulation`             | no material (vacuum insulation panels have no `materials.yaml` row); conductivity only  |
| `Ext cladding <N> mm`          | `external_insulation`             | no material named                                                                       |
| `<N> mm Drylining`             | `internal_dry_lining_insulation`  | no material named                                                                       |
| `Wall U = …`                   | `external_insulation`             | the wall measure the contract's typology default assumes (`homeinventory.yaml`: "for the wall, `external_insulation`"); thickness derived (§5.5) |
| `NL.Wall.Ins.01` / `.02`       | `external_insulation`             | no material named                                                                       |

A cavity fill's occurrence states no `thickness_in_mm` — the measure has no
such option since contract `7df3b02` and derives the thickness of a fill from
`facade.cavity_width_in_mm` × `fill_extent_in_percent` / 100. The document
keeps the fill's thickness in `tabula.insulation_thickness_in_mm` (50, 60 or
100 for the three Irish codes). Prefilling `cavity_wall_insulation` also
states `facade.cavity_wall_exists: true` and `facade.cavity_width_in_mm` = the
fill's `tabula.insulation_thickness_in_mm`: HiSim refuses a cavity fill on an
inventory that states no cavity wall (`inventory.contradiction`), and the
width makes the arithmetic reproduce the row.

### 5.3 Floors

By the row's `Code_CellarCond` where the code does not say: `N` (an unheated
cellar or crawl space below the floor) → `basement_ceiling_insulation`; `-`
(no cellar, the floor is on the ground) → `solid_ground_floor_insulation`.
The one Irish code that names the position, `70mm rigid phenolic board fitted
to the ceilig of unh space` (`IE.N.AB.04`, whose `Code_CellarCond` is `-`), is
`basement_ceiling_insulation` (owner). Material where the code names one:
phenolic → `phenolic_rigid_board`.

Every NL `AB` and `MFH` band has `Code_CellarCond` `N` and every NL `SFH` and
`TH` band `-`, so Dutch flats get `basement_ceiling_insulation` and Dutch
houses `solid_ground_floor_insulation`. A Dutch house with a crawl space under
a timber floor would, by the contract's own fit rule, be
`suspended_ground_floor_insulation`; TABULA's `-` does not distinguish it, and
the document follows TABULA. A frontend that prefills the occurrence into an
inventory stating `floor.suspended: true` has to swap the id, since the
contract refuses `solid_ground_floor_insulation` on a suspended floor.

### 5.4 Which sub-elements count

A sub-element whose code is `0` did nothing. A sub-element whose area
`A_Calc_*` is `0` carries no weight in the area-weighted U-value and is left
out even when it has a code (NL rows put the generic code on every part,
`Floor_2`, `Wall_2`, `Roof_2`, with area `0`; `IE.N.TH.04`'s `Roof_2` has
`Insulation25cm` and area `0`). The entries that remain are the parts the
simulated U-value is made of.

### 5.5 Options of an insulation occurrence

- `thickness_in_mm` = `d_Insulation_Measure_*` × 1000, an integer (owner,
  2026-12-04), except where the code's own words name a thickness the
  two-decimal column rounds away; then the mapping file states the code's
  figure (owner, 2026-12-05; below).
- `declared_thermal_conductivity_in_w_per_m_k` = the thickness in metres /
  `R_Measure_*`, rounded to four decimal places (owner). The pair reproduces
  the row's added resistance, which is what the DRAFT rule's formula needs,
  so the simulated U-value stays TABULA's whichever thickness is stated. A
  U-only code is the exception (below).
- `material` only where the code names one (owner): EPS board →
  `eps_rigid_board`, bead → `eps_beads`, rigid urethane → `pir_rigid_board`,
  phenolic → `phenolic_rigid_board`. Each is a `materials.yaml` row whose
  `measures` lists the measure (checked at build). Vacuum boards, cladding,
  dry lining, the Irish loft rolls and every Dutch code name no row: no
  `material`, the conductivity stands alone, which the contract allows (the
  DRAFT rule takes the material's conductivity only "without a declared
  conductivity").
- `installation_year` is never stated (§4.4).
- `fill_extent_in_percent: 100` on a cavity fill (owner).

**U-only codes** (`IE.Wall.Wall U = 0.14.01`, `IE.Roof.Roof U=0.10.00`,
`IE.Floor.Floor U=0.15.01`, …: ten codes, all on the newest Irish bands `10`
and all variant `003`, six of them insulation and four windows and doors):
the row states `d_Insulation_Measure_*` = `0` for every insulation one of
them, so no thickness can be read off the row. Their `measure_type` is
`Replace`, and their `R_Measure_*` is not an added layer: it is 1 /
`U_Actual_*`, the resistance of the whole renovated part (7.69 = 1/0.13,
5.56 = 1/0.18, 10.0 = 1/0.10, 7.14 = 1/0.14, 3.57 = 1/0.28, 3.33 = 1/0.30).
**Owner decision of 2026-12-05: derive one**, in the form of 2026-12-11: the
layer that, added to the unrenovated part, gives the row's U-value. HiSim
assumes a conductivity of 0.035 W/(m·K), typical of EPS and mineral wool, and
states `thickness_in_mm` = (1 / `U_Actual_*` of the row − 1 / `U_Actual_*` of
the `001` row) × 0.035 × 1000, rounded half up to whole millimetres, with
`declared_thermal_conductivity_in_w_per_m_k` = 0.035. The layer reproduces
the resistance it must add within the rounding of a millimetre (at most
0.014 m²K/W), so the DRAFT rule's arithmetic gives the row's refurbished value
within 0.0005 W/(m²K) (T-SER). The provenance says the thickness is HiSim's,
not TABULA's: `tabula.insulation_thickness_in_mm` keeps the row's `0`,
`tabula.thickness_origin` is `derived_from_resistance`,
`tabula.added_thermal_resistance_in_m2_k_per_w` keeps `R_Measure_*` as the row
has it, and the code's figure is carried as
`tabula.target_u_value_in_watt_per_m2_per_kelvin`, so the frontend can show
"insulated to U = 0.14 W/(m²K)". The element's measure is chosen by the
element's rule (§5.1–5.3). Where the code's figure and `U_Actual_*` differ
(`IE.Floor.Floor U=0.14.01` has `U_Actual` 0.28), the element carries
`U_Actual`, the value HiSim simulates, and the layer is derived to reach it.

The five derived thicknesses (seven entries; `IE.N.AB.10` has two roof and two
wall parts): `Roof U=0.13` 50 mm (0.16 → 0.13), `Wall U = 0.18` 28 mm
(0.21 → 0.18), `Roof U=0.10` 131 mm (0.16 → 0.10), `Wall U = 0.14` 83 mm
(0.21 → 0.14), `Floor U=0.14` 28 mm (0.36 → 0.28) (§5.8).

**`IE.N.SFH.10`'s `003` floor gets no occurrence.** Its code says
`Floor U=0.15`, but the row's `U_Actual_Floor_1` is 0.30, the existing state's
value: in the simulation the variant does nothing to the floor, and no layer
added to it gives 0.30 again. HiSim publishes no measure entry for this part,
so the variant's floor carries no measures and the flat object no floor key,
and a test pins it. It is the one part of a selectable refurbished row with a
code that the document leaves out for this reason; `tabula_measures.yaml`
keeps the code's entry, because the row uses it.

**Where the code's words and `d` disagree.** The table stores `d` with two
decimals: `77.5 mm Drylining` and `82.5 mm Drylining` are `0.08`,
`Ext cladding 90 mm` is `0.10`, the `75mm` rafter upgrade is `0.08`. **Owner
decision of 2026-12-05: the code's own figure is stated**, by a
`thickness_in_mm` on the mapping-file entry (78, 83, 90 and 75; the contract's
option is an integer, so the two half-millimetre codes are rounded up), and
the conductivity follows from that figure, `thickness / 1000 / R` (0.0248,
0.0247, 0.0207, 0.0314), so `R` and the simulated U-value stay TABULA's.
`tabula.thickness_origin` is `mapping_file` on these four and
`tabula.insulation_thickness_in_mm` keeps the column's 80, 80, 100 and 80.

### 5.6 Windows and doors

`windows` (the measure, a key every inventory states; the occurrence is the
windows in place):

| Option                                   | From                                                                                                                                                                                                                   |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `u_value_in_watt_per_m2_per_kelvin`      | `U_Actual_Window_*` of the sub-element (owner)                                                                                                                                                                         |
| `glazing_panes`                          | the code where it says (`2G` → 2, `3G` → 3); for the Dutch codes and the U-only Irish codes by HiSim's rule from the U-value: U ≤ 1.0 → 3, 1.0 < U ≤ 3.0 → 2, U > 3.0 → 1 (owner, 2026-12-05)                          |
| `low_emissivity_coating`                 | `true` where the code says `lowE`; for the other codes by HiSim's rule: `true` where U ≤ 2.2 (no uncoated double unit reaches that), unstated otherwise (owner, 2026-12-05)                                           |
| `frame_material`                         | `plastic` where the code says `PVC` (the contract's word for PVC and uPVC); unstated otherwise — TABULA's Dutch codes and the U-only Irish ones name no frame                                                            |
| `condition`, `installation_year`         | unstated                                                                                                                                                                                                               |

`external_doors` (the measure, a key every inventory states): `u_value_…` =
`U_Actual_Door_1`; `frame_material: plastic` where the code says `PVC door`;
`glazing_panes`, `condition`, `installation_year` unstated. Where a refurbished
row states a door U-value of `0` with a door area above `0` (every NL `002`
row; TABULA's usual refurbishment leaves the Dutch door alone and records
nothing for it), the element's value is what HiSim simulates: the row's own
unrefurbished `U_Door_1` (3.5, 1.65 or 2.0 W/(m²K)), with the origin `TABULA row,
U_Door_1, because U_Actual_Door_1 is 0 and the row states no door measure`
(see §10.4). The element has no `external_doors` entry, because the row names
no door measure.

### 5.7 The mapping file, `hisim/renovisor/tabula_measures.yaml`

One entry per TABULA measure code a selectable refurbished row uses. The
entry names the measure, or the rule that chooses it, and the options the
code itself fixes; everything numeric comes from the row by §5.5 and §5.6 and
is not repeated here.

```yaml
# TABULA measure code -> contract measure. One entry per code a selectable
# refurbished row (variant 002 or 003 of a band HiSim can place a request in)
# uses, the rows of a country HiSim still refuses included; the build fails on
# a code without an entry and on an entry without a code. `measure` is a
# measure id of the vendored measures.yaml or one of the rules `by_roof_type`
# (Code_RoofType: UC -> rolled_out_attic_insulation,
# FR -> warm_roof_insulation, TR -> rafter_insulation) and
# `by_cellar_condition` (Code_CellarCond: N -> basement_ceiling_insulation,
# - -> solid_ground_floor_insulation). `material` is a materials.yaml asp_id
# whose row lists the measure. `options` are the option values the code's
# words fix; thickness, conductivity and U-values come from the row, except
# that `thickness_in_mm` states the code's own figure where the table's
# two-decimal d column rounds it away (the conductivity then follows from it),
# and that a U-only code (d = 0) gets a thickness derived at the assumed
# conductivity 0.035 W/(m K), which `derive_thickness` marks: the layer that,
# added to the 001 construction, gives the row's U-value,
# (1/U_row - 1/U_001) x 0.035. TABULA's R of such a row is 1/U of the whole
# renovated construction, not an added layer.
codes:
  "IE.Roof.Insulation25cm.01":
    measure: by_roof_type
  "IE.Roof.Flat roof insulation 110mm (rigid urethane).01":
    measure: warm_roof_insulation
    material: pir_rigid_board
  "IE.Roof.Insulation rafter upgrade (75mm insulation) + plasterboard.01":
    measure: rafter_insulation
    thickness_in_mm: 75 # the column says 0.08
  "IE.Roof.Roof U=0.13.00":
    measure: by_roof_type
    derive_thickness: true # d = 0: (1/0.13 - 1/0.16) m2K/W x 0.035 -> 50 mm
  "IE.Wall.Fill Bead10cm.01":
    measure: cavity_wall_insulation
    material: eps_beads
    options: { fill_extent_in_percent: 100 }
  "IE.Wall.EWI - 100mm EPS.01":
    measure: external_insulation
    material: eps_rigid_board
  "IE.Wall.EWI 40 mm vacum boards.01":
    measure: external_insulation
  "IE.Wall.Ext cladding 90 mm .01":
    measure: external_insulation
    thickness_in_mm: 90 # the column says 0.10
  "IE.Wall.77.5 mm Drylining .01":
    measure: internal_dry_lining_insulation
    thickness_in_mm: 78 # the column says 0.08; the option is an integer
  "IE.Wall.Wall U = 0.14.01":
    measure: external_insulation
    derive_thickness: true # d = 0: (1/0.14 - 1/0.21) m2K/W x 0.035 -> 83 mm
  "IE.Floor.70mm rigid phenolic board.01":
    measure: by_cellar_condition
    material: phenolic_rigid_board
  "IE.Floor.70mm rigid phenolic board fitted to the ceilig of unh space.01":
    measure: basement_ceiling_insulation
    material: phenolic_rigid_board
  "IE.Window.PVC arg 3G lowE soft c 05, 16 mm gap.01":
    measure: windows
    options: { glazing_panes: 3, frame_material: plastic, low_emissivity_coating: true }
  "IE.Window.Window U=0.7.01":
    measure: windows # glazing_panes and low_emissivity_coating by the U-value rule
  "IE.Door.PVC door.01":
    measure: external_doors
    options: { frame_material: plastic }
  "NL.Wall.Ins.02":
    measure: external_insulation
  "NL.Floor.Ins.01":
    measure: by_cellar_condition
  # … one entry per code; 61 today, the 17 Spanish ones in §5.9
```

Build-time checks (HiSim tests, marker `base`): every code of a selectable
refurbished row has an entry and every entry a code (two-way, as
`not_implemented_yet.yaml` is held); every `measure` is an id of the vendored
catalogue, or one of the two rules; every `material` is an
`asp_id` of the vendored `materials.yaml` whose `measures` lists the measure
the entry resolves to; every option name and value under `options` is the
measure's; `derive_thickness` is set exactly on the codes whose rows state
`d` = `0`, and `thickness_in_mm` only on a code whose row states `d` > `0`.
A changed TABULA table or catalogue that breaks any of these fails HiSim's
build, not a run.

### 5.8 The 44 Irish and Dutch codes

Every code the Irish and Dutch rows use (92 refurbished rows: IE 48, NL 44; the
17 Spanish codes are in §5.9), with the measure it maps to and how many
sub-element uses it has in the table
(zero-area uses included; the document drops those by §5.4).

| TABULA measure code                                                        | Uses | Measure                            | Material                 | Notes                                        |
| -------------------------------------------------------------------------- | ---: | ---------------------------------- | ------------------------ | -------------------------------------------- |
| `IE.Roof.Insulation10cm.01`                                                |    4 | `rolled_out_attic_insulation` (UC) | —                        | λ 0.0380                                     |
| `IE.Roof.Insulation15cm.01`                                                |    4 | `rolled_out_attic_insulation` (UC) | —                        | λ 0.0390                                     |
| `IE.Roof.Insulation20cm.01`                                                |    8 | `rolled_out_attic_insulation` (UC) | —                        | λ 0.0400                                     |
| `IE.Roof.Insulation25cm.01`                                                |   22 | `rolled_out_attic_insulation` (UC) | —                        | λ 0.0400; 2 zero-area uses                   |
| `IE.Roof.Flat roof insulation 60mm (rigid urethane).01`                    |    5 | `warm_roof_insulation`             | `pir_rigid_board`        | λ 0.0276                                     |
| `IE.Roof.Flat roof insulation 110mm (rigid urethane).01`                   |   13 | `warm_roof_insulation`             | `pir_rigid_board`        | λ 0.0264                                     |
| `IE.Roof.Insulation rafter upgrade (75mm insulation) + plasterboard.01`    |    1 | `rafter_insulation`                | —                        | 75 mm from the code (`d` 0.08); λ 0.0314     |
| `IE.Roof.Insulation rafter upgrade (100mm insulation) + plasterboard.01`   |    1 | `rafter_insulation`                | —                        |                                              |
| `IE.Roof.Roof U=0.10.00`                                                   |    2 | `warm_roof_insulation` (FR)        | —                        | U-only, `IE.N.AB.10`; U 0.16 → 0.10: 131 mm derived (R 10.0 = 1/U) |
| `IE.Roof.Roof U=0.13.00`                                                   |    1 | `rolled_out_attic_insulation` (UC) | —                        | U-only, `IE.N.SFH.10`; U 0.16 → 0.13: 50 mm derived (R 7.69 = 1/U) |
| `IE.Wall.Fill Bead 5cm.01`                                                 |    7 | `cavity_wall_insulation`           | `eps_beads`              | extent 100 %                                 |
| `IE.Wall.Fill Bead 6cm.01`                                                 |    3 | `cavity_wall_insulation`           | `eps_beads`              | extent 100 %                                 |
| `IE.Wall.Fill Bead10cm.01`                                                 |    2 | `cavity_wall_insulation`           | `eps_beads`              | extent 100 %                                 |
| `IE.Wall.EWI - 100mm EPS.01`                                               |    8 | `external_insulation`              | `eps_rigid_board`        | λ 0.0310                                     |
| `IE.Wall.EWI 40 mm vacum boards.01`                                        |    2 | `external_insulation`              | —                        | λ 0.0080, no row                             |
| `IE.Wall.Ext cladding 70 mm .01`                                           |    1 | `external_insulation`              | —                        |                                              |
| `IE.Wall.Ext cladding 80 mm .01`                                           |    6 | `external_insulation`              | —                        |                                              |
| `IE.Wall.Ext cladding 90 mm .01`                                           |   10 | `external_insulation`              | —                        | 90 mm from the code (`d` 0.10); λ 0.0207     |
| `IE.Wall.Ext cladding 100 mm .01`                                          |    5 | `external_insulation`              | —                        |                                              |
| `IE.Wall.50 mm Drylining .01`                                              |    4 | `internal_dry_lining_insulation`   | —                        |                                              |
| `IE.Wall.77.5 mm Drylining .01`                                            |    5 | `internal_dry_lining_insulation`   | —                        | 78 mm from the code (`d` 0.08); λ 0.0248     |
| `IE.Wall.82.5 mm Drylining .01`                                            |    5 | `internal_dry_lining_insulation`   | —                        | 83 mm from the code (`d` 0.08); λ 0.0247     |
| `IE.Wall.Wall U = 0.14.01`                                                 |    2 | `external_insulation`              | —                        | U-only, `IE.N.AB.10`; U 0.21 → 0.14: 83 mm derived (R 7.14 = 1/U) |
| `IE.Wall.Wall U = 0.18.01`                                                 |    1 | `external_insulation`              | —                        | U-only, `IE.N.SFH.10`; U 0.21 → 0.18: 28 mm derived (R 5.56 = 1/U) |
| `IE.Floor.70mm rigid phenolic board.01`                                    |    4 | `solid_ground_floor_insulation` (-) | `phenolic_rigid_board`   | λ 0.0350 as the row has it                   |
| `IE.Floor.70mm rigid phenolic board fitted to the ceilig of unh space.01`  |    2 | `basement_ceiling_insulation`      | `phenolic_rigid_board`   | λ 0.0210                                     |
| `IE.Floor.Floor U=0.14.01`                                                 |    1 | `solid_ground_floor_insulation` (-) | —                        | U-only, `IE.N.AB.10`; U 0.36 → 0.28 (not the code's 0.14): 28 mm derived (R 3.57 = 1/U) |
| `IE.Floor.Floor U=0.15.01`                                                 |    1 | `solid_ground_floor_insulation` (-) | —                        | U-only, `IE.N.SFH.10`; the row keeps the existing U 0.30: no occurrence (§5.5) |
| `IE.Window.PVC air 2G lowE  hard c.15, 16mm gap.01`                        |   19 | `windows`                          | —                        | 2 panes, plastic, low-E; U 2.0, g 0.72       |
| `IE.Window.PVC arg 3G lowE soft c 05, 16 mm gap.01`                        |   19 | `windows`                          | —                        | 3 panes, plastic, low-E; U 1.3, g 0.57       |
| `IE.Window.Window U=0.7.01`                                                |    1 | `windows`                          | —                        | U 0.7 → 3 panes by rule                      |
| `IE.Window.Window U=1.2.01`                                                |    1 | `windows`                          | —                        | U 1.2 → 2 panes by rule                      |
| `IE.Door.PVC door.01`                                                      |   24 | `external_doors`                   | —                        | plastic; U 1.6                               |
| `IE.Door.Door U=1.2.01`                                                    |    1 | `external_doors`                   | —                        | U 1.2                                        |
| `IE.Door.Door U=1.8.01`                                                    |    1 | `external_doors`                   | —                        | U 1.8                                        |
| `NL.Roof.Ins.01`                                                           |   40 | by roof type (FR / TR)             | —                        | 150 mm, R 3.5; 15 zero-area uses             |
| `NL.Roof.Ins.02`                                                           |   48 | by roof type (FR / TR)             | —                        | 210 mm, R 6.0; 18 zero-area uses             |
| `NL.Wall.Ins.01`                                                           |   40 | `external_insulation`              | —                        | 90 mm, R 3.5; half zero-area                 |
| `NL.Wall.Ins.02`                                                           |   48 | `external_insulation`              | —                        | 130 mm, R 5.0; half zero-area                |
| `NL.Floor.Ins.01`                                                          |   40 | by cellar condition (N / -)        | —                        | 90 mm, R 3.5; half zero-area                 |
| `NL.Floor.Ins.02`                                                          |   48 | by cellar condition (N / -)        | —                        | 130 mm, R 5.0; half zero-area                |
| `NL.Window.Ins.01`                                                         |   40 | `windows`                          | —                        | U 1.8, g 0.6 → 2 panes, low-E by rule        |
| `NL.Window.Ins.02`                                                         |   48 | `windows`                          | —                        | U 1.0, g 0.6 → 3 panes, low-E by rule        |
| `NL.Door.Ins.02`                                                           |   24 | `external_doors`                   | —                        | U 1.4                                        |

Ten measure ids are used: `rolled_out_attic_insulation`,
`warm_roof_insulation`, `rafter_insulation`, `cavity_wall_insulation`,
`external_insulation`, `internal_dry_lining_insulation`,
`solid_ground_floor_insulation`, `basement_ceiling_insulation`, `windows`,
`external_doors`. No code is unmapped.

### 5.9 Spain

Spain appears in the document once HiSim accepts it. What differs from the
other countries:

- **The houses are Mediterranean.** TABULA has Spanish houses for the
  Mediterranean region only, `ES.ME.<TYPE>.<NN>`. HiSim uses them for every
  Spanish region it has weather for (owner decision of 2026-12-22). The
  country's entry says so in `note`; show it beside the houses.
- **HiSim corrects some rows** (`hisim/inputs/housing/tabula_corrections.yaml`), for example:
  the named roof insulation covers the whole roof, no floor is insulated with a
  window measure, the advanced refurbishment has the window of the usual one
  where the table gives it a worse one,
  and 100 mm of wall insulation outside (`ES.Wall.ExteriorInsulation.06`) have
  the thermal resistance of their thickness, 3.23 instead of 1.49 m²K/W.
  `tabula_row_notes` names each correction of a variant.
- **17 measure codes**, mapped by the rules above:

| TABULA code | Measure | Options and figures |
| ----------- | ------- | ------------------- |
| `ES.Roof.Insulation.01` / `.03` / `.05` / `.06` | by roof type (FR / TR) | 20, 60, 80, 100 mm |
| `ES.Wall.ExteriorInsulation.01` / `.03` / `.04` / `.05` / `.06` | `external_insulation` | 30, 50, 60, 80, 100 mm |
| `ES.Wall.InteriorInsulation.01` / `.03` | `internal_dry_lining_insulation` | 30, 50 mm |
| `ES.Wall.InsulationCavity.01` | `cavity_wall_insulation` | extent 100 %; 30 mm in `tabula`; no material named |
| `ES.Floor.Insulation.05` / `.06` | by cellar condition (- / N) | 80, 100 mm |
| `ES.Window.WindowReplacement.01` / `.02` / `.03` | `windows` | U 1.84, 1.66, 1.44 → 2 panes, low-E by rule |

The table's two other codes, `ES.Window.DoubleWindow.01` and
`ES.Window.RollerShutterBox.01`, are no longer used once the rows are corrected,
so they have no entry.

## 6. What a variant changes that no occurrence can say

Two row values apply to a house with that `retrofit_status` whatever
U-values the inventory states (`tabula.py` module docstring;
`calculation-request.md` §3.3.2, `retrofit_status`):

- **Air infiltration**, `n_air_infiltration` in 1/h: in Ireland 0.4 or 0.2
  unrenovated, 0.05–0.2 usual, 0.05–0.2 advanced; in the Netherlands 0.4
  unrenovated and usual alike, 0.1 advanced. The contract's
  `shallow_air_tightness_measures` and `ventilation_system` do not state an
  infiltration rate (renovisorissues #127 item 12), so the figure is a property
  of the variant.
- **Thermal-bridging surcharge**, `delta_U_ThermalBridging` in W/(m²K): Irish
  rows 0.15 or 0.10 unrenovated and usual, 0.05–0.12 advanced; Dutch rows `0`
  in every variant, for which HiSim uses 0.1 (`TabulaBuildingDerivation`), which the
  document says through `thermal_bridging_surcharge_origin`.

The frontend shows them as what the variant does to the house's air tightness
and junctions; it cannot carry them into an inventory, and it does not need
to: they follow from `retrofit_status` in every run.

## 7. Serving and consuming

**Backend** (as for the capability document, `backend-implementation-spec.md`
§5): at version registration run `python -m hisim.renovisor variants --out
<dir>/refurbishment_variants.json` in the image; refuse to register an image
whose command exits non-zero; serve the file at
`GET /api/v1/hisim/{version}/refurbishment-variants` with `ETag` = its hash
and `Cache-Control: max-age=31536000, immutable`; `404` for a version that is
not registered. The backend does not read the document.

**Frontend**:

1. At startup, with the capability document, fetch it for the resolved version
   and compare the three hashes of `translator.contract`
   (`home_inventory_version`, `measures_version`, `materials_version`) with
   the `sha256` of its own checkout's `homeinventory.yaml`, `measures.yaml`
   and `materials.yaml`; `commit` names the contract commit and is not
   compared. The capability document has no such block (its
   `catalogue_revision` identifies only), so this comparison is this
   document's own. A mismatch means the occurrences are written against
   other contract files: the frontend reports it and does not prefill from
   the document (item 3). It never
   checks the content against its catalogue: the occurrences are validated
   against the contract by HiSim at build (rule 8), and a measure id that
   vanished from the catalogue fails HiSim's build before any image carries
   it.
2. Where the inventory form asks for `retrofit_status`, show for the house's
   country, typology and band what each answer stands for: the occurrences
   per element with the code's words beside them (`tabula.measure_code`), the
   element U-values before and after, the infiltration rate and the surcharge.
   A band with `fallback` shows the note instead of the usual refurbishment.
3. Optionally prefill `already_performed_measures` from the variant's flat
   object when the user picks a refurbished status and has stated none of its
   keys; mark the copied keys as prefilled so the user corrects rather than
   confirms. Under §2.2 the prefilled house is the same house. Prefilling
   `cavity_wall_insulation` also states `facade.cavity_wall_exists: true` and
   `facade.cavity_width_in_mm` = the fill's `tabula.insulation_thickness_in_mm`
   (§5.2); without the cavity wall the request is refused.

## 8. Worked example

`refurbishment-variants.example.json` holds two bands, validated against the
schema: `IE.N.SFH.05` (Irish detached house,
1967–1977, the mockup's house) with all three variants, and `NL.N.SFH.06`
(Dutch detached house, 2015 or later) whose `usual_refurb` falls back to the
existing state. The `translator` block carries the translator version, the
contract commit and hashes and the TABULA table's hash, with placeholders for
the two HiSim commits (and for `engine_version`); a real document carries the
image's. Its two bands, `unsupported_countries` and its `translator` block
but for the two commits are, since the move into HiSim, exactly what the
generator writes (`tests/renovisor/test_variants.py`), so the
element U-values carry every digit the simulation uses (`5.700000000000001`
for the averaged window); the table below rounds them.

`IE.N.SFH.05`, read off the example:

| Element | Unrenovated      | Usual refurbishment (`002`)                                                                             | Advanced refurbishment (`003`)                                                                                  |
| ------- | ---------------- | ------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| roof    | 0.68             | `rolled_out_attic_insulation` 250 mm, λ 0.0400 → 0.13                                                   | the same → 0.13                                                                                                 |
| facade  | 1.78             | `cavity_wall_insulation` `eps_beads`, full (100 mm cavity), λ 0.0391 → 0.32                            | `external_insulation` 90 mm (the code's figure; the column says 0.10), λ 0.0207 → 0.204                        |
| floor   | 1.38             | nothing → 1.38                                                                                          | `solid_ground_floor_insulation` `phenolic_rigid_board` 70 mm, λ 0.0350 → 0.50                                   |
| window  | 5.7              | `windows` 2 panes, plastic, low-E, U 2.0 (g 0.72)                                                       | `windows` 3 panes, plastic, low-E, U 1.3 (g 0.57)                                                               |
| door    | 2.87 (estimated) | nothing; HiSim's estimate for the variant, 2.04                                                         | nothing; 2.03                                                                                                   |
| n_inf   | 0.4 1/h          | 0.2 1/h                                                                                                 | 0.1 1/h                                                                                                         |
| ΔU_tb   | 0.15             | 0.15                                                                                                    | 0.10                                                                                                            |

The series check of §2.2: 1 / (1/0.68 + 6.25) = 0.130 and
1 / (1/1.78 + 2.56) = 0.320, the row's refurbished values; the advanced
floor is a `Replace` entry, where 1 / (1/1.38 + 2.0) = 0.367 is not the
row's 0.5 (§2.2, the known divergence).

## 9. Notes for the contract owner

Things TABULA states about a refurbishment that `measures.yaml` at `12da9bb`
has no option for. The document drops them, or keeps them in the `tabula`
block only; none is an issue, each is a note.

1. **Glazing gas fill** (`arg` = argon in the Irish advanced window code).
   `windows` has panes, frame, coating and U-value; the fill is part of the
   U-value and is not stated.
2. **Coating kind and emissivity** (`hard c.15`, `soft c 05`): only the boolean
   `low_emissivity_coating` exists.
3. **Glazing solar transmittance** `g_gl_n` (0.72 / 0.57 / 0.6 / 0.61): no
   option on `windows`. HiSim's `Building` reads the row's g-value for solar
   gains, so a stated window with another g than the row's is simulated with
   the row's; carried as `tabula.g_value` so the frontend can at least show it.
4. **Door glazing**: TABULA records the door's U-value and, in Ireland, "PVC
   door"; `glazing_panes` of `external_doors` cannot be filled from it.
5. **Insulation material for most codes**: cladding, dry lining, the loft
   rolls and every Dutch code name no product, and the occurrence states a
   conductivity without a material. The contract allows it; a `material` of
   "unknown" is not needed.
6. **Vacuum insulation panels** (`EWI 40 mm vacum boards`, λ 0.008): no
   `materials.yaml` row. Only if the Irish advanced refurbishment of pre-1900
   houses is to be priced by material.
7. **The measure type** (`Add`, `Replace`, `ReplaceInsulation`): an
   occurrence cannot say whether a layer was added or a construction
   replaced. For `ReplaceInsulation` (the Dutch roof) TABULA's arithmetic is
   the added layer's anyway, so nothing is lost; for `Replace` it is not:
   the Irish phenolic floor diverges (§2.2), and for the U-only codes HiSim
   derives the layer that reaches the row's value (§5.5). If the contract ever wants a stage-0
   occurrence to state a replaced construction's U-value directly, that is
   the case for it.
8. **Infiltration and thermal bridging** are the subject of renovisorissues
   #127 item 12 and not repeated.

## 10. Decisions, and what is open

### 10.1 Decided by the owner, 2026-12-04

The producer, the per-image document, the serving, the occurrence form, the
separate mapping file with the build-time check, the roof rule by
`Code_RoofType`, the wall rules (bead → cavity fill at 100 %, EWI and
cladding → external, dry lining → internal; NL → external), the floor rules by
`Code_CellarCond` and the "ceiling of unheated space" code, the option
arithmetic (`d` × 1000, `d`/`R`), the materials (four `asp_id`s, none for
vacuum boards), the window and door options, the element U-value being the
one HiSim simulates, infiltration and thermal bridging as variant properties,
the fallback band saying so, and no Spanish entries. (Changed by the owner
decisions of 2026-12-22: Spain follows with its Mediterranean houses once its
prices are in, §5.9.)

### 10.2 Decided by the owner, 2026-12-05, on this spec's open points

1. **`UC` → `rolled_out_attic_insulation`** (§5.1), as recommended.
2. **U-only codes derive a thickness** (§5.5): HiSim assumes 0.035 W/(m·K),
   typical of EPS and mineral wool, states that conductivity and a
   `thickness_in_mm` rounded to whole millimetres, keeps the row's `0`, `R`
   and the target U-value in `tabula` and marks the thickness
   `derived_from_resistance`. (This spec had recommended an occurrence
   without a thickness; the owner preferred a figure the frontend can show.)
   **Revised by the owner on 2026-12-11:** the thickness was first `R` ×
   0.035, but on these `Replace` rows `R` is 1/U of the whole renovated part,
   so that layer added to the unrenovated part gave about half the row's
   U-value. The thickness is now (1/U_row − 1/U_001) × 0.035 × 1000: 50, 28,
   131, 83 and 28 mm, each reproducing the resistance it adds within
   0.014 m²K/W. `IE.N.SFH.10`'s `003` floor, whose row keeps the existing
   U-value, gets no occurrence.
3. **The code's own thickness is stated** where the two-decimal `d` column
   rounds it away (§5.5, four codes), by the mapping-file entry; the
   conductivity follows from it, so `R` and the simulated U-value stay
   TABULA's.
4. **The pane and coating rules from the U-value** (§5.6) stand as proposed
   and are HiSim's rule: panes U ≤ 1.0 → 3, ≤ 3.0 → 2, else 1; low-E where
   U ≤ 2.2.

### 10.3 Open

1. **Whether the variant's installations** (TABULA's `Code_SysH_*`,
   `Code_SysW_*`) are wanted as a second block (§2.3). Left as written: not
   now.
2. **Whether the frontend prefills** (§7 item 3) or only shows. Left as
   written: the document serves both; the choice is the frontend's.

### 10.4 Findings for HiSim, outside this document

- Every NL `002` row states a door area above `0` and a door U-value of `0`
  (TABULA records no door work in the Dutch usual refurbishment). HiSim's
  `Building` estimates a door only for a row without a door area, so a Dutch
  house with `usual_refurb` and no stated door is simulated with a lossless
  door, and the document will say `0.0` for it. HiSim tracks it as bead
  `hisim-component-physics-4g9.133`;
  the document reports what the simulation does and changes with the fix.
  *Fixed (2026-12-12):* the `Building` now gives such a door the row's own
  `U_Door_1` when it is positive, otherwise its estimated door U-value. Every
  NL `002` door takes `U_Door_1`: 3.5 W/(m²K) in bands 01–04, 2.0 in
  `NL.AB.04`, 1.65 in band 05. The document carries these values (§5.6).
- `IE.Floor.Floor U=0.14.01` and `Floor U=0.15.01` carry a `U_Actual` (0.28,
  0.30) that is not the code's figure. The document carries `U_Actual`; the
  discrepancy is TABULA's. On `IE.N.SFH.10`'s `003` row the 0.30 is the
  existing state's value, so the variant leaves the floor alone in the
  simulation and the document gives it no occurrence (§5.5).

## 11. Tests and acceptance (HiSim)

Marker `base` unless stated; the document builds in seconds.

| Id      | What                                                                                                                                                         |
| ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| T-MAP   | Two-way check of `tabula_measures.yaml` against the selectable refurbished rows and the vendored catalogue and materials (§5.7)                             |
| T-VAR   | The document validates against `refurbishment-variants.schema.json`; every band of `TabulaIndex.bands()` for a served country appears once with three variants |
| T-ENV   | For every variant, the five element U-values, the infiltration rate and the surcharge equal `ArchetypeEnvelope.of(code, 100.0)` (rule 5)                      |
| T-OCC   | For every variant, a synthetic inventory holding its `already_performed_measures` validates against the contract's expanded schema (rule 8)                   |
| T-FLAT  | The flat object equals the one derived from `elements` by the larger-area rule (§4.5)                                                                        |
| T-FALL  | The six bands without `002` carry `fallback` on `usual_refurb` with the `001` values and `{}`; every other `usual_refurb` has `fallback: null`                 |
| T-SER   | For every insulation occurrence, the published layer added to the unrenovated part, `1 / (1 / u_unrenovated + thickness_in_mm / 1000 / conductivity)`, equals the sub-element's refurbished U-value within 0.005 (0.006 on a Spanish roof, whose corrected U-value has two decimals only), the U-only codes' derived layers included; the one exception, the four phenolic floors, is listed by name (§2.2). The `IE.N.SFH.10` `003` floor has no occurrence, which its own test pins (§5.5) |
| T-PAIR  | For every insulation occurrence, `thickness_in_mm / 1000 / conductivity` equals the resistance the layer adds within 0.015 m²K/W: the row's `R`, or 1/U_row − 1/U_unrenovated for a `derived_from_resistance` thickness (§5.5)                                                    |

Acceptance: the command runs in the CI image, the example beside this file
(`hisim/renovisor/interface/`)
validates against the schema, and the frontend renders the example's two
bands.
