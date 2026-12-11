"""Check: does the preset's heat pump build when the building's heating reference temperature is below -7 degC?"""
from hisim.config.context import SizingContext
from hisim.simulationparameters import SimulationParameters
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig

for t_ref in (-7.0, -7.5, -8.0, -10.0, -12.2, -3.0):
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
        SizingContext(heating_load_in_watt=8000.0, heating_reference_temperature_in_celsius=t_ref))
    try:
        MoreAdvancedHeatPumpHPLib(my_simulation_parameters=SimulationParameters.one_day_only(2021, 900), config=config)
        print(t_ref, "builds")
    except Exception as error:  # noqa: BLE001
        print(t_ref, type(error).__name__, error)
