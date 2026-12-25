"""Coverage checks for the space-heating buffer twin tests.

The per-step simulation runs are split by generator family across ``tests/test_space_heating_buffer_twins_*.py`` so
Pants runs them in parallel and caches each family against only its own YAML and component targets. This module verifies
that every energy-system file with a space-heating buffer is listed and assigned to a split module.
"""

import pytest

from hisim.components.simple_water_storage import SimpleHotWaterStorage
from tests.space_heating_buffer_twins_helper import (
    BufferTwins,
    check_end_temperatures_without_each_circuit,
    check_end_temperatures_without_each_circuit_carry_the_end_temperature,
    check_file,
)

__all__ = [
    "BufferTwins",
    "check_end_temperatures_without_each_circuit",
    "check_end_temperatures_without_each_circuit_carry_the_end_temperature",
    "check_file",
]


@pytest.mark.base
def test_every_energy_system_file_with_a_buffer_is_checked() -> None:
    """A new file with a space-heating buffer cannot escape the per-step checks."""
    listed = set(BufferTwins.TWINS) | set(BufferTwins.derived_files())
    found = set()
    for path in sorted((BufferTwins.ROOT / "energy_systems").glob("*.energy_system.yaml")):
        text = path.read_text(encoding="utf-8")
        has_buffer = SimpleHotWaterStorage.get_full_classname() in text or any(
            f"heating/{assembly}" in text
            for assembly in (
                "gas_condensing_boiler",
                "gas_conventional_boiler",
                "oil_boiler",
                "oil_condensing_boiler",
                "pellet_boiler",
                "wood_chip_boiler",
                "hydrogen_boiler",
                "air_source_heat_pump",
            )
        )
        if has_buffer:
            found.add(path.name[: -len(".energy_system.yaml")])
    assert found <= listed, sorted(found - listed)


@pytest.mark.base
def test_every_buffer_twin_belongs_to_exactly_one_split_module() -> None:
    """The split modules partition every recorded and derived buffer file without omission or overlap."""
    expected = set(BufferTwins.TWINS) | set(BufferTwins.derived_files())
    assigned = [name for names in BufferTwins.SPLIT_FILES.values() for name in names]
    assert len(assigned) == len(set(assigned)), "duplicate buffer file in BufferTwins.SPLIT_FILES"
    assert set(assigned) == expected, (sorted(expected - set(assigned)), sorted(set(assigned) - expected))
