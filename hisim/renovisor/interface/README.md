# The interface bundle

The specs and machine-readable schemas of the interfaces HiSim owns, shipped with every image so that a
spec cannot differ from what the image it describes writes (owner decision of 2026-12-05). The backend
serves them per engine version. The interfaces HiSim shares with other parties still live in
renovisorissues `specs/` and are vendored in `../contract/`; they move here under bead
hisim-renovisor-translator-epc.31.

| File | What it is | Produced by |
|---|---|---|
| `refurbishment-variants.md` | `GET /api/v1/hisim/{version}/refurbishment-variants`: what TABULA's usual (`002`) and advanced (`003`) refurbishment mean for every selectable house, as `measures.yaml` occurrences, with the element U-values, infiltration and thermal bridging HiSim simulates | `python -m hisim.renovisor variants --out FILE` |
| `refurbishment-variants.core.md` | Its binding rules and decisions on one page; start there | |
| `refurbishment-variants.schema.json` | The document's JSON Schema (2020-12, strict); the command validates every document against it before writing | |
| `refurbishment-variants.example.json` | Two bands of the document (`IE.N.SFH.05`, `NL.N.SFH.06` with its fallback); `tests/renovisor/test_variants.py` holds it to the schema and to the generator | |
| `cost-inputs.md` | The input lists of `economics_result.json` (schema 14) and `result.json` (schema 1): `input_values`, `input_sources` and `value_inputs`, which list for every published cost figure the inputs behind it, the KPI label rule with `partial_reasons`, and the flag `energy_effect_not_simulated` on the figures that miss the savings of a measure HiSim does not simulate (renovisorissues #145; owner, 2026-12-21) | `python -m hisim.economics staged` and `python -m hisim.renovisor run` |
| `cost-inputs.core.md` | Its binding rules and decisions on one page; start there | |
| `cost-inputs.schema.json` | The three keys' JSON Schema (2020-12, strict), with the rule each document adds, what `result.json` gains beside them and `economics_result.json`'s `energy_effect_not_simulated`; `economics_result.schema.json` carries the same definitions, and `tests/renovisor/test_cost_inputs_bundle.py` holds them equal | |
| `cost-input-names.json` | The English name tables every input's `label` is built from, keyed by segment of the input's `parameter`, with the templates that join them; a copy of `hisim/economics/input_names.json`, which the same test holds it equal to | |
| `cost-inputs.example.json` | An excerpt of each document of the contract mockup's priced plan; `tests/renovisor/test_staged_economics.py` holds it to what the run writes | |

| If your task is… | Read |
|---|---|
| change what a `retrofit_status` means | shape and build: `refurbishment-variants.md` §3–§4; a TABULA code's mapping: §5 and `../tabula_measures.yaml`; how the variant is selected and overridden by stated U-values: renovisorissues `specs/calculation-request.md` §7.3 and §4 |
| display or translate the inputs behind a cost figure | `cost-inputs.core.md`, then `cost-inputs.md` §4–§5; the labels: §4.1 and `cost-input-names.json` |
