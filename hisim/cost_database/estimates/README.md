# AI cost estimates: batch files and the two-agent procedure

This directory holds one file per **estimate batch**: the estimates one agent run produced for the cost database,
with the brief the agents were given, what they read and why they chose each number. A value an AI estimated
(`"evidence_class": "judgement"`, `"author": "ai"`) is committed only together with its batch file, so a reviewer can
reproduce or challenge it. `python -m hisim.economics validate` (and `tests/test_economics_data_and_integration.py`)
holds every such value equal to what its batch file states.

An estimate is the last resort. Field data from the pilot partners comes first, then a systematic published source
(one cost study per country, or another country's value times a price index, rated `derived`), and only then an AI
estimate, rated `judgement`.

## The batch file

`<date>_<name>.json`, for example `2027-01-15_ie_heat_generators.json`. The name is the date the batch was made and a
lowercase name of letters, digits and underscores.

```jsonc
{"batch": "2027-01-15_ie_heat_generators",          // the file name without .json
 "date": "2027-01-15",                              // the date the name starts with
 "model": "<model name and version>",
 "brief": "<the brief both agents were given, word for word>",
 "estimates": [
   {"parameter": "devices_IE.HEAT_PUMP@2026.specific_investment",   // the value's path, as the ledger names it
    "unit": "EUR/kW",                                               // its unit, as the ledger records it
    "value": {"min": 1300, "best_estimate": 1600, "max": 2000},     // the first agent's estimate: this is committed
    "sources_read": ["src_seai_heat_pump_grant_2026"],              // registry ids of what it read; may be empty
    "reasoning": "<one paragraph: how the number was reached>",
    "second_estimate": {"value": {"min": 1200, "best_estimate": 1500, "max": 1900},
                        "sources_read": [], "reasoning": "<...>", "agrees": true}}]}
```

- `parameter` is the value's path in the provenance ledger: `devices_<C>.<CLASS>@<year>.<field>`,
  `energy_prices_<C>.<carrier>@<year>.<field>`, `escalation_defaults_<C>.carriers.<carrier>` (or
  `.asset_classes.<CLASS>`), `co2_price_paths.<C>.<path>@<year>`. `validate` names the path of every value it checks.
- `unit` is the unit the ledger records: `EUR/kW` for a heat pump price, `a` for a service life, `1/a` for a
  maintenance rate, `EUR/kWh` for a working price.
- `sources_read` lists registry ids of `hisim/cost_database/sources.json`. A source an agent read that is not yet in
  the registry is added there first, with its URL and retrieval date. Excerpt ids (`src_x#excerpt`) are refused until
  the registry stores excerpts.
- For a field the database stores as a band (prices, maintenance rates), the committed value equals the first
  estimate's minimum, best estimate and maximum. For a field it stores as one number (service life, emission factor,
  escalation rate, CO2 price point), the committed value equals the best estimate; the band of such an estimate only
  serves the agreement rule.
- `agrees` must be what the two bands say; the loader recomputes it. It must be true, except beside an
  `owner_decision` (below).

The batch is named by one registry entry, which the values cite:

```jsonc
{"id": "src_ai_2027_01_15_ie_heat_generators", "kind": "EXPERT_ESTIMATE", "author": "ai",
 "citation": "AI estimate (<model>, 2027-01-15): installed prices of heat generators in Ireland",
 "url": null, "publication_year": 2027, "retrieved": "2027-01-15",
 "notes": "Two blind estimates per value; brief, sources read and reasoning in the batch file.",
 "estimate_batch": "2027-01-15_ie_heat_generators"}
```

A value's provenance block then reads `{"evidence_class": "judgement", "author": "ai", "band_basis": "judgement",
"source_ids": ["src_ai_2027_01_15_ie_heat_generators"]}`. `src_ai_estimates`, the placeholders made in July 2026, is
the only AI estimate entry without a batch file; its values are replaced batch by batch, and a test holds their number
to a ceiling that only goes down.

## Corrections and owner decisions

Normally the first estimate is committed. An entry may carry one of two blocks that state another value. Both
estimates stay in the file as they were made. Only a field of a device or energy price row can hold one: an escalation
rate and a CO2 price point share their sources with the rest of their table or path, so the loader refuses a
correction or decision of a single one.

**`correction`: a published page proves a factual error both estimates share**, in a rule or in arithmetic. A
different judgement is no correction.

```jsonc
"correction": {"error": "The brief taxed the labour at the reduced rate, which does not cover this job.",
               "original_value": {"min": 6, "best_estimate": 31, "max": 64},      // the first estimate, repeated
               "value": {"min": 6, "best_estimate": 33.4, "max": 64},             // this is committed
               "calculation": "27.6 EUR without VAT x 1.21 = 33.4",
               "evidence": [{"source_id": "src_<the page>", "excerpt": "<the sentence that proves the error>"}]}
```

It is accepted only if the two estimates agree, the corrected best estimate lies inside both bands, and the band does
not grow. An exact estimate, such as a VAT rate, has no band to move in, so its correction goes to the owner. The
registry entry of each page holds its address and quotes the same excerpt. The note of the row says what was corrected
and that "no second estimate confirms the correction".

**`owner_decision`: the project owner chose the value**, because the estimates disagree or a correction does not fit
their bands. It is the only way a disagreeing pair gets into a batch file, and it is written only after the owner has
answered.

```jsonc
"owner_decision": {"value": {"min": 600, "best_estimate": 740, "max": 1300},      // this is committed
                   "decided_on": "2027-01-20", "wording": "<the owner's answer, word for word>",
                   "source_id": "src_owner_decision_2027_01_20"}
```

The value cites the batch and the decision's registry entry, of kind `EXPERT_ESTIMATE` and author `human`. The citation
of that entry contains "a decision, not a check of the sources", so a published input list shows that a person decided
the number and that nobody checked what it rests on. The value itself has the author `human` as well, because a person
set it; it is not `ai_checked_by_human`, which is a check of the sources. The id of the registry entry starts with
`src_owner_decision_`, and published results count a value that cites one as unreviewed.

## The brief

One brief per batch, written before either agent starts, and given word for word to both. Per value:

```text
Item:         <what is priced, in plain words: "air-to-water heat pump, 6 to 12 kW, single-family house">
Parameter:    <the ledger path: devices_IE.HEAT_PUMP@2026.specific_investment>
Country:      <IE>
Year:         <the price level: 2026>
Unit:         <EUR/kW, incl. VAT, final household price>
Price scope:  <installed: device, small parts, labour and commissioning; no planning, no removal of the old device>
              | <device_only: the device alone>
Band:         min and max state the spread between buildings and installations (cheap and expensive cases),
              not how sure you are of the number.
Report:       min, best_estimate, max; the sources you read (URL and retrieval date); one paragraph of reasoning.
```

## The procedure

1. **First estimate.** Agent A gets the brief and makes its estimates. Every source it read becomes a registry entry
   in `sources.json` (URL, retrieval date) and is listed in `sources_read`.
2. **Blind second estimate.** Agent B runs in a separate context and gets the same brief and nothing else: it sees
   neither A's values nor A's sources or reasoning. It reports its own band, sources and reasoning.
3. **Agreement.** The two estimates agree when each best estimate lies inside the other's band:
   `A.min <= B.best_estimate <= A.max` and `B.min <= A.best_estimate <= B.max`
   (`hisim.economics.estimate_batches.BatchEstimate.estimates_agree`). A band is **never widened to make two
   estimates agree**: the band states the spread between buildings, and a lack of good data is expressed by the
   evidence class, never by a wider band.
4. **Plausibility panel.** With the new rows, the reference setups are priced again and the panel of
   `hisim/cost_database/plausibility_checks.json` (effective carrier prices, equivalent annual cost per m2, cost per
   unit of heat, maintenance-to-investment ratio, band width) is compared with the panel on the shipped database. The
   panel needs evaluated results, so it is not part of `validate`: simulate each reference setup once with the
   lifecycle costs on (the German and the Irish economic example of `system_setups/economic_example/` and the RenoVisor
   mockup), then re-price each result directory with
   `python -m hisim.economics report <results_dir> --parameters <parameters.json>`, where the parameters file is the
   run's stored parameters with `cost_database_path` pointing to a copy of `hisim/cost_database/` that holds the new
   rows. `cost_summary.md` and `lifecycle_report.html` list the panel's findings. Run the same command once with the
   shipped database and compare.
5. **Disagreement or a new WARN or FAIL.** If the two estimates disagree, or the panel shows a WARN or FAIL the shipped
   database does not, the item goes to a person. Nothing of it is committed until that person decides; the loader
   refuses a batch file whose estimates disagree without an `owner_decision`.
6. **Commit.** The batch file holds the agreeing estimates; the registry entry names it; each value states A's
   estimate, or the corrected or decided value, and cites the entry. Run `python -m hisim.economics validate`: it fails when a value differs from its batch,
   when a batch file is missing, when `agrees` is false or wrong, and when an AI estimate cites no batch. The pull
   request description names the brief, the agreement of every value and the panel's verdicts before and after.

A person who checks an AI estimate against its sources may rate it `ai_checked_by_human` with a signed `checked`
block on the committed row's provenance block (the batch's registry entry stays `"author": "ai"` so the link to
`estimate_batch` remains intact); an agent never writes that block, and the approval of a pull request does not count
as a check.
