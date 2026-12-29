> Start with `cost-inputs.core.md`; this file is the reference, read it by section.

# The input list of published cost values — `input_values`, `input_sources`, `value_inputs`

**For:** the RenoVisor frontend (reads and displays), the simulation backend (stores and
serves both documents, runs the Rust twins), HiSim (produces) · **Status:** agreed with the
frontend team on 2026-12-21 (renovisorissues #145) and built; §9.2 lists where the build
differs from what was agreed, and §9.3 what is still asked · **Lives in:** HiSim's interface
bundle `hisim/renovisor/interface/`, shipped with every image and served by the backend per
version (owner decision of 2026-12-05) · **The schema:**
[`cost-inputs.schema.json`](./cost-inputs.schema.json) (JSON Schema 2020-12, strict) · **The
name tables:** [`cost-input-names.json`](./cost-input-names.json) · **A worked example:**
[`cost-inputs.example.json`](./cost-inputs.example.json)

> Where the other documents named here live: `economics_result.json` is described by
> `hisim/economics/economics_result.schema.json` and by `economics-hisim-spec.md` in
> `specs/` of
> [renovisorissues](https://jugit.fz-juelich.de/iek-3/groups/urbanmodels/renovisorissues);
> `result.json` by `hisim/renovisor/how_to_use.md` and the decision register
> `roadmap/renovisor/challenges.md` (Q21, Q22) in the HiSim repository; what `result.json`
> gains with this change is `$defs/resultJsonAdditions` of the schema here.
> The decisions behind it are D4, D13, D16 and D18 to D28 of
> `roadmap/cost_provenance_spec.md` in the HiSim repository.

> One concern only: **for every cost value HiSim publishes, which inputs went into it, and
> what stands behind each input.** The owner's decision (2026-12-20): a reader must be able
> to see, for any value, the full list of what it was computed from — value, unit, how good
> the evidence is, who set it, and the sources — instead of one aggregate quality mark. Three
> keys added to two existing documents carry that list. No existing key of either document
> changes.

## 0. Terms

- **Figure** — one published number or band of a document, e.g. the plan's net present
  value, a cost item's investment, the operational CO2 KPI.
- **Input** — one resolved number or categorical choice that entered the calculation.
  Example: `devices_IE.PV@2026.specific_investment` = 1400 / 1750 / 2300 EUR/kW, the price of
  photovoltaics per kilowatt in the Irish table of HiSim's cost database, in the row valid
  from 2026. An input is not a figure: it is what figures are computed from.
- **Cost item** — one thing that costs money over the horizon: a component (`pv-azimuth_180_tilt_30-PVSystem`), an
  envelope measure (`external_insulation`) or an energy carrier (`ELECTRICITY`). In
  `economics_result.json` a cost item is one row of `by_subject`; the engine's word for it
  is "cost subject".
- **Cost database** — the data files HiSim ships under `hisim/cost_database/` (device
  prices, service lives, maintenance rates, energy prices, emission factors, escalation
  rates, the CO2 price path) and `hisim/subsidy_catalog/` (grant schemes).
- **Ledger** — the list of all inputs of one evaluation, which the cost engine keeps while
  it calculates. Every cash flow the engine books carries the ids of the inputs its amount
  is computed from, and so does every figure that is no cash flow (a CO2 mass, the sunk
  cost, the maximum of a subsidy scheme). `cost_provenance.json`, written beside
  `economics_result.json`, is the ledger. The three sections are built from it; they are
  not a second calculation. `result.json` draws on two ledgers (§4.4).
- **Origin** — where an input came from; one of seven words (§4.1). The two origins HiSim
  sourced itself are `DATABASE_ENTRY` and `ENGINE_DEFAULT`; the others are values somebody
  else stated or the simulation computed.
- **Evidence class** — what stands behind the best estimate of an input HiSim sourced. One
  of four, with no order between them:
  - `field_data`: an aggregate over the costs of completed projects, delivered to HiSim and
    not published. Example: the median installed price of 240 external wall insulations.
  - `published`: a study, statistic, statute or price list that states the value for exactly
    this item, country and unit, with a checked verbatim excerpt.
  - `derived`: stated arithmetic on field data or published values, each operand cited.
    Example: a 2015 price times a construction price index.
  - `judgement`: an estimate by a person or an AI without a source that states the value.
    Every value whose source has no checked excerpt is `judgement` too, which today is every
    value of the database (§7).
- **Author** — who set the value and its citation: `human`, `ai`, or `ai_checked_by_human`
  (an AI set it and a named person checked it; see **checked**). The author is a second
  attribute beside the evidence class, not a quality level: a careful AI derivation and a
  careless human guess both exist.
- **Checked** — the signed statement `{by, on, what}` of the person who checked a value an
  AI set. Only a person writes it.
- **Source** — one entry of HiSim's source registries: a document, a statute, a data set or
  an estimate record, with its citation and, where it has one, its URL.
- **Source text** — the source of a value HiSim did not source, in the words of whoever
  stated the value. Example: the `source` string of the cost block a request carries for an
  envelope measure.
- **Band** — a value with three slots, `min`, `best_estimate` and `max`: the spread between
  a cheap and an expensive case (asbestos doubling the cost of a roof), not a confidence
  interval. A lack of good data never widens a band; it is expressed by the evidence class.
- **Band basis** — what the two ends of a band rest on: `source_statistic` (a statistic the
  source states, e.g. the 10th and 90th percentile), `source_range` (a range the source
  gives) or `judgement` (assumed).
- **Price scope** — what a device price covers: `installed` (what the household pays for
  the finished job: device or material, small parts, labour, commissioning; without
  planning and without removing the old device) or `device_only`.
- **JSON Pointer** — a path into a JSON document (RFC 6901): `/plan/by_subject/6/npv_in_euro`
  is the member `npv_in_euro` of the seventh element of `by_subject` of `plan`.
- **Stage** — one step of a staged plan in `economics_result.json` (`stages[].index`, 0 for
  the house as it is). Each stage is translated from a calculation request of its own.
- **Perspective** — whose money an evaluation counts and under which rules (with or without
  subsidies, owner or society). `economics_result.json` is written under one perspective,
  named in its `parameters`.
- **Label of an input** — its readable English name, `label`, e.g. "Photovoltaics, price
  per kW" (§4.1). Not the KPI label.
- **KPI label** — the word `SIMULATED`, `PARTIAL` or `MOCKED` every leaf of `result.json`
  carries in its `provenance` key (decision Q21). Not to be confused with the ledger, which
  HiSim's code also calls "provenance".

## 1. Rules

1. **Three keys, two documents, one shape.** `economics_result.json` and `result.json`
   each carry the top-level keys `input_values`, `input_sources` and `value_inputs`,
   described by one schema and written inside the document, not as a second resource
   (D23, D27). No existing key of either document changes or moves. `result.json` also
   carries `schema_version` and, on every KPI leaf, `partial_reasons` (§3, §6). Both
   documents also flag the figures that leave out the energy effect of a measure HiSim does
   not simulate (§6.1).
2. **The list is derived from the ledgers, not written by hand.** The inputs of a figure
   built from cash flows are the union of the inputs of those cash flows; a figure that is
   no cash flow cites its inputs directly. A figure that is a difference (the comparison)
   lists the inputs of both sides. A discounted figure also lists the records of the
   interest rate and the horizon that discount it.
3. **No share, no weight, no rating of a figure** (D4). The sections do not say how much an
   input contributed, do not order inputs by importance and carry no quality mark per
   figure. A consumer must not compute one either (§5.4).
4. **An input HiSim sourced states its evidence class and its author; an input HiSim did
   not source states its origin and its source text instead** (D13). For the origins
   `REQUEST`, `CONFIG_OVERRIDE`, `SCENARIO_OVERLAY`, `SIMULATION_OUTPUT` and
   `IN_MEMORY_DEFINITION` the keys `evidence_class` and `author` are null. Null means "not
   rated by HiSim", not "bad".
5. **`value_inputs` addresses figures by JSON Pointer into the same document.** A pointer
   addresses one figure, or a row, and then covers every figure beneath it that has no
   longer pointer of its own. A series never has one list for all its rows: every row of an
   annual series has its own (D24). The lookup for a figure is: the longest key of
   `value_inputs` that equals the figure's pointer or is a prefix of it ending at a `/`.
6. **An empty list is a statement; no pointer is another.** `[]` means nothing was booked
   under the figure, which is therefore zero. A figure with no pointer at or above it is not
   built from cost inputs (a simulated quantity, a year, a count), or it is null: a figure
   the document withholds has no list (§9.2).
7. **Every reference resolves inside the document.** Every id of `value_inputs` is the `id`
   of one entry of `input_values`; every entry of `input_values` is cited at least once;
   every id in an input's `source_ids` (without its `#excerpt` part) is the `id` of one
   entry of `input_sources`; every source is cited at least once. Lists are ascending and
   free of duplicates.
8. **An id is local to its document, and each document has one `input_values` table.** In
   `economics_result.json` an id equals the record's index in the `cost_provenance.json`
   beside it, so the two files can be read together. In `result.json` the writer assigns
   the ids (§4.4). An id means nothing in another document or another calculation.
9. **A list holds what the figure's formula reads, and nothing else** (D19). The investment
   of the photovoltaic system lists its price, size, count, fixed installation cost and
   planning cost, not the maintenance rate or the service life of the same data row (§7.3).
   A figure summed from many cash flows lists the inputs of all of them.
10. **A zero is an input, and every number has a unit.** A removal cost of 0 EUR is listed
    as "0 EUR, judgement", not omitted: the reader must be able to see that the removal of
    the old boiler was priced at nothing. `unit` is null for a categorical value only. A
    band is spelled `{min, best_estimate, max}` in both documents, whatever the spelling of
    the figures beside it (D28).
11. **A value read from a calculation request says where.** A `REQUEST` input carries the
    JSON Pointer of the request field it was read from, `request_pointer`; in
    `economics_result.json` it also carries the index of the stage whose request that is,
    `request_stage` (§4.1).
12. **Nothing private is written.** `input_sources` carries citation, URL and excerpts. The
    path of the archived copy that proves a citation, the name of a party that delivered
    field data and the reference of a data agreement are never part of a document.
13. **Strict schema.** HiSim validates the three sections of each document before writing:
    `economics_result.json` against `economics_result.schema.json`, whose definitions of
    the three keys are this bundle's, and `result.json` against
    `cost-inputs.schema.json`. The Rust twins of both documents write the same sections,
    and a twin without them fails its parity check.

## 2. What the sections are for

### 2.1 The question they answer

"This plan costs 81,700 EUR over twenty years — on what does that number rest?" Before this
change the answer was a file beside the document (`cost_provenance.json`) and a command line
tool. The sections put the answer into the documents the frontend already reads, in a form it
can show: per figure the list of inputs, and per input the value, the unit, the evidence, the
author and the sources.

### 2.2 What they are not

- Not a quality score. In the measured calculation 96 of the 98 database inputs are
  `judgement` by `ai` (§7.2). The sections make that visible input by input; they do not
  condense it into "this result is 80 % estimated". The owner rejected such shares because
  each KPI that multiplies several inputs would need its own attribution rule.
- Not the uncertainty. The band of a figure states the spread between buildings and price
  worlds and is already in the documents. Evidence and band are independent (§0, **band**).
- Not a replacement for the KPI label of `result.json` (§6) or for `by_subject[].
  investment_origin` and `investment_source` of `economics_result.json`. Those stay as they
  are.

## 3. Where the sections are

| Document | Change | Version |
|---|---|---|
| `economics_result.json` | carries `input_values`, `input_sources`, `value_inputs` at top level, last; its existing `provenance` object (`cost_provenance`, `explain_command`) stays; `energy_effect_not_simulated` on every `by_subject` row and at top level, after `unpriced_investment` (§6.1) | `schema_version` 13 → **14** (15 since 2026-12-26, with these sections unchanged) |
| `result.json` | carries the same three keys at top level, last; `partial_reasons` on every KPI leaf (§6), with the reason `energy_effect_not_simulated` (§6.1); and `schema_version`, first; every existing key stays | `schema_version` **1**: the document stated none before. A reader refuses a version it does not know instead of testing for a key (D28) |

`hisim/economics` may not import `hisim.renovisor`, so the engine validates
`economics_result.json` against its own schema; that schema carries the definitions of this
bundle under the same names (`inputValue`, `economicsResultInputValue`, `ledgerBand`,
`derivation`, `humanCheck`, `inputSource`, `sourceExcerpt`, `fieldData`,
`energyEffectNotSimulated`), and
`tests/renovisor/test_cost_inputs_bundle.py` holds them equal.

## 4. The shape

Authoritative: `cost-inputs.schema.json`. Required keys are always present; a key with
nothing to say is null or an empty list, never absent.

### 4.1 `input_values`

```jsonc
{
  "id": 129,
  "parameter": "devices_IE.PV@2026.specific_investment",
  "label": "Photovoltaics, price per kW",
  "value": {"min": 1400.0, "best_estimate": 1750.0, "max": 2300.0},
  "unit": "EUR/kW",
  "origin": "DATABASE_ENTRY",
  "evidence_class": "judgement",
  "author": "ai",
  "band_basis": "judgement",
  "price_scope": "installed",
  "source_ids": ["src_ai_2026_12_22_ie_solar_and_battery"],
  "source_text": null,
  "detail": null,
  "derivation": null,
  "checked": null,
  "request_pointer": null,
  "request_stage": null
}
```

| Key | Type | Meaning |
|---|---|---|
| `id` | integer | what `value_inputs` cites (rule 8) |
| `parameter` | string | HiSim's dotted name of the input: `<file>.<row>@<valid from year>.<field>` for a database value, `<cost item>.<field>` for a value of one cost item, `parameters.<field>` for a parameter of the whole evaluation, `simulation.<carrier>.<field>` for a simulated energy quantity. A stable identifier, not a display label (§5.3) |
| `label` | string | the readable English name (D22); how it is built is below the origins table |
| `value` | number, string or band | the value as the engine used it. A band is `{min, best_estimate, max}` — the ledger's spelling, which differs from the `{min, best, max}` of the figures of `economics_result.json` and from the `{low, best_estimate, high}` of `result.json` |
| `unit` | string or null | present for every number: for example `EUR/kW`, `EUR/m2`, `EUR`, `EUR/a`, `EUR/kWh`, `EUR/t`, `a` (a duration in years), `calendar year`, `1/a` (per year), `1` (a share or a count), `kWh/a`, `kg/kWh`, `kW`, `L`, `m2`; the set is open; null exactly for a categorical value |
| `origin` | string | one of the seven words below |
| `evidence_class` | string or null | §0; stated for `DATABASE_ENTRY` and `ENGINE_DEFAULT`; for `REQUEST` what the request states, null while it states none (§4.5); null for every other origin |
| `author` | string or null | §0; null as `evidence_class` |
| `band_basis` | string or null | §0; null for a value that is no band |
| `price_scope` | string or null | §0; stated on the `specific_investment` of a device row and on an investment priced from the envelope cost overlay only |
| `source_ids` | array of strings | ids of `input_sources`; empty unless the origin is `DATABASE_ENTRY` or `ENGINE_DEFAULT`. An id may name the passage that states the value, as `<source id>#<excerpt id>`: `src_x#door_sfh` is the entry `door_sfh` in the `excerpts` of source `src_x`. Look the source up by the part before the `#`; no value has a suffix until the first excerpts exist (§4.2) |
| `source_text` | string or null | §0; a string exactly for `REQUEST`, `CONFIG_OVERRIDE` and `SCENARIO_OVERLAY` |
| `detail` | string or null | a sentence the record carries beside the value: which request field it was read from, which simulation output it is, the note of a subsidy scheme |
| `derivation` | object or null | the arithmetic of a `derived` value; none exists in today's data |
| `checked` | object or null | `{by, on, what}`, exactly when `author` is `ai_checked_by_human`; none exists in today's data |
| `request_pointer` | string or null | the JSON Pointer of the calculation-request field a `REQUEST` value was read from, e.g. `/package/measures/2/cost`; null for every other origin, and for a `REQUEST` value no single field states |
| `request_stage` | integer or null | in `economics_result.json`, the stage (`stages[].index`) whose request `request_pointer` points into, stated exactly when the pointer is (`$defs/economicsResultInputValue`); always null in `result.json`, which answers one request (`$defs/resultJsonInputValue`) |

**The stage of a request value.** A staged plan is priced from one calculation request per
stage, so a pointer alone does not say which request to open. A value two stages both read
(the installation year of the existing boiler) is therefore two inputs, one per stage, each
with its `request_stage`. In the worked example the price band of the external wall
insulation is read from `/package/measures/2/cost` of stage 1, the package:

```jsonc
{"id": 193, "parameter": "external_insulation.investment_cost_override_in_euro",
 "label": "External wall insulation, stated price",
 "value": {"min": 7000.0, "best_estimate": 8400.0, "max": 9800.0}, "unit": "EUR",
 "origin": "REQUEST", "source_text": "materials.yaml measure_costs IE, External Wall Insulation / EPS boards",
 "request_pointer": "/package/measures/2/cost", "request_stage": 1, ...}
```

The seven origins:

| `origin` | What it is | Rated? | Example from the measured run |
|---|---|---|---|
| `DATABASE_ENTRY` | a value of HiSim's cost database, envelope cost overlay or subsidy catalogue | class, author, sources | the price of photovoltaics; the electricity emission factor; the amount of a grant scheme |
| `ENGINE_DEFAULT` | a default of the cost engine, used because nobody stated another value | class, author, sources | the general price escalation of 2 % per year |
| `REQUEST` | a value the calculation request carries | origin, source text, pointer | the price band of the external wall insulation; the construction year |
| `CONFIG_OVERRIDE` | a value stated by whoever set the calculation up, in place of a database value or an engine default, or computed by the translator from the request | origin and source text | the horizon and the interest rate of the pricing parameters; a reader's quote of 450 EUR; an energy price the pricing parameters state; the translator's statement that a kept floor costs nothing; a U-value the translator computed; an installation year assumed at mid-life |
| `SCENARIO_OVERLAY` | a what-if value of a scenario | origin and source text | none in a RenoVisor run today |
| `SIMULATION_OUTPUT` | a quantity the simulation computed | origin and `detail` | the size of the heat pump; the electricity bought per year |
| `IN_MEMORY_DEFINITION` | a contract term defined in code instead of a data file | origin and `detail` | none in the measured run |

A stated value keeps its stated origin even when it equals the engine's default (D20): the
backend priced the measured plan with a horizon of 20 years and 3 % interest, which are the
defaults, and both are listed as `CONFIG_OVERRIDE` with the source text "the staged
command's --parameters block (parameters.horizon_years)". The calculation request itself
carries no economic parameters, so an energy price stated in the pricing parameters is a
`CONFIG_OVERRIDE` too ("stated in the economic parameters (parameters.energy_prices)"). A
reader's quote arrives in the same parameters block and is a `CONFIG_OVERRIDE`; its source
text ("reader's quote for ... : plumber") tells it from the translator's assumptions. A value
the translator computes from several request fields (a U-value from layers, a battery's
capacity from two fields, the purchased sizes) is a `CONFIG_OVERRIDE` with the source text
"the translator's computation from the calculation request: ..."; a value the request states
in one field is a `REQUEST` with that field's pointer.

**How the label is built (D22).** HiSim derives it from the `parameter` and the name tables
of `cost-input-names.json`, never from text written per document or per calculation, and
never shows an identifier:

| `parameter` | Label | Example |
|---|---|---|
| `<file>.<row>@<year>.<field>` (device and energy price rows) | the row's display name, a comma, the field's text; "per kW / m2 / litre / device" is taken from the unit | `Photovoltaics, price per kW`; `Electricity, CO2 emission factor`; `Gas boiler, service life` |
| `escalation_defaults_<cc>.<group>.<row>` | the row's display name and "price escalation per year" | `Electricity, price escalation per year` |
| `co2_price_paths.<cc>.<path>@<year>` | year and path | `CO2 price in 2030, central path` |
| `allocation_<cc>_<year>.<rule>` (how costs are split between landlord and tenant) | the rule's text | `Modernisation levy, share of the cost per year` |
| `subsidy.<scheme>` | the scheme's display name and "amount" or "kind of benefit" | `SEAI solar PV grant, amount` |
| `subsidy.<scheme>.benefit.<term>` (a subsidised loan's terms) | the scheme's display name, the term's text | `<scheme's name>, loan interest rate` |
| `subsidy_context.<question>` | "Grant eligibility" and the question's text | `Grant eligibility, construction year of the building` |
| `parameters.<field>` | the field's text | `Interest rate` |
| `parameters.energy_prices.<carrier>.<field>` (an energy price the pricing parameters state) | the carrier's display name, the field's text, as for the database's price | `Natural gas, price per kWh` |
| `parameters.energy_price_escalation_rates.<carrier>` | the carrier's display name and "price escalation per year" | `Heating oil, price escalation per year` |
| `financing.<term>` | "Loan" and the term's text | `Loan, interest rate` |
| `economic_context.<fact>` (a fact of the home or its tenancy) | the fact's text | `Living area` |
| `tariffs.<contract>.<term>` (a tariff contract) | "Tariff" and the term's text; a price per time band names the band | `Tariff, standing charge per year`; `Tariff, price per kWh in the time band HT` |
| `existing_assets.<row>.<field>` | "Existing", the row's display name, the field's text | `Existing gas boiler, installation year` |
| `simulation.<carrier>.energy_bought`, `.energy_sold` and `.billed_peak`, `simulation.useful_heat_delivered` | fixed texts | `Electricity bought per year` |
| `<cost item>.<field>` | the display name of the cost row the item is priced as, or, for a measure without a cost row, HiSim's name of the measure (§9.2), the field's text | `Photovoltaics, size`; `Hot water tank and pipe insulation, quoted price` |
| `materials.<material>.<field>` (the CO2 footprint, the thickness it holds for, the installed thickness), `envelope.<element>.area_in_m2` | the contract's own name of the material (`name` in `materials.yaml`) or HiSim's name of the element, the field's text | `EPS Rigid board, CO2 footprint per m2`; `EPS Rigid board, installed thickness`; `Facade, area` |

**The name tables are keyed by segment, with templates** (frontend addition (a) of #145).
`cost-input-names.json` holds one table per kind of segment of a `parameter` — row names
(`asset_classes`: `HEAT_PUMP` → name "heat pump"; `carriers`), field texts (`device_fields`:
`service_life_in_years` → "service life"; `subsidy_context_fields`:
`building.construction_year` → "construction year of the building"), HiSim's measure names
(`measures`), and the others the file lists — plus `templates`, which put the parts together:
`"device_field": "{asset_class}, {device_field}"`. A label is the template filled with the
texts of its parameter's segments, its first letter capitalised. The tables are not keyed by
the whole `parameter`, because a parameter carries the year its row is valid from, a contract
id or the name of a cost item: a table of whole parameters would never be complete. A
translation replaces the texts and, where the word order differs, the templates; it needs no
code. Two kinds of name are not in the file: a subsidy scheme's display name is its
catalogue's `display_name`, and a material's name is the contract's own (`materials.yaml`).

**Naming a row of `by_subject`.** The same tables name the cost items themselves. A
parameter spells an asset class by its row in the cost database (`HEAT_PUMP`), a `by_subject`
row by its `asset_class` (`HeatPump`), and the two differ for almost every class. Each entry
of `asset_classes` therefore states both beside its key:

```jsonc
"HEAT_PUMP": {"name": "heat pump", "result_value": "HeatPump"}
```

To name a row, find the entry whose `result_value` equals the row's `asset_class` and show its
`name`; the values are unique, and every asset class a result can state has an entry. A row
`envelope_<element>` is a kept element, named by `envelope_elements[<element>]`, since its
asset class is only the product it would be renewed with. A row `existing_<measure_id>`, such as
`existing_roof_covering`, is a part the house has and no measure renews; it is named by its asset
class like any other row. A row of kind `carrier` is named by `carriers[<subject>]`, and a measure's row without an asset class by `measures[<measure_id>]`.
The rows the engine adds itself (`financing`, `replacement reserve`, `co2 damage`) have no
asset class and no table; their subject is readable. A translation replaces `name` and keeps
`result_value`.

The file has a `schema_version` (1) and a `comment`; every other key is a table. HiSim's
build fails on a field, row, scheme, measure or material without a name, so no input is
published with a bare identifier. Two things a consumer should know: a label is English
only, and it is not unique (the electricity bought in the reference and in the plan are two
inputs with one label, told apart by `id` and `value`).

### 4.2 `input_sources`

```jsonc
{
  "id": "src_ai_2026_12_22_ie_solar_and_battery",
  "kind": "EXPERT_ESTIMATE",
  "citation": "AI estimate (Claude Opus 5.6, 2026-12-22): installed prices of solar panels, a battery and solar thermal collectors in Ireland",
  "url": null,
  "publication_year": 2026,
  "retrieved": "2026-12-22",
  "author": "ai",
  "notes": "Two blind estimates per value by two runs of the same model, which partly opened the same pages, so their agreement is weaker evidence than that of two independent people. ...",
  "excerpts": [],
  "field_data": null
}
```

`kind` is one of `MARKET_SURVEY`, `STANDARD`, `STATUTE`, `MANUFACTURER`, `LITERATURE`,
`PROJECT_DATA`, `EXPERT_ESTIMATE` (an estimate record, of a person or an AI) and
`FIELD_DATA`. `author` says who entered the source into the registry, not who wrote the
document. `excerpts` (the verbatim passages that contain the numbers taken from a source:
`{id, locator, text, value, unit}`) and `field_data` (`{number_of_projects,
period_start_year, period_end_year, region, statistics}`) are part of the shape so that it
need not change when HiSim's citation checks and the first field data arrive; **until then
`excerpts` is empty and `field_data` is null in every document**.

### 4.3 `value_inputs`

```jsonc
"value_inputs": {
  "/plan/by_subject/6/investment_in_euro":        [129, 130, 131, 136],
  "/plan/by_subject/9/npv_in_euro":               [],
  "/plan/co2/operational_year1_in_kg":            [126, 207]
}
```

**In `economics_result.json`**, for each of the two evaluations `reference` and `plan`
(`<e>` below) and for `comparison`. The last column is the number of ids measured on the
priced run of §7, reference / plan.

| Pointer | What it covers | Ids |
|---|---|---|
| `/<e>/totals/npv_in_euro`, `.../equivalent_annual_cost_in_euro`, `.../monthly_equivalent_cost_in_euro` | each headline figure; every cash flow of the evaluation, plus every record of the interest rate and the horizon that discount them | 80 / 89 |
| `/<e>/totals/levelized_cost_of_heat_in_euro_per_kwh` | the heat costs only: the cash flows of the components that make, store or give off heat, and the energy bills they have a share in; plus the records of the interest rate and the horizon, and the annual heat it divides by, the declared demand, else the heat delivered (on the plan: of every stage the house is run in for some year) | |
| `/<e>/totals/monthly_cost_year1_in_euro` | the cash flows of year 1 | |
| `/<e>/totals/investment_year0_in_euro` | the purchases of year 0 | `[]` / 30 |
| `/<e>/totals/sunk_cost_written_off_in_euro` | per replaced asset its price, size, number of units, service life and age: the installation year of a part of the house, and for one replaced after year 0 also its age in the year it is replaced ("age"), counted from its last renewal or, if the plan never renewed it, from its installation year; for a part the plan bought that age alone, counted from its last renewal or its purchase | `[]` / 18 |
| `/<e>/by_group/<group>`, `/<e>/by_category/<category>` | the cash flows of the group or category | |
| `/<e>/by_payer/<payer>` | the cash flows that payer pays | |
| `/<e>/by_subject/<i>/npv_in_euro` | every cash flow of the cost item | `[]` for rows that book nothing |
| `/<e>/by_subject/<i>/investment_in_euro` | the cost item's year-0 purchase: its investment, planning and removal cash flows of year 0 | 1 to 6 on the plan |
| `/<e>/by_subject/<i>/investment_by_stage` | every purchase a stage of the plan made for the cost item, in any year: its investment, planning and removal cash flows (the array has no finer list) | |
| `/<e>/by_subject/<i>/subsidy_in_euro`, `.../replacements_in_euro`, `.../maintenance_in_euro`, `.../fixed_operation_in_euro`, `.../residual_value_in_euro` | the cost item's cash flows of that kind | |
| `/<e>/annual/<y>` | the row of year `y`: the cash flows of that year, plus the interest rate and the horizon for its discounted figure | `[]` for the reference's year 0 |
| `/<e>/cumulative/<y>` | the row: the cash flows of the years 0 to `y` | `[]` for the reference's year 0 |
| `/<e>/energy_year1/<i>` | the row: the carrier's year-1 volumes, charges, revenue and effective price | 8 for the plan's electricity |
| `/<e>/co2/embodied_in_kg` | per cost item its embodied CO2 (or the factor, size and count it is computed from) and what dates its installations and so their number: its service life, a kept device's age, and the horizon; on the plan those of every stage that installs the item | |
| `/<e>/co2/operational_year1_in_kg` | per carrier the emission factor and the energy bought per year; on the plan those of the stage the house is in during year 1 | 2 on the plan |
| `/<e>/co2/by_year_in_kg/<y>` | the same for year `y`; on the plan those of the stage the house is in during that year; `[]` for year 0, which has no operation | |
| `/<e>/co2/lifecycle_in_kg` | the union of the embodied list and all by-year lists | |
| `/<e>/subsidies/<i>` | the row, awarded or not: the scheme, the answers that decide eligibility, and the cost of every cost item of the row's measure in the row's stage; they stand behind the amount and behind both maxima | 9 for the solar PV grant; `[]` for the rows that state no amount and no maximum (loans) |
| `/<e>/financing/loans/<i>` | the row: the loan terms and the purchases financed | `[not measured: the run bought for cash]` |
| `/comparison/npv_delta_in_euro` and the other differences, `/comparison/discounted_payback_year` | the union of the reference's and the plan's list of the same figure | 127 |
| `/comparison/cumulative_delta/<y>` | the row: the union of the two `cumulative/<y>` lists | |
| `/comparison/monthly_cost_year1_delta_in_euro`, `/comparison/energy_bill_year1_delta_in_euro`, `/comparison/lifecycle_co2_delta_in_kg` | as above | 16 for the energy bill |

With these pointers every band of reference, plan and comparison that is not null has a
list; HiSim's writer refuses a document in which one has none. The bands of `parameters`
echo inputs and have none. A pointer names an array position (`by_subject/6`, `annual/12`),
which is stable within one document only. `financing.loans[].debt_service_by_year_in_euro`
and `subsidies[].amount_by_year_in_euro` keep the list of their row: every year of a loan or
of a grant rests on the same terms.

**In `result.json`:**

| Pointer | What it covers | Ids |
|---|---|---|
| `/kpis/emissions_in_kg_co2_per_year` | per billed carrier the emission factor (`DATABASE_ENTRY`) and the energy bought per year (`SIMULATION_OUTPUT`) | 2 for the package (electricity), 4 for the baseline (gas and electricity) |
| `/kpis/embodied_co2_in_kg` | per insulation layer the material's CO2 footprint per m2 (`REQUEST`), the thickness it holds for (`REQUEST`) and the installed one (`REQUEST`, or `CONFIG_OVERRIDE` when the translator chose it), and the element's area (`REQUEST` when the request states it, `SIMULATION_OUTPUT` when HiSim scaled it from the archetype), for insulation of the basement's walls the measure's assumed size (`CONFIG_OVERRIDE`); two other layers on one element share the area | 4 for the package (one layer); the baseline has no such KPI |

No other KPI of `result.json` gets a pointer: the others are simulation results, placeholders
(`MOCKED`) or, for the `costs` block, absent with a reason (the money is in
`economics_result.json`). The embodied CO2 KPI uses no value of the cost database; it has a
list because every value shows what went into it (D21). Note that it is a different figure
from `/<e>/co2/embodied_in_kg` of `economics_result.json`, which counts every component
bought. For an insulation layer that has a price both use the same figure; every other component's factor,
and that of the few insulation materials without a footprint, comes from the cost database.
Foundation insulation (`external_foundation_insulation`) is priced and not simulated, so the KPI leaves
it out; `economics_result.json` counts it with its material's figure when the request states its material
and its thickness, else with the cost database's.

### 4.4 One table per document, two ledgers behind `result.json`

HiSim records the inputs of `result.json` in two places: the operational CO2 KPI's in the
cost engine's ledger of the perspective the KPI is read from (`brownfield_net`), the
embodied CO2 KPI's in a small ledger of the KPI block, because the cost engine never
sees those. Both ledgers number their records from 0, so their indices overlap.

The frontend sees none of this. The writer of `result.json` copies the cited records of
both ledgers into the one `input_values` table and numbers them 0, 1, 2, ... in order of
first citation: operational CO2 first, embodied CO2 after it; a record both KPIs cite is
listed once. `value_inputs` cites these document ids and nothing else. An input does not say
which ledger it came from; its `origin` and `parameter` say what it is. No input of
`result.json` names a stage. For the measured package:

```jsonc
"input_values": [
  {"id": 0, "parameter": "simulation.ELECTRICITY.energy_bought", "label": "Electricity bought per year", "unit": "kWh/a", "origin": "SIMULATION_OUTPUT", ...},
  {"id": 1, "parameter": "energy_prices_IE.ELECTRICITY@2026.emission_factor_in_kg_per_kwh", "label": "Electricity, CO2 emission factor", "value": 0.1979, "unit": "kg/kWh", "origin": "DATABASE_ENTRY", "evidence_class": "judgement", "author": "ai", ...},
  {"id": 2, "parameter": "materials.eps_rigid_board.co2_footprint_a1_a3_c3_c4_kg_m2", "label": "EPS Rigid board, CO2 footprint per m2", "unit": "kg/m2", "origin": "REQUEST", "request_pointer": "/package/measures/2/options/material", "request_stage": null, ...},
  {"id": 3, "parameter": "materials.eps_rigid_board.thickness_for_u_0_3_cm", "label": "EPS Rigid board, thickness the CO2 footprint holds for", "value": 11.833333, "unit": "cm", "origin": "REQUEST", ...},
  {"id": 4, "parameter": "materials.eps_rigid_board.installed_thickness_in_cm", "label": "EPS Rigid board, installed thickness", "value": 12.0, "unit": "cm", "origin": "REQUEST", ...},
  {"id": 5, "parameter": "envelope.facade.area_in_m2", "label": "Facade, area", "value": 140.0, "unit": "m2", "origin": "REQUEST", ...}
],
"value_inputs": {
  "/kpis/emissions_in_kg_co2_per_year": [0, 1],
  "/kpis/embodied_co2_in_kg": [2, 3, 4, 5]
}
```

Consequence: the ids of `result.json` cannot be looked up in a `cost_provenance.json`; the
document is self-contained. `economics_result.json` has one ledger and keeps its indices.

### 4.5 Evidence for request values — planned, needs a contract field (D26)

A value the request carries is listed with its origin, its source text and its pointer, and
no rating, because HiSim did not source it (D13). HiSim proposed on #145 that the contract
states the rating, so that whoever owns the number rates it. **This is planned and not
built: it needs fields the contract does not have yet**, and HiSim cannot add them to the
contract's request schema on its own (bead hisim-cost-request-evidence-fields-3c7e):

| Where | Today | Proposed addition |
|---|---|---|
| `calculation-request.schema.json`, `$defs.cost_band` (a measure's `cost`) | `min_in_euro_per_m2`, `max_in_euro_per_m2` (or `..._per_kwp`), `source` | `evidence_class` (`field_data`, `published`, `derived`, `judgement`) and `author` (`human`, `ai`), both required once agreed |
| `materials.yaml`, each row of `measure_costs.<country>[].costs[]` | `label`, `measures`, `materials`, `cost: {min, max}`, `unit` | `evidence_class` and `author`, which the frontend copies into the request's `cost` beside `source` |
| `materials.yaml`, each material row that states `co2_footprint_a1_a3_c3_c4_kg_m2` | the number | `co2_footprint_evidence_class` and `co2_footprint_author` |

Once the contract carries them, HiSim copies the two words into the `REQUEST` input
unchanged and checks only that they are members of the two vocabularies; it does not judge
them. Until then `evidence_class` and `author` of a `REQUEST` input are null. The schema
already admits both states (both null, or both stated), so the shape does not change. The
request may state the author `human` or `ai` only: `ai_checked_by_human` is reserved for
values that carry HiSim's signed `checked` statement (§0), and the schema refuses it on a
`REQUEST` input.

## 5. How to render

### 5.1 From a figure to its inputs

1. Take the figure's JSON Pointer and find the longest key of `value_inputs` that equals it
   or is a prefix of it ending at a `/` (rule 5).
2. No key: offer no input list for this figure (rule 6). Key with `[]`: say that nothing
   was booked.
3. Otherwise resolve each id in `input_values`, and each of an input's `source_ids` in
   `input_sources`.

### 5.2 Group by cost item

A headline figure has 80 to 127 inputs; a flat list of that length helps nobody. Group it:

- The groups are the rows of `by_subject` of the evaluation. The inputs of a group are the
  list of the row's `npv_in_euro`. Measured on the run of §7: the union of these lists over
  all rows equals the list of `/<e>/totals/npv_in_euro` exactly, for both evaluations, so no
  input is lost by grouping.
- Rows whose list is `[]` (kept envelope elements that book nothing) need no group.
- Inputs whose `parameter` starts with `parameters.` (the horizon, the interest rate, the
  escalation rates) appear in many rows. Show them once, as a group "general assumptions",
  and leave them out of the rows.
- A database input shared by two cost items (two components priced from one row) appears in
  both groups. That is correct: both use it.
- For a figure of one cost item (a `by_subject` column, an `energy_year1` row, a `subsidies`
  row) the list is short enough to show flat.

### 5.3 One input

- **Name.** Show `label`. `parameter` is the identifier behind it: stable, and useful as a
  tooltip or for a bug report. A translated label is built from `parameter` and a translated
  copy of `cost-input-names.json` (§4.1).
- **Value and unit.** Show all three slots of a band. Show a zero (rule 10). A value
  without a unit is a category (`DETACHED`, `LUMP_SUM`).
- **For `DATABASE_ENTRY` and `ENGINE_DEFAULT`:** the evidence class and the author, as two
  separate statements ("judgement · set by an AI"), never merged into one word or colour;
  for `ai_checked_by_human` also who checked it and when (`checked`); the band basis beside
  the band; the price scope beside a device price; then each source: citation, link when
  `url` is not null, date read, and its excerpts when there are any.
- **For the other origins:** the origin in words ("stated in the request", "reader's quote
  or assumption of the calculation", "computed by the simulation") and the `source_text`;
  `detail` as a secondary line; for a `REQUEST` input the request field
  (`request_pointer`, in the request of stage `request_stage`) if the view can show it.
  Show no evidence class and no author, and do not show their absence as a defect (rule 4).
- `detail` of a subsidy scheme can be long and can carry a warning of the data row
  ("AI-GENERATED PLACEHOLDER ... NEEDS TO BE EXAMINED"); show it as written.

### 5.4 What not to show

No percentage per input, no "main driver", no ordering by importance, no single badge per
figure such as "mostly AI" or a traffic light computed from the inputs (D4). The order of
`input_values` is the ledger's and carries no meaning. The one aggregated statement that
exists is the KPI label of `result.json` (§6), in the vocabulary that document already has.

## 6. The KPI label of `result.json`

Every leaf of `result.json` is labelled `SIMULATED` (computed from the run), `MOCKED` (a
constant standing in for a missing model) or `PARTIAL` (decision Q21: "a real computation
used at least one mocked or unreviewed input"). Before this change a KPI was `PARTIAL` only
when the run covered less than a year and the figure was extrapolated, so the operational CO2
KPI was `SIMULATED` on a full-year run although the Irish emission factors are estimates an
AI made in July 2026 that nobody has reviewed. The rule below was agreed on #145 (D18).

**The rule:** a KPI with at least one cost-database input (`origin` `DATABASE_ENTRY`) whose
`author` is `ai` is `PARTIAL`. So is one with an input the project owner chose between two AI
estimates: its author is `human` and it cites a source whose id starts with `src_owner_decision_`,
but choosing is no check of the sources. Any other input of author `human`, and one of author
`ai_checked_by_human`, counts as reviewed. The rule does not read the evidence class, and is the
existing definition applied; it adds no new label.

**`partial_reasons` (D25).** Every KPI leaf carries `partial_reasons`, a list from a closed
set, in this order, empty unless the leaf is `PARTIAL` and non-empty when it is:

| Reason | Meaning |
|---|---|
| `short_run` | the simulated period is shorter than a year and the figure was extrapolated |
| `unreviewed_input` | at least one cost-database input of author `ai`, or chosen by the project owner between two AI estimates |
| `energy_effect_not_simulated` | the package carries out a measure that changes energy use and HiSim does not simulate; the figure leaves out its effect (§6.1) |

```jsonc
"emissions_in_kg_co2_per_year": {"value": 1355.6, "provenance": "PARTIAL", "partial_reasons": ["unreviewed_input"], "source": "...", "period": {...}}
```

**Its consequence.** On a full-year run, `emissions_in_kg_co2_per_year` changes from
`SIMULATED` to `PARTIAL` with the reason `unreviewed_input`, for the baseline and for the
package of the Irish mockup: their electricity (0.1979 kg/kWh) and gas (0.1847 kg/kWh) emission
factors are `judgement` by `ai`. That is a change of label, not of the figure. The other
leaves keep their labels; `embodied_co2_in_kg` stays `SIMULATED`, since it has no
cost-database input. On a run shorter than a year the emissions KPI was `PARTIAL` already;
its reasons are `short_run` and `unreviewed_input`, and the energy demand's `short_run` alone.
`economics_result.json` carries no such label and is not affected.

### 6.1 The effect on energy use HiSim does not simulate

Every measure of the catalogue is priced, also a measure HiSim does not simulate, because a
plan that leaves a cost out looks cheaper than it is. Such a measure states its energy effect,
and there is no default:

- **none** — it changes no energy use: a facade render, a consumer unit, an assessment, a
  survey. Pricing it without a simulation is exact, and nothing is flagged.
- **not simulated** — it changes energy use, but HiSim has no physics for it yet. Hydraulic
  balancing lowers the use, an evaporative cooler raises it. The cost is counted, while the energy
  the plan is priced with is simulated without the measure.

A figure that simulating the effect would change is flagged, not withheld: it is the price of
the plan with its energy as simulated, not an unknown. This is a second concern beside the
input lists, carried in the same versions because neither is released yet.

| Document | Where | What |
|---|---|---|
| `result.json` | `partial_reasons` of the energy demand, the emissions and the self-sufficiency | the reason `energy_effect_not_simulated`, so the leaf is `PARTIAL`; its `source` names the measures |
| `result.json` | `partial_reasons` of the figures of the rooms and their heating: `summer_heat_protection`, `comfort`, `underheating`, `generator_reach` but the generator's maximal supply | the same, for the measures that act there: all but `vehicles` and `other_electricity_generation`, which change the electricity only |
| `economics_result.json` | every `by_subject` row | `energy_effect_not_simulated`: `true` on the rows of such a measure, `false` on every other row; on the reference only a measure of stage 0 can be `true` |
| `economics_result.json` | top level, after `unpriced_investment` | `energy_effect_not_simulated`: `null` without such a measure, else the measures and the figures that leave their effect out (`$defs/energyEffectNotSimulated`) |

```jsonc
// economics_result.json, a plan with hydraulic balancing in a stage of year 3, whose first full year is year 4
"energy_effect_not_simulated": {
  "code": "energy_effect_not_simulated",
  "measure_ids": ["hydraulic_balancing"],
  "figures": ["/plan/totals/npv_in_euro", "/plan/by_group/Energy", "/plan/by_category/ENERGY_WORKING",
              "/plan/by_payer/OWNER_OCCUPIER", "/plan/by_subject/7/npv_in_euro",
              "/plan/co2/lifecycle_in_kg", "/comparison/npv_delta_in_euro", ...],
  "series": [{"series": "/plan/annual", "member": "/by_group/Energy", "from_year": 4, "to_year": 20},
             {"series": "/plan/co2/by_year_in_kg", "member": "", "from_year": 4, "to_year": 20}, ...],
  "note": "the plan carries out measures that change energy use but have no physics in HiSim yet (hydraulic_balancing): ..."
}
// result.json, the same package
"energy_demand_in_kilowatt_hour_per_year": {"value": 14210.0, "provenance": "PARTIAL", "partial_reasons": ["energy_effect_not_simulated"], "source": "...; leaves out the effect on energy use of hydraulic_balancing, which HiSim does not simulate", "period": {...}}
```

**Which figures.** `figures` lists JSON Pointers; a pointer covers everything beneath it.
`series` lists the years of the annual series: the figure `member` of every row from
`from_year` to `to_year` is marked, the rows being the years 0, 1, 2, ... A figure is marked
exactly when it rests on simulated energy of a year in which the house is run with such a measure.
That starts in the year after the purchase: a stage is paid for in its `from_year` and changes the
energy use, the running costs and the CO2 from the next year on, for every `from_year`, and
`annual[].stage` is the stage the house is run in during the year. The marked figures are:

- **The totals and splits** of an evaluation: net present value, equivalent annual and monthly
  cost, levelized cost of heat, and the groups, categories, payers and carrier rows of
  `by_subject` that hold energy cash flows; the operational and lifecycle CO2.
- **The figures of year 1** (`energy_year1`, the year-1 monthly cost, the year-1 CO2 and the
  year-1 differences) only if the measure's stage starts in year 0.
- **The reference** only for a measure of stage 0, which is part of the house without the plan.
- **The differences** of `comparison`, the payback year and the change of the warm rent included
  (the tenant pays the energy bill), from the year after the first stage starts.
  Before, both sides are the same house and lack the same effect, which cancels.
- **Never** an investment, a subsidy, a loan, a standing charge or embodied CO2, and never a
  figure that is `null` for want of a price. A plan that never pays back states `null` too and
  is marked, because the effect might make it pay back.

**Which measures are not simulated today.** Nine change no energy use: `facade_surface`,
`roof_covering` (without reflective paint), `consumer_unit`, `hygrothermal_assessment`,
`ventilation_concept`, `wooden_beam_end_survey`, `airtightness_test`,
`overheating_risk_assessment`, `electrical_grid_capacity_check`. Fourteen change it without
HiSim simulating it: `window_shading`, `window_thermal_covers`, `ventilation_system`,
`shallow_air_tightness_measures`, `diy_sealing_of_air_leaks`, `chimney_removal`,
`dehumidifier`, `hydraulic_balancing`, `radiator_reflector_panels`, `low_energy_lighting`,
`white_appliances`, `temperature_control_system`,
`other_electricity_generation`, `external_foundation_insulation`.
`optimize_behaviour_for_self_consumption_of_pv` is acted on in a house with a heat pump only, where it changes
nothing without photovoltaics, and `temperature_control_system` is simulated only as an `energy_management_system` in a house with a heat pump and
photovoltaics, where the flag does not name it. For three the options decide: `roof_covering` changes it with
reflective paint, `air_conditioners` is not simulated as an evaporative cooler, and `vehicles` when a car is charged at home, fully or partly
(`charging_location` `home` or `mixed`). A combustion car and a car charged at `work` change
nothing at the home's meter; an electric car that states no location counts as charged at home.
HiSim acts on such a measure, and the flag names it, once its cost database prices everything the
measure can buy. Until then the measure is accepted, reported `not_implemented_yet` and never flagged;
the image's capability document says which measures that are.

## 7. Measured on a real calculation

All numbers of this section come from the RenoVisor test case of HiSim
(`tests/renovisor/test_staged_economics.py`) on the commit that first writes the sections:
the contract's worked mockup `calculation-request.mockup-1.yaml` (an Irish detached house of
1975 with a gas boiler; a package of five measures), baseline and package each simulated
over one January day, the plan priced with a horizon of 20 years, 3 % interest, the
perspective `brownfield_net`, cash, full subsidies and a reader's quote of 450 EUR for the
hot-water lagging. The length of the run changes the energy quantities, not the number or kind
of inputs.

The worked example `cost-inputs.example.json` is an excerpt of the same case, and the test holds
it to what the run writes. The test now simulates the first week of January: the first day alone
is too dark in Ireland for the package's solar panels to sell electricity, and the example would
lose the feed-in price.

### 7.1 Sizes

| | Bytes, compact | Bytes, gzip |
|---|---|---|
| `economics_result.json` without the three keys | 98,442 | 19,975 |
| `input_values` (162 entries) | 82,220 | 6,921 |
| `input_sources` (18 entries) | 14,409 | 5,208 |
| `value_inputs` (444 pointers, 10,145 ids) | 51,599 | 3,319 |
| the three keys together | 148,278 | 15,273 |
| `economics_result.json` with the three keys | 246,719 | 35,339 |

As HiSim writes it (indented by two spaces) the document is 418,556 bytes. That is 12 kB
compact and 0.3 kB gzip more than the 234,496 and 34,998 bytes measured on the prototype for
#145 (§9.2). `result.json` of the package is 17,030 bytes as written; its three keys take
2,489 bytes compact (4 inputs, 1 source, 2 pointers; 2,224 on the prototype). The
baseline's is 16,691 bytes, with 2,884 bytes for the three keys (4 inputs, 2 sources, 1
pointer; 2,709 on the prototype).

### 7.2 The inputs

| `origin` | Listed | `evidence_class` · `author` |
|---|---|---|
| `DATABASE_ENTRY` | 98 | 96 `judgement` · `ai`; 2 `judgement` · `human` (the feed-in price) |
| `SIMULATION_OUTPUT` | 27 | null |
| `CONFIG_OVERRIDE` | 19 | null |
| `REQUEST` | 15, 14 of them with a pointer | null (§4.5) |
| `ENGINE_DEFAULT` | 3 | `judgement` · `human` |

No listed input is `field_data`, `published` or `derived`, none has a derivation or a
`checked` block, and every band of the database has the basis `judgement`. 36 of the 162
listed inputs are zero (rule 10): installation, planning and removal costs, and the costs of
kept envelope elements. Every number has a unit; the 16 inputs without one are categories.
This is the state of the database, which the sections are meant to show; it improves as the
data is replaced.

### 7.3 Figures and their lists

155 of the 444 pointers have the list `[]`; no band with a value has an empty list. The
median non-empty list has 16 ids, the longest 127 (the comparison). Worked example, the
photovoltaic system of the plan (`/plan/by_subject/18`): its investment is its size in kW
times 750 / 900 / 1,150 EUR/kW; its list has 4 inputs — the price, the size, the
fixed installation cost (0 EUR) and the planning cost (0 EUR). The plan's sunk cost lists 16
inputs: for each of the four assets the package replaces, its price, size, service life and
installation year.

## 8. What is still open on HiSim's side

None of it changes the shape.

1. **The subsidy catalogue's overall state-aid ceiling** is not an input of the ledger
   (bead hisim-cost-state-aid-cap-record-4em8). No shipped catalogue sets a ceiling, so no
   figure is affected today; a catalogue that sets one would publish capped amounts without
   that input.
2. **`excerpts` and `field_data`** are empty and null until the citation checks and the
   first field data exist (§4.2).
3. **Loans** were not measured: the run bought for cash.
4. **Evidence for request values** waits for the contract's fields (§4.5).
5. **The Rust twins** of both documents are the backend's; they write the same sections.

## 9. Decisions, and what is open

### 9.1 Decided

By the owner, 2026-12-20: the full list of inputs per value and no shares or aggregate
rating (D4); four evidence classes and a separate author (D2); origin and source text, and no
class, for values HiSim did not source (D13); a band states its basis (D15); both documents
get the list in one step and one spec (D16); the copy that proves a citation stays private
(D14); the `PARTIAL` rule of §6 (D18); a list holds only what the figure's formula reads
(D19); a stated parameter keeps its stated origin, and every number has a unit (D20); the
embodied CO2 KPI of `result.json` gets a list from its request inputs (D21).

By the owner, 2026-12-21, and agreed by the frontend team on #145: an English `label` per
input (D22); the keys inside the documents (D23); a list per row of an annual series (D24);
`partial_reasons` (D25); evidence class and author for request values as a change of the
contract (D26, planned, §4.5); the key names (D27); one band spelling and `schema_version`
for `result.json` (D28). The frontend's additions: the name tables in this bundle (§4.1), and
a pointer into the request on every request value (§4.1). The owner's decisions of the same
day on the build: a request value two stages read is one input per stage, with the stage's
index (`request_stage`); an energy price the pricing parameters state, and a value the
translator computes from the request, are `CONFIG_OVERRIDE`; the existing generator's
installation year and each technical attribute are stated one by one.

By the owner, 2026-12-21, after #145: every catalogue measure is priced, a measure HiSim does
not simulate states its energy effect with no default, and the figures that leave it out are
flagged in both documents, in schema versions 14 and 1 (§6.1).

### 9.2 Where the build differs from what was agreed on #145

- **`request_stage` beside `request_pointer`.** Not in the agreed shape: a staged plan has a
  request per stage, and a pointer alone does not say which (§4.1). Always null in
  `result.json`. The two schemas state the rule apart: `$defs/economicsResultInputValue`
  requires the stage beside a pointer, `$defs/resultJsonInputValue` refuses a stage.
- **Measure names are HiSim's.** The agreed text named a cost item without a cost row by
  "the contract's name of the measure", but `measures.yaml` names measures by id only. HiSim's
  table `measures` holds an English name per catalogue measure, and a test fails on a
  catalogue measure without one or a name without a measure.
- **The name tables are keyed by segment, with templates**, not by whole `parameter` (§4.1).
  An entry of `asset_classes` also states the value a result publishes for the class.
- **Investment lists follow the figure.** `by_subject[].investment_in_euro` lists the year-0
  investment, planning and removal cash flows of the cost item, and `investment_by_stage`
  every purchase of those kinds a stage made, in any year. The prototype listed the
  investment cash flows only, so some lists are longer than the table on #145 said.
- **A subsidy row lists its whole measure**: the cost of every cost item of the row's
  measure in the row's stage, not only one cost item's. The row names no cost item, and its
  `max_amount_for_measure_in_euro` sums over all of them anyway.
- **A null figure has no list.** A figure the document withholds (`warm_rent_change`, an
  investment whose price is unknown) gets no pointer, so the run lists 444 pointers where the
  prototype listed 445.
- **A discounted figure lists every record of the interest rate and the horizon**, not only
  the first one of each.
- **`price_scope`, `checked` and a source's `author`** are now read from the ledger and the
  source registry, as the draft's open items 3 and 4 asked; they add no key to the sections.
- **`cost_provenance.json` changes by keys and ids.** Every record gains `request_stage`,
  `price_scope` and `checked`, last; a request value two stages read is now two records,
  which shifts the index of every later record. A figure does not change. Since an id of
  `economics_result.json` is the index in the `cost_provenance.json` beside it, the two
  files of one calculation still agree; ids of different HiSim versions do not.
- **Sizes.** 246.7 kB compact and 35.3 kB gzip for the measured `economics_result.json`,
  against 234.5 and 35.0 agreed; `result.json`'s three keys 2,489 bytes against 2,224 (§7.1).
  The difference is `request_pointer` and `request_stage` on every input, `price_scope` and
  `checked`, and 162 inputs instead of 156 after the per-stage split.
- **`energy_effect_not_simulated`** in both documents (§6.1): a key and a reason #145 did not
  discuss, added before either version was released.
- **The full-year emissions label is `PARTIAL`** wherever an emission factor is an
  unreviewed AI estimate, which today is every Irish run (§6). This is the agreed rule,
  stated here because it changes what a full-year run shows.

### 9.3 What is still asked

- The contract fields for evidence of request values (§4.5); until they exist, request
  values show no rating.
- The frontend's one question on #145: does grouping by `by_subject` row (§5.2) work in the
  cost views?
- An installation year for `facade_surface` and `consumer_unit`: neither measure has an
  option for it, so HiSim dates the existing facade surface and consumer unit at mid-life of
  their service life. Can the frontend offer an `installation_year` option on both?
- Does the frontend mark the figures `energy_effect_not_simulated` names (§6.1), and how?

## 10. Tests and acceptance (HiSim)

Both documents validate against their schemas before they are written; every band of
reference, plan and comparison that is not null has a pointer at or above it, and none with
a value has an empty list; rule 7 holds; in `result.json` no two inputs share an id although
two ledgers feed the table, and no input names a stage; every pointed input of a staged plan
resolves in the request of its stage; every input has a label and the build fails on a
field, row, scheme, measure or material without a name; a leaf's `partial_reasons` is
non-empty exactly when it is `PARTIAL`; the figures and years
`energy_effect_not_simulated` marks are exactly those that move when the energy use of the stages
with the measure changes (`tests/economics/test_missing_energy_effect.py`), and only the rows of
its measures are flagged; no key named
`archive_path` is written; the union of
the `by_subject` lists equals the total's list (§5.2). `tests/renovisor/test_cost_inputs_bundle.py`
holds the definitions of `economics_result.schema.json` equal to this bundle's,
`cost-input-names.json` equal to the engine's `hisim/economics/input_names.json`, and the
example to the schema; `tests/renovisor/test_staged_economics.py` holds the example equal to
what the run writes.
