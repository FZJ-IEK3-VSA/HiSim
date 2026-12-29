# cost-inputs.md — core

Agreed with the frontend team on 2026-12-21 (renovisorissues #145) and built; numbered
sections, cited by section. It lives in HiSim's interface bundle,
`hisim/renovisor/interface/`, beside its schema, its name tables and its example, and ships
with every image (owner decision of 2026-12-05).

## Rules that bind

- (§1.1, §3) `economics_result.json` (since schema version 14; now 15) and `result.json` (schema
  version 1, its first) each carry three top-level keys, `input_values`, `input_sources`
  and `value_inputs`, in one shape and inside the document; no existing key changes.
  `result.json` also carries `partial_reasons` on every KPI leaf.
- (§1.2) The list is derived from the ledgers: the inputs of a figure are the union of the
  inputs of the cash flows it is built from, or what a figure that is no cash flow cites; a
  difference lists both sides; a discounted figure adds the interest rate and the horizon.
- (§1.3) No share, no weight, no ordering by importance and no rating per figure; a
  consumer computes none either (D4).
- (§1.4) `DATABASE_ENTRY` and `ENGINE_DEFAULT` inputs state `evidence_class`
  (`field_data`, `published`, `derived`, `judgement`) and `author` (`human`, `ai`,
  `ai_checked_by_human`) and cite `input_sources`; `CONFIG_OVERRIDE`, `SCENARIO_OVERLAY`,
  `SIMULATION_OUTPUT` and `IN_MEMORY_DEFINITION` inputs state their origin and a source
  text or a detail, with class and author null; a `REQUEST` input states what the request
  states, which is nothing until the contract has the fields (§4.5), and never the author
  `ai_checked_by_human` (D13, D26).
- (§1.5) A key of `value_inputs` is a JSON Pointer into the same document; it covers the
  figure or row it addresses and every figure beneath it without a longer pointer. Every
  row of an annual series has its own list (D24).
- (§1.6) `[]` means nothing was booked and the figure is zero; no pointer means the figure
  is not built from cost inputs, or is null.
- (§1.7) Every id resolves in `input_values`, every source id in `input_sources`, and
  nothing is listed that is not cited.
- (§1.8, §4.4) One `input_values` table per document, ids local to it. In
  `economics_result.json` an id is the index in the `cost_provenance.json` beside it. In
  `result.json` the writer numbers the inputs 0, 1, 2, ... in order of first citation,
  because they come from two ledgers whose indices overlap.
- (§1.9) A list holds what the figure's formula reads and nothing else (D19).
- (§1.10) A zero is listed; every number has a unit, and `unit` is null for a categorical
  value only; a band is `{min, best_estimate, max}` in both documents (D28).
- (§1.11, §4.1) A `REQUEST` input carries `request_pointer`, the JSON Pointer of the request
  field it was read from. In `economics_result.json` a pointed input also carries
  `request_stage`, the index of the stage whose request that is; a value two stages read is
  one input per stage. In `result.json` `request_stage` is always null.
- (§1.12) No archive path, partner name or data agreement is written.
- (§1.13, §3) Strict schema; HiSim validates before writing; `economics_result.schema.json`
  carries this bundle's definitions under the same camelCase names, and a test holds them
  equal; the Rust twins write the same keys.
- (§4.1) Every input has an English `label`, built from `cost-input-names.json`: tables
  keyed by segment of the `parameter` (a row, a field, a measure) and templates that put the
  texts together; a scheme's catalogue display name; the contract's own name of a material;
  never an identifier (D22). Measure names are HiSim's, since the contract has ids only.
  An entry of `asset_classes` also states `result_value`, the spelling of
  `by_subject[].asset_class`: look a row's asset class up by it to name the row.
- (§4.3) `result.json` has pointers for `/kpis/emissions_in_kg_co2_per_year` and
  `/kpis/embodied_co2_in_kg` only. In `economics_result.json` every band that is not null
  has a pointer at or above it.
- (§6) A KPI with a cost-database input of author `ai` is `PARTIAL`; `partial_reasons` is a
  list from the closed set `short_run`, `unreviewed_input`, `energy_effect_not_simulated`,
  non-empty exactly when the leaf is `PARTIAL` (D18, D25). On a full-year run the emissions
  KPI is now `PARTIAL`.
- (§6.1) A measure HiSim does not simulate states its energy effect, `none` or
  `not simulated`, with no default. For a `not simulated` measure the package carries out,
  every simulated figure of `result.json` it could change is `PARTIAL` with
  `energy_effect_not_simulated`: energy demand, emissions, self-sufficiency, and the figures of
  the rooms and their heating unless the measure changes the electricity only;
  in `economics_result.json` its `by_subject` rows state `energy_effect_not_simulated: true`
  (every other row `false`), and the top-level `energy_effect_not_simulated` names the measures,
  the JSON Pointers of the figures that leave their effect out (`figures`) and the marked years
  of the annual series (`series`), or is `null`. A figure is marked exactly when it rests on
  simulated energy of a year in which the house is run with the measure, that is from the year
  after its stage starts (a stage is paid for in its `from_year` and saves from the next year on,
  which `annual[].stage` states); a measure of stage 0 marks
  the reference too; an investment is never marked. Nothing is withheld.
- (§5.2) Render a headline figure grouped by `by_subject` row; the union of the rows'
  lists equals the total's list.

## Decisions taken

- 2026-12-20 (owner, HiSim cost provenance spec): the full input list per value and no
  shares (D4); evidence class and author as two attributes (D2); origin and source text,
  no class, for values HiSim did not source (D13); a band states its basis (D15); both
  documents in one step and one spec (D16); the proving copy of a citation stays private
  (D14); the `PARTIAL` rule (D18); narrow lists (D19); a stated parameter keeps its stated
  origin and every number has a unit (D20); the embodied CO2 KPI gets a list (D21). (§9.1)
- 2026-12-21 (owner; agreed by the frontend team on #145): a `label` per input (D22); the
  keys inside the documents (D23); a list per row of an annual series (D24);
  `partial_reasons` (D25); evidence and author for request values as a contract change
  (D26, planned); the key names (D27); one band spelling and `schema_version` for
  `result.json` (D28); the name tables in the bundle; a request pointer on every request
  value. (§9.1)
- 2026-12-21 (owner, on the build): the stage index beside a request pointer; an energy
  price of the pricing parameters and a value the translator computes are
  `CONFIG_OVERRIDE`. (§9.1)
- 2026-12-21 (owner, after #145): every catalogue measure is priced; a measure HiSim does
  not simulate states its energy effect, with no default; the figures that leave it out
  are flagged in both documents, in versions 14 and 1. (§6.1, §9.1)
- Where the build differs from what #145 agreed: `request_stage`;
  HiSim's measure names; tables keyed by segment; investment lists with planning and
  removal; a subsidy row lists its whole measure; a null figure has no list; every
  discounting record; `cost_provenance.json` gains keys and its ids shift; sizes;
  `energy_effect_not_simulated`. (§9.2)

## Open

- Evidence for request values: planned, needs a contract field (§4.5; bead
  hisim-cost-request-evidence-fields-3c7e).
- Questions to the frontend: does grouping by `by_subject` row work in the cost views?
  (§5.2) Can `facade_surface` and `consumer_unit` get an `installation_year` option? Does the
  frontend mark the figures `energy_effect_not_simulated` names, and how? (§9.3)
- On HiSim's side: the state-aid ceiling as an input (bead
  hisim-cost-state-aid-cap-record-4em8); excerpts and field data; loans unmeasured. (§8)

## Measured (the mockup plan of `tests/renovisor/test_staged_economics.py`, §7)

| | |
|---|---|
| inputs / sources listed | 162 / 18 |
| listed database inputs rated `judgement` · `ai` | 96 of 98 |
| inputs behind a headline figure | 80 (reference), 89 (plan), 127 (comparison) |
| pointers / of them `[]` | 444 / 155 |
| the three keys, compact / gzip | 148,278 / 15,273 bytes |
| `economics_result.json` without → with, compact | 98,442 → 246,719 bytes |
| `economics_result.json` without → with, gzip | 19,975 → 35,339 bytes |
| `result.json`, the three keys, compact | package 2,489 bytes, baseline 2,884 bytes |

## Reading map

| If your task is…                               | Read                                  | Section   |
| ---------------------------------------------- | ------------------------------------- | --------- |
| understand a word (input, origin, evidence class) | Terms                              | §0        |
| display the input list                         | How to render                         | §5        |
| parse the three keys                           | The shape; `cost-inputs.schema.json`  | §4        |
| know how a label is built, or translate it     | `input_values`; `cost-input-names.json` | §4.1    |
| open the request field of a request value      | `input_values`, the stage of a request value | §4.1 |
| know which figure has a list                   | `value_inputs`                        | §4.3      |
| see how two ledgers become one table           | One table per document                | §4.4      |
| change the contract for request values         | Evidence for request values           | §4.5      |
| implement the KPI label and its reasons        | The KPI label of `result.json`        | §6        |
| mark figures that leave out a measure's energy effect | The effect HiSim does not simulate | §6.1 |
| judge the size                                 | Measured: sizes                       | §7.1      |
| see where the build differs from #145          | Decisions, and what is open           | §9.2      |

Command: `sed -n '/^## 5\./,/^## 6\./p' hisim/renovisor/interface/cost-inputs.md`

## Not covered here

How a cost value is sourced, rated and checked inside HiSim → `roadmap/cost_provenance_spec.md`
(HiSim repository). The figures of `economics_result.json` themselves →
`economics-hisim-spec.md`. The KPIs of `result.json` and their labels →
`hisim/renovisor/how_to_use.md` and decision Q21. How a request states a cost block →
`calculation-request.md`.
