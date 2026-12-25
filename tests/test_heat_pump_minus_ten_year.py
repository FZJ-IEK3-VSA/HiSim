"""A heat pump sized at a heating reference temperature of -10 °C builds and runs a whole year.

Before the sourced capacity law the generic air/water machine could not be rated below -7 °C ("COP too low"),
so a Dutch house (NL's design temperature is -10 °C) failed at the build. This test runs the recorded heat-pump
twin for the whole of 2021 with the weather's design temperature set to -10 °C and checks that the heat pump is
actually rated at -10 °C, heats, and books finite positive energies. It runs an energy-system file end to end, so
it carries the ``extendedbase`` marker.
"""

from pathlib import Path
from typing import Any, ClassVar, Dict

import pytest
import yaml

from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.energy_system.assemblies.twins import metered_directly_shape
from hisim.energy_system.executor import run_energy_system
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.extendedbase


class MinusTenYearRun:
    """Repository paths for the -10 °C full-year heat-pump test."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    COMPOSED: ClassVar[Path] = ROOT / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml"


def test_a_heat_pump_rated_at_minus_ten_runs_a_full_year(tmp_path: Path) -> None:
    """Catches a -10 °C design temperature refusing to build, falling back to -7 °C, or booking no heat."""
    derived = metered_directly_shape(load_energy_system(MinusTenYearRun.COMPOSED))
    document: Dict[str, Any] = yaml.safe_load(dump_energy_system(derived))
    document["components"]["Weather"]["config"]["heating_reference_temperature_in_celsius"] = -10.0
    energy_system = tmp_path / "minus_ten.energy_system.yaml"
    energy_system.write_text(
        yaml.safe_dump(document, sort_keys=False).replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8"
    )
    parameters = tmp_path / "year.simulation.yaml"
    year_params = SimulationParameters.full_year(year=2021, seconds_per_timestep=900)
    parameters.write_text(
        yaml.safe_dump(
            {
                "start_date": year_params.start_date.isoformat(),
                "end_date": year_params.end_date.isoformat(),
                "seconds_per_timestep": 900,
                "country": "DE",
                "logging_level": 3,
                "post_processing_options": [],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    built = run_energy_system(energy_system, parameters, result_directory=str(tmp_path / "results"))
    heat_pumps = [
        component for _name, component in built.wired.components if isinstance(component, MoreAdvancedHeatPumpHPLib)
    ]
    assert len(heat_pumps) == 1
    assert heat_pumps[0].heatpump.rating_source_temperature_in_celsius == pytest.approx(-10.0)

    results = built.simulator.results_data_frame
    electricity = [name for name in results.columns if "ElectricalInputPowerSH [" in name]
    heating = [name for name in results.columns if "ThermalOutputPowerSH [" in name]
    assert len(electricity) == 1 and len(heating) == 1
    total_electricity = float(results[electricity[0]].sum())
    total_heating = float(results[heating[0]].sum())
    assert total_electricity > 0.0
    assert total_heating > total_electricity
    assert results[electricity[0]].notna().all()
    assert results[heating[0]].notna().all()
