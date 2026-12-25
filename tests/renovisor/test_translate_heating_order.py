"""Component-order regression for the translated heat-pump-plus-solar-thermal base file."""

import pytest

from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.renovisor.translate import BaseFiles
from hisim.renovisor.translate_editor import default_assembly_resolver
from hisim.renovisor.vocabulary import HeatGenerator
from tests.renovisor.test_translate import baseline, translate


@pytest.mark.base
def test_the_heat_pump_solar_translation_keeps_the_controllers_before_the_pump() -> None:
    """The expanded translation lists its components in the base file's order, both heat pump controllers before the pump.

    Components of one kind are evaluated in this order. Pinning the whole list keeps a reordered base file or assembly
    from silently moving translated results.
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
    expanded, _ = expand_imports(system.model, default_assembly_resolver())
    assert list(expanded.components) == [
        "Building",
        "RoomThermostat",
        "Household",
        "Weather",
        "HeatDistributionController",
        "HeatingCurveController",
        "heating-ControllerSH",
        "heating-ControllerDHW",
        "heating-HeatPump",
        "heating-Buffer",
        "HeatDistributionSystem",
        "solar-Collector",
        "solar-Controller",
        "dhw-DHWStorage",
        "grid-ElectricityMeter",
    ]
