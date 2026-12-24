# refurbishment-variants.md — core

Proposal of 2026-12-05, numbered sections; cited by section. It lives in HiSim's
interface bundle, `hisim/renovisor/interface/`, beside its schema and example, and
ships with every image (owner decision of 2026-12-05).

## Rules that bind

- (§1.1) HiSim produces the document, `python -m hisim.renovisor variants
  --out FILE`, once per image; the backend serves it at
  `GET /api/v1/hisim/{version}/refurbishment-variants`, immutable, strong ETag;
  the frontend reads it. Ownership as for the capability document.
- (§1.2) A function of the image alone (HiSim commit, vendored contract, TABULA
  table); no timestamp.
- (§1.3) Each variant is occurrences of `measures.yaml` measures, the form of
  `already_performed_measures`; infiltration and thermal bridging are variant
  properties, not occurrences (#127 item 12).
- (§1.4) The TABULA-code → measure mapping is one file in HiSim,
  `hisim/renovisor/tabula_measures.yaml`; the build fails on an unmapped code
  and on an unused entry.
- (§1.5) An element's U-value in the document is the one `ArchetypeEnvelope`
  gives the simulation, bit for bit.
- (§1.6) Agrees with `calculation-request.md` §4 / §7.6: a stated occurrence
  settles the element at the same U-value the variant's row has, for every
  `Add` and `ReplaceInsulation` entry and every U-only code's derived layer;
  the four `Replace` phenolic floors are the one divergence (§2.2). The U-only
  `IE.N.SFH.10` `003` floor, whose row keeps the existing U-value, has no
  occurrence (§5.5).
- (§1.7) A band without `002` falls back to `001`: `fallback` on its
  `usual_refurb`, which carries the `001` values and `{}`.
- (§1.8) Strict schema; HiSim validates the document against it and every
  occurrence against the contract's expanded inventory schema before writing.
- (§5.4) A sub-element with code `0` or area `0` carries no entry.
- (§4.5) The flat `already_performed_measures` takes, for a measure id on two
  sub-elements of one element, the larger-area occurrence.

## Decisions taken

- 2026-12-04 (owner): producer, per-image document, serving, occurrence form,
  separate mapping file with build check, roof by `Code_RoofType`, walls (bead →
  cavity fill 100 %, EWI/cladding → external, drylining → internal, NL →
  external), floors by `Code_CellarCond` and the "ceiling of unheated space"
  code, options `d`×1000 and `d`/`R`, four materials and none for vacuum
  boards, window/door options, HiSim's simulated U-value per element,
  infiltration and thermal bridging as variant properties, fallback stated, no
  ES entries. (§10.1)
- 2026-12-05 (owner, on this spec's open points): `UC` →
  `rolled_out_attic_insulation`; U-only codes (`d` = 0 in every row) derive a
  thickness at conductivity 0.035 W/(m·K), rounded to mm, marked
  `derived_from_resistance`, target U and `R` kept in `tabula`; the four codes
  whose figure the two-decimal `d` rounds away state the code's figure from the
  mapping file, conductivity from it; panes/low-E from the U-value for NL and
  U-only windows are HiSim's rule (≤ 1.0 → 3, ≤ 3.0 → 2, else 1; low-E where
  ≤ 2.2). (§10.2)
- 2026-12-11 (owner): the U-only thickness is (1/U_row − 1/U_001) × 0.035 ×
  1000, the layer that added to the unrenovated part gives the row's U-value,
  because those rows' `R` is 1/U of the whole renovated part; the
  `IE.N.SFH.10` `003` floor, whose row keeps U 0.30, gets no occurrence.
  (§5.5, §10.2)
- 2026-12-22 (owner): Spain is served with TABULA's Mediterranean houses
  (`ES.ME.…`) and HiSim's corrections of their rows, once its prices are in;
  until then `ES` stays under `unsupported_countries`. The optional keys `note`
  (country) and `tabula_row_notes` (variant) tell the user. (§5.9)
- Open: an installations block (not now), prefill vs show (the frontend's).
  (§10.3)

## Reading map

| If your task is…                                 | Read                                   | Section    |
| ------------------------------------------------ | -------------------------------------- | ---------- |
| understand what the document is and is not for   | Terms; What the document is for        | §0, §2     |
| change how it is built                           | How it is produced; Tests              | §3, §11    |
| change its shape                                 | The shape; `refurbishment-variants.schema.json` | §4 |
| add or change a TABULA code's mapping            | The mapping; the 61 codes              | §5, §5.7–5.9 |
| see what was decided and what is open            | Decisions; Open                        | §10.2–10.3 |
| see what the contract cannot express             | Notes for the contract owner           | §9         |
| serve or consume it                              | Serving and consuming; Worked example  | §7, §8     |

Command: `sed -n '/^## 5\./,/^## 6\./p' hisim/renovisor/interface/refurbishment-variants.md`

## Not covered here

Which measures a release implements → `measure-capabilities.md`. How the
variant is selected and what a request's U-values override →
`calculation-request.md` §3.3.3, §4, §7.3. Countries, queue, lookups →
`backend-functions.md`. All three are shared specs in `specs/` of renovisorissues.
