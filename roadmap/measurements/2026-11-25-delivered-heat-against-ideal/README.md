# Delivered heat against the ideal demand, 2026-11-25

What was measured: in six full-year runs that were on disk, the heat the building's ports received against the KPI
"Theoretical heating demand", to see how the levelized cost of heat moves when its denominator becomes the delivered
heat. No run was made for it. Cited by `roadmap/economics_on_energy_ports_spec.md` §7.1, which holds the table.

## The runs and their inputs

| run | input | translated or run on |
|---|---|---|
| j27e baseline (IE gas boiler, no measure) | `j27e_baseline_request.yaml` | main `b6517fafd` (2026-10-21) |
| j27e mockup (heat pump, PV, insulation) | `hisim/renovisor/contract/calculation-request.mockup-1.yaml` at `b6517fafd` | main `b6517fafd` |
| boiler-basis, condensing gas boiler package | `boiler_condensing_gas_after_request.json` | main `c3d1935e2` (2026-11-13) |
| `household_gas_building_sizer` | `energy_systems/household_gas_building_sizer.energy_system.yaml` at main of 2026-11-04 | main of 2026-11-04 |
| `household_heatpump_building_sizer` | `energy_systems/household_heatpump_building_sizer.energy_system.yaml`, same | same |
| `household_heatpump_car_building_sizer` | `energy_systems/household_heatpump_car_building_sizer.energy_system.yaml`, same | same |

The RenoVisor runs are the 2019 Dublin year at 900 s (`python -m hisim.renovisor run <request> --period full_year`);
the twins ran with `full_year_900s_sankey.simulation.yaml` (2021, 900 s, energy balance exported).

The energy-system files the three requests translated to were not kept: `python -m hisim.renovisor translate
<request> --out <dir>` on the commit of the table writes them again byte for byte (checked on 2026-12-11:
`renovisor_d56beac7a31fe7bb`, `renovisor_e0bbd79419af470e`, `renovisor_5675fa8cce18fcd9`). Commit `9b092df16`, the
last of 2026-10-21, already adds `installation_year` to the baseline's boiler.

## Read the numbers again

In each run directory: `balance_report.json`, component `Building`, the ports of carrier `space_heating_heat` and role
`consumption`, summed over the year, against the KPI "Theoretical heating demand" in `all_kpis.json`. The two j27e
runs predate the building's energy ports; there the heat distribution system's output is the delivered heat.
