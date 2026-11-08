"""The matplotlib Sankey figure of a run's ``overall`` energy view, drawn with ``matplotlib.sankey``.

``draw_overall`` computes the library's parameters of a run's inputs by the placement search and writes
``overall.png``, ``overall.pdf``, ``overall.svg`` and ``overall.layout.json`` (plus ``overall.layout_error.json``
when the layout has faults) into a directory. The graph half (``graph``, ``orientation``) derives every node's role,
the main chain, the trees and every flow's side; ``parameters`` turns them into the library's parameters; ``search``
builds the library's diagram, routes the connectors (``connectors``), places the labels (``labels``, ``texts``),
checks and repairs; ``render`` finishes and saves the last round's drawing; ``pins`` reads a hand layout.
"""

from pathlib import Path
from typing import List, Optional, Tuple

from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputError, SankeyInputs
from hisim.postprocessing.energy_balance.figure.parameters import LayoutConstants
from hisim.postprocessing.energy_balance.figure.pins import PinFile
from hisim.postprocessing.energy_balance.figure.render import SankeyFigure
from hisim.postprocessing.energy_balance.figure.search import Fault, Layout, PlacementSearch


def draw_overall(inputs: SankeyInputs, directory: Path, pins: Optional[Path] = None, constants: Optional[LayoutConstants] = None) -> Tuple[Layout, List[Path]]:
    """Compute the layout of a run's overall view and write the figure and the layout file into a directory.

    Example: ``draw_overall(SankeyInputs.from_result_directory(result), result / "energy_sankeys")``.

    Args:
        inputs: The run's inputs.
        directory: Where the files go; created if missing.
        pins: A complete pin file (a hand layout) to draw instead of the computed layout, or None.
        constants: The layout constants (the defaults when omitted).

    Returns:
        The layout (its ``faults`` list what failed) and the paths written; nothing is written for a run whose view
        has nothing to draw.
    """
    constants = constants or LayoutConstants()
    layout = PinFile.draw(inputs, pins, constants) if pins is not None else PlacementSearch.run(inputs, constants)
    if layout.nothing_to_draw:
        return layout, []
    return layout, SankeyFigure.write(layout, directory, constants)


__all__ = ["Fault", "Layout", "LayoutConstants", "SankeyInputError", "SankeyInputs", "draw_overall"]
