"""Configuration module."""

from typing import Any, ClassVar, Optional, Tuple
from dataclasses import dataclass, field
from dataclasses_json import dataclass_json
from hisim.loadtypes import LoadTypes, ComponentType
from hisim import log
from hisim.hydronics import Water

"""
Sources for opex techno-economic parameters:
        [1]: https://de.statista.com/statistik/daten/studie/914784/umfrage/entwicklung-der-strompreise-in-deutschland-verivox-verbraucherpreisindex/
        [2]: https://echtsolar.de/einspeiseverguetung/  (average of monthly injection revenue)
        [3]: https://de.statista.com/statistik/daten/studie/779/umfrage/durchschnittspreis-fuer-dieselkraftstoff-seit-dem-jahr-1950/
        [4]: https://de.statista.com/statistik/daten/studie/168286/umfrage/entwicklung-der-gaspreise-fuer-haushaltskunden-seit-2006/
        [5]: https://de.statista.com/statistik/daten/studie/38897/umfrage/co2-emissionsfaktor-fuer-den-strommix-in-deutschland-seit-1990/
        [6]: https://www.destatis.de/DE/Themen/Wirtschaft/Preise/Erdgas-Strom-DurchschnittsPreise/_inhalt.html#421258
        [7]: https://de.statista.com/statistik/daten/studie/250114/umfrage/preis-fuer-fernwaerme-nach-anschlusswert-in-deutschland/
        [8]: https://www.google.com/url?sa=t&source=web&rct=j&opi=89978449&url=https://www.bafa.de/SharedDocs/Downloads/DE/Energie/
             eew_infoblatt_co2_faktoren_2022.pdf%3F__blob%3DpublicationFile%26v%3D6&ved=2ahUKEwjai6GzsP2MAxW6RPEDHbV2G-cQFnoECFkQAQ&usg=AOvVaw1U3FERIjm5HLPDAuuO5ig0
        [9]: https://www.umweltbundesamt.de/themen/co2-emissionen-pro-kilowattstunde-strom-2024
        [10]: https://www-genesis.destatis.de/datenbank/online/statistic/61243/table/61243-0002
        [11]: https://www.bafa.de/SharedDocs/Downloads/DE/Energie/eew_infoblatt_co2_faktoren_2025.pdf?__blob=publicationFile&v=3
        [12]: https://de.statista.com/statistik/daten/studie/2633/umfrage/entwicklung-des-verbraucherpreises-fuer-leichtes-heizoel-seit-1960/
        [13]: https://de.statista.com/statistik/daten/studie/214738/umfrage/preisentwicklung-fuer-holzpellets-in-deutschland/
        [14]: https://www.umweltbundesamt.de/system/files/medien/479/publikationen/
              factsheet_ansatz_zur_neubewertung_von_co2-emissionen_aus_der_holzverbrennung_0.pdf
        [15]: https://mediathek.fnr.de/energiepreisentwicklung.html
        [16]: https://de.statista.com/statistik/daten/studie/250114/umfrage/preis-fuer-fernwaerme-nach-anschlusswert-in-deutschland/
        [17]: https://doi.org/10.1016/j.enbuild.2022.112480 (Knosala et al. 2022)
        [18]: https://doi.org/10.1016/j.enbuild.2024.114814
        [19]: https://op.europa.eu/en/publication-detail/-/publication/380090c3-a2dc-11ee-b164-01aa75ed71a1/language-en
        [20]: https://sonnstrom.de/photovoltaikanlage-und-waermepumpe-stromzaehler/
        [21]: https://www.verivox.de/
        [22]: https://ariadneprojekt.de/publikation/analyse-heizkosten-und-treibhausgasemissionen-in-bestandswohngebauden/
        [23]: https://www.e-control.at/konsumenten/strom/strompreis/was-kostet-eine-kwh
        [24]: https://www.umweltbundesamt.at/fileadmin/site/publikationen/rep0888.pdf
        [25]: https://www.oem-ag.at/fileadmin/user_upload/Dokumente/marktpreis/Marktpreise_2024.pdf
        [26]: https://www.e-control.at/preismonitor
        [27]: https://www.heizoel24.at/heizoelpreise
        [28]: https://de.statista.com/statistik/daten/studie/796450/umfrage/durchschnittlicher-preis-fuer-einen-liter-diesel-in-oesterreich/
        [29]: https://www.propellets.at/aktuelle-pelletpreise
        [30]: https://www.biomasseverband.at/energietraegervergleich/
        [31]: https://waermepreise.at/tarifuebersicht/#/?seite=19&kunde=1&art=1
        [32]: https://www.erdgasautos.at/wasserstoff/tanken/
        [33]: https://www.squarevest.ag/blog/strompreisentwicklung-prognose
        [34]: https://kostenlos.com/wp-content/uploads/gas/BMWK-Wirtschaftslichkeitsberechnung-zum-Gaspreis-Prognose-bis-2042.png
        [35]: https://trading.de/prognosen/oelpreis/
"""
opex_techno_economic_parameters = {
    "DE": {
        2018: {
            "electricity_costs_in_euro_per_kwh": 0.27825,  # EUR/kWh  # Source: [1]
            "electricity_footprint_in_kg_per_kwh": 0.473,  # kgCO2eq/kWh  # Source: [5]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.1205,  # EUR/kWh  # Source: [2]
            "gas_costs_in_euro_per_kwh": 0.0664,  # EUR/kWh  # Source: [4]
            "gas_footprint_in_kg_per_kwh": 0.24,  # kgCO2eq/kWh
            "oil_costs_in_euro_per_l": 1.159835766,  # EUR/l
            "oil_footprint_in_kg_per_l": 3.2,  # kgCO2eq/l
            "diesel_costs_in_euro_per_l": 1.2890,  # EUR/l  # Source: [3]
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l
            "pellet_costs_in_euro_per_t": 247,  # EUR/t # Source: [13]
            "pellet_footprint_in_kg_per_kwh": 0.036,  # kgCo2eq/kWh # Source: [8]
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: [15] using value for 2024 as almost constant over past years
            "wood_chip_footprint_in_kg_per_kwh": 0.0313,  # kgCo2eq/kWh # Source : [14]
            "district_heating_costs_in_euro_per_kwh": 0.07672,  # EUR/kWh Source : [16]
            "district_heating_footprint_in_kg_per_kwh": 0.280,  # kgCo2eq/kWh Source : [8]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.25,  # Source: [17] using value of 2020 and assuming it is almost constant for several years
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
        2019: {
            "electricity_costs_in_euro_per_kwh": 0.295,  # EUR/kWh  # Source: [1]
            "electricity_footprint_in_kg_per_kwh": 0.411,  # kgCO2eq/kWh  # Source: [5]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.1072,  # EUR/kWh  # Source: [2]
            "gas_costs_in_euro_per_kwh": 0.0728,  # EUR/kWh  # Source: [4]
            "gas_footprint_in_kg_per_kwh": 0.24,  # kgCO2eq/kWh
            "oil_costs_in_euro_per_l": 1.159835766,  # EUR/l
            "oil_footprint_in_kg_per_l": 3.2,  # kgCO2eq/l
            "diesel_costs_in_euro_per_l": 1.2670,  # EUR/l  # Source: [3]
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l
            "pellet_costs_in_euro_per_t": 251,  # EUR/t # Source: [13]
            "pellet_footprint_in_kg_per_kwh": 0.036,  # kgCo2eq/kWh # Source: [8]
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: [15] using value for 2024 as almost constant over past years
            "wood_chip_footprint_in_kg_per_kwh": 0.0313,  # kgCo2eq/kWh # Source : [14]
            "district_heating_costs_in_euro_per_kwh": 0.07904,  # EUR/kWh Source : [16]
            "district_heating_footprint_in_kg_per_kwh": 0.280,  # kgCo2eq/kWh Source : [8]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.25,  # Source: [17] using value of 2020 and assuming it is almost constant for several years
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
        2020: {
            "electricity_costs_in_euro_per_kwh": 0.3005,  # EUR/kWh  # Source: [1]
            "electricity_footprint_in_kg_per_kwh": 0.369,  # kgCO2eq/kWh  # Source: [5]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.0838,  # EUR/kWh  # Source: [2]
            "gas_costs_in_euro_per_kwh": 0.0699,  # EUR/kWh  # Source: [4]
            "gas_footprint_in_kg_per_kwh": 0.24,  # kgCO2eq/kWh
            "oil_costs_in_euro_per_l": 1.159835766,  # EUR/l
            "oil_footprint_in_kg_per_l": 3.2,  # kgCO2eq/l
            "diesel_costs_in_euro_per_l": 1.1240,  # EUR/l  # Source: [3]
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l
            "pellet_costs_in_euro_per_t": 237,  # EUR/t # Source: [13]
            "pellet_footprint_in_kg_per_kwh": 0.036,  # kgCo2eq/kWh # Source: [8]
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: [15] using value for 2024 as almost constant over past years
            "wood_chip_footprint_in_kg_per_kwh": 0.0313,  # kgCo2eq/kWh # Source : [14]
            "district_heating_costs_in_euro_per_kwh": 0.07656,  # EUR/kWh Source : [16]
            "district_heating_footprint_in_kg_per_kwh": 0.280,  # kgCo2eq/kWh Source : [8]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.25,  # Source: [17] using value of 2020 and assuming it is almost constant for several years
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
        2021: {
            "electricity_costs_in_euro_per_kwh": 0.3005,  # EUR/kWh  # Source: [1]
            "electricity_footprint_in_kg_per_kwh": 0.410,  # kgCO2eq/kWh  # Source: [5]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.0753,  # EUR/kWh  # Source: [2]
            "gas_costs_in_euro_per_kwh": 0.0745,  # EUR/kWh  # Source: [4]
            "gas_footprint_in_kg_per_kwh": 0.24,  # kgCO2eq/kWh
            "oil_costs_in_euro_per_l": 1.159835766,  # EUR/l
            "oil_footprint_in_kg_per_l": 3.2,  # kgCO2eq/l
            "diesel_costs_in_euro_per_l": 1.399,  # EUR/l  # Source: [3]
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l
            "pellet_costs_in_euro_per_t": 241,  # EUR/t # Source: [13]
            "pellet_footprint_in_kg_per_kwh": 0.036,  # kgCo2eq/kWh # Source: [8]
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: [15] using value for 2024 as almost constant over past years
            "wood_chip_footprint_in_kg_per_kwh": 0.0313,  # kgCo2eq/kWh # Source : [14]
            "district_heating_costs_in_euro_per_kwh": 0.08277,  # EUR/kWh Source : [16]
            "district_heating_footprint_in_kg_per_kwh": 0.280,  # kgCo2eq/kWh Source : [8]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.25,  # Source: [17] using value of 2020 and assuming it is almost constant for several years
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
        2022: {
            "electricity_costs_in_euro_per_kwh": 0.43025,  # EUR/kWh  # Source: [1]
            "electricity_footprint_in_kg_per_kwh": 0.434,  # kgCO2eq/kWh  # Source: [5]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.0723,  # EUR/kWh  # Source: [2]
            "gas_costs_in_euro_per_kwh": 0.0951,  # EUR/kWh  # Source: [4]
            "gas_footprint_in_kg_per_kwh": 0.24,  # kgCO2eq/kWh
            "oil_costs_in_euro_per_l": 1.159835766,  # EUR/l
            "oil_footprint_in_kg_per_l": 3.2,  # kgCO2eq/l
            "diesel_costs_in_euro_per_l": 1.96,  # EUR/l  # Source: [3]
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l
            "pellet_costs_in_euro_per_t": 519,  # EUR/t # Source: [13]
            "pellet_footprint_in_kg_per_kwh": 0.036,  # kgCo2eq/kWh # Source: [8]
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: [15] using value for 2024 as almost constant over past years
            "wood_chip_footprint_in_kg_per_kwh": 0.0313,  # kgCo2eq/kWh # Source : [14]
            "district_heating_costs_in_euro_per_kwh": 0.11945,  # EUR/kWh Source : [16]
            "district_heating_footprint_in_kg_per_kwh": 0.280,  # kgCo2eq/kWh Source : [8]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.25,  # Source: [17] using value of 2020 and assuming it is almost constant for several years
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
        2023: {
            "electricity_costs_in_euro_per_kwh": 0.4175,  # EUR/kWh  # Source: [6]
            "electricity_footprint_in_kg_per_kwh": 0.380,  # kgCO2eq/kWh  # Source: [5]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.0733,  # EUR/kWh  # Source: [2]
            "gas_costs_in_euro_per_kwh": 0.1141,  # EUR/kWh  # Source: [6]
            "gas_footprint_in_kg_per_kwh": 0.247,  # kgCO2eq/kWh
            "oil_costs_in_euro_per_l": 1.159835766,  # EUR/l
            "oil_footprint_in_kg_per_l": 3.2,  # kgCO2eq/l
            "diesel_costs_in_euro_per_l": 1.73,  # EUR/l  # Source: [3]
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l
            "pellet_costs_in_euro_per_t": 390,  # EUR/t # Source: [13]
            "pellet_footprint_in_kg_per_kwh": 0.036,  # kgCo2eq/kWh # Source: [8]
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: [15] using value for 2024 as almost constant over past years
            "wood_chip_footprint_in_kg_per_kwh": 0.0313,  # kgCo2eq/kWh # Source : [14]
            "district_heating_costs_in_euro_per_kwh": 0.15034,  # EUR/kWh Source : [16]
            "district_heating_footprint_in_kg_per_kwh": 0.280,  # kgCo2eq/kWh Source : [8]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.25,  # Source: [17] using value of 2020 and assuming it is almost constant for several years
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
        2024: {
            "electricity_costs_in_euro_per_kwh": 0.3125,  # EUR/kWh  # Source: [22], normal costs + CO2-price of 2024
            "electricity_footprint_in_kg_per_kwh": 0.338,  # kgCO2eq/kWh  # Source: [22]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.0692,  # EUR/kWh  # Source: [2] average of 2024 values
            "gas_costs_in_euro_per_kwh": 0.1166,  # EUR/kWh  # Source: [22], normal costs + CO2-price of 2024
            "gas_footprint_in_kg_per_kwh": 0.24,  # kgCO2eq/kWh # Source: [22]
            "oil_costs_in_euro_per_l": 1.13,  # EUR/l # Source: [22,11], normal costs + CO2-price of 2024
            "oil_footprint_in_kg_per_l": 3.14,  # kgCO2eq/l # Source: [22],
            "diesel_costs_in_euro_per_l": 1.6649,  # EUR/l  # Source: [3]
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l
            "pellet_costs_in_euro_per_t": 278.55,  # EUR/t # Source: [22,11], normal costs + CO2-price of 2024
            "pellet_footprint_in_kg_per_kwh": 0.036,  # kgCo2eq/kWh # Source: [22]
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: [15]
            "wood_chip_footprint_in_kg_per_kwh": 0.0313,  # kgCo2eq/kWh # Source : [14]
            "district_heating_costs_in_euro_per_kwh": 0.121,  # EUR/kWh # Source: [22], normal costs + CO2-price of 2024
            "district_heating_footprint_in_kg_per_kwh": 0.169,  # kgCo2eq/kWh # Source: [22]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.25,  # Source: [17] using value of 2020 and assuming it is almost constant for several years
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
        2050: {
            "electricity_costs_in_euro_per_kwh": 0.2810,  # Source: [22], normal costs + CO2-price of 2050 (2050 CO2-price from linear regression)
            "electricity_footprint_in_kg_per_kwh": 0.0,  # kgCO2eq/kWh  # Source: [22], carbon free in 2050
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.0692,  # EUR/kWh  # Source: own assumption, same as 2024
            "gas_costs_in_euro_per_kwh": 0.3,  # Source: [22], normal costs + CO2-price of 2050 (2050 CO2-price from linear regression)
            "gas_footprint_in_kg_per_kwh": 0.24,  # kgCO2eq/kWh # Source: [22]
            "oil_costs_in_euro_per_l": 3.34,  # Source: [22,11], normal costs + CO2-price of 2050 (2050 CO2-price from linear regression)
            "oil_footprint_in_kg_per_l": 3.14,  # kgCO2eq/l # Source: [22]
            "diesel_costs_in_euro_per_l": 2 * 1.6649,  # EUR/l  # Source: own assumption (more expensive than in 2024)
            "diesel_footprint_in_kg_per_l": 2.0,  # kgCO2eq/l, same as 2024
            "pellet_costs_in_euro_per_t": 366.30,  # Source: [22], normal costs + CO2-price of 2050 (2050 CO2-price from linear regression)
            "pellet_footprint_in_kg_per_kwh": 0.0,  # kgCo2eq/kWh # assume carbon free
            "wood_chip_costs_in_euro_per_t": 96,  # EUR/t Source: own assumption, same as 2024
            "wood_chip_footprint_in_kg_per_kwh": 0.0,  # kgCo2eq/kWh # assume carbon free
            "district_heating_costs_in_euro_per_kwh": 0.1410,  # Source: [22], normal costs + CO2-price of 2050 (2050 CO2-price from linear regression)
            "district_heating_footprint_in_kg_per_kwh": 0.0,  # kgCO2eq/kWh  # Source: [22], carbon free in 2050
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.1790,  # Source: [22], normal costs + CO2-price of 2050 (2050 CO2-price from linear regression)
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,  # kgCO2eq/kWh
        },
    },
    "AT": {
        2025: {
            "electricity_costs_in_euro_per_kwh": 0.292,  # [23]
            "electricity_footprint_in_kg_per_kwh": 0.167,  # [24]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.06305,  # [25] mean of values
            "gas_costs_in_euro_per_kwh": 0.1065,  # average from [26]
            "gas_footprint_in_kg_per_kwh": 0.249,  # [24]
            "oil_costs_in_euro_per_l": 1.089,  # [27]
            "oil_footprint_in_kg_per_l": 0.352,  # [24]
            "diesel_costs_in_euro_per_l": 1.54,  # average of 2025 values (up until September) [28]
            "diesel_footprint_in_kg_per_l": 0.332,  # [24]
            "pellet_costs_in_euro_per_t": 297.98,  # [29]
            "pellet_footprint_in_kg_per_kwh": 0.026,  # [24]
            "wood_chip_costs_in_euro_per_t": 307.02,  # [30]
            "wood_chip_footprint_in_kg_per_kwh": 0.019,  # [24]
            "district_heating_costs_in_euro_per_kwh": 0.1,  # average estimated based on [31]
            "district_heating_footprint_in_kg_per_kwh": 0.179,  # [24] district heating average
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.39,  # average value from [32]
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,
        },
        2040: {
            "electricity_costs_in_euro_per_kwh": 0.32,  # [33]
            "electricity_footprint_in_kg_per_kwh": 0.007,  # [24]
            "electricity_to_grid_revenue_in_euro_per_kwh": 0.06305,  # same as for 2025, no data on future development found
            "gas_costs_in_euro_per_kwh": 0.16,  # [34]
            "gas_footprint_in_kg_per_kwh": 0.249,  # [24]
            "oil_costs_in_euro_per_l": 1.5,  # very rough average based on [35]
            "oil_footprint_in_kg_per_l": 0.352,  # [24]
            "diesel_costs_in_euro_per_l": 1.54,  # assume same value as 2025
            "diesel_footprint_in_kg_per_l": 0.332,  # [24]
            "pellet_costs_in_euro_per_t": 297.98,  # assume same value as 2025
            "pellet_footprint_in_kg_per_kwh": 0.026,  # [24]
            "wood_chip_costs_in_euro_per_t": 307.02,  # assume same value as 2025
            "wood_chip_footprint_in_kg_per_kwh": 0.019,  # [24]
            "district_heating_costs_in_euro_per_kwh": 0.1,  # assume same value as 2025
            "district_heating_footprint_in_kg_per_kwh": 0.179,  # [24]
            "green_hydrogen_gas_costs_in_euro_per_kwh": 0.39,  # assume same value as 2025
            "green_hydrogen_gas_footprint_in_kg_per_kwh": 0,
        }
    }
}


@dataclass_json
@dataclass
class EmissionFactorsAndCostsForFuelsConfig:
    """Emission factors and costs for fuels config class."""

    electricity_costs_in_euro_per_kwh: float  # EUR/kWh
    electricity_footprint_in_kg_per_kwh: float  # kgCO2eq/kWh
    electricity_to_grid_revenue_in_euro_per_kwh: float  # EUR/kWh
    gas_costs_in_euro_per_kwh: float  # EUR/kWh
    gas_footprint_in_kg_per_kwh: float  # kgCO2eq/kWh
    oil_costs_in_euro_per_l: float  # EUR/l
    oil_footprint_in_kg_per_l: float  # kgCO2eq/l
    diesel_costs_in_euro_per_l: float  # EUR/l
    diesel_footprint_in_kg_per_l: float  # kgCO2eq/l
    pellet_costs_in_euro_per_t: float  # EUR/t
    pellet_footprint_in_kg_per_kwh: float  # kgCo2eq/kWh
    wood_chip_costs_in_euro_per_t: float  # EUR/t
    wood_chip_footprint_in_kg_per_kwh: float  # kgCo2eq/kWh
    district_heating_costs_in_euro_per_kwh: float  # EUR/kWh
    district_heating_footprint_in_kg_per_kwh: float  # kgCo2eq/kWh
    green_hydrogen_gas_costs_in_euro_per_kwh: float  # EUR/kWh
    green_hydrogen_gas_footprint_in_kg_per_kwh: float  # kgCo2eq/kWh

    @classmethod
    def get_values_for_year(
        cls, year: int, country: str
    ) -> "EmissionFactorsAndCostsForFuelsConfig":  # pylint: disable=too-many-return-statements
        """Get emission factors and fuel costs for certain year."""

        if country not in opex_techno_economic_parameters:
            raise KeyError(f"No Emission and cost factors implemented yet for the country '{country}'.")

        if year not in opex_techno_economic_parameters[country]:
            raise KeyError(f"No Emission and cost factors implemented yet for the year {year} in {country}.")

        return EmissionFactorsAndCostsForFuelsConfig(**opex_techno_economic_parameters[country][year])


"""
Sources for capex techno-economic parameters:
        [18]: http://dx.doi.org/10.1016/j.enbuild.2017.04.079
        [19]: /hisim/inputs/costs_and_emissions/why_project/emission_factors_and_costs_devices.csv
        (values are taken from WHY-project: https://cordis.europa.eu/project/id/891943/results but no concrete source was found)
        [20]: https://www.gebaeudeforum.de/service/downloads/ -> search for "Wärmeerzeugung im Bestand mit EE", January 2024
        [21]: https://  doi.org/10.3390/su13041938
        [22]:
            https://www.duh.de/fileadmin/user_upload/download/Projektinformation/Energieeffizienz/Wärmepumpen/300623_Waermepumpen_Faktenpapier_Neuauflage_Digital.pdf
        [23]: VDI2067-1
        [24]: https://doi.org/10.1016/j.renene.2023.01.117
        [25]: https://solarenergie.de/stromspeicher/preise
        [26]: https://www.ostrom.de/en/post/how-much-does-a-smart-meter-cost-in-2025
        [27]: https://mcsmeters.com/collections/gas-meters
        [28]: https://www.gasag.de/magazin/energiesparen/energiemanagementsystem-privathaushalt/
        [29]: https://www.adac.de/rund-ums-haus/energie/spartipps/energiemanagementsystem-zuhause/
        [30]: https://www.co2online.de/modernisieren-und-bauen/solarthermie/solarthermie-preise-kosten-amortisation/
        [31]: https://www.finanztip.de/photovoltaik/pv-anlage-finanzieren/
        [31]: https://www.kfw.de/inlandsfoerderung/Unternehmen/Energie-Umwelt/F%C3%B6rderprodukte/Erneuerbare-Energien-Standard-(270)/
        [32]: hisim/components/simple_water_storage.py -> function get_scaled_hot_water_storage
        [33]: https://renewa.de/sanierung/gewerke/heizung/fussbodenheizung/foerderung
        [34]: https://www.vattenfall.de/infowelt-energie/nachhaltig-heizen/fussbodenheizung-kosten-fuer-einbau-und-betrieb#
        [35]: https://www.dein-heizungsbauer.de/ratgeber/bauen-sanieren/fussbodenheizung-oder-heizkoerper/#c3851
        [36]: https://www.heizsparer.de/heizung/heizkorper/fussbodenheizung/fussbodenheizung-oder-heizkoerper
        [37]: https://www.co2online.de/modernisieren-und-bauen/heizung/oelheizung-laufende-kosten/
        [38]: https://www.vaillant.at/privatanwender/tipps-und-wissen/heiztechnologien/warmepumpen/kosten-warmepumpe/#anschaffungskosten
        [39]: https://www.co2online.de/modernisieren-und-bauen/heizung/heizungsarten-im-vergleich/
        [40]: https://www.thermondo.de/info/rat/waermepumpe/lebensdauer-einer-waermepumpe/
        [41]:
            https://bl-api.webcloud7.ch/politik-und-behorden/direktionen/bau-und-umweltschutzdirektion/umweltschutz-energie/energie/publikationen/dokumente-publikationen/oekobilanz-waermeerzeugungssysteme-2012.pdf
        [42]: https://www.thermondo.de/info/rat/vergleich/lebensdauer-heizung/
        [43]: https://www.energiesparverband.at/fileadmin/esv/Broschueren/Infoblatt-Fernwaerme.pdf
        [44]: https://www.umweltbundesamt.de/themen/klima-energie/erneuerbare-energien/photovoltaik
        [45]: https://www.wko.at/netzwerke/infopoint-stromspeicher
        [46]: https://www.co2online.de/modernisieren-und-bauen/solarthermie/solarthermie-preise-kosten-amortisation/
        [47]: https://www.energieinstitut.at/privatpersonen/photovoltaik-und-solarthermie/solaranlagen
        [48]: IRENA (2020), "Green Hydrogen Cost Reduction: Scaling up Electrolysers to Meet the
        1.5C Climate Goal", https://www.irena.org/publications/2020/Dec/Green-hydrogen-cost-reduction
        [49]: IEA (2023), "Global Hydrogen Review 2023", https://www.iea.org/reports/global-hydrogen-review-2023
        [50]: ecoinvent-based life-cycle inventories for photovoltaic power electronics (inverter,
        2500 W to 500 kW), used here as the closest published proxy for a rectifier's embodied
        emissions: https://www.ecoinvent.org
        [51]: Clean Hydrogen Partnership (FCH 2 JU), MAWP Key Performance Indicators, "Residential
        micro-CHP for single family homes and small buildings (0.3-5 kW)", state of the art 2024:
        https://www.clean-hydrogen.europa.eu/residential-micro-chp-single-family-homes-and-small-buildings-03-5-kw_en
        """
capex_techno_economic_parameters = {
    "DE": {
        2024: {
            # CAPEX per kW
            ComponentType.HEAT_PUMP: {
                "investment_costs_in_euro_per_kw": 1600,  # Source: [22]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.015,  # Source: [20]
                "technical_lifetime_in_years": 18,  # Source: [20]
                "co2_footprint_in_kg_per_kw": 165.84,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0.3,  # Source: [20]
            },
            ComponentType.GAS_HEATER: {
                "investment_costs_in_euro_per_kw": 0.36 * 1600,  # 36% of heat pump costs, Source: [20]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.032,  # Source: [20]
                "technical_lifetime_in_years": 18,  # Source: [20]
                "co2_footprint_in_kg_per_kw": 49.47,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.OIL_HEATER: {
                # 75% of gas heater costs, Source: [19] + 80% of investment costs for oil tank, Source: [37]
                "investment_costs_in_euro_per_kw": 0.75 * 0.36 * 1600 * (1 + 0.8),
                "maintenance_costs_as_percentage_of_investment_per_year": 0.05,  # Source: [37]
                "technical_lifetime_in_years": 18,  # assume same as gas heater based on [19]
                "co2_footprint_in_kg_per_kw": 19.4,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.PELLET_HEATER: {
                # 96% of heat pump costs, Source: [20] + 19% of investment costs for pellet storage, Source: [20]
                "investment_costs_in_euro_per_kw": 0.96 * 1600 * (1 + 0.19),
                "maintenance_costs_as_percentage_of_investment_per_year": 0.047,  # Source: [20]
                "technical_lifetime_in_years": 18,  # Source: [20]
                "co2_footprint_in_kg_per_kw": 49.47,  # assume similar to gas heater based on [19]
                "subsidy_as_percentage_of_investment_costs": 0.3,
            },
            ComponentType.WOOD_CHIP_HEATER: {
                # 96% of heat pump costs, Source: [20] + 19% of investment costs for pellet storage, Source: [20]
                "investment_costs_in_euro_per_kw": 0.96 * 1600 * (1 + 0.19),
                "maintenance_costs_as_percentage_of_investment_per_year": 0.047,  # Source: [20]
                "technical_lifetime_in_years": 18,  # Source: [20]
                "co2_footprint_in_kg_per_kw": 49.47,  # assume similar to gas heater based on [19]
                "subsidy_as_percentage_of_investment_costs": 0.3,
            },
            ComponentType.DISTRICT_HEATING: {
                "investment_costs_in_euro_per_kw": 0.636 * 1600,  # 63.6% of heat pump costs, Source: [20]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.026,  # Source: [20]
                "technical_lifetime_in_years": 20,  # Source: [20]
                "co2_footprint_in_kg_per_kw": 35.09,  # Source: [19], biomass district heating
                "subsidy_as_percentage_of_investment_costs": 0.3,
            },
            ComponentType.ELECTRIC_HEATER: {
                "investment_costs_in_euro_per_kw": 0.196 * 1600,  # 19.6% of heat pump costs, tankless dhw heater (Durchlauferhitzer) included, Source: [20]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [20]
                "technical_lifetime_in_years": 22,  # Source: [20]
                "co2_footprint_in_kg_per_kw": 1.21,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0,  # Source: [20]
            },
            ComponentType.HYDROGEN_HEATER: {
                "investment_costs_in_euro_per_kw": 0.36
                * 1600,  # 36% of heat pump costs, Source: [20], same as gas heater
                "maintenance_costs_as_percentage_of_investment_per_year": 0.032,  # Source: [20]
                "technical_lifetime_in_years": 18,  # Source: [20]
                "co2_footprint_in_kg_per_kw": 49.47,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0.3,  # green hydrogen, source: [20]
            },
            ComponentType.PV: {
                "investment_costs_in_euro_per_kw": 794.41,  # Source: [19]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [25]
                "technical_lifetime_in_years": 25,  # Source: [19]
                "co2_footprint_in_kg_per_kw": 330.51,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0,
                # there is a cheaper KfW loan for PV and batteries but it depends on several factors (bank, risk class etc.),
                # that's why we assume 0% subsidy here, source: [31]
            },
            # PROPOSED VALUES, NOT YET REVIEWED BY THE COST OWNER (added 2026-09-07 so that a
            # stock all-options run of electrolyzer_with_renewables reaches its KPIs instead of
            # dying in COMPUTE_OPEX/COMPUTE_CAPEX). Every figure below is the midpoint of a
            # published range for a megawatt-scale industrial installation, not a measurement, and
            # the two devices are industrial equipment rather than the household appliances the
            # rest of this table describes -- so the orders of magnitude differ by design.
            ComponentType.ELECTROLYZER: {
                # PEM system at the MW scale including balance of plant; [48] and [49] report
                # 1400-1800 EUR/kW for European 2023-2024 installations, midpoint taken.
                "investment_costs_in_euro_per_kw": 1600,
                # 2-4 % of investment per year, stack replacement included, Source: [48, 49]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.03,
                # System lifetime; the stack's shorter 10 years, which [19] records for the whole
                # device, is carried by the maintenance share above rather than by a 10-year
                # replacement of everything. Source: [48, 49]
                "technical_lifetime_in_years": 15,
                "co2_footprint_in_kg_per_kw": 190.5,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.TRANSFORMER_AND_RECTIFIER: {
                # Grid-side power supply of a large electrolyzer -- step-down transformer plus
                # rectifier -- at 100-200 EUR/kW, which is the ~10 % share [48] attributes to the
                # power supply of a MW-scale system; midpoint taken.
                "investment_costs_in_euro_per_kw": 150,
                "maintenance_costs_as_percentage_of_investment_per_year": 0.015,  # 1-2 %/year
                # Grid transformers and industrial rectifiers are 25-30 year assets, Source: [23]
                "technical_lifetime_in_years": 27,
                # No published inventory for a rectifier was found; power electronics of the same
                # duty (a PV inverter) carry roughly this, Source: [50]
                "co2_footprint_in_kg_per_kw": 60,
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            # PROPOSED VALUES, NOT YET REVIEWED BY THE COST OWNER (added 2026-09-08 so that a
            # stock all-options run of dynamic_components reaches its KPIs instead of dying in
            # COMPUTE_OPEX/COMPUTE_CAPEX). The device this row prices is the one the component
            # models: a residential fuel-cell micro-CHP of a few kW electrical (the component's
            # own reference machine is a BlueGen-class SOFC), not an engine CHP and not an
            # industrial unit -- a fuel cell costs several times an engine of the same output, so
            # the figure below is deliberately far above the household heaters above it.
            ComponentType.CHP: {
                # Per kW of *electrical* rating, which is how m-CHP costs are quoted. [51] states
                # 5500 EUR/kW as the 2024 state of the art for the 0.3-5 kW class, which is the
                # year and class this table row is for, so it is taken as it stands rather than as
                # the midpoint of a range. [19] records 6767 EUR/kW for a hydrogen fuel cell,
                # older and higher, and is what says this is the right order of magnitude.
                "investment_costs_in_euro_per_kw": 5500,
                # [51] quotes maintenance per kWh produced (3.5 EUR ct/kWh in 2024) rather than as
                # a share of the investment, so the share is derived from that source's own
                # figures: 60000 h of stack durability over a 14-year appliance life is about
                # 4300 operating hours per year, and 4300 h * 1 kW * 0.035 EUR/kWh = 150 EUR per
                # kW per year, which is 2.7 % of the 5500 EUR/kW above. Source: [51]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.027,
                # Appliance lifetime with the stack replaced as maintenance, 2024 state of the
                # art; the stack's own shorter life is carried by the maintenance share above.
                # [19] records 5 years for the whole device, which is a stack life, not an
                # appliance life. Source: [51]
                "technical_lifetime_in_years": 14,
                "co2_footprint_in_kg_per_kw": 405.5,  # hydrogen fuel cell, Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            # CAPEX per kWh
            ComponentType.BATTERY: {
                "investment_costs_in_euro_per_kwh": 546,  # Source: [21]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.032,  # Source: [20]
                "technical_lifetime_in_years": 10,  # Source: [19]
                "co2_footprint_in_kg_per_kwh": 130.7,  # Source: [19]
                "subsidy_as_percentage_of_investment_costs": 0,
                # there is a cheaper KfW loan for PV and batteries but it depends on several factors (bank, risk class etc.),
                # that's why we assume 0% subsidy here, source: [31]
            },
            # CAPEX per liter
            ComponentType.THERMAL_ENERGY_STORAGE: {
                "investment_costs_in_euro_per_liter": 14.51,  # EUR/liter, Source: [19]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [20]
                "technical_lifetime_in_years": 20,  # Source: [20]
                "co2_footprint_in_kg_per_liter": 29.79
                / 50,  # Source: [19] ([19] is in kg/kW, and we assume 1kW approx. = 50l, based on [32])
                "subsidy_as_percentage_of_investment_costs": 0.15,
            },
            # CAPEX per m2
            ComponentType.SOLAR_THERMAL_SYSTEM: {
                "investment_costs_in_euro_per_m2": 797,  # Source: [30]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [20]
                "technical_lifetime_in_years": 20,
                "co2_footprint_in_kg_per_m2": 92.4,  # kgCO2eq/m2, source: [24]
                "subsidy_as_percentage_of_investment_costs": 0.3,  # Source: [30]
            },
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING: {
                "investment_costs_in_euro_per_m2": 75,  # Source: [34] Germany
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [23]
                "technical_lifetime_in_years": 50,  # Source: [23]
                "co2_footprint_in_kg_per_m2": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0.15,  # Source: [33]
            },
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR: {
                "investment_costs_in_euro_per_m2": 75 * 0.75,  # Source: [34, 35]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [23]
                "technical_lifetime_in_years": 30,  # Source: [36]
                "co2_footprint_in_kg_per_m2": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR: {
                # Best estimates of the HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR row in
                # hisim/cost_database/devices_DE.json (investment 46/80/120 EUR/m2, maintenance 0.005-0.015,
                # embodied CO2 5.9 kgCO2eq/m2; sources: hausjournal 2022, homeandsmart 2026,
                # Henger et al. 2026, Gergely et al. 2025, Kermi/IBU EPD 2023, VDI 2067 [23], heizsparer [36]).
                "investment_costs_in_euro_per_m2": 80,
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,
                "technical_lifetime_in_years": 30,
                "co2_footprint_in_kg_per_m2": 5.9,
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            # CAPEX per device
            ComponentType.ELECTRICITY_METER: {
                "investment_costs_in_euro": 100,  # EUR, Source: [26]
                # A fraction of the investment per year, like every other row:
                # 2.4 * 100 EUR = 240 EUR/year, i.e. 20 EUR per month (check on verivox).
                "maintenance_costs_as_percentage_of_investment_per_year": 2.4,
                "technical_lifetime_in_years": 20,  # no idea, assumption
                "co2_footprint_in_kg": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.GAS_METER: {
                "investment_costs_in_euro": 200,  # EUR, Source: [27]
                # A fraction of the investment per year, like every other row:
                # 1.8 * 200 EUR = 360 EUR/year, i.e. 30 EUR per month (check on verivox).
                "maintenance_costs_as_percentage_of_investment_per_year": 1.8,
                "technical_lifetime_in_years": 20,  # no idea, assumption
                "co2_footprint_in_kg": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.ENERGY_MANAGEMENT_SYSTEM: {
                "investment_costs_in_euro": 3500,  # EUR/kW, Source: [28]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.028,  # Source: [28]
                "technical_lifetime_in_years": 20,  # no idea, assumption
                "co2_footprint_in_kg": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0.15,  # Source: [29]
            },
        },
    },
    "AT": {  # some values for Germany + 11% https://de.statista.com/statistik/daten/studie/1127741/umfrage/preisniveauindex-in-den-dach-laendern/)
        2025: {
            # CAPEX per kW
            ComponentType.HEAT_PUMP: {
                "investment_costs_in_euro_per_kw": 3000,  # Source: [38]
                "maintenance_costs_as_percentage_of_investment_per_year": 150 / (3000 * 10),  # assuming a 10 kW device, Source: [39]
                "technical_lifetime_in_years": 17,  # Source: [40]
                "co2_footprint_in_kg_per_kw": 130,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0
            },
            ComponentType.GAS_HEATER: {
                "investment_costs_in_euro_per_kw": 600,  # 400-800
                "maintenance_costs_as_percentage_of_investment_per_year": 200 / (600 * 10),  # assuming a 10 kW device, Source: [39]
                "technical_lifetime_in_years": 17,  # Source: [42]
                "co2_footprint_in_kg_per_kw": 50,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.OIL_HEATER: {
                "investment_costs_in_euro_per_kw": 750,  # 500-900
                "maintenance_costs_as_percentage_of_investment_per_year": 175 / (750 * 10),  # assuming a 10 kW device, Source: [37]
                "technical_lifetime_in_years": 20,  # Source: [42]
                "co2_footprint_in_kg_per_kw": 60,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.PELLET_HEATER: {
                "investment_costs_in_euro_per_kw": 1200,
                "maintenance_costs_as_percentage_of_investment_per_year": 400 / (2000 * 10),  # assuming a 10 kW device, Source: [37]
                "technical_lifetime_in_years": 18,  # Source: [42]
                "co2_footprint_in_kg_per_kw": 110,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.WOOD_CHIP_HEATER: {
                "investment_costs_in_euro_per_kw": 2000,
                "maintenance_costs_as_percentage_of_investment_per_year": 400 / (2000 * 10),  # assuming a 10 kW device, Source: [37]
                "technical_lifetime_in_years": 25,
                "co2_footprint_in_kg_per_kw": 120,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.DISTRICT_HEATING: {
                "investment_costs_in_euro_per_kw": 40000 / 15,  # assuming a connected load of 15 kW , Source: [20]
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [37]
                "technical_lifetime_in_years": 30,  # Source: [43]
                "co2_footprint_in_kg_per_kw": 100,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.PV: {
                "investment_costs_in_euro_per_kw": 1200,
                "maintenance_costs_as_percentage_of_investment_per_year": 0.02,  # Source: [37]
                "technical_lifetime_in_years": 27,  # Source: [44]
                "co2_footprint_in_kg_per_kw": 110,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            # CAPEX per kWh
            ComponentType.BATTERY: {
                "investment_costs_in_euro_per_kwh": 450,
                "maintenance_costs_as_percentage_of_investment_per_year": 100 / (450 * 10),  # assuming a 10 kWh device, Source: [41]
                "technical_lifetime_in_years": 15,  # Source: [45]
                "co2_footprint_in_kg_per_kwh": 150,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            # CAPEX per liter
            ComponentType.THERMAL_ENERGY_STORAGE: {
                "investment_costs_in_euro_per_liter": 14.51 + (14.51 * 0.11),  # Source: [19] Germany + 11%
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [20]
                "technical_lifetime_in_years": 20,  # Source: [20]
                "co2_footprint_in_kg_per_liter": 29.79
                / 50,  # Source: [19] ([19] is in kg/kW, and we assume 1kW approx. = 50l, based on [32])
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            # CAPEX per m2
            ComponentType.SOLAR_THERMAL_SYSTEM: {
                "investment_costs_in_euro_per_m2": 680,  # Source: [46]
                "maintenance_costs_as_percentage_of_investment_per_year": 90 / (680 * 10),  # assuming a 10 m2 device,  Source: [20]
                "technical_lifetime_in_years": 23,  # Source: [47]
                "co2_footprint_in_kg_per_m2": 100,  # Source: [41]
                "subsidy_as_percentage_of_investment_costs": 0,
            },

            ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING: {
                "investment_costs_in_euro_per_m2": 75 + (75 * 0.11),  # Source: [34] Germany + 11%
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [23]
                "technical_lifetime_in_years": 50,  # Source: [23]
                "co2_footprint_in_kg_per_m2": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR: {
                "investment_costs_in_euro_per_m2": 75 * 0.75 + (75 * 0.75 * 0.11),  # Source: [34, 35] Germany + 11%
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,  # Source: [23]
                "technical_lifetime_in_years": 30,  # Source: [36]
                "co2_footprint_in_kg_per_m2": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR: {
                # Best estimates of the HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR row in
                # hisim/cost_database/devices_DE.json (investment 46/80/120 EUR/m2, maintenance 0.005-0.015,
                # embodied CO2 5.9 kgCO2eq/m2; sources: hausjournal 2022, homeandsmart 2026,
                # Henger et al. 2026, Gergely et al. 2025, Kermi/IBU EPD 2023, VDI 2067 [23], heizsparer [36]).
                "investment_costs_in_euro_per_m2": 80,
                "maintenance_costs_as_percentage_of_investment_per_year": 0.01,
                "technical_lifetime_in_years": 30,
                "co2_footprint_in_kg_per_m2": 5.9,
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            # CAPEX per device
            ComponentType.ELECTRICITY_METER: {
                "investment_costs_in_euro": 100 + (100 * 0.11),  # Source: [26] Germany + 11%
                "maintenance_costs_as_percentage_of_investment_per_year": 0.2,  # assume 20€ per month, check on verivox
                "technical_lifetime_in_years": 20,  # no idea, assumption
                "co2_footprint_in_kg": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.GAS_METER: {
                "investment_costs_in_euro": 200 + (200 * 0.11),  # Source: [27] Germany + 11%
                "maintenance_costs_as_percentage_of_investment_per_year": 0.15,  # assume around 30€ per year, check on verivox
                "technical_lifetime_in_years": 20,  # no idea, assumption
                "co2_footprint_in_kg": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
            ComponentType.ENERGY_MANAGEMENT_SYSTEM: {
                "investment_costs_in_euro": 3500 + (3500 * 0.11),  # Source: [28] Germany + 11%
                "maintenance_costs_as_percentage_of_investment_per_year": 0.028,  # Source: [28]
                "technical_lifetime_in_years": 20,  # no idea, assumption
                "co2_footprint_in_kg": 0,  # no idea, assume 0
                "subsidy_as_percentage_of_investment_costs": 0,
            },
        }
    }
}


@dataclass_json
@dataclass
class EmissionFactorsAndCostsForDevicesConfig:
    """Emission factors and costs for devices config class."""

    technical_lifetime_in_years: float
    maintenance_costs_as_percentage_of_investment_per_year: float
    subsidy_as_percentage_of_investment_costs: float
    investment_costs_in_euro_per_kw: Optional[float] = None
    investment_costs_in_euro_per_kwh: Optional[float] = None
    investment_costs_in_euro_per_liter: Optional[float] = None
    investment_costs_in_euro_per_m2: Optional[float] = None
    investment_costs_in_euro: Optional[float] = None
    co2_footprint_in_kg_per_kw: Optional[float] = None
    co2_footprint_in_kg_per_kwh: Optional[float] = None
    co2_footprint_in_kg_per_liter: Optional[float] = None
    co2_footprint_in_kg_per_m2: Optional[float] = None
    co2_footprint_in_kg: Optional[float] = None

    @classmethod
    def get_values_for_year(
        cls, year: int, device: ComponentType, country: str
    ) -> "EmissionFactorsAndCostsForDevicesConfig":
        """Get emission factors and costs for a given year and device."""

        if country not in capex_techno_economic_parameters:
            raise KeyError(f"No data available for country '{country}'.")

        if year not in capex_techno_economic_parameters[country]:
            log.warning(
                f"No capex and emission data available for year {year}. "
                f"Using data from year {next(iter(capex_techno_economic_parameters[country]))}"
            )
            year = next(iter(capex_techno_economic_parameters[country]))

        if device not in capex_techno_economic_parameters[country][year]:
            raise KeyError(f"No data available for device '{device}' in country '{country}' for year {year}.")

        capex_techno_economic_values = cls(**capex_techno_economic_parameters[country][year][device])

        return capex_techno_economic_values


class PlaceholderCountryFactors:
    """Registers a country in the legacy cost and emission tables with values that cannot be mistaken for data.

    The two module-level tables above, ``opex_techno_economic_parameters`` (fuel prices and emission
    factors per year) and ``capex_techno_economic_parameters`` (device costs per year), carry reviewed
    numbers for Germany and Austria only. Every component's ``get_cost_opex`` reads them through
    :meth:`EmissionFactorsAndCostsForFuelsConfig.get_values_for_year`, and the KPI collection calls
    ``get_cost_opex`` on every component, so a simulation whose country is not in the tables crashes
    in post-processing. The two easy ways out are both wrong: leaving the country at ``DE`` prices an
    Irish house with German numbers and nobody sees it, and returning zeros hides the gap just as well.

    This class takes the third way. For a country without reviewed data it copies the German table
    row for row and replaces every number by :attr:`SENTINEL`, minus one billion, so that any KPI
    computed from it is visibly absurd. A run then completes, and the presence of the sentinel in a
    cost or emission figure says "no data for this country yet" louder than any log line. The real
    fix for a country is to replace its placeholder block by sourced values; :meth:`is_placeholder`
    lets a consumer tell the two apart.

    Example::

        factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(2021, "IE")
        factors.electricity_costs_in_euro_per_kwh   # -1000000000.0 until Irish data exists
    """

    #: The value every placeholder number takes. Large, negative and round, so it cannot pass as data.
    SENTINEL: ClassVar[float] = -1_000_000_000.0

    #: Countries registered as placeholders, in registration order.
    REGISTERED: ClassVar[Tuple[str, ...]] = ()

    @classmethod
    def like(cls, template: Any) -> Any:
        """Return a deep copy of *template* with every number replaced by :attr:`SENTINEL`.

        Dictionary keys (years, component types, field names) are kept, so the copy has exactly the
        shape the getters expect; booleans are kept too, being flags rather than data.

        Args:
            template: A per-year table of one country, e.g. ``opex_techno_economic_parameters["DE"]``.

        Returns:
            The placeholder table.
        """
        if isinstance(template, dict):
            return {key: cls.like(value) for key, value in template.items()}
        if isinstance(template, bool):
            return template
        if isinstance(template, (int, float)):
            return cls.SENTINEL
        return template

    @classmethod
    def register(cls, country: str, template_country: str = "DE") -> None:
        """Add *country* to both legacy tables as a placeholder copy of *template_country*.

        Args:
            country: The ISO 3166-1 alpha-2 code to register, e.g. ``"IE"``.
            template_country: The country whose table shape is copied; ``DE`` has the most years.

        Raises:
            KeyError: If *template_country* is not in the tables.
            ValueError: If *country* already has a table, so a reviewed dataset is never overwritten.
        """
        if country in opex_techno_economic_parameters or country in capex_techno_economic_parameters:
            raise ValueError(f"Country '{country}' already has legacy cost and emission tables; not overwriting them.")
        opex_techno_economic_parameters[country] = cls.like(opex_techno_economic_parameters[template_country])
        capex_techno_economic_parameters[country] = cls.like(capex_techno_economic_parameters[template_country])
        cls.REGISTERED = cls.REGISTERED + (country,)

    @classmethod
    def is_placeholder(cls, country: str) -> bool:
        """Return whether *country*'s legacy tables are sentinel placeholders rather than data."""
        return country in cls.REGISTERED


# Ireland is simulated by the RenoVisor translation layer, and its legacy tables are placeholders
# until sourced Irish fuel prices, emission factors and device costs exist (roadmap/renovisor/
# challenges.md, finding F2). Every legacy cost and CO2 KPI of an Irish run therefore reads as
# -1e9-scaled nonsense on purpose; the lifecycle cost engine has its own Irish data files and is unaffected.
PlaceholderCountryFactors.register("IE")


@dataclass_json
@dataclass
class PhysicsConfig:
    """Physics config class.

    Returns physical and chemical properties of different energy carries.

    Sources:
    Schmidt 2020: Wasserstofftechnik  S.170ff
    https://gammel.de/de/lexikon/heizwert---brennwert/4838.
    Values are taken at standard conditions (25°C)
    https://energyfaculty.com/physical-and-thermal-properties/

    Brennwert: Higher heating value gross caloric value, Heizwert: Lower heating value or net caloric value.
    """

    # Solid fuels: each figure as its source states it, once; the per-m3 heating value is their product.
    # density here = bulk density (Schüttdichte), i.e. per Schüttraummeter of the loose fuel.

    # Pellets. Source: https://www.chemie.de/lexikon/Holzpellet.html, "Heizwert Hi größer als 18 MJ/kg = 5 kWh/kg
    # = 3,25 kWh/l" and "Schüttdichte 650 kg/m³"; 18 MJ/kg at 650 kg/m3 is 11.7 GJ/m3.
    PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = 18e6
    PELLETS_BULK_DENSITY_IN_KG_PER_M3: ClassVar[float] = 650
    PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: ClassVar[float] = (
        PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG * PELLETS_BULK_DENSITY_IN_KG_PER_M3
    )

    # Wood chips. Source: [14] in the source list at the top of this module (UBA factsheet of 30 Oct 2024), table 1,
    # "Holzhackschnitzel": lower heating value 15.6 GJ per tonne of fresh mass at 15 % water content for forest
    # softwood, forest hardwood and industrial residue chips (landscape-care wood: 14.3 GJ/t).
    # The 15.6 is GJ per TONNE; until hisim-cost-data-l07.15 it was read per m3, 17.3 instead of 4.33 kWh/kg, four times too much.
    # Cross-check: FNR "Basisdaten Bioenergie Deutschland", spruce chips at 15 % water: 15.6 MJ/kg, 194 kg/m3.
    WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = 15.6e6
    # Bulk density: the same table's typical German mix, each row's share times its bulk density:
    # forest softwood 59.0 % at 0.295 t/m3, forest hardwood 24.6 % at 0.194, landscape-care wood 13.6 % at 0.295,
    # industrial residue 2.9 % at 0.194: 0.59 * 0.295 + 0.246 * 0.194 + 0.136 * 0.295 + 0.029 * 0.194 = 0.2675 t/m3
    # (the shares, rounded by UBA, add up to 100.1 %), rounded to the table's three decimals: 0.268 t/m3 = 268 kg/m3.
    # UBA labels softwood 0.295 and hardwood 0.194, which the FNR cross-check (spruce, a softwood, at 194 kg/m3)
    # contradicts.
    WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3: ClassVar[float] = 268
    WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: ClassVar[float] = (
        WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG * WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3
    )  # 15.6 MJ/kg times 268 kg/m3 = 4.1808 GJ/m3

    # Init
    density_in_kg_per_m3: float
    lower_heating_value_in_joule_per_m3: float
    higher_heating_value_in_joule_per_m3: float
    specific_heat_capacity_in_joule_per_kg_per_kelvin: float

    # Post-Init
    specific_volume_in_m3_per_kg: float = field(init=False)
    lower_heating_value_in_joule_per_kg: float = field(init=False)
    higher_heating_value_in_joule_per_kg: float = field(init=False)
    specific_heat_capacity_in_watthour_per_kg_per_kelvin: float = field(init=False)

    def __post_init__(self):
        """Post init function.

        These variables are calculated automatically based on init values.
        """

        self.specific_volume_in_m3_per_kg = 1 / self.density_in_kg_per_m3
        self.lower_heating_value_in_joule_per_kg = self.lower_heating_value_in_joule_per_m3 / self.density_in_kg_per_m3
        self.higher_heating_value_in_joule_per_kg = (
            self.higher_heating_value_in_joule_per_m3 / self.density_in_kg_per_m3
        )
        self.specific_heat_capacity_in_watthour_per_kg_per_kelvin = (
            self.specific_heat_capacity_in_joule_per_kg_per_kelvin / 3600
        )

    @classmethod
    def get_properties_for_energy_carrier(cls, energy_carrier: LoadTypes) -> "PhysicsConfig":
        """Get physical and chemical properties from specific energy carrier."""
        if energy_carrier == LoadTypes.GAS:
            # natural gas (here we use the values of methane because this is what natural gas for residential heating mostly consists of)
            return PhysicsConfig(
                density_in_kg_per_m3=0.71750,
                lower_heating_value_in_joule_per_m3=35.895 * 1e6,
                higher_heating_value_in_joule_per_m3=39.819 * 1e6,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=2190,
            )
        if energy_carrier == LoadTypes.GREEN_HYDROGEN:
            return PhysicsConfig(
                density_in_kg_per_m3=0.08989,
                lower_heating_value_in_joule_per_m3=10.783 * 1e6,
                higher_heating_value_in_joule_per_m3=12.745 * 1e6,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=14200,
            )
        if energy_carrier == LoadTypes.OIL:
            return PhysicsConfig(
                density_in_kg_per_m3=0.83 * 1e3,
                lower_heating_value_in_joule_per_m3=35.358 * 1e9,
                higher_heating_value_in_joule_per_m3=37.682 * 1e9,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=1970,
            )
        if energy_carrier == LoadTypes.PELLETS:
            # density and heating value: see the PELLETS_* class constants
            # higher heating value of pellets unknown -> set to lower heating value
            return PhysicsConfig(
                density_in_kg_per_m3=cls.PELLETS_BULK_DENSITY_IN_KG_PER_M3,
                lower_heating_value_in_joule_per_m3=cls.PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                higher_heating_value_in_joule_per_m3=cls.PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=2500,
            )
        if energy_carrier == LoadTypes.WOOD_CHIPS:
            # density and heating value: see the WOOD_CHIPS_* class constants
            # source heat capacity: https://www.schweizer-fn.de/stoff/wkapazitaet/wkapazitaet_baustoff_erde.php
            # higher heating value of wood chips unknown -> set to lower heating value
            return PhysicsConfig(
                density_in_kg_per_m3=cls.WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3,
                lower_heating_value_in_joule_per_m3=cls.WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                higher_heating_value_in_joule_per_m3=cls.WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=2000,  # estimated based on values for different woods
            )
        if energy_carrier == LoadTypes.WATER:
            # The specific heat and the density are the hydronics library's (992 kg/m3, water at 40 degC), so the
            # heat distribution system's pipe water and the storages hold water of the same density.
            return PhysicsConfig(
                density_in_kg_per_m3=Water.DENSITY_KG_PER_M3,
                lower_heating_value_in_joule_per_m3=0,
                higher_heating_value_in_joule_per_m3=0,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=Water.SPECIFIC_HEAT_J_PER_KG_K,
            )

        raise ValueError(f"Energy carrier {energy_carrier} not implemented in PhysicsConfig yet.")

    # Schmidt 2020: Wasserstofftechnik  S.170ff
    # fuel value H2:    10.782 MJ/m³    (S.172)
    # density H2:       0.08989 kg/m³   (S. 23) -> standard conditions
    # hydrogen_density_in_kg_per_m3 = 0.08989  # [kg/m³]
    # hydrogen_specific_volume_in_m3_per_kg = 1 / hydrogen_density_in_kg_per_m3  # [m^3/kg]
    # hydrogen_specific_fuel_value_in_joule_per_m3 = 10.782 * 10**6  # [J/m³]
    # hydrogen_specific_fuel_value_in_joule_per_kg = hydrogen_specific_fuel_value_in_joule_per_m3 / hydrogen_density_in_kg_per_m3  # [J/kg]

    # Schmidt 2020: Wasserstofftechnik  S.170ff
    # fuel value Methan:    35.894 MJ/m³    (S.172)
    # density Methan:       0.71750 kg/m³   (S. 23) -> standard conditions
    # natural_gas_density = 0.71750  # [kg/m³]
    # natural_gas_specific_volume = 1 / hydrogen_density_in_kg_per_m3  # [m^3/kg]
    # natural_gas_specific_fuel_value_per_m_3 = 35.894 * 10**6  # [J/m³]
    # natural_gas_specific_fuel_value_per_kg = natural_gas_specific_fuel_value_per_m_3 / natural_gas_density  # [J/kg]


def __getattr__(name: str) -> Any:
    """Return the moved DHW config for the forbidden connector and warn about the old path.

    Args:
        name: the attribute asked of this module.

    Returns:
        Any: :class:`HouseholdWarmWaterDemandConfig` when asked for by that name.

    Raises:
        AttributeError: for every other missing attribute.
    """
    if name != "HouseholdWarmWaterDemandConfig":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import warnings

    warnings.warn(
        "hisim.components.configuration.HouseholdWarmWaterDemandConfig is only a compatibility shim for "
        "loadprofilegenerator_utsp_connector.py; import it from hisim.components.shared instead. "
        "Remove the shim once the connector may be edited.",
        DeprecationWarning,
        stacklevel=2,
    )
    from hisim.components import shared

    return shared.HouseholdWarmWaterDemandConfig
