# Delivered heat against the ideal demand, 2026-11-25

What was measured: in six full-year runs that were on disk, the heat the building's ports received against the KPI
"Theoretical heating demand", to see how the levelized cost of heat moves when its denominator becomes the delivered
heat. No run was made for it. Cited by `roadmap/economics_on_energy_ports_spec.md` §7.1, which holds the table.

## The runs and their inputs

| run | inputs here | made on |
|---|---|---|
| j27e baseline (IE gas boiler, no measure) | `j27e_baseline/request.yaml` and the energy-system file it translated to | main of 2026-10-21 |
| j27e mockup (heat pump, PV, insulation) | `j27e_mockup/`: the energy-system file translated from the vendored mockup request | main of 2026-10-21 |
| boiler-basis, condensing gas boiler package | `boiler_condensing_gas_after/`: request, translated energy-system file, `run1.sh` | 2026-11-13 |
| `household_gas_building_sizer` | `energy_systems/household_gas_building_sizer.energy_system.yaml` at main of 2026-11-04 | 2026-11-04 |
| `household_heatpump_building_sizer` | `energy_systems/household_heatpump_building_sizer.energy_system.yaml`, same | 2026-11-04 |
| `household_heatpump_car_building_sizer` | `energy_systems/household_heatpump_car_building_sizer.energy_system.yaml`, same | 2026-11-04 |

The RenoVisor runs are the 2019 Dublin year at 900 s (`python -m hisim.renovisor run <request> --period full_year`);
the twins ran with `full_year_900s_sankey.simulation.yaml` (2021, 900 s, energy balance exported).

## Read the numbers again

In each run directory: `balance_report.json`, component `Building`, the ports of carrier `space_heating_heat` and role
`consumption`, summed over the year, against the KPI "Theoretical heating demand" in `all_kpis.json`. The two j27e
runs predate the building's energy ports; there the heat distribution system's output is the delivered heat.
