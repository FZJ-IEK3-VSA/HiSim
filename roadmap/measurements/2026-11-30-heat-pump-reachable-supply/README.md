# The air/water heat pump's reachable supply, 2026-11-30

What was measured: the highest space-heating supply the air/water heat pump (`MoreAdvancedHeatPumpHPLib`, preset
`air_water`, hplib Generic group 1 rated at A-7/W52) reaches, from the component's own functions; no simulation. The
compressor's maximal outlet is `T_max = 69.04 + 1.759 · T_outdoor` (°C), 56.72 °C at −7 °C, independent of the
machine's size, its rating temperature and a stated SCOP; above it the backup rod adds the lift at COP 1. Cited by
`roadmap/emitters_and_room_temperature_spec.md` (§9 and Appendix A.4), which states the result.

Base commit: origin/main `569e2f018`.

## Files

- `reachable_supply.py`: prints the line, the compressor's COP on it, the rated power up to the rating point and the
  rod's share, for three sizes and three rating temperatures.
- `rating_below_minus7.py`: prints whether the preset builds for a heating reference temperature below −7 °C.

Their printed output was not kept: both run in seconds on the base commit, without a simulation.

## Run again

```bash
git worktree add WORKTREE 569e2f018
PYTHONPATH=WORKTREE python roadmap/measurements/2026-11-30-heat-pump-reachable-supply/reachable_supply.py
```
