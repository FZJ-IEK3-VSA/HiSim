| Group | Flow | May 2026 (kWh) | Today (kWh) | Change (kWh) | Change (%) | Note |
|---|---|---:|---:|---:|---:|---|
| Electricity | PV electricity (AC) to the meter | 26,318.5 | 26,318.5 | -0.0 | -0.0 % |  |
| Electricity | Grid import | 1,994.1 | 1,787.9 | -206.2 | -10.3 % |  |
| Electricity | Grid export | 18,834.4 | 18,856.4 | +22.0 | +0.1 % |  |
| Electricity | Household electricity | 4,658.5 | 4,658.5 | -0.0 | -0.0 % | same LPG profile |
| Electricity | Heat pump electricity, space heating | 2,765.4 | 2,684.1 | -81.3 | -2.9 % |  |
| Electricity | Heat pump electricity, hot water | 1,156.9 | 1,053.8 | -103.1 | -8.9 % |  |
| Electricity | Battery charging (AC) | 3,840.4 | 3,555.9 | -284.6 | -7.4 % |  |
| Electricity | Battery discharging (AC) | 2,943.0 | 2,702.3 | -240.7 | -8.2 % |  |
| Electricity | Battery inverter loss | 721.6 | 702.2 | -19.4 | -2.7 % | old: derived from AC/DC columns |
| Electricity | Battery cell loss | 175.8 | 162.6 | -13.3 | -7.6 % | old: derived |
| Electricity | Battery stored change (+ stored) | -0.0 | -11.1 | -11.1 | n/a | old: derived from SOC |
| Electricity | Appliance electricity not released indoors | 1,771.8 | 1,771.8 | -0.0 | -0.0 % | old: residual, not output |
| Heat pump | Ambient heat | 13,511.5 | 11,905.0 | -1,606.5 | -11.9 % |  |
| Heat pump | Space-heating heat, heat pump side | 13,194.4 | 12,329.1 | -865.2 | -6.6 % | today one value at both ends |
| Heat pump | Space-heating heat, received by the buffer | 13,131.4 | 12,329.1 | -802.2 | -6.1 % | drawn band |
| Heat pump | Hot-water heat, heat pump side | 4,239.4 | 3,313.7 | -925.6 | -21.8 % |  |
| Heat pump | Hot-water heat, received by the tank | 4,218.8 | 3,313.7 | -905.1 | -21.5 % | drawn band |
| Heat pump | Heat pump: unaccounted loss (link gaps to buffer + tank) | 83.5 | 0.0 | -83.5 | -100.0 % | May 2026 unaccounted loss (grey dashed) |
| Buffer | Buffer standby loss | 326.3 | 647.3 | +321.1 | +98.4 % |  |
| Buffer | Buffer stored change (+ stored) | -4.1 | -1.5 | +2.6 | +62.9 % |  |
| Buffer | Buffer: unaccounted loss | 385.6 | 0.0 | -385.6 | -100.0 % | May 2026 unaccounted loss (grey dashed) |
| Buffer | Heating water, buffer -> heat distribution | 12,423.6 | 11,683.3 | -740.3 | -6.0 % |  |
| Buffer | Heat distribution: unaccounted loss | 10.0 | 0.0 | -10.0 | -100.0 % | May 2026 unaccounted loss (grey dashed) |
| Building | Heat to the rooms | 12,413.6 | 11,683.3 | -730.3 | -5.9 % |  |
| Building | Solar gains | 1,558.2 | 3,821.5 | +2,263.3 | +145.2 % |  |
| Building | Appliance heat to the building | 2,886.7 | 2,886.7 | -0.0 | -0.0 % |  |
| Building | Body heat to the building | 1,689.5 | 1,689.6 | +0.1 | +0.0 % |  |
| Building | Building stored change (+ stored) | -19.8 | -19.6 | +0.2 | +1.0 % | old: derived C_m x dT_m |
| Building | Building losses to outdoors, total | 18,567.8 | 20,100.7 | +1,532.8 | +8.3 % | old: residual, not output |
| Building |   transmission, opaque | n/a | 10,957.2 | n/a | n/a | not output in May 2026 |
| Building |   transmission, windows and doors | n/a | 3,358.1 | n/a | n/a | not output in May 2026 |
| Building |   ventilation | n/a | 5,738.6 | n/a | n/a | not output in May 2026 |
| Building |   gains lost through windows | n/a | 46.7 | n/a | n/a | not output in May 2026 |
| Hot water | Hot water drawn at the taps | 3,044.2 | 3,034.7 | -9.5 | -0.3 % |  |
| Hot water | Tank standby loss | 226.3 | 276.8 | +50.4 | +22.3 % |  |
| Hot water | Tank stored change (+ stored) | -0.6 | 2.3 | +2.9 | n/a |  |
| Hot water | Hot-water tank: unaccounted loss | 949.0 | 0.0 | -949.0 | -100.0 % | May 2026 unaccounted loss (grey dashed) |
| Hot water | Unmet hot water | n/a | 9.5 | n/a | n/a | not modelled in May 2026 |

| KPI | May 2026 | Today | Change | Change (%) | Note |
|---|---:|---:|---:|---:|---|
| Heat pump electricity, total (kWh) | 3,922.3 | 3,737.9 | -184.4 | -4.7 % |  |
| Heat pump heat, total, heat pump side (kWh) | 17,433.7 | 15,642.9 | -1,790.9 | -10.3 % |  |
| SPF heat pump total, heat pump side (-) | 4.44 | 4.18 | -0.26 | -5.8 % | (SH+DHW heat)/(SH+DHW electricity) |
| SPF space heating, KPI (-) | 4.77 | 4.59 | -0.18 | -3.7 % | all_kpis.json |
| SPF hot water (-) | 3.66 | 3.14 | -0.52 | -14.2 % |  |
| Mean flow temperature SH heat pump (°C) | 27.1 | 33.0 | +5.8 | +21.5 % | KPI, includes idle steps |
| Max flow temperature SH heat pump (°C) | 51.0 | 58.1 | +7.1 | +13.8 % | KPI |
| Theoretical heating demand (kWh) | 13,677.6 | 11,867.3 | -1,810.4 | -13.2 % | KPI |
| Internal gains (kWh) | 4,576.2 | 4,576.3 | +0.1 | +0.0 % | KPI |
| Total electricity consumption (kWh) | 9,478.2 | 9,261.1 | -217.1 | -2.3 % | KPI |
| PV yield (kWh/kWp) | 1,181.7 | 1,181.7 | -0.0 | -0.0 % | 22.27 kWp both |
| Self-consumption rate (%) | 25.0 | 25.1 | +0.1 | +0.3 % | KPI |
| Self-sufficiency rate (%) | 69.6 | 71.4 | +1.9 | +2.7 % | KPI |
| Battery round trip (%) | 76.6 | 76.0 | -0.6 | -0.8 % | AC out / AC in |
| Battery losses (kWh) | 897.5 | 864.8 | -32.7 | -3.6 % | KPI |
| Lowest indoor air temperature (°C) | 17.9 | 18.6 | +0.7 | +4.0 % | KPI |
| Highest indoor air temperature (°C) | 29.2 | 31.9 | +2.7 | +9.4 % | KPI |
| Degree-hours below 20 °C set point (K h) | 229.9 | 15.6 | -214.3 | -93.2 % | KPI |
| Degree-hours above 25 °C (K h) | 176.7 | 406.8 | +230.1 | +130.2 % | KPI |
| Unmet hot water (kWh) | n/a | 9.5 | n/a | n/a | May 2026: not modelled; tank min 28.6 °C, 116 h below 40 °C |
| Heat pump starts (-) | n/a | 1,650.0 | n/a | n/a | May 2026 KPI 'cycles' was always 0 (fixed by #1095) |
