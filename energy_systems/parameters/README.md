# Simulation-parameter files in JSON

These files say how a simulation runs: the period, the time step and what to do with the results. They say nothing about
the house. HiSim reads them like the YAML files of [`simulation_parameters/`](../../simulation_parameters/README.md):

```bash
hisim energy-system run energy_systems/basic_household.energy_system.yaml \
    energy_systems/parameters/2021_15minutely_plots.simulation.json
```

## The fields

```json
{
    "start_date": "2021-01-01T00:00:00",
    "end_date": "2022-01-01T00:00:00",
    "seconds_per_timestep": 60,
    "post_processing_options": ["PLOT_LINE", "COMPUTE_KPIS"],
    "logging_level": 3,
    "result_directory": "",
    "skip_finished_results": false,
    "log_connections": false
}
```

| Field                       | Type                     | Required | Default             | Description                                                                                       |
| --------------------------- | ------------------------ | -------- | ------------------- | ------------------------------------------------------------------------------------------------- |
| `start_date`              | ISO 8601 datetime string | yes      | —                  | First timestep of the simulation                                                                  |
| `end_date`                | ISO 8601 datetime string | yes      | —                  | First timestep**after** the simulation ends                                                 |
| `seconds_per_timestep`    | int                      | yes      | —                  | Duration of each timestep in seconds (e.g.`60` for 1-minute resolution)                         |
| `post_processing_options` | array of strings         | no       | `[]`              | Post-processing tasks to run after the simulation (see below)                                     |
| `logging_level`           | int                      | no       | `3` (Information) | The log contains messages up to this level: `1` Error, `2` Warning, `3` Information, `4` Debug, `5` Profile, `6` Trace |
| `result_directory`        | string                   | no       | `""`              | Output directory for results. Auto-generated from the input file name if empty                 |
| `skip_finished_results`   | bool                     | no       | `false`           | If`true`, skip recomputation if a result directory already exists                               |
| `log_connections`         | bool                     | no       | `false`           | If`true`, write component connections to `component_connections.json` in the result directory |

## Post-processing options

The `post_processing_options` array accepts any combination of the following string values:

| Value                                             | Description                                                         |
| ------------------------------------------------- | ------------------------------------------------------------------- |
| `PLOT_LINE`                                     | Line plots for all outputs                                          |
| `PLOT_CARPET`                                   | Carpet plots (heat maps over time)                                  |
| `PLOT_SANKEY`                                   | Draws the energy flows of the run as one figure in `energy_sankeys/`; needs `COMPUTE_KPIS` and implies `EXPORT_ENERGY_BALANCE` |
| `EXPORT_ENERGY_BALANCE`                         | Per-component energy balance (`balance_report.json`) and a Sankey per energy carrier (`energy_sankeys/`). Only the files: every run checks the balances and fails on one that does not close |
| `PLOT_SINGLE_DAYS`                              | Detailed plots for representative single days                       |
| `PLOT_MONTHLY_BAR_CHARTS`                       | Monthly bar charts for key outputs                                  |
| `PLOT_SPECIAL_TESTING_SINGLE_DAY`               | Single-day plots used in automated testing                          |
| `OPEN_DIRECTORY_IN_EXPLORER`                    | Open the result directory in the file explorer after the simulation |
| `EXPORT_TO_CSV`                                 | Export all time-series outputs to CSV                               |
| `EXPORT_TO_PKL`                                 | Export all time-series outputs to a pickle file                     |
| `EXPORT_MONTHLY_RESULTS`                        | Export monthly aggregates to CSV                                    |
| `EXPORT_RESULTS_IN_ONE_FILE`                    | Combine all outputs into a single file                              |
| `MAKE_NETWORK_CHARTS`                           | Generate component wiring diagrams                                  |
| `GENERATE_PDF_REPORT`                           | Generate a PDF summary report                                       |
| `WRITE_COMPONENTS_TO_REPORT`                    | Include component descriptions in the PDF report                    |
| `WRITE_ALL_OUTPUTS_TO_REPORT`                   | Include all output plots in the PDF report                          |
| `WRITE_NETWORK_CHARTS_TO_REPORT`                | Include wiring diagrams in the PDF report                           |
| `INCLUDE_CONFIGS_IN_PDF_REPORT`                 | Include component configurations in the PDF report                  |
| `INCLUDE_IMAGES_IN_PDF_REPORT`                  | Include images in the PDF report                                    |
| `COMPUTE_OPEX`                                  | Calculate operational expenditure costs                             |
| `COMPUTE_CAPEX`                                 | Calculate capital expenditure costs                                 |
| `COMPUTE_KPIS`                                  | Calculate key performance indicators                                |
| `PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION`       | Prepare outputs for multi-scenario comparison                       |
| `WRITE_KPIS_TO_JSON`                            | Write KPI results to a JSON file                                    |
| `WRITE_KPIS_TO_JSON_FOR_BUILDING_SIZER`         | Write KPIs in the format expected by the building sizer             |
| `PROVIDE_DETAILED_ITERATION_LOGGING`            | Write per-timestep convergence details to a log file                |
| `COMPUTE_LIFECYCLE_COSTS`                       | Run the lifecycle cost engine (`roadmap/cost_spec.md`); writes new files only |
| `LIFECYCLE_COST_REPORT`                         | Also write the lifecycle reports (`cost_summary.md`, `lifecycle_report.html`, charts); implies `COMPUTE_LIFECYCLE_COSTS` |
| `LIFECYCLE_COST_AUDIT_HEATMAP`                  | Also draw the ledger heatmap `cost_audit_timeline_heatmap.png` beside `cost_audit.csv`; implies `COMPUTE_LIFECYCLE_COSTS` |

## The files here

| File                                                      | Resolution | Post-processing                            |
| --------------------------------------------------------- | ---------- | ------------------------------------------ |
| `2021_minutely_plots.simulation.json`                   | 1 min      | Line, carpet, single-day and monthly plots |
| `2021_minutely_full.simulation.json`                    | 1 min      | All options enabled                        |
| `2021_minutely_none.simulation.json`                    | 1 min      | None                                       |
| `2021_15minutely_plots.simulation.json`                 | 15 min     | Line, carpet, single-day and monthly plots |
| `2021_15minutely_noplots.simulation.json`               | 15 min     | KPIs, costs, outputs to compare scenarios  |
| `2021_15minutely_noplots_buildingsizer.simulation.json` | 15 min     | KPIs for building sizer                    |
| `2021_hourly_report.simulation.json`                    | 60 min     | Full PDF report with KPIs                  |
