"""Test for manual calculation of thermal conductances H_tr in building module.

The aim is to implement scalability in the building module by scaling up the area of the building.
Therefore some functions must be adjusted which are tested here before.
"""
import numpy as np
from pytest import mark

from hisim import utils
from hisim.components import building
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.config import SizingContext
from hisim.simulationparameters import SimulationParameters

# # in case you want to check on all TABULA buildings -> run test over all building_codes
# d_f = pd.read_csv(
#     utils.HISIMPATH["housing"],
#     decimal=",",
#     sep=";",
#     encoding="cp1252",
#     low_memory=False,
# )

# for building_code in d_f["Code_BuildingVariant"]:
#     if isinstance(building_code, str):
#         my_residence_config.building_code = building_code

#         my_residence = building.Building(
#             config=my_residence_config, my_simulation_parameters=my_simulation_parameters)
#         log.information(building_code)


@mark.buildingtest
@utils.measure_execution_time
def test_building_thermal_conductance_calculation() -> None:
    """Verify thermal conductance H_tr values match hand-calculated values.

    The H_tr values read from TABULA building data are compared against
    hand-calculated values using U * A * b_tr for windows/doors and opaque
    surfaces. This validates the building module's thermal conductance
    calculations before scaling up building area for scalability testing.
    """

    building_code = "DE.N.SFH.05.Gen.ReEx.001.001"
    building_heat_capacity_class = "medium"
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=seconds_per_timestep
    )

    # Set Residence
    my_residence_config = (
        building.BuildingConfig.preset_german_single_family_home("Building")
    )
    my_residence_config.building_code = building_code
    my_residence_config.building_heat_capacity_class = building_heat_capacity_class
    # No weather component takes part in this test; the identity only has to be set for the building to be
    # buildable, and a description is more honest than a fake station name.
    # The design outside temperature is the weather's (D-21) and there is no weather here either,
    # so the number the building has always been computed against is stated on the config.
    my_residence_config.heating_reference_temperature_in_celsius = -7.0
    # The technical room's location follows from the TABULA row; resolving sizes it, the only field left AUTO.
    my_residence_config = my_residence_config.resolve(SizingContext())
    my_residence = building.Building(
        config=my_residence_config, my_simulation_parameters=my_simulation_parameters
    )

    # Test calculation of the thermal conductances H_Transmission (H_tr) given by TABULA
    # building function: get_thermal_conductance_between_exterior_and_windows_and_door_in_watt_per_kelvin
    w_s = [
        "Window_1",
        "Window_2",
        "Door_1",
    ]
    list_h_tr_window_in_watt_per_kelvin = []
    list_h_tr_window_calculated_in_watt_per_kelvin = []

    buildingdata_ref = TabulaBuildingDerivation.lookup_row(building_code)

    k = 0
    for w_i in w_s:
        list_h_tr_window_in_watt_per_kelvin.append(
            buildingdata_ref[
                "H_Transmission_" + w_i
            ].values[0]
        )
        # with H_Tr = U * A * b_tr [W/K] -> by calculating H_tr manually one can later scale this up by scaling up A_Calc
        h_tr_i_in_watt_per_kelvin = (
            buildingdata_ref["U_Actual_" + w_i].values[
                0
            ]
            * buildingdata_ref["A_" + w_i].values[0]
            * 1.0
        )
        list_h_tr_window_calculated_in_watt_per_kelvin.append(h_tr_i_in_watt_per_kelvin)
        k = k + 1

    # check if calculated H_tr is equal to H_tr which was read from buildingdata directly
    np.testing.assert_allclose(list_h_tr_window_in_watt_per_kelvin, list_h_tr_window_calculated_in_watt_per_kelvin, atol=0.02)
    # and the building loses the same through its windows and its door
    parameters = my_residence.model_parameters
    np.testing.assert_allclose(
        parameters.heat_conductance_window_in_watt_per_kelvin + parameters.heat_conductance_door_in_watt_per_kelvin,
        sum(list_h_tr_window_calculated_in_watt_per_kelvin),
    )

    # building function: get_thermal_conductance_of_opaque_surfaces_in_watt_per_kelvin
    opaque_walls = [
        "Wall_1",
        "Wall_2",
        "Wall_3",
        "Roof_1",
        "Roof_2",
        "Floor_1",
        "Floor_2",
    ]
    list_h_tr_opaque_in_watt_per_kelvin = []
    list_h_tr_opaque_calculated_in_watt_per_kelvin = []
    k = 0
    for o_p in opaque_walls:
        list_h_tr_opaque_in_watt_per_kelvin.append(
            buildingdata_ref[
                "H_Transmission_" + o_p
            ].values[0]
        )
        # with H_Tr = U * A * b_tr [W/K] -> by calculating H_tr manually one can later scale this up by scaling up A_Calc
        h_tr_i_in_watt_per_kelvin = (
            buildingdata_ref["U_Actual_" + o_p].values[
                0
            ]
            * buildingdata_ref["A_" + o_p].values[0]
            * buildingdata_ref[
                "b_Transmission_" + o_p
            ].values[0]
        )

        list_h_tr_opaque_calculated_in_watt_per_kelvin.append(h_tr_i_in_watt_per_kelvin)
        k = k + 1

    # check if calculated H_tr is equal to H_tr which was read from buildingdata directly
    np.testing.assert_allclose(list_h_tr_opaque_in_watt_per_kelvin, list_h_tr_opaque_calculated_in_watt_per_kelvin, atol=0.02)
    # and the building loses the same through its walls, its roof and its floor
    np.testing.assert_allclose(
        parameters.heat_conductance_facade_in_watt_per_kelvin
        + parameters.heat_conductance_roof_in_watt_per_kelvin
        + parameters.heat_conductance_floor_in_watt_per_kelvin,
        sum(list_h_tr_opaque_calculated_in_watt_per_kelvin),
    )
