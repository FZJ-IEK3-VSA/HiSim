"""The boiler-type assemblies and their buffer-volume parameter (hisim-boiler-type-assemblies-a7a8).

Fast declaration checks: the two boiler-type siblings carry the boiler type their names state, every boiler
assembly passes its buffer volume through with AUTO as the default and a monotone contract on it, and every
buffer-volume range reaches the smallest vessel the AUTO sizing laws can produce for a one-apartment house.
"""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

import pytest

from hisim.components.generic_boiler import GenericBoilerConfig
from hisim.components.simple_water_storage import HotWaterStorageSizingEnum, SimpleHotWaterStorageConfig
from hisim.energy_system.assemblies.model import AssemblyFile, ParameterType
from hisim.energy_system.assemblies.parameters import ParameterChecks
from hisim.energy_system.assemblies.resolver import AssemblyResolver

pytestmark = pytest.mark.base

LIBRARY = Path(__file__).resolve().parents[1] / "energy_systems" / "assemblies"

BOILER_ASSEMBLIES: Tuple[str, ...] = (
    "heating/gas_condensing_boiler",
    "heating/gas_conventional_boiler",
    "heating/oil_boiler",
    "heating/oil_condensing_boiler",
    "heating/pellet_boiler",
    "heating/wood_chip_boiler",
    "heating/hydrogen_boiler",
)


def model_of(name: str) -> AssemblyFile:
    """Return the parsed assembly ``name`` of the real library."""
    return AssemblyResolver([LIBRARY]).resolve(name, "boiler assembly contract").model


@pytest.mark.parametrize(
    ("name", "preset", "boiler_type"),
    [
        ("heating/gas_conventional_boiler", "condensing_gas", "CONVENTIONAL"),
        ("heating/oil_condensing_boiler", "oil", "CONDENSING"),
    ],
)
def test_a_boiler_type_sibling_writes_the_boiler_type_its_name_states(
    name: str, preset: str, boiler_type: str
) -> None:
    """Catches a boiler-type sibling running the preset's own boiler type instead of the one its name states."""
    boiler = model_of(name).components["Boiler"].entry

    assert boiler.preset == preset
    assert boiler.config.get("boiler_type") == boiler_type


@pytest.mark.parametrize("name", BOILER_ASSEMBLIES)
def test_every_boiler_assembly_exposes_its_buffer_volume_with_the_buffer_monotone(name: str) -> None:
    """Catches a boiler assembly missing the buffer parameter, its AUTO default, its feed, or its monotone."""
    model = model_of(name)
    parameter = model.parameters.get("buffer_volume_in_liter")

    assert parameter is not None
    assert parameter.type is ParameterType.FLOAT
    assert parameter.unit == "LITER"
    assert parameter.default == ParameterChecks.AUTO_SPELLING
    assert model.components["Buffer"].entry.config.get("volume_heating_water_storage_in_liter") == {
        "$param": "buffer_volume_in_liter"
    }
    assert model.tests is not None
    matches = [
        entry
        for entry in model.tests.monotone
        if entry.parameter == "buffer_volume_in_liter"
        and entry.kpi == "Standby heat loss of Hot water storage"
        and entry.member == "Buffer"
        and entry.direction.value == "increasing"
    ]
    assert len(matches) == 1
    assert not matches[0].applies_when, "the buffer-volume sweep must run on every base, including pinned powers"


@pytest.mark.parametrize("name", BOILER_ASSEMBLIES)
def test_the_buffer_volume_range_reaches_the_smallest_auto_sized_vessel(name: str) -> None:
    """Catches a range minimum tied to the declared power minimum while AUTO can size a smaller boiler.

    The smallest AUTO boiler power is one apartment's 2.5 kW domestic-hot-water demand with no space-heating
    load, so the buffer law's volume there must lie inside the parameter's declared range.
    """
    model = model_of(name)
    parameter = model.parameters["buffer_volume_in_liter"]
    assert parameter.range is not None
    buffer_config = model.components["Buffer"].entry.config
    sizing_option = HotWaterStorageSizingEnum(
        buffer_config.get(
            "sizing_option", HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM.value
        )
    )
    litres_per_kilowatt = SimpleHotWaterStorageConfig.LITRES_PER_KILOWATT_BY_SIZING_OPTION[sizing_option]
    smallest_auto_power_in_watt = GenericBoilerConfig.scale_thermal_power(0.0, 1.0)
    smallest_auto_volume_in_liter = smallest_auto_power_in_watt / 1e3 * litres_per_kilowatt

    assert parameter.range[0] <= smallest_auto_volume_in_liter
