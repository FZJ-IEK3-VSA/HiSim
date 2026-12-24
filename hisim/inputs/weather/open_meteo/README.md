# Open-Meteo weather files (`OPEN_METEO`)

Hourly weather of 2019, one file per place.

## Source and licence

**[Weather data by Open-Meteo.com](https://open-meteo.com/)**, licensed under
[Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/).
The data comes from the IFS weather model of the European Centre for Medium-Range Weather Forecasts (ECMWF),
at a resolution of 9 km. Cite: Zippenfenig, P. (2023). Open-Meteo.com Weather API. Zenodo.
https://doi.org/10.5281/ZENODO.7970649

**Changes made:** the variables were selected and renamed, the place's offset from UTC was added to the header, and the result was written as
CSV. The values are as delivered. Open-Meteo
corrected the temperature to the height of the station, which the request states.

Anyone who passes these files on has to keep the credit, the link to the licence and the note on the changes.
Open-Meteo's free service, through which they were downloaded on 2026-12-22, is for non-commercial use; the licence
of the data has no such limit (https://open-meteo.com/en/licence, https://open-meteo.com/en/terms).

## Files

A file's name states the place, the latitude, the longitude and the year. `LocationEnum` lists the stations.

| Station | Province or country | Place | Latitude, longitude | Height in m | SHA-256 (first 16 digits) |
|---|---|---|---|---|---|
| `IE` | Ireland | Dublin | 53.37, -6.26 | 25 | `856b05ba7fa9451f` |
| `NL` | Netherlands | Amsterdam | 52.37, 4.9 | 5 | `0dcc7ab734400a44` |
| `ES_BI` | Bizkaia | Bilbao airport | 43.298, -2.906 | 39 | `6246ae0504b266cf` |
| `ES_SS` | Gipuzkoa | San Sebastian airport | 43.357, -1.792 | 8 | `01b75b1ecbd661c3` |
| `ES_VI` | Araba/Álava | Vitoria airport | 42.883, -2.724 | 508 | `98fad53575f4fad1` |
| `ES_NA` | Navarra | Pamplona airport | 42.77, -1.646 | 452 | `943a92a61c31ead4` |
| `ES_LO` | La Rioja | Logrono airport | 42.452, -2.331 | 352 | `2254cbfcf228565f` |
| `ES_HU` | Huesca | Huesca airfield | 42.084, -0.325 | 541 | `5b9612f142502670` |
| `ES_Z` | Zaragoza | Zaragoza airport | 41.661, -1.004 | 247 | `9dd6049c68dc8548` |
| `ES_L` | Lleida | Lleida | 41.626, 0.598 | 192 | `508d2e470555a2b2` |
| `ES_T` | Tarragona | Reus airport | 41.15, 1.179 | 68 | `aa96d3c55c754d8c` |
| `ES_GI` | Girona | Girona airport | 41.912, 2.763 | 127 | `2190253fe88795eb` |
| `ES_B` | Barcelona | Barcelona airport | 41.293, 2.07 | 6 | `5e6966141b95ccfc` |

Each was written by `scripts/fetch_open_meteo_weather.py`, for example:

```bash
python scripts/fetch_open_meteo_weather.py --name "Bilbao airport" --latitude 43.298 --longitude -2.906 \
    --elevation 39 --utc-offset 1 --directory hisim/inputs/weather/open_meteo/spain
```

## Format

The first two lines hold the place's name, longitude and latitude, and how many hours its standard time is ahead of UTC.
Then follow the 8,760 hours of the year, stamped in UTC:
temperature in °C, relative humidity in %, pressure in hPa, wind speed in m/s at 10 m, wind direction in degrees, and the
global and direct irradiance on a horizontal surface in W/m². An irradiance is the mean of the hour that ends at the stamp;
the other values stand at the stamp. HiSim's reader takes this into account and lays the year onto the place's standard time
(`read_era5_data`).

## Checks

**Ireland and the Netherlands**, against ground measurements of 2019: Met Éireann's Dublin Airport (daily and hourly data, station 532, CC BY 4.0)
and KNMI's Schiphol (hourly data, station 240). The NSRDB files are those HiSim used until 2026-12-22. Degree days are below 15 °C, the sun is in kWh/m².

| Place | | Measured | Here | NSRDB file before |
|---|---|---|---|---|
| Dublin | yearly sun | 957 (360 days) | 990 (+3 %) | 713 (−25 %) |
| | degree days | 2,021 | 1,883 (−7 %) | 1,763 (−13 %) |
| | mean temperature | 9.9 °C | 10.3 °C | 10.5 °C |
| Amsterdam | yearly sun | 1,109 | 1,153 (+4 %) | 852 (−23 %) |
| | degree days | 1,773 | 1,847 (+4 %) | 1,818 (+3 %) |
| | mean temperature | 11.3 °C | 11.0 °C | 11.1 °C |

Dublin Airport lies 46 m higher than the place of the file, which explains about 0.3 K. Single months of the sun lie between 8 % below and 21 % above the measurements; the NSRDB files had less than half of the sun in December.

**Spain.** Heating degree days below 15 °C against the station's own hourly measurements of 2019 (NOAA, ISD-Lite), and the yearly global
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
