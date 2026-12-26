# HiSim Repeatable Physical & Visual Plausibility Audit Specification (Draft v1)

**Purpose:** Define a fast, repeatable, automated + VLM-assisted plausibility audit workflow that runs every ~100–200 PRs (or after major physics, sizing, economics, or post-processing changes) to catch silent regressions, broken KPIs, implausible sizing/costs, and visual chart defects across all generated figures.

**Design Principles:**
1. **Pure Matplotlib publication-quality outputs (PNG + optional SVG/PDF):** Avoid interactive HTML/Plotly dependencies for core scientific figures so every chart embeds directly into papers, reports, and PDFs.
2. **Deterministic invariants first, VLM vision second:** Every numerical, thermodynamic, sizing, accounting, and cross-file identity that *can* be checked in Python *is* checked deterministically in `< 3 s` per scenario.
3. **100% visual image coverage via local VLM (DeepSeek V4.1 Vision on vLLM):** Every single generated PNG is audited automatically with a structured sidecar ground-truth JSON and a 7-point defect rubric (no sampling blind spots, no generic "looks good" rubber-stamping).
4. **Fast by default (~60 s/scenario), deep on demand:** Standard runs skip the 776 legacy per-output PNGs (`~240 s` wall-clock) in favor of the curated Sankey + Lifecycle + System Overview pack (`~15–20` high-density PNGs in `~10 s`), with `--include-legacy-plots` available for periodic exhaustive sweeps.

---

## 1. Full Shipped Energy-System Sweep (`--all-shipped`) + Stress-Test Overlays

To guarantee that any user downloading HiSim and running *any* shipped system gets plausible, defect-free results, the standard full sweep auto-discovers **all shipped `energy_systems/*.energy_system.yaml` files** (currently **24** files: 12 composed building-sizer twins + 12 standalone/example setups) and runs them in parallel (`--workers N`), alongside targeted stress-test overlays:

1. **All Shipped Setups (`--all-shipped`, auto-discovered from `energy_systems/*.energy_system.yaml`):**
   - **12 composed building-sizer twins:** `district_heating`, `electric_heating`, `gas`, `gas_solar_thermal`, `heatpump`, `heatpump_car`, `heatpump_solar_thermal`, `hydrogen_boiler`, `oil`, `pellets`, `wood_chips`, `simple_air_conditioner`.
   - **12 standalone/example setups:** `air_conditioned_house`, `automatic_default_connections`, `basic_household`, `basic_household_only_heating`, `default_connections`, `dynamic_components`, `electrolyzer_with_renewables`, `gas_boiler_household`, `household_gas_solar_thermal`, `simple_system_setup_one`, `simple_system_setup_two`, `two_electric_cars`.
   - For setups containing components without cost-facts declarations (e.g., `Car`, `CarBattery`, `SimpleAirConditioner`, or toy component setups), the runner checks `CostDeclarationRule` up front and runs simulation + KPIs + energy balance + Sankey + overview charts without failing on lifecycle cost refusal (recording `"lifecycle_skipped_reason"` explicitly in the report).
   - Automatically switches `Household.data_acquisition_mode` to `USE_PREDEFINED_PROFILE` in an in-memory copy when `RENOVISOR_LPG_KEY` is unset so the full sweep runs 100% offline.
2. **Targeted Stress-Test Overlays (`--scenarios S1 S2 S3 S4 S5`):**
   - **S1 (`hp_ufh_pv_bat_de`):** `household_heatpump_building_sizer` (DE, UFH 35/28 °C, PV + Battery + EMS).
   - **S2 (`hp_r32_rad_de`):** Heat pump with `refrigerant: R32` (`60 °C` supply limit) + `70/55 °C` radiators (stress-tests low-limit compressor/inline backup-rod split).
   - **S3 (`gas_solar_strat_de`):** `household_gas_solar_thermal_building_sizer` (combustion, solar collector, bivalent `StratifiedDHWStorage`).
   - **S4 (`district_partload`):** `household_district_heating_building_sizer` + part-load + non-DE country variant (IE or NL).
   - **S5 (`cooling_summer`):** Heat pump with `cooling_enabled: true` (or air conditioner) in warm climate (active cooling Sankey, EER, summer airing).

Each scenario runs a full calendar year at `900 s` (`35,040` steps; `--days N` supported for fast smoke tests) with:
- `COMPUTE_KPIS`, `WRITE_KPIS_TO_JSON`
- `EXPORT_ENERGY_BALANCE`, `PLOT_SANKEY`
- `EXPORT_TO_CSV`, `EXPORT_RESULTS_IN_ONE_FILE`, `EXPORT_MONTHLY_RESULTS`
- `COMPUTE_LIFECYCLE_COSTS`, `LIFECYCLE_COST_REPORT`, `LIFECYCLE_COST_AUDIT_HEATMAP` (when supported by the setup's cost declarations)
- `PLOT_SYSTEM_OVERVIEW` (the 12-chart publication-quality Matplotlib diagnostic overview pack)
- Optional `--include-legacy-plots` (`PLOT_LINE`, `PLOT_CARPET`, `PLOT_SINGLE_DAYS`, `PLOT_MONTHLY_BAR_CHARTS`)

---

## 2. Publication-Quality Matplotlib System Overview Pack (`PLOT_SYSTEM_OVERVIEW`)

Replaces ad-hoc browsing of 776 legacy per-output PNGs with **12 modular, domain-native Matplotlib figures** (each rendered only if the required components exist in the energy system, supporting PNG at 150–300 DPI plus optional SVG/PDF):

1. **`overview_01_synchronized_carpets.png`** (`hisim-viz-sync-carpets-v1a1`): 5 vertically aligned 24h × 365d carpet tracks sharing the exact day-of-year axis (Signed Net Grid Power `RdBu_r` centered at 0, Battery SOC, EMS temperature raise, Emitter inlet temp with design-limit contour, Indoor air temp `coolwarm`).
2. **`overview_02_hp_operating_map.png`** (`hisim-viz-hp-operating-map-v2b2`): Effective step COP vs outdoor temperature colored by supply temperature with Carnot reference curves + thermal modulation hexbin, defrost zone, backup rod markers, and daily load line.
3. **`overview_03_duration_and_duck_curves.png`** (`hisim-viz-duration-duck-v3c3`): Sorted 8,760-h thermal & electrical load-duration curves + 4-season typical diurnal "duck curves" (P10–P90 bands).
4. **`overview_04_monthly_ridgelines.png`** (`hisim-viz-monthly-ridgeline-v4d4`): 12-month KDE ridgeline ("joy") plots for indoor air temperature and DHW cylinder temperature with comfort/overboost threshold bands and monthly min/max markers.
5. **`overview_05_calendar_heatmaps.png`** (`hisim-viz-calendar-heatmap-v5e5`): Mon–Sun × 53-week GitHub-style calendar heatmaps (daily net grid energy + daily DHW consumption) exposing vacation blocks, weekday/weekend patterns, and seasonal import/export flip dates.
6. **`overview_06_monthly_butterfly_spf.png`** (`hisim-viz-butterfly-spf-v6f6`): Monthly electricity butterfly balance (supply upward vs demand/export downward + self-sufficiency overlay) and monthly thermal supply with true energy-weighted SPF (`ΣQ_th / ΣE_el`).
7. **`overview_07_worst_case_zooms.png`** (`hisim-viz-worst-case-zooms-v7g7`): Auto-detected 48–72h event-triggered diagnostic zooms (worst indoor comfort drop, coldest winter 72h stress test, worst DHW depletion) replacing fixed Jan-1-only plots.
8. **`overview_08_cycling_hydronics_battery.png`** (`hisim-viz-cycling-hydronics-v9h8`): Log-scale HP SH/DHW run-length cycling histogram, hydronic supply-vs-return scatter with iso-ΔT lines & design ceiling, and monthly battery daily DOD violins.
9. **`overview_09_economics_waterfall_bubbles.png`** (`hisim-viz-econ-waterfall-v10i9`): 20-year NPV waterfall bridge (CAPEX → Replacements → Maint/Fixed → Grid → Feed-in → Residual → Net NPV) + component CAPEX vs ongoing-cost anomaly bubble chart with clean display names.
10. **`overview_10_en16798_adaptive_comfort.png`** (`hisim-viz-en16798-comfort-v11j0`): EN 16798-1 adaptive thermal comfort scatter (`T_indoor` vs exponentially weighted running mean outdoor temperature `T_rm` with Cat I/II/III bands, colored by `HeatingSeason`) + annual hours breakdown bar chart.
11. **`overview_11_controller_state_timeline.png`** (`hisim-viz-state-timeline-v12k1`): Full-year categorical operating-mode carpet (`OFF`, `SH`, `SH+EMS`, `DHW`, `DHW+EMS`, `Defrost/Rod`) + 48h swimlane Gantt zoom + top annual mode-switching transition counts.
12. **`overview_12_ecdf_and_heat_balance.png`** (`hisim-viz-ecdf-heat-balance-v14l2`): Empirical temperature exceedance curves (ECDF for indoor air, active emitter inlet, DHW tank with design/comfort markers) + weekly stacked building thermal supply & internal gains.

*(Polar clocks and Plotly HTML charts are intentionally excluded from the core scientific publication pack.)*

---

## 3. Stage 1 — Deterministic Physical & Accounting Forensics (`scripts/plausibility_audit.py`)

Runs in `< 3 s` per scenario against a completed simulation output directory (or executes the scenario matrix first via `--run`). Emits `audit_deterministic.json` and exits non-zero on P0 findings (when `--fail-on-p0` is passed).

### Mandatory Check Families
1. **Energy Balance & Numerical Integrity (P0):**
   - `balance_report.json`: `verdict == "closes"`, `0` loop faults, `0` unlinked/unmetered/undeclared flows, all components within closure tolerance (`≤ 1e-4 %`), all meters agree.
   - `all_results.csv`: `0` NaN/Inf columns, expected row count matches `SimulationParameters`.
   - Silent dead-output check: if `DefrostTimeInSeconds.sum() > 0` then `DefrostEvents.sum() > 0`; if `cooling_enabled == false` then no cooling Sankey (`cooling.html`) and no non-zero/varying `CoolingTargetTemperatureInCelsius`.
2. **Cross-File KPI / Balance / Sankey Consistency (P0):**
   - `|Σ(EMS per-load grid imports) - ElectricityMeter total grid import| / meter_import ≤ 2 %`.
   - `|Buffer standby loss KPI - balance_report buffer loss| / max(1, balance_loss) ≤ 1 %`.
   - `|Battery losses KPI - balance_report battery loss| / max(1, balance_loss) ≤ 2 %`.
   - Sankey `overall.layout.json` data-panel `Peak grid import` / `Peak grid export` (in kW) match `all_kpis.json` `Max power from/to grid` within `2 %` (catches 1,000× unit errors!).
   - `all_results_monthly.csv`: monthly COP `≥ 1.0` in every month where HP runs (catches unweighted idle-zero averaging!).
   - KPI typo/sanity check: no misspelled keys (e.g. `self-suffiency`), no negative energy totals where non-negative expected.
3. **Sizing & Engineering Plausibility Bounds (P1):**
   - Single-orientation rooftop PV module area `≤ 0.55 × total_roof_area` (flags impossible >100% single-slope coverage).
   - Battery: `150 ≤ EFC/yr ≤ 400` and capacity `≤ 1.5 × daily_hh_kWh` (or warn if heavily under-cycled).
   - Space-heating buffer: `U ≤ 1.2 W/(m²·K)` and standby loss `≤ 5 %` of space-heating demand.
   - Heat pump SPF: `2.0 ≤ SPF_sh ≤ 6.5`, `1.8 ≤ SPF_dhw ≤ 4.5` (air-source); gas boiler efficiency `0.70 ≤ η ≤ 1.08`.
4. **Thermal & Hydronic Comfort / Physical Limits (P1):**
   - Indoor air temperature: `T_in_min ≥ 17.5 °C` year-round (not just heating season!), `< 50 h/yr` below `18 °C`, `< 200 h/yr` above `26 °C` (DE temperate).
   - Emitter supply: hours above design supply temperature `< 50 h/yr`; UFH max `ΔT ≤ 12 K` (radiators `≤ 25 K`).
   - DHW: unmet DHW `≤ 1 %` of demand; tank hours `< 40 °C ≤ 50 h/yr`; HP DHW supply `≤ refrigerant max` (and warn if `> 65 °C` for `> 50 h/yr`).
   - Short-cycling: median SH run duration `≥ 30 min`, total HP starts `< 3,000 / yr`.
5. **Lifecycle Economics Sanity (P1):**
   - Unit CAPEX/OPEX bands per asset class (DE 2024 reference):
     - Buffer/DHW tank `≤ 8 €/L` (or total `< 4,000 €` for `≤ 500 L`)
     - Residential HEMS CAPEX `≤ 1,500 €`, maintenance `≤ 1.5 %/yr`
     - Battery maintenance `≤ 1.5 %/yr`
     - Installed A/W HP `1,800–5,500 €/kW`; rooftop PV `900–2,200 €/kWp`
   - Subsidy context check: if `apply_subsidies == true` and `subsidies == 0 €`, warn if `subsidy_context.building` has `null` core fields (`construction_year`, `heated_floor_area_in_m2`).
6. **Optional Base-vs-Tip Delta Mode (`--compare-to <baseline_dir>`):**
   - Computes percentage and absolute deltas on every scalar KPI, balance flow, and NPV line item; flags any shift `> 5 %` (or `> 1 K` on min/max temperatures).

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
1. **100% Image Coverage:** Recursively discovers *every* `.png` under `--results-dir` (Sankey, Lifecycle, System Overview, and legacy per-output plots if present).
2. **SHA-256 Content Caching:** Hashes `(image_bytes + sidecar_json + prompt_version + model_name)`. Re-runs skip unchanged images in `0 ms` and only call vLLM on new/changed PNGs.
3. **Chart-Specific Ground-Truth Sidecar Injection:** Before calling the VLM on `<image>.png`, the script automatically assembles a compact (~200–400 token) JSON sidecar tailored to that image's family:
   - **`overall.png`:** Top-level KPIs (`Max power from/to grid` in kW, grid import/export, SPF, self-sufficiency, `cooling_enabled`, battery RTE, layout warnings).
   - **Lifecycle PNGs (`lifecycle_*.png`, `cost_audit_*.png`):** `lifecycle_costs.json` totals, Year-1 monthly burden per perspective (`greenfield_gross`, `operating`), subsidies total, uncertainty band widths, component NPV table.
   - **Overview / Per-Output PNGs:** Realized component config parameters (rated power, design supply/return temp, `cooling_enabled`, buffer U-value, PV kWp, battery kWh) + actual `min / mean / p95 / max / sum` from `all_results.csv` for the relevant columns!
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
5. **Strict Structured JSON Output Schema per Image:**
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
6. **Dry-Run / Offline Mode (`--dry-run`):** Generates the exact prompt payloads + sidecar JSONs for every discovered PNG without hitting vLLM, so the script is 100% unit-testable in CI without a GPU!

---

## 5. Stage 3 — Consolidated Report (`AUDIT_REPORT.md`) & Cadence

`scripts/plausibility_audit.py` merges `audit_deterministic.json` + optional `audit_vlm.json` (across all 5 scenarios) into a single structured `AUDIT_REPORT.md`:
- Executive scorecard matrix (5 scenarios × Balance / Sizing / Comfort / KPIs / Economics / VLM Pass Rate).
- All P0 findings first, then P1, then P2 — each with scenario ID, exact file link, numerical/quoted evidence, and optional base-vs-tip delta.
- **Recommended Cadence:** Run manually via CLI every ~100–200 PRs, before major releases, or after touching heat-pump/hydronics/EMS/economics/Sankey code. Not a per-PR CI blocker (keeps CI fast).
