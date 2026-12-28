"""Unit tests for Chart 11 (Controller State-Machine Carpet, 48h Gantt & Transition Counts)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.state_timeline import (
    CHART_STEM,
    STATE_BACKUP_ROD,
    STATE_DEFROST_EVENT,
    STATE_SH_FROST_FRACTION,
    STATE_SH_NORMAL,
    classify_operating_states,
    render_state_timeline,
)

pytestmark = pytest.mark.base


def test_state_classification_separates_coarse_defrost_fraction_from_backup_rod(tmp_path: Path) -> None:
    """Coarse-step frost/defrost fraction stays SH (not red Backup Rod); pure defrost and rod are distinct."""
    index = pd.date_range("2021-01-01", periods=4, freq="15min")
    df = pd.DataFrame(
        {
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": [4000.0, 4000.0, 0.0, 4000.0],
            "heating-HeatPump - ThermalOutputPowerDHW [Heating - W]": [0.0, 0.0, 0.0, 0.0],
            "heating-HeatPump - DefrostHeatFromCircuitInWatt [Heating - W]": [0.0, 230.0, 2000.0, 230.0],
            "heating-HeatPump - ElectricalInputPowerHeatingRod [Electricity - W]": [0.0, 0.0, 0.0, 2500.0],
            "HeatingCurveController - HeatingSeason [Any - binary]": [1.0, 1.0, 1.0, 1.0],
        },
        index=index,
    )
    states = classify_operating_states(OverviewChartContext(results=df, output_dir=tmp_path))
    assert states.tolist() == [STATE_SH_NORMAL, STATE_SH_FROST_FRACTION, STATE_DEFROST_EVENT, STATE_BACKUP_ROD]


def test_state_timeline_renders_carpet_gantt_and_transitions(tmp_path: Path) -> None:
    """Multi-month HP system renders categorical carpet, 48h swimlane Gantt, and transitions."""
    index = pd.date_range("2021-01-01", periods=40 * 96, freq="15min")
    n = len(index)
    t = np.arange(n)
    df = pd.DataFrame(
        {
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": np.where((t % 16) < 7, 5000.0, 0.0),
            "heating-HeatPump - ThermalOutputPowerDHW [Heating - W]": np.where((t % 48) == 10, 4200.0, 0.0),
            "heating-HeatPump - DefrostHeatFromCircuitInWatt [Heating - W]": np.where((t % 16) < 4, 250.0, 0.0),
            "heating-HeatPump - ElectricalInputPowerHeatingRod [Electricity - W]": np.where((t % 500) == 1, 2500.0, 0.0),
            "control-EMS - SpaceHeatingWaterStorageTemperatureModifier [Temperature - °C]": np.where((t % 96) > 44, 8.0, 0.0),
            "control-EMS - DomesticHotWaterStorageTemperatureModifier [Temperature - °C]": np.where((t % 96) > 48, 10.0, 0.0),
            "HeatingCurveController - HeatingSeason [Any - binary]": np.where(t < 30 * 96, 1.0, 0.0),
        },
        index=index,
    )
    outcome = render_state_timeline(OverviewChartContext(results=df, output_dir=tmp_path, formats=("png", "pdf")))
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_state_timeline_renders_short_run_without_carpet(tmp_path: Path) -> None:
    """Short 3-day run omits the carpet cleanly and renders the Gantt + transition panels."""
    index = pd.date_range("2021-01-01", periods=3 * 24, freq="60min")
    df = pd.DataFrame(
        {
            "GasBoiler - ThermalOutputPowerSh [Heating - W]": np.where(np.arange(len(index)) % 4 < 2, 6000.0, 0.0),
        },
        index=index,
    )
    outcome = render_state_timeline(OverviewChartContext(results=df, output_dir=tmp_path))
    assert outcome.rendered
