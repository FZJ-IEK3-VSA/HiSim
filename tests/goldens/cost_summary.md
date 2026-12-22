# Lifecycle cost summary

Simulation year 2026, country DE, horizon 20 a, interest 3.0%, price basis 2026. Monetary values as `best_estimate [min | max]` (roadmap/cost_spec.md §3.9).

## Plausibility checks

| Status | Check | Value | Expected |
|---|---|---|---|
| OK | subjects sum to total (brownfield_gross) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (brownfield_net) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (financed_net) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (landlord) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (tenant) | delta 0.00 EUR | 0 |
| OK | residual value <= purchases (brownfield_gross) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | residual value <= purchases (brownfield_net) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | subsidies <= eligible basis (brownfield_net) | 14,736 vs 38,960 EUR | support below its cost basis |
| OK | residual value <= purchases (financed_net) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | subsidies <= eligible basis (financed_net) | 14,736 vs 38,960 EUR | support below its cost basis |
| OK | residual value <= purchases (landlord) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | subsidies <= eligible basis (landlord) | 14,736 vs 38,960 EUR | support below its cost basis |
| OK | effective ELECTRICITY price (year 1) | 0.351 EUR/kWh | 0.1 - 0.6 EUR/kWh |
| OK | equivalent annual cost per m2 (brownfield_gross) | 17.178 EUR/m2a | 5 - 80 EUR/m2a |
| OK | system cost per unit of heat | 0.172 EUR/kWh | 0.05 - 0.5 EUR/kWh |
| OK | maintenance / investment NPV ratio (brownfield_gross) | 0.112  | 0.02 - 0.8  |
| WARN(!) | uncertainty band width (max-min)/gross costs (brownfield_gross) | 1.211 x | 0 - 1.1 x |

- **uncertainty band width (max-min)/gross costs (brownfield_gross)**: over 20 years; the low end is zero or below, so the width is compared with 90,599 EUR of costs before credits; very wide bands usually mean a band typo in the data

## Perspectives

| Perspective | NPV | Equivalent annual cost | Monthly (year 1) | System cost/kWh heat |
|---|---|---|---|---|
| brownfield_gross | 38,336 [-11,343 | 98,359] EUR | 2,577 [-762 | 6,611] EUR/a | -723 [-1,022 | -435] EUR/mo | 0.17 [-0.05 | 0.44] EUR/kWh |
| brownfield_net | 23,600 [-32,266 | 87,501] EUR | 1,586 [-2,169 | 5,881] EUR/a | -857 [-1,251 | -514] EUR/mo | 0.11 [-0.14 | 0.39] EUR/kWh |
| financed_net | 24,115 [-55,412 | 112k] EUR | 1,621 [-3,725 | 7,515] EUR/a | -710 [-1,185 | -246] EUR/mo | 0.11 [-0.25 | 0.50] EUR/kWh |
| landlord | -28,064 [-113k | 39,795] EUR | -1,886 [-7,596 | 2,675] EUR/a | -1,115 [-1,677 | -738] EUR/mo | -0.13 [-0.51 | 0.18] EUR/kWh |
| tenant | 51,663 [29,191 | 99,254] EUR | 3,473 [1,962 | 6,671] EUR/a | 258 [137 | 513] EUR/mo | 0.23 [0.13 | 0.44] EUR/kWh |

## Cost structure (brownfield_gross)

| Display group | NPV |
|---|---|
| Investment & financing | 38,960 [26,240 | 60,000] EUR |
| Feed-in revenue | -2,790 [-3,161 | -2,232] EUR |
| Residual value & anyway credit | -49,474 [-75,604 | -33,344] EUR |
| Replacements | 13,423 [10,738 | 17,450] EUR |
| Energy | 32,333 [27,937 | 38,928] EUR |
| Maintenance & operation | 5,882 [2,507 | 17,557] EUR |

## Per subject (brownfield_gross)

| Subject | NPV | Year-0 investment | Subsidies |
|---|---|---|---|
| HeatPump | 12,092 [-2,182 | 30,449] EUR | 16,000 [12,800 | 20,800] EUR | -0.00 EUR |
| Envelope.Windows | -3,301 [-33,936 | 31,214] EUR | 22,960 [13,440 | 39,200] EUR | -0.00 EUR |
| ELECTRICITY | 32,333 [27,937 | 38,928] EUR | 0.00 EUR | -0.00 EUR |
| ELECTRICITY_FEED_IN | -2,790 [-3,161 | -2,232] EUR | 0.00 EUR | -0.00 EUR |

## Subsidy decisions

- **HeatPump** (all perspectives with subsidy decisions): applied BEG EM heat pump — base grant (30 %) (DE_BEG_EM_HP_BASE_2024) (4,800 [3,840 | 6,240] EUR (30.0% x 16,000 EUR eligible basis = 4,800 EUR; cap not binding (30,000 EUR eligible cost))), BEG EM heat pump — income bonus (30 %) (DE_BEG_EM_HP_INCOME_2024) (4,800 [3,840 | 6,240] EUR (30.0% x 16,000 EUR eligible basis = 4,800 EUR; cap not binding (30,000 EUR eligible cost))), BEG EM heat pump — efficiency bonus (5 %) (DE_BEG_EM_HP_EFFICIENCY_2024) (800 [640 | 1,040] EUR (5.0% x 16,000 EUR eligible basis = 800 EUR; cap not binding (30,000 EUR eligible cost)))
  - undetermined BEG EM heat pump — speed bonus (20 %) (DE_BEG_EM_HP_SPEED_2024) (missing: building.existing_heating.energy_carrier, building.existing_heating.is_functional)
  - answering the open questions could unlock up to 800 EUR
- **Envelope.Windows** (all perspectives with subsidy decisions): applied §35c income-tax credit (20 % over 3 years) (DE_TAX_35C_2024) (4,592 [2,688 | 7,840] EUR, tax credit paid over 3 years (20.0% x 22,960 EUR eligible basis = 4,592 EUR; cap not binding (200,000 EUR eligible cost)))
  - undetermined BEG EM envelope grant (15 %) (DE_BEG_EM_ENVELOPE_2024) (missing: measure.technical_attributes.u_value)
  - undetermined BEG EM envelope — iSFP bonus (5 %) (DE_BEG_EM_ENVELOPE_ISFP_2024) (missing: building.has_renovation_roadmap)
  - answering the open questions could unlock up to 256 EUR

## Variant comparison (brownfield_net)

- NPV delta (variant - reference): -45,064 [-50,684 | -39,632] EUR
- Equivalent annual cost delta: -3,029 [-3,407 | -2,664] EUR/a
- Discounted payback [a]: earliest 0, expected 2, latest 4 across the three worlds (None = never within horizon)

| Subject | NPV delta |
|---|---|
| ELECTRICITY | -55,591 [-66,014 | -48,642] EUR |
| Envelope.Windows | 0.00 EUR |
| ELECTRICITY_FEED_IN | 0.00 EUR |
| HeatPump | 10,527 [-2,042 | 26,382] EUR |

_Generated <DATE> by hisim.economics; trace any value with `python -m hisim.economics explain`._
