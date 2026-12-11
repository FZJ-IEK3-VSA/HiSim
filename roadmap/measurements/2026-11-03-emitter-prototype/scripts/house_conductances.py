"""The 5R1C conductances of each house (ISO 13790 annex C names), from the Building component as HiSim builds it."""
import dataclasses
import json

from hisim.components.building.building import Building
from hisim.components.building.config import BuildingConfig
from hisim.simulationparameters import SimulationParameters

out = {}
for h in ["02.001", "02.002", "02.003", "06.001", "06.002", "06.003", "12.001"]:
    c = BuildingConfig.preset_german_single_family_home("Building")
    c = dataclasses.replace(c, building_code=f"DE.N.SFH.{h[:2]}.Gen.ReEx.001.{h[3:]}", heating_reference_temperature_in_celsius=-7.0, weather_identity="Aachen/DWD_TRY/weather/test-reference-years_1995-2012_1-location/data_processed/aachen_center")
    b = Building(config=c, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900))
    out[h] = {
        "H_ve": b.thermal_conductance_by_ventilation_in_watt_per_kelvin,
        "H_tr_w": b.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin,
        "H_tr_em": b.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
        "H_tr_ms": b.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
        "H_tr_is": b.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin,
        "load_W": b.my_building_information.max_thermal_building_demand_in_watt,
    }
    print(h, {k: round(v, 1) for k, v in out[h].items()})
json.dump(out, open("WORK_DIR/emitter-runs/scripts/house_conductances.json", "w"), indent=1)
