# RenoVisor's Dublin weather year: is NSRDB 2019 representative? 2026-11-28

What was measured: the irradiance and temperature of the Dublin weather file RenoVisor runs on (NREL NSRDB, Meteosat
PSM v3, 2019, site 165308) against Met Éireann's Dublin Airport long-term values, PVGIS-SARAH2/SARAH3 and ERA5, and
the effect of PVGIS data on two RenoVisor runs (`st_hp4.json` of `../2026-11-28-stratified-solar-94/req/`, heat pump
with 4 m² of solar thermal; `req/gas_pv.json`, gas boiler with PV), full year at 900 s. Result: 2019 was a normal
year; the file holds 713 kWh/(m²·a) of global horizontal irradiance against 974 measured at Dublin Airport and 990
from SARAH3 for 2019, and is 0.6 K warmer than ERA5. PVGIS data raise PV yield by 46 %, solar-thermal yield by 52 %
and final energy by 2.5 % (gas) to 4.8 % (heat pump). Cited by `roadmap/stratified_water_storage_spec.md` §7 as E7 and
in D15.

Base commit: origin/main `429cbff09`.

## Files

- `sources/`: the monthly reference data as downloaded (Met Éireann Dublin Airport, PVGIS monthly radiation for ERA5,
  SARAH2 and SARAH3).
- `scripts/make_variants.py`: builds the alternative weather files (SARAH3 irradiance, SARAH3 with ERA5 temperature
  and wind, the PVGIS TMY) in HiSim's NSRDB format from PVGIS downloads; `scripts/nsrdb_remote.py`: reads NSRDB's
  other years for the site.
- `scripts/run_all.sh <variant>...`: both requests on each weather variant (it swaps the Dublin file in the worktree;
  copy `st_hp4.json` into `req/` first);
  `scripts/compare.py`: the table, `compare_tables.md` its output.

Not kept: the PVGIS hourly series and TMY downloads and the variant files (about 20 MB, rebuilt by
`make_variants.py`), the runs, the check of HiSim's weather reader against the file.
