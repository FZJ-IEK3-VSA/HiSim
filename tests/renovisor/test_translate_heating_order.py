"""Component-order regression for the translated heat-pump-plus-solar-thermal base file."""

import pytest

from hisim.renovisor.translate import BaseFiles
from hisim.renovisor.vocabulary import HeatGenerator
from tests.renovisor.test_translate import baseline, translate


@pytest.mark.base
def test_the_heat_pump_solar_translation_keeps_the_controllers_before_the_pump() -> None:
    """The re-recorded base file's order reaches RenoVisor unchanged (hisim-solar-thermal-composed-files-e271).

    The translator copies the base file in file order, which is the simulation's evaluation order, so pinning
    the translated component order keeps a future base-file reorder from silently moving translated results.
    """
    system = translate(
        baseline(
            {
                "already_performed_measures.heating_system.type_of_system": "air_source_heat_pump",
                "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"},
            }
        )
    )

    assert system.base_file_name == BaseFiles.select(HeatGenerator.AIR_SOURCE_HEAT_PUMP, with_solar_thermal=True)
    assert list(system.model.components) == [
        "Building",
        "RoomThermostat",
        "UTSPConnector",
        "Weather",
        "PVSystem",
        "HeatDistributionController",
        "HeatingCurveController",
        "MoreAdvancedHeatPumpHPLibControllerSH",
        "HeatPumpControllerDHW",
        "MoreAdvancedHeatPumpHPLib",
        "SimpleHotWaterStorage",
        "HeatDistributionSystem",
        "SolarThermalSystem",
        "SolarThermalSystemController",
        "DHWStorage",
    ]
