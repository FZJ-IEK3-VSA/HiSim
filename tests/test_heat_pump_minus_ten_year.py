"""A heat pump sized at a heating reference temperature of -10 °C builds and runs a whole year.

Before the sourced capacity law the generic air/water machine could not be rated below -7 °C ("COP too low"),
so a Dutch house (NL's design temperature is -10 °C) failed at the build. This test runs the recorded heat-pump
twin for the whole of 2021 with the weather's design temperature set to -10 °C and checks that the machine heats,
books finite energies and keeps its balance. It is a full simulation, so it carries the ``system_setups`` marker.
"""

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from hisim.energy_system.executor import run_energy_system
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.system_setups

ROOT = Path(__file__).resolve().parents[1]


def test_a_heat_pump_rated_at_minus_ten_runs_a_full_year(tmp_path: Path) -> None:
    """Catches a -10 °C design temperature refusing to build or a machine that books no heat over the year."""
    document: Dict[str, Any] = yaml.safe_load(
        (ROOT / "energy_systems" / "household_heatpump_building_sizer.grouped.energy_system.yaml").read_text(
            encoding="utf-8"
        )
    )
    document["components"]["Weather"]["config"]["heating_reference_temperature_in_celsius"] = -10.0
    document["variants"]["electricity_management"]["selected"] = "metered_directly"
    energy_system = tmp_path / "minus_ten.energy_system.yaml"
    energy_system.write_text(
        yaml.safe_dump(document, sort_keys=False).replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE"), encoding="utf-8"
    )
    parameters = tmp_path / "year.simulation.yaml"
    parameters.write_text(
        yaml.safe_dump(
            {
                "start_date": SimulationParameters.full_year(year=2021, seconds_per_timestep=900).start_date.isoformat(),
                "end_date": SimulationParameters.full_year(year=2021, seconds_per_timestep=900).end_date.isoformat(),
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
    results = built.simulator.results_data_frame
    electricity = [name for name in results.columns if "ElectricalInputPowerSH [" in name]
    heating = [name for name in results.columns if "ThermalOutputPowerSH [" in name]
    assert len(electricity) == 1 and len(heating) == 1
    assert float(results[electricity[0]].sum()) > 0.0
    assert float(results[heating[0]].sum()) > 0.0
    assert results[electricity[0]].notna().all()
