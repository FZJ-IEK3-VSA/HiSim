"""The houses with a solar collector have the layered hot-water cylinder, and the collector gives more heat into it.

The first test reads every energy-system file with a hot-water cylinder. The second one runs the two composed solar houses
for a week of June, once as recorded with ``StratifiedDHWStorage`` and once with ``SimpleDHWStorage`` in its place. The
third one gives the gas house a collector that is large for its cylinder.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, Mapping, Tuple

import pytest

from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig
from hisim.components.solar_thermal_system import SolarThermalSystemConfig, SolarThermalSystemController
from hisim.components.stratified_dhw_storage import StratifiedDHWStorage, StratifiedDHWStorageConfig
from hisim.energy_system.loader import load_energy_system
from tests.test_stratified_dhw_storage import _column, _run_solar_setup


class SolarHouses:
    """The energy-system files, and one June week of a composed solar house."""

    #: The folder of the energy-system files.
    ENERGY_SYSTEMS: ClassVar[Path] = Path(__file__).resolve().parents[1] / "energy_systems"

    #: The composed houses with a collector.
    COMPOSED: ClassVar[Tuple[str, ...]] = ("household_gas_solar_thermal_building_sizer", "household_heatpump_solar_thermal_building_sizer")

    #: The cylinder's component name in the composed houses.
    CYLINDER: ClassVar[str] = "dhw-DHWStorage"

    #: The cylinder's outputs whose sums over the week are compared, in Wh, by a short name.
    HEATS: ClassVar[Dict[str, str]] = {
        "collector": StratifiedDHWStorage.ThermalEnergyFromSecondaryHeatGenerator,
        "backup": StratifiedDHWStorage.ThermalEnergyFromHeatGenerator,
        "tap": StratifiedDHWStorage.ThermalEnergyConsumptionDHW,
        "unmet": StratifiedDHWStorage.ThermalEnergyUnmetDHWInWattHour,
    }

    #: The least collector heat in the week with the layered cylinder, as a multiple of the heat with the mixed one. Measured
    #: at 60 s and at 900 s: 1.28 beside the gas boiler and 1.76 beside the heat pump.
    MINIMAL_COLLECTOR_HEAT_RATIO: ClassVar[Dict[str, float]] = {
        "household_gas_solar_thermal_building_sizer": 1.2,
        "household_heatpump_solar_thermal_building_sizer": 1.5,
    }

    #: The most backup heat in the week with the layered cylinder, as a multiple of the heat with the mixed one. Measured: 0.12
    #: beside the gas boiler and 0.16 to 0.17 beside the heat pump.
    MAXIMAL_BACKUP_HEAT_RATIO: ClassVar[float] = 0.3

    @classmethod
    def june_week(cls, folder: Path, house: str, seconds_per_timestep: int, class_overrides: Mapping[str, str]) -> Tuple[Dict[str, float], Dict[str, Any]]:
        """Run the first week of June 2021 of a house and return the cylinder's heats in kWh and the balance report."""
        results, built = _run_solar_setup(
            folder,
            cls.ENERGY_SYSTEMS / f"{house}.composed.energy_system.yaml",
            start="2021-06-01",
            end="2021-06-08",
            seconds_per_timestep=seconds_per_timestep,
            class_overrides=class_overrides,
        )
        frame = built.simulator.results_data_frame
        heats = {name: float(_column(frame, cls.CYLINDER, output).sum()) / 1000.0 for name, output in cls.HEATS.items()}
        return heats, json.loads((results / "balance_report.json").read_text(encoding="utf-8"))


@pytest.mark.base
def test_exactly_the_houses_with_a_collector_have_the_layered_cylinder() -> None:
    """Every file with a collector has the cylinder in layers, every other file with a cylinder the one of one temperature."""
    seen = {True: 0, False: 0}
    for path in sorted(SolarHouses.ENERGY_SYSTEMS.glob("*.energy_system.yaml")):
        model = load_energy_system(path)
        used = {component.class_path for component in model.components.values()} | {entry.assembly for entry in model.imports.values()}
        layered = used & {StratifiedDHWStorageConfig.MAIN_CLASS, "dhw/stratified_cylinder"}
        mixed = used & {SimpleDHWStorageConfig.MAIN_CLASS, "dhw/indirect_cylinder"}
        if layered or mixed:
            has_collector = bool(used & {SolarThermalSystemConfig.MAIN_CLASS, "heating/solar_thermal"})
            assert (bool(layered), bool(mixed)) == (has_collector, not has_collector), (path.name, layered, mixed)
            seen[has_collector] += 1
    assert seen[True] >= 3 and seen[False] >= 10, seen


@pytest.mark.system_setups
@pytest.mark.parametrize("house", SolarHouses.COMPOSED, ids=["gas_solar", "heatpump_solar"])
@pytest.mark.parametrize("seconds_per_timestep", [60, 900], ids=["60s", "900s"])
def test_the_collector_gives_more_heat_into_the_layered_cylinder(tmp_path: Path, house: str, seconds_per_timestep: int) -> None:
    """Only the cylinder's class differs between the two runs: clearly more solar heat, clearly less backup heat, the same hot water at the tap.

    Both runs close their balance in every step.
    """
    layered, layered_report = SolarHouses.june_week(tmp_path / "layered", house, seconds_per_timestep, {})
    mixed_class = {SolarHouses.CYLINDER: SimpleDHWStorage.get_full_classname()}
    mixed, mixed_report = SolarHouses.june_week(tmp_path / "mixed", house, seconds_per_timestep, mixed_class)

    for report in (layered_report, mixed_report):
        assert report["verdict"] == "closes" and not report["loop_faults"], report
        (cylinder,) = [entry for entry in report["components"] if entry["component"] == SolarHouses.CYLINDER]
        assert cylinder["verdict"] == "closes" and cylinder["failing_steps"] == 0, cylinder

    assert layered["collector"] >= SolarHouses.MINIMAL_COLLECTOR_HEAT_RATIO[house] * mixed["collector"], (layered, mixed)
    assert layered["backup"] <= SolarHouses.MAXIMAL_BACKUP_HEAT_RATIO * mixed["backup"], (layered, mixed)
    # The collector and the backup cannot give the cylinder much more than leaves it at the tap in the same week.
    assert layered["collector"] + layered["backup"] == pytest.approx(layered["tap"], rel=0.25), layered
    assert layered["tap"] == pytest.approx(mixed["tap"], rel=0.01)
    assert layered["unmet"] <= mixed["unmet"] + 1e-6


@pytest.mark.system_setups
def test_a_large_collector_keeps_every_layer_near_the_maximum_storage_temperature(tmp_path: Path) -> None:
    """The pump stops on the upper sensor, so 10 m² beside the 250 l cylinder charge it to 80 °C and no layer far beyond.

    In these sunny days of May the bottom layer stays several kelvin colder. A pump that stopped on the lower sensor would
    heat the layers above it past the 90 °C at which the cylinder refuses to go on.
    """
    source = SolarHouses.ENERGY_SYSTEMS / "household_gas_solar_thermal_building_sizer.composed.energy_system.yaml"
    import_line = "    assembly: heating/solar_thermal\n"
    text = source.read_text(encoding="utf-8")
    assert text.count(import_line) == 1
    large = tmp_path / source.name
    large.write_text(text.replace(import_line, f"{import_line}    parameters: {{area_in_m2: 10.0}}\n"), encoding="utf-8")

    _, built = _run_solar_setup(tmp_path / "run", large, start="2021-05-13", end="2021-05-19", seconds_per_timestep=900, class_overrides={})

    frame = built.simulator.results_data_frame
    layers = [name for name in frame.columns if name.startswith(f"{SolarHouses.CYLINDER} - WaterTemperatureOfLayer")]
    assert len(layers) == 10
    hottest_in_celsius = float(frame[layers].to_numpy().max())
    maximum_in_celsius = SolarThermalSystemController.MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS
    assert maximum_in_celsius - 1.0 <= hottest_in_celsius <= maximum_in_celsius + 1.0
