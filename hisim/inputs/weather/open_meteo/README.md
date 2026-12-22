# Open-Meteo weather files (`OPEN_METEO`)

Hourly weather of 2019, one file per place.

## Source and licence

**[Weather data by Open-Meteo.com](https://open-meteo.com/)**, licensed under
[Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/).
The data comes from the IFS weather model of the European Centre for Medium-Range Weather Forecasts (ECMWF),
at a resolution of 9 km. Cite: Zippenfenig, P. (2023). Open-Meteo.com Weather API. Zenodo.
https://doi.org/10.5281/ZENODO.7970649

**Changes made:** the variables were selected and renamed, and written as CSV. The values are as delivered. Open-Meteo
corrected the temperature to the height of the station, which the request states.

Anyone who passes these files on has to keep the credit, the link to the licence and the note on the changes.
Open-Meteo's free service, through which they were downloaded on 2026-12-22, is for non-commercial use; the licence
of the data has no such limit (https://open-meteo.com/en/licence, https://open-meteo.com/en/terms).

## Files

A file's name states the place, the latitude, the longitude and the year. `LocationEnum` lists the stations.

| Station | Province | Place | Latitude, longitude | Height in m | SHA-256 (first 16 digits) |
|---|---|---|---|---|---|
| `ES_BI` | Bizkaia | Bilbao airport | 43.298, -2.906 | 39 | `42bc2d35a7f89fcf` |
| `ES_SS` | Gipuzkoa | San Sebastian airport | 43.357, -1.792 | 8 | `c29e90979502b9d6` |
| `ES_VI` | Araba/Álava | Vitoria airport | 42.883, -2.724 | 508 | `479eb4c4af0721e4` |
| `ES_NA` | Navarra | Pamplona airport | 42.77, -1.646 | 452 | `9a52bf3dc5f47e0b` |
| `ES_LO` | La Rioja | Logrono airport | 42.452, -2.331 | 352 | `29f210600d68b604` |
| `ES_HU` | Huesca | Huesca airfield | 42.084, -0.325 | 541 | `b90af1886f210343` |
| `ES_Z` | Zaragoza | Zaragoza airport | 41.661, -1.004 | 247 | `f44c88f39a98fc3b` |
| `ES_L` | Lleida | Lleida | 41.626, 0.598 | 192 | `4341a7d79b3018a4` |
| `ES_T` | Tarragona | Reus airport | 41.15, 1.179 | 68 | `97c1668c8aaea0d6` |
| `ES_GI` | Girona | Girona airport | 41.912, 2.763 | 127 | `a959c476da04b235` |
| `ES_B` | Barcelona | Barcelona airport | 41.293, 2.07 | 6 | `2cb55d6603625f9e` |

Each was written by `scripts/fetch_open_meteo_weather.py`, for example:

```bash
python scripts/fetch_open_meteo_weather.py --name "Bilbao airport" --latitude 43.298 --longitude -2.906 \
    --elevation 39 --directory hisim/inputs/weather/open_meteo/spain
```

## Format

The first two lines hold the place's name, longitude and latitude. Then follow the 8,760 hours of the year, stamped in UTC:
temperature in °C, relative humidity in %, pressure in hPa, wind speed in m/s at 10 m, wind direction in degrees, and the
global and direct irradiance on a horizontal surface in W/m². An irradiance is the mean of the hour that ends at the stamp;
the other values stand at the stamp. HiSim's reader takes this into account (`read_era5_data`).

## Checks

Heating degree days below 15 °C against the station's own hourly measurements of 2019 (NOAA, ISD-Lite), and the yearly global
sun against the satellite data of PVGIS-SARAH3 for 2019, in kWh/m²:

| Place | Degree days, measured | here | Difference | Sun here | PVGIS | Difference |
|---|---|---|---|---|---|---|
| Bilbao airport | 930 | 941 | +1 % | 1,378 | 1,331 | +4 % |
| San Sebastian airport | 846 | 942 | +11 % | 1,380 | 1,346 | +3 % |
| Vitoria airport | 1,782 | 1,616 | -9 % | 1,445 | 1,469 | -2 % |
| Pamplona airport | 1,621 | 1,585 | -2 % | 1,566 | 1,562 | +0 % |
| Logrono airport | 1,295 | 1,328 | +3 % | 1,559 | 1,621 | -4 % |
| Huesca airfield | 1,473 | 1,398 | -5 % | 1,715 | 1,784 | -4 % |
| Zaragoza airport | 1,023 | 977 | -4 % | 1,712 | 1,772 | -3 % |
| Lleida | 1,252 | 1,156 | -8 % | 1,718 | 1,780 | -3 % |
| Reus airport | 813 | 743 | -9 % | 1,720 | 1,746 | -1 % |
| Girona airport | 1,190 | 1,039 | -13 % | 1,623 | 1,687 | -4 % |
| Barcelona airport | 622 | 702 | +13 % | 1,692 | 1,710 | -1 % |

- **Sun:** within 4 % in every place. Single months differ by up to 16 %.
- **Temperature:** Girona is the weakest. Its airport lies in a valley where winter nights are 1.8 K colder than in the
  model. Vitoria, Reus and Lleida are 8 to 9 % too mild, San Sebastián and Barcelona 11 to 13 % too cold.
- 2019 was milder than earlier years. Spain's official climate guide counts 1,192 degree days in Zaragoza for 1998 to 2007,
  and the station itself measured 1,023 in 2019.
