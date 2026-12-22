#Housing database for Building class

**Source & License**:

 [![License: CC BY 4.0](https://img.shields.io/badge/License-CC%20BY%204.0-lightgrey.svg)](https://creativecommons.org/licenses/by/4.0/)

**Summary**:

Data contains TABULA\EPISCOPE project data used by class Building to define the simulated residence to be considered and the input values used for the 5R1C model.

`data_processed/episcope-tabula.csv` is the table as published. Where a row contradicts itself, `tabula_corrections.yaml` states the corrected value with its reason and source, and HiSim applies it when it reads the table. So far this concerns Spanish rows (`ES.ME`) only.

**Content**

* **number of columns**: 1 tool manufacturer
* **length**: 1 year
* **time increment**: 15min 

| datetime |  [W] |
| :--- | :--- |
| 2019-01-01 00:00:00+01:00 | 15680 |
| 2019-01-01 00:15:00+01:00 | 15520 |
| ... | ... |
