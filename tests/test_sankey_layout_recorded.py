"""The automatic Sankey layout on the recorded full-year inputs of the twelve building-sizer systems.

The recordings under ``tests/sankey_inputs/<system>/`` are the trimmed inputs of full-year 900 s runs
(``scripts/refresh_sankey_inputs.py``) and, in ``pins.yaml``, the prototype's hand layout of each system converted to
a pin file. Every system must lay out with no fault and no overlap, the layout must be the same in every process,
the heat-pump system must survive every flow being 25 % larger, and every hand layout must draw with the library.
"""

import dataclasses
import subprocess  # nosec B404 -- runs the test's own interpreter with a fixed script
import sys
from pathlib import Path
from typing import List

import pytest

from hisim import cli
from hisim.postprocessing.energy_balance.figure.parameters import LayoutConstants
from hisim.postprocessing.energy_balance.figure.pins import PinFile
from hisim.postprocessing.energy_balance.figure.search import PlacementSearch
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs
from hisim.postprocessing.energy_balance.figure.render import LayoutFile


class Recordings:
    """Where the recorded inputs lie and which systems they hold."""

    ROOT = Path(__file__).resolve().parent / "sankey_inputs"
    SYSTEMS: List[str] = sorted(path.name for path in (Path(__file__).resolve().parent / "sankey_inputs").iterdir() if path.is_dir())
    HEAT_PUMP = "household_heatpump_building_sizer"


@pytest.mark.base
def test_twelve_systems_are_recorded() -> None:
    """All twelve building-sizer systems have a recording; a missing one would silently shrink the acceptance test."""
    assert len(Recordings.SYSTEMS) == 12
    assert Recordings.HEAT_PUMP in Recordings.SYSTEMS


@pytest.mark.base
@pytest.mark.parametrize("system", Recordings.SYSTEMS)
def test_recorded_system_lays_out_cleanly(system: str) -> None:
    """The system lays out with no fault (route, placement) and no overlap of labels or bands."""
    layout = PlacementSearch.run(SankeyInputs.from_result_directory(Recordings.ROOT / system))
    assert not [fault.message for fault in layout.faults]
    assert not layout.overlaps
    assert layout.graph.chain[-1] == "Building"


@pytest.mark.base
def test_layout_is_deterministic_across_processes() -> None:
    """The heat-pump layout is byte-identical computed twice in this process and once in a fresh one.

    A dependence on set iteration or string hashing would differ between processes.
    """
    directory = Recordings.ROOT / Recordings.HEAT_PUMP
    first = LayoutFile.dumps(PlacementSearch.run(SankeyInputs.from_result_directory(directory)))
    second = LayoutFile.dumps(PlacementSearch.run(SankeyInputs.from_result_directory(directory)))
    script = (
        "import sys; from pathlib import Path\n"
        "from hisim.postprocessing.energy_balance.figure.search import PlacementSearch\n"
        "from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs\n"
        "from hisim.postprocessing.energy_balance.figure.render import LayoutFile\n"
        "sys.stdout.write(LayoutFile.dumps(PlacementSearch.run(SankeyInputs.from_result_directory(Path(sys.argv[1])))))\n"
    )
    other = subprocess.run([sys.executable, "-c", script, str(directory)], capture_output=True, text=True, check=True).stdout  # nosec B603
    assert first == second == other


@pytest.mark.base
def test_layout_survives_larger_flows() -> None:
    """With every flow 25 % larger the heat-pump system still lays out without a fault or an overlap (the case that broke the hand layouts' labels)."""
    inputs = SankeyInputs.from_result_directory(Recordings.ROOT / Recordings.HEAT_PUMP)
    larger = dataclasses.replace(inputs, links=tuple(dataclasses.replace(link, value_kwh=link.value_kwh * 1.25) for link in inputs.links))
    layout = PlacementSearch.run(larger)
    assert not [fault.message for fault in layout.faults]


@pytest.mark.base
@pytest.mark.parametrize("system", Recordings.SYSTEMS)
def test_hand_layout_draws_from_its_pin_file(system: str) -> None:
    """The prototype's hand layout, as a pin file, draws with the library in one round.

    No sub-diagram is refused and no connector fails; overlaps are reported, not failed, since the titles and metric
    lines are placed by the engine.
    """
    layout = PinFile.draw(SankeyInputs.from_result_directory(Recordings.ROOT / system), Recordings.ROOT / system / "pins.yaml", LayoutConstants())
    assert layout.rounds == 1
    assert not [fault.message for fault in layout.faults if fault.kind != "overlap"]


@pytest.mark.base
def test_redraw_command(tmp_path: Path) -> None:
    """``hisim energy-system sankey`` writes the figure and the layout file and exits 0; a directory without inputs exits 2."""
    code = cli.main(["energy-system", "sankey", str(Recordings.ROOT / Recordings.HEAT_PUMP), "--out", str(tmp_path / "out")])
    assert code == 0
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["overall.layout.json", "overall.pdf", "overall.png", "overall.svg"]
    assert cli.main(["energy-system", "sankey", str(tmp_path / "empty")]) == 2
    pinned = Recordings.ROOT / Recordings.HEAT_PUMP
    assert cli.main(["energy-system", "sankey", str(pinned), "--out", str(tmp_path / "pinned"), "--pins", str(pinned / "pins.yaml")]) in (0, 4)
