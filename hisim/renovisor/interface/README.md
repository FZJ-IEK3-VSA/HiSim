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

| If your task is… | Read |
|---|---|
| change what a `retrofit_status` means | shape and build: `refurbishment-variants.md` §3–§4; a TABULA code's mapping: §5 and `../tabula_measures.yaml`; how the variant is selected and overridden by stated U-values: renovisorissues `specs/calculation-request.md` §7.3 and §4 |
