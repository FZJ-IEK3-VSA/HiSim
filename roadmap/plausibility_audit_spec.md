# HiSim Repeatable Physical & Visual Plausibility Audit Specification (Draft v1)

**Status:** A draft of what is to be built. The two scripts, the option `PLOT_SYSTEM_OVERVIEW` and the charts exist only once their beads are closed: `hisim-audit-workflow-runner-a1x1` for §1, §3 and §5, `hisim-audit-vlm-inspector-b2y2` for §4, and for §2 the bead named beside each chart. Run times and image counts are targets, not measurements.

**Purpose:** Define a fast, repeatable, automated + VLM-assisted plausibility audit workflow that somebody starts by hand every ~100–200 PRs, before a release, or after major physics, sizing, economics, or post-processing changes (it is no CI gate, so CI stays fast) to catch silent regressions, broken KPIs, implausible sizing/costs, and visual chart defects across all generated figures.

**Design Principles:**
1. **Pure Matplotlib publication-quality outputs (PNG + optional SVG/PDF):** Avoid interactive HTML/Plotly dependencies for core scientific figures so every chart embeds directly into papers, reports, and PDFs.
2. **Deterministic invariants first, VLM vision second:** Every numerical, thermodynamic, sizing, accounting, and cross-file identity that *can* be checked in Python *is* checked deterministically in a few seconds per scenario.
3. **100% visual image coverage via local VLM (DeepSeek V4.1 Vision on vLLM):** Every single generated PNG is audited automatically with a structured sidecar ground-truth JSON and a 7-point defect rubric (no sampling blind spots, no generic "looks good" rubber-stamping).
4. **Fast by default (target ~60 s/scenario), deep on demand:** Standard runs skip the legacy per-output PNGs, several per output of every component, in favor of the curated Sankey + Lifecycle + System Overview pack, with `--include-legacy-plots` available for periodic exhaustive sweeps.

---

## 1. Full Shipped Energy-System Sweep (`--all-shipped`) + Stress-Test Overlays

To guarantee that any user downloading HiSim and running *any* shipped system gets plausible, defect-free results, the full audit discovers **all shipped `energy_systems/*.energy_system.yaml` files** and runs them in parallel (`--workers N`); a second call runs the stress-test overlays:

1. **All Shipped Setups (`--all-shipped`):**
   - The glob is the only list, so a new or renamed file is audited without a change here.
   - For setups with a priced component that states no cost facts (`Car`, `CarBattery` and `CHP` today), the runner asks `CostDeclarationRule` up front and runs simulation + KPIs + energy balance + Sankey + overview charts without lifecycle costs (recording `"lifecycle_skipped_reason"` explicitly in the report).
   - Every file runs as shipped, its household included: the local LoadProfileGenerator computes it or the cache holds it (`lpg_source` `LOCAL_PYLPG`, the default), which needs no key. The runner never exchanges a computed household for the predefined profile: that is one stored household (CHR01), whatever the file states.
2. **Targeted Stress-Test Overlays (`--run --scenarios S1 S2 S3 S4 S5`):**
   - S1 and S3 are shipped files without a change. They make `--run` alone a short audit; after an `--all-shipped` sweep, `--scenarios S2 S4 S5` is enough.
   - **S1 (`hp_ufh_pv_bat_de`):** `household_heatpump_building_sizer` (DE, UFH 35/28 °C, PV + Battery + EMS).
   - **S2 (`hp_r32_rad_de`):** Heat pump with `refrigerant: R32` (`60 °C` supply limit) + `70/55 °C` radiators (stress-tests low-limit compressor/inline backup-rod split).
   - **S3 (`gas_solar_strat_de`):** `household_gas_solar_thermal_building_sizer` (combustion, solar collector, bivalent `StratifiedDHWStorage`).
   - **S4 (`district_partload`):** `household_district_heating_building_sizer` + part-load + non-DE country variant (IE or NL).
   - **S5 (`cooling_summer`):** Heat pump with `cooling_enabled: true` (or air conditioner) in warm climate (active cooling Sankey, EER, summer airing).

Each scenario runs a full calendar year at `900 s` (`35,040` steps; `--days N` for a smoke test, which leaves out every check with a bound per year) with:
- `COMPUTE_KPIS`, `WRITE_KPIS_TO_JSON`
- `EXPORT_ENERGY_BALANCE`, `PLOT_SANKEY`
- `EXPORT_TO_CSV`, `EXPORT_RESULTS_IN_ONE_FILE`, `EXPORT_MONTHLY_RESULTS`
- `COMPUTE_LIFECYCLE_COSTS`, `LIFECYCLE_COST_REPORT`, `LIFECYCLE_COST_AUDIT_HEATMAP` (when supported by the setup's cost declarations)
- `PLOT_SYSTEM_OVERVIEW` (the 12-chart pack of §2; a new option, the next number after the highest in `PostProcessingOptions`, added with the first chart)
- Optional `--include-legacy-plots` (`PLOT_LINE`, `PLOT_CARPET`, `PLOT_SINGLE_DAYS`, `PLOT_MONTHLY_BAR_CHARTS`)

The golden gate (`scripts/golden_check.py`, `scripts/runner.py`) stays apart: it asks whether a KPI moved against a stored reference, the audit whether a result is plausible, and the audit needs files the gate does not write (CSV, lifecycle costs, overview charts). Both run a file through `hisim.energy_system.executor`, so there is one way to run an energy system and two lists of what to run.

---

## 2. Publication-Quality Matplotlib System Overview Pack (`PLOT_SYSTEM_OVERVIEW`)

Replaces ad-hoc browsing of the legacy per-output PNGs with **12 modular, domain-native Matplotlib figures** (each rendered only if the required components exist in the energy system, supporting PNG at 150–300 DPI plus optional SVG/PDF).

The pack is one package, `hisim/postprocessing/overview_charts/`: one module per chart, one registry that `PLOT_SYSTEM_OVERVIEW` runs through (the chart of the costs is drawn after it, because the costs are calculated after the post-processing), and shared code for loading results, finding columns and styling. Each chart is drawn from the same context object and answers with its files or with the reason why it was left out, so a further chart is one module and one registry entry. A chart of the costs is no registry entry: like `COST_CHART` in `runner.py` it is drawn by `generate_cost_chart_from_ppdt`, which the simulator calls after the cost engine.

1. **`overview_01_synchronized_carpets.png`** (`hisim-viz-sync-carpets-v1a1`): 5 vertically aligned 24h × 365d carpet tracks sharing the exact day-of-year axis (Signed Net Grid Power `RdBu_r` centered at 0, Battery SOC, EMS temperature raise, Emitter inlet temp with design-limit contour, Indoor air temp `coolwarm`).
2. **`overview_02_hp_operating_map.png`** (`hisim-viz-hp-operating-map-v2b2`): Step COP (compressor and backup rod) vs outdoor temperature colored by supply temperature, with Carnot curves at the share and supply temperature the run reached and the outdoor temperatures of its defrosting + heat output hexbin with backup rod markers, rated and lowest output, and the daily mean heat to the building.
3. **`overview_03_duration_and_duck_curves.png`** (`hisim-viz-duration-duck-v3c3`): Duration curves of heat and electricity over all hours of the run + for each season the typical day ("duck curve") of the grid exchange and the house load (median and P10–P90 band).
4. **`overview_04_monthly_ridgelines.png`** (`hisim-viz-monthly-ridgeline-v4d4`): Ridgeline ("joy") plots, one row per month, for indoor air temperature and DHW cylinder temperature (one panel each, drawn where the house has it), with the limits of the comfort KPIs and of the regular hot-water supply as bands, monthly min/max markers and the hours beyond each limit.
5. **`overview_05_calendar_heatmaps.png`** (`hisim-viz-calendar-heatmap-v5e5`): Mon–Sun × 53-week GitHub-style calendar heatmaps (daily net grid energy + daily DHW consumption, one panel each, drawn where the house has it) exposing vacation blocks, weekday/weekend patterns, and the seasonal change between import and export, with the first and the last day of net export in the title.
6. **`overview_06_monthly_butterfly_spf.png`** (`hisim-viz-butterfly-spf-v6f6`): Monthly electricity balance of the meter (generation, battery discharging and import upward; household, heat pump by use, other devices, battery charging and export downward, both sides equally high) with the self-sufficiency of each month + monthly heat for the rooms and the hot water with the heat pump's energy-weighted performance factor (`ΣQ_th / ΣE_el`, compressor and backup rod as in the KPIs).
7. **`overview_07_worst_case_zooms.png`** (`hisim-viz-worst-case-zooms-v7g7`): The worst days of the run in detail: 72 h around the step in which the room is furthest below its heating set temperature, 72 h around the coldest day, and 48 h around the lowest temperature of the hot-water tank. The charts of the option `PLOT_SINGLE_DAYS` still show the first day of the run.
8. **`overview_08_cycling_hydronics_battery.png`** (`hisim-viz-cycling-hydronics-v9h8`): Log-scale HP SH/DHW run-length cycling histogram, hydronic supply-vs-return map with iso-ΔT lines & design supply temperature (cells of 0.5 K, coloured by the mean water drawn, since a year has too many steps for a point each), and monthly battery daily DOD violins (one panel each, drawn where the house has it).
9. **`overview_09_economics_waterfall_bubbles.png`** (`hisim-viz-econ-waterfall-v10i9`): NPV waterfall over the observation period, one bar for each cost group that is not 0 (these groups take the place of the CAPEX, grid and maintenance bars planned at first) and the total with its range, in the perspective with subsidies (`brownfield_net` or `greenfield_net`) + bubble chart of each device's investment against its further costs without energy and feed-in, named by its KPI tag, or by its name in the cost files if it has no tag or shares it. The lifecycle report already draws the investment per device, the cost per device and the bridge from a reference to a variant (`hisim/economics/report_plots.py`); this chart splits the NPV of one house by kind of cost and takes the cost groups, their order and colours from `PresentationStyle`. The post-processing does not import the cost engine, so the engine hands it these sums as a `CostOverview` (`hisim/contracts/cost_overview.py`).
10. **`overview_10_en16798_adaptive_comfort.png`** (`hisim-viz-en16798-comfort-v11j0`): Operative temperature of the rooms (0.3 air + 0.7 inner surfaces) over the running mean of the outdoor temperature, rated by the categories I to III of EN 16798-1: one panel for the heating season with its fixed limits, one for the rest of the year with the fixed limits for a cooled house or the adaptive ones for a house that nothing cools (each drawn where the run has steps in that season), + the hours by category. Only the adaptive limits are bound to a running mean from 10 to 30 °C; hours of their panel outside it are shown as not rated. It differs from the first plan in two points: the plan had the air temperature, but the standard rates the operative one; and it had one scatter coloured by `HeatingSeason`, but each season has limits of its own, and cells coloured by their hours show a year that has too many steps for a point each.
11. **`overview_11_controller_state_timeline.png`** (`hisim-viz-state-timeline-v12k1`): For each heat pump and each boiler a full-year carpet of its operating mode (off in and outside the heating season, for the rooms, for the hot water, both also while the energy manager raises the set temperature, cooling) + the two days with the most starts with a lane for everything it does at the same time (also defrosting and the backup rod) + the running time by month + the starts and switches by month. The modes, times and starts are the ones the devices publish, not thresholds on powers or changes from step to step. Chart 7 shows the coldest day, chart 8 the lengths of the runs.
12. **`overview_12_ecdf_and_heat_balance.png`** (`hisim-viz-ecdf-heat-balance-v14l2`): Empirical temperature exceedance curves (ECDF for indoor air, active emitter inlet, DHW tank with design/comfort markers) + weekly stacked building thermal supply & internal gains.

*(Polar clocks and Plotly HTML charts are intentionally excluded from the core scientific publication pack.)*

---

## 3. Stage 1 — Deterministic Physical & Accounting Forensics (`scripts/plausibility_audit.py`)

Runs in a few seconds per scenario against a completed simulation output directory (`--results-dir`, or executes the scenarios first via `--run` or `--all-shipped`). Emits `audit_deterministic.json` and `AUDIT_REPORT.md` and then exits non-zero if there is a P0 finding.

A check runs only where the run has what it reads. If the component, the column, the file or the block is missing (no heat pump, no `cooling_enabled`, no lifecycle costs), the check stands in the report as skipped, with the reason; it neither fails nor counts as passed.

Some checks fail on today's HiSim, and are meant to: they show a known fault until its bead, named beside the check, is closed.

### Mandatory Check Families
1. **Energy Balance & Numerical Integrity (P0):**
   - `balance_report.json`: `verdict == "closes"` (or `"nothing_declared"` with an empty list of components, as in `simple_system_setup_one`), `0` loop faults, `0` unlinked/unmetered/undeclared flows, all components within the tolerance the report itself states (`tolerance`: `max(1e-6 kWh, 0.1 % of the throughput)`), all meters agree.
   - `all_results.csv`: `0` NaN/Inf columns, expected row count matches `SimulationParameters`.
   - Silent dead-output check: if `DefrostTimeInSeconds.sum() > 0` then `DefrostHeatFromCircuitInWatt.sum() > 0`, and in a run whose steps are no longer than `part_load_above_seconds` (600 s) the last value of `DefrostEvents`, a running count, is above 0. Longer steps, as the audit's 900 s, average defrosting into a time fraction and count no events.
   - If no component cools (no air conditioner, no `cooling_enabled: true`) then no cooling Sankey (`cooling.html`). Fails today for a heat pump that defrosts (`hisim-audit-sankey-defrost-net-c3d4`).
2. **Cross-File KPI / Balance / Sankey Consistency (P0):**
   - `|Σ(EMS per-load grid imports) - ElectricityMeter total grid import| / max(1 kWh, meter_import) ≤ 2 %`. The battery is one of the loads, with its standby draw and what it charges from the grid. S1: 1,455.64 kWh against 1,456.18 kWh; the difference is one step in which the backup heating rod runs, which the energy manager does not see (`hisim-energy-manager-misses-backup-rod-e5k9`). The share of a district's surplus controller is in no load's figure, so the check would fail for a house with one; no shipped house has one.
   - `|Buffer standby loss KPI - balance_report buffer loss| / max(1 kWh, balance_loss) ≤ 1 %`. The balance's loss is `loss_kwh` plus the heat released into the heated zone (`production_kwh` of the carrier `room_heat`), because a buffer in the heated zone books its whole loss there. Fails today at 1.3 % in S1 (`hisim-audit-buffer-loss-sign-s9t0`).
   - `|Battery losses KPI + Battery standby energy KPI - balance_report battery loss| / max(1 kWh, balance_loss) ≤ 2 %`, the balance's loss taken as for the buffer. The balance counts the standby draw as a loss, the KPI reports it apart (S1: 310.7 + 13.7 = 324.4 kWh).
   - The rows `Peak grid import` / `Peak grid export` (in kW) of the Sankey's data panel, read from the text of `energy_sankeys/overall.svg` (`overall.layout.json` does not hold the panel), match `Max power from grid` / `Max power to grid` in `all_kpis.json` within `2 %` (catches 1,000× unit errors in the drawing), and these KPIs match the largest value of the meter's columns in `all_results.csv`.
   - Heat pump, every month in which it draws electricity: heat over electricity, summed from `all_results.csv`, is `≥ 1.0`; and in every month in which it heats the rooms, or the hot water, `all_results_monthly.csv` states the heat over electricity for that purpose, and it is `≥ 1.0`.
   - KPI typo/sanity check: no misspelled keys (e.g. `self-suffiency`), no negative energy totals where non-negative expected.
3. **Sizing & Engineering Plausibility Bounds (P1):**
   - Every metric of `hisim/postprocessing/energy_balance/plausibility_ranges.yaml` lies in the range that file gives (among them the battery's full cycles per year, the seasonal performance factor, the underheating degree-hours and the DHW tank's hours below 40 °C). The audit reads the file and repeats none of its numbers. The bounds written out below and in family 4 have no entry there; apart from the battery size, which is the owner's law, and the limit for small buffers, which is the EU's, they are estimates without a source until they get one.
   - Rooftop PV in one orientation: module area `≤ 0.55 × roof_area_in_m2` of the Building, the area of all slopes: half of it is one side of a gable roof, plus a margin of a tenth. Today's sizing law fills 0.6 (`GenericPvSystemConfig.USABLE_ROOF_FRACTION`) and fails the check on purpose until it follows the direction of the roof (`hisim-pv-sizing-plausible-c620`).
   - Battery: capacity no larger than `BatteryConfig.CAPACITY_LAW` gives for the household and the PV of the run (twice the mean daily consumption, at most 1.5 kWh per kWp, at least 10 kWh), so that only a size stated by hand can fail.
   - Space-heating buffer: `U ≤ 1.2 W/(m²·K)`, below about 107 l the largest value of a new tank (Regulation (EU) No 814/2013, `BufferHeatLoss`), and standby loss `≤ 5 %` of space-heating demand. HiSim's default is that value at every volume, about 0.76 W/(m²·K) at 400 l, and passes both.
   - Heat pump SPF by use: `2.0 ≤ SPF_sh ≤ 6.5`, `1.8 ≤ SPF_dhw ≤ 4.5` (air-source); gas boiler efficiency `0.70 ≤ η ≤ 1.08`.
4. **Thermal & Hydronic Comfort / Physical Limits (P1):**
   - Indoor air temperature, year-round (not just heating season!): never more than `2.5 K` below the heating set point of the step and `< 50 h/yr` more than `2 K` below it, that is 17.5 °C and 18 °C at a set point of 20 °C; `< 200 h/yr` above `26 °C` (DE temperate). The set point is lowered by a night setback and not raised by the energy manager, as for the underheating KPIs. S1 fails today with 13.7 °C on 28 September (`hisim-audit-heating-season-override-w3x4`).
   - Emitter supply: hours above design supply temperature `< 50 h/yr`; UFH max `ΔT ≤ 12 K` (radiators `≤ 25 K`).
   - DHW: unmet DHW `≤ 1 %` of demand; HP DHW supply `≤ refrigerant max` (and warn if `> 65 °C` for `> 50 h/yr`).
   - Short-cycling: median SH run duration `≥ 30 min`, total HP starts `< 3,000 / yr`.
5. **Lifecycle Economics Sanity (P1):**
   - Unit price and maintenance rate of every priced device lie between `min` and `max` of the newest row for its type in `hisim/cost_database/devices_<country>.json`, at the installed size (scaling exponent included). The audit has no bands of its own. A run priced from an older row shows where that row is off (German battery maintenance: 3.2 %/yr in the row of 2024, at most 1.5 %/yr in the row of 2026), any run a wrong size or unit.
   - The range checks of the lifecycle report (`hisim/cost_database/plausibility_checks.json`) raise no warning.
   - Subsidy context check: if `apply_subsidies == true` and `subsidies == 0 €`, warn if `subsidy_context.building` in `economic_inputs.json` lacks a core field (`construction_year`, `heated_floor_area_in_m2`) or has `null` there.
6. **Optional Base-vs-Tip Delta Mode (`--compare-to <baseline_dir>`):**
   - Computes percentage and absolute deltas on every scalar KPI, balance flow, and NPV line item; flags any shift `> 5 %` (or `> 1 K` on min/max temperatures). From a baseline of 0 there is no percentage: any change is flagged with its absolute value.

---

## 4. Stage 2 — Automated 100%-Image Local VLM Auditor (`scripts/audit_images_vlm.py`)

Designed for a local OpenAI-compatible **vLLM** server running **DeepSeek V4.1 (with vision encoder)** (or any OpenAI-compatible multimodal endpoint).

### CLI Interface
```bash
python scripts/audit_images_vlm.py \
  --results-dir /path/to/scenario/results \
  --base-url http://localhost:8000/v1 \
  --model deepseek-v4.1 \
  --api-key EMPTY \
  --concurrency 4 \
  --cache-dir .cache/vlm_audit \
  --out audit_vlm.json
```

### Key Design Mechanics
1. **100% Image Coverage:** Recursively discovers *every* `.png` under `--results-dir` (Sankey, Lifecycle, System Overview, and legacy per-output plots if present). A directory without any PNG is an error, not an empty pass.
2. **SHA-256 Content Caching:** Hashes `(image_bytes + sidecar_json + prompt_version + model_name)`. Re-runs send no request for unchanged images and only call vLLM on new/changed PNGs.
3. **Chart-Specific Ground-Truth Sidecar Injection:** Before calling the VLM on `<image>.png`, the script automatically assembles a compact (~200–400 token) JSON sidecar tailored to that image's family:
   - **`overall.png`:** Top-level KPIs (`Max power from/to grid` in kW, grid import/export, SPF, self-sufficiency, `cooling_enabled`, battery RTE, layout warnings).
   - **Lifecycle PNGs (`lifecycle_*.png`, `cost_audit_*.png`, `overview_09_economics_*.png`):** `lifecycle_costs.json` totals, Year-1 monthly burden per perspective (`greenfield_gross`, `operating`), subsidies total, uncertainty band widths, component NPV table; for the overview chart also its bars, the range of its total and the two coordinates of each device.
   - **Overview / Per-Output PNGs:** Realized component config parameters (rated power, design supply/return temp, `cooling_enabled`, buffer U-value, PV kWp, battery kWh) + actual `min / mean / p95 / max / sum` from `all_results.csv` for the relevant columns!
   - An image that belongs to no family gets the per-output sidecar, and the report lists it as such, so that a new chart without ground truth of its own is seen. An input file that is missing is named in the sidecar and in the report, and the image is audited with the rest.
4. **Adversarial System Prompt & 7-Point Defect Rubric:**
   > *You are an adversarial building-energy physicist and scientific-chart QA reviewer. Do NOT rubber-stamp charts as "looks good". Compare every visible number, unit, label, legend, and physical pattern in the image against the provided ground-truth JSON sidecar and physical laws (1st/2nd law of thermodynamics, building comfort, hydronic limits).*
   > *Check all 7 categories strictly:*
   > 1. `unit_or_value_mismatch` (P0): Displayed numbers/units contradict ground-truth sidecar (e.g. 1,000× W↔kW error, wrong sign, wrong perspective).
   > 2. `physical_or_thermodynamic_violation` (P0/P1): COP < 1 when running, active cooling curves when `cooling_enabled: false`, `T_indoor < 17 °C`, UFH > design limit, Year-0 operating reserve, negative standby loss mismatch.
   > 3. `text_collision_or_clipping` (P1): Labels overlapping ribbons, curves, bars, other text, or clipped at panel borders.
   > 4. `contrast_or_legibility` (P1): Dark text on dark cells/bars, unreadable tiny fonts, missing labels on large treemap tiles.
   > 5. `legend_axis_or_colormap_error` (P1): Unexplained visual marks/ticks, sequential colormap on signed `+/-` data, wrong axis unit (e.g. `Timesteps` on binary 0/1), misleading axis scale.
   > 6. `raw_identifiers_or_typos` (P1/P2): Raw Python field names (`HeatLossInWatt`, `battery-battery-Battery`) or spelling typos (`self-suffiency`).
   > 7. `blank_degenerate_or_duplicate` (P1/P2): >80% empty plot, degenerate `[X | X]` bands, identical left/right panels, or flat-zero series plotted without reason.
5. **Strict Structured JSON Output Schema per Image** (an invented example of a unit error)**:**
   ```json
   {
     "image_path": "energy_sankeys/overall.png",
     "sha256": "...",
     "verdict": "fail",
     "highest_severity": "P0",
     "findings": [
       {
         "severity": "P0",
         "category": "unit_or_value_mismatch",
         "summary": "Peak grid import/export displayed as 0.01 kW / 0.02 kW instead of 8.41 kW / 17.72 kW",
         "quoted_text": "Peak grid import: 0.01 kW",
         "expected_vs_observed": "Sidecar Max power from grid = 8.41 kW; image shows 0.01 kW (1000x too small)",
         "location": "bottom-left Grid and battery table"
       }
     ]
   }
   ```
6. **Failed Requests:** Each request has a time limit and is repeated a few times. An image that then has no answer, or none that fits the schema, stands in `audit_vlm.json` with the verdict `error` and the cause; the others are still audited, and the script exits non-zero.
7. **One Client:** `scripts/duplicate_purposes/judge.py` already sends requests to an OpenAI-compatible endpoint, reads the answer's envelope and keeps verdicts by hash. That part moves into a module both scripts use, and learns to send images.
8. **Dry-Run / Offline Mode (`--dry-run`):** Generates the exact prompt payloads + sidecar JSONs for every discovered PNG without hitting vLLM, so the script is 100% unit-testable in CI without a GPU!

---

## 5. Stage 3 — Consolidated Report (`AUDIT_REPORT.md`)

`scripts/plausibility_audit.py` merges `audit_deterministic.json` + optional `audit_vlm.json` of every audited scenario into a single structured `AUDIT_REPORT.md`. It alone writes the report; `scripts/audit_images_vlm.py` writes `audit_vlm.json` and nothing else:
- Executive scorecard matrix (one row per scenario × Balance / Sizing / Comfort / KPIs / Economics / VLM Pass Rate).
- All P0 findings first, then P1, then P2 — each with scenario ID, exact file link, numerical/quoted evidence, and optional base-vs-tip delta.
