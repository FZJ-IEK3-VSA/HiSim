"""The matplotlib Sankey figure of a run's ``overall`` energy view, laid out automatically.

``draw_overall`` computes the layout of a run's inputs and writes ``overall.png``, ``overall.pdf``, ``overall.svg``
and ``overall.layout.json`` (plus ``overall.layout_error.json`` when the layout has faults) into a directory. The
layout engine (``engine``) derives every node's role, the main chain, the trees, orientations, sizes, positions,
routes and labels from the drawn graph (``graph``); the renderer (``render``) only draws what the layout computed.
"""

from pathlib import Path
from typing import List, Optional, Tuple

from hisim.postprocessing.energy_balance.figure.engine import Fault, Layout, LayoutEngine
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputError, SankeyInputs
from hisim.postprocessing.energy_balance.figure.layout import LayoutConstants
from hisim.postprocessing.energy_balance.figure.render import SankeyFigure


def draw_overall(inputs: SankeyInputs, directory: Path, constants: Optional[LayoutConstants] = None) -> Tuple[Layout, List[Path]]:
    """Compute the layout of a run's overall view and write the figure and the layout file into a directory.

    Example: ``draw_overall(SankeyInputs.from_result_directory(result), result / "energy_sankeys")``.

    Args:
        inputs: The run's inputs.
        directory: Where the files go; created if missing.
        constants: The layout constants (the defaults when omitted).

    Returns:
        The layout (its ``faults`` list what failed) and the paths written; nothing is written for a run whose view
        has nothing to draw.
    """
    constants = constants or LayoutConstants()
    layout = LayoutEngine.run(inputs, constants)
    if layout.nothing_to_draw:
        return layout, []
    return layout, SankeyFigure.write(layout, directory, constants)


__all__ = ["Fault", "Layout", "LayoutConstants", "SankeyInputError", "SankeyInputs", "draw_overall"]
