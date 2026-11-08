"""Drawing a computed Sankey layout with matplotlib and writing the figure and the layout file.

The renderer draws only what the layout computed: trunks as rectangles, terminal flows as branches with an
arrowhead (output) or a notch (input), links as bands with rounded corners, every label line by line at its box.
The figure's size follows from the canvas at the layout's fixed pixels per unit, plus a title line and the caption.
"""

from __future__ import annotations

import json
import math
import textwrap
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Sequence, Tuple

import matplotlib
import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Polygon

from hisim.postprocessing.energy_balance.figure.engine import Layout
from hisim.postprocessing.energy_balance.figure.graph import FlowKind
from hisim.postprocessing.energy_balance.figure.layout import Branch, LayoutConstants
from hisim.postprocessing.energy_balance.figure.routing import Route

Point = Tuple[float, float]


class SankeyFigure:
    """Draws a layout into a matplotlib figure and writes PNG, PDF, SVG and the layout file."""

    #: The outline colour of every band.
    OUTLINE: ClassVar[str] = "#404040"
    #: The colours of a residual: grey, or red for a residual that is an error.
    RESIDUAL_GREY: ClassVar[str] = "#9e9e9e"
    ERROR_RED: ClassVar[str] = "#c62828"
    #: Inches above the canvas for the title and below it for the caption.
    TITLE_IN: ClassVar[float] = 0.55
    CAPTION_IN: ClassVar[float] = 0.7
    #: The height of one caption line, in inches, and the mean width of a caption character, in px.
    CAPTION_LINE_IN: ClassVar[float] = 0.19
    CAPTION_PX_PER_CHARACTER: ClassVar[float] = 7.6
    #: Points sampled along a rounded corner.
    CORNER_SAMPLES: ClassVar[int] = 16
    #: The file names written into the output directory.
    STEM: ClassVar[str] = "overall"

    @staticmethod
    def draw(layout: Layout, constants: LayoutConstants) -> Figure:
        """Return the figure of a layout, sized from its canvas at the layout's pixels per unit."""
        canvas = layout.canvas
        width_in = canvas.width * constants.px_per_unit / constants.dpi
        axes_in = canvas.height * constants.px_per_unit / constants.dpi
        caption = SankeyFigure.wrap_caption(layout.caption, width_in * constants.dpi)
        caption_in = SankeyFigure.CAPTION_IN + max(0, len(caption) - 2) * SankeyFigure.CAPTION_LINE_IN
        height_in = SankeyFigure.TITLE_IN + axes_in + caption_in
        figure = Figure(figsize=(width_in, height_in), dpi=constants.dpi)
        FigureCanvasAgg(figure)
        axes = figure.add_axes((0.0, caption_in / height_in, 1.0, axes_in / height_in))
        axes.set_xlim(canvas.x0, canvas.x1)
        axes.set_ylim(canvas.y0, canvas.y1)
        axes.axis("off")
        for name, frame in layout.geometry.frames.items():
            box = frame.box
            corners = [(box.x0, box.y0), (box.x1, box.y0), (box.x1, box.y1), (box.x0, box.y1)]
            axes.add_patch(Polygon(corners, closed=True, facecolor=layout.styles[name].color, edgecolor=SankeyFigure.OUTLINE, linewidth=0.6, zorder=2))
        for flow_id, branch in layout.geometry.branches.items():
            SankeyFigure.draw_branch(axes, layout, flow_id, branch, constants)
        for link_id, (start, end) in layout.geometry.connections.items():
            width = SankeyFigure.link_width(layout, link_id)
            SankeyFigure.draw_band(axes, [start, end], (), width, layout.styles[layout.graph.links[link_id].source].color)
        for link_id, route in layout.routes.items():
            SankeyFigure.draw_route(axes, layout, link_id, route, constants)
        units_per_pt = constants.dpi / 72.0 / constants.px_per_unit
        for label in layout.labels:
            line_height = label.block.font_pt * 1.25 * units_per_pt
            x = {"left": label.box.x0, "right": label.box.x1}.get(label.align, label.box.centre[0])
            for k, line in enumerate(label.block.lines):
                y = label.box.y1 - (k + 0.5) * line_height
                axes.text(
                    x,
                    y,
                    line,
                    ha=label.align,
                    va="center",
                    fontsize=label.block.font_pt,
                    color=label.block.color,
                    fontweight="bold" if k < label.block.bold_lines else "normal",
                    zorder=6,
                )
        figure.text(0.5, 1 - 0.28 / height_in, layout.title, ha="center", va="center", fontsize=14)
        figure.text(0.005, 0.08 / height_in, "\n".join(caption), fontsize=9, color="#555555", ha="left", va="bottom", linespacing=1.5)
        return figure

    @staticmethod
    def wrap_caption(lines: Sequence[str], width_px: float) -> List[str]:
        """Return the caption lines wrapped to the figure's width (9 pt DejaVu Sans averages about 7.5 px a character).

        Example: a 300-character line on a 1,500 px wide figure becomes two lines of at most 197 characters.
        """
        characters = max(40, int(width_px / SankeyFigure.CAPTION_PX_PER_CHARACTER))
        wrapped: List[str] = []
        for line in lines:
            wrapped.extend(textwrap.wrap(line, characters) or [""])
        return wrapped

    @staticmethod
    def link_width(layout: Layout, link_id: int) -> float:
        """Return the drawn width of a link, in u."""
        return layout.geometry.link_width(link_id)

    @staticmethod
    def branch_outline(branch: Branch, shoulder: float) -> List[Point]:
        """Return the outline of a branch: a band with an arrowhead at the tip (output), a notch (input) or flat (cut).

        The arrowhead is half the band's width plus ``shoulder`` long and its shoulders stick out ``shoulder`` u; a
        notch is half the band's width deep. Example: an eastward output of width 1 from (0, 0), 2 u long, has its tip
        at (2, 0) and its shoulders at x = 1.4.
        """
        dx, dy = branch.direction.vector
        nx, ny = branch.direction.turned_left().vector
        half = branch.width / 2
        sx, sy = branch.start

        def at(along: float, across: float) -> Point:
            return sx + dx * along + nx * across, sy + dy * along + ny * across

        length = branch.length
        if branch.is_cut:
            return [at(0, half), at(length, half), at(length, -half), at(0, -half)]
        if branch.is_input:
            depth = min(half, 0.8 * length)
            return [at(0, half), at(length, half), at(length - depth, 0), at(length, -half), at(0, -half)]
        head = min(half + shoulder, length)
        body = length - head
        return [at(0, half), at(body, half), at(body, half + shoulder), at(length, 0), at(body, -half - shoulder), at(body, -half), at(0, -half)]

    @staticmethod
    def draw_branch(axes: Any, layout: Layout, flow_id: str, branch: Branch, constants: LayoutConstants) -> None:
        """Draw one terminal flow's branch; a residual is grey and hatched with a dashed outline, red for an error."""
        node = flow_id.split("|", 1)[0]
        flow = next(f for f in layout.graph.node(node).flows if f.flow_id == flow_id)
        outline = SankeyFigure.branch_outline(branch, constants.shoulder)
        if flow.kind is FlowKind.RESIDUAL:
            error = any(label.key == f"flow:{flow_id}" and label.block.color == SankeyFigure.ERROR_RED for label in layout.labels)
            edge = SankeyFigure.ERROR_RED if error else SankeyFigure.RESIDUAL_GREY
            axes.add_patch(Polygon(outline, closed=True, facecolor="#e0e0e0", edgecolor=edge, hatch="///", linestyle="--", linewidth=1.0, zorder=3))
            return
        color = layout.styles[node].color
        axes.add_patch(Polygon(outline, closed=True, facecolor=color, edgecolor=SankeyFigure.OUTLINE if not branch.is_cut else color, linewidth=0.6, zorder=3))

    @staticmethod
    def rounded_centre_line(points: Sequence[Point], radii: Sequence[float]) -> Tuple[np.ndarray, np.ndarray]:
        """Return a dense centre line of an orthogonal route with rounded corners and its unit tangents.

        Each inner corner k is replaced by a quarter circle of radius ``radii[k - 1]``, sampled at
        ``CORNER_SAMPLES`` points. Example: [(0, 0), (2, 0), (2, 2)] with radius 1 runs straight to (1, 0), turns
        through a quarter circle around (1, 1) and ends at (2, 2).
        """
        array = [np.array(p, dtype=float) for p in points]

        def unit(vector: np.ndarray) -> np.ndarray:
            return vector / float(np.hypot(*vector))

        line, tangents = [array[0]], [unit(array[1] - array[0])]
        for k in range(1, len(array) - 1):
            before, after = unit(array[k] - array[k - 1]), unit(array[k + 1] - array[k])
            radius = radii[k - 1] if k - 1 < len(radii) else 0.0
            centre = array[k] - before * radius + after * radius
            for theta in np.linspace(0.0, math.pi / 2, SankeyFigure.CORNER_SAMPLES):
                line.append(centre + radius * (math.cos(theta) * (-after) + math.sin(theta) * before))
                tangents.append(math.sin(theta) * after + math.cos(theta) * before)
        line.append(array[-1])
        tangents.append(unit(array[-1] - array[-2]))
        return np.array(line), np.array(tangents)

    @staticmethod
    def draw_band(axes: Any, points: Sequence[Point], radii: Sequence[float], width: float, color: str) -> None:
        """Draw a band of ``width`` along a route with rounded corners, filled, with thin dark sides."""
        line, tangents = SankeyFigure.rounded_centre_line(points, radii)
        normals = np.column_stack([-tangents[:, 1], tangents[:, 0]])
        left, right = line + normals * width / 2, line - normals * width / 2
        axes.add_patch(Polygon(np.vstack([left, right[::-1]]), closed=True, facecolor=color, edgecolor="none", zorder=2))
        for side in (left, right):
            axes.plot(side[:, 0], side[:, 1], color=SankeyFigure.OUTLINE, linewidth=0.6, zorder=2.1, solid_capstyle="butt")

    @staticmethod
    def draw_route(axes: Any, layout: Layout, link_id: int, route: Route, constants: LayoutConstants) -> None:
        """Draw a routed cross-link; a failed route is drawn as two short dashed stubs at its ports."""
        color = layout.styles[layout.graph.links[link_id].source].color
        if route.shape != "failed":
            SankeyFigure.draw_band(axes, route.points, route.radii, route.width, color)
            return
        (x_a, y_a), (x_b, y_b) = route.points
        for (x, y), (tx, ty) in (((x_a, y_a), (x_b, y_b)), ((x_b, y_b), (x_a, y_a))):
            length = math.hypot(tx - x, ty - y) or 1.0
            stub = (x + (tx - x) / length * constants.lead, y + (ty - y) / length * constants.lead)
            axes.plot([x, stub[0]], [y, stub[1]], color=color, linewidth=max(1.0, route.width * constants.px_per_unit * 72 / constants.dpi), linestyle="--", zorder=2)

    @staticmethod
    def write(layout: Layout, directory: Path, constants: LayoutConstants) -> List[Path]:
        """Write the figure as PNG, PDF and SVG and the layout file into a directory; return the paths written."""
        directory.mkdir(parents=True, exist_ok=True)
        written = []
        with matplotlib.rc_context({"font.family": "DejaVu Sans", "svg.fonttype": "none", "svg.hashsalt": "hisim", "pdf.compression": 6}):
            figure = SankeyFigure.draw(layout, constants)
            for extension in ("png", "pdf", "svg"):
                path = directory / f"{SankeyFigure.STEM}.{extension}"
                metadata: Dict[str, Any] = {"Date": None} if extension in ("svg", "pdf") else {}
                if extension == "pdf":
                    metadata["CreationDate"] = None
                    del metadata["Date"]
                figure.savefig(path, dpi=constants.dpi, facecolor="white", metadata=metadata)
                written.append(path)
        layout_path = directory / f"{SankeyFigure.STEM}.layout.json"
        layout_path.write_text(LayoutFile.dumps(layout), encoding="utf-8")
        written.append(layout_path)
        error_path = directory / f"{SankeyFigure.STEM}.layout_error.json"
        if layout.faults:
            error_path.write_text(json.dumps({"faults": [f.message for f in layout.faults]}, indent=1), encoding="utf-8")
            written.append(error_path)
        elif error_path.exists():
            error_path.unlink()
        return written


class LayoutFile:
    """Serialises a layout to ``overall.layout.json``: every placement, route and label, rounded, in a fixed order."""

    #: Decimal places of every coordinate in the file.
    DIGITS: ClassVar[int] = 4
    #: The schema of the layout file.
    SCHEMA: ClassVar[str] = "hisim.sankey_layout/1"

    @staticmethod
    def rounded(value: float) -> float:
        """Return a coordinate rounded to the file's digits, with -0.0 written as 0.0."""
        result = round(value, LayoutFile.DIGITS)
        return 0.0 if result == 0 else result

    @staticmethod
    def dumps(layout: Layout) -> str:
        """Return the layout as JSON text (sorted keys, two-space indent)."""
        r = LayoutFile.rounded
        geometry = layout.geometry
        document = {
            "schema": LayoutFile.SCHEMA,
            "title": layout.title,
            "kwh_per_unit": layout.kwh_per_unit,
            "min_band_kwh": r(layout.min_band_kwh),
            "canvas": [r(layout.canvas.x0), r(layout.canvas.y0), r(layout.canvas.x1), r(layout.canvas.y1)],
            "chain": list(layout.graph.chain),
            "growth_rounds": layout.rounds,
            "nodes": [
                {
                    "name": name,
                    "role": layout.graph.roles[name].value,
                    "parent": geometry.edge_of[name].anchor if name in geometry.edge_of else None,
                    "axis": frame.axis.value,
                    "tail": [r(frame.tail_x), r(frame.tail_y)],
                    "length": r(frame.length),
                    "width": r(frame.width),
                }
                for name, frame in geometry.frames.items()
            ],
            "flows": [
                {"id": key, "side": a.side.value, "offset": r(a.offset), "width": r(a.width), "inflated": a.inflated} for key, a in sorted(geometry.attachments.items())
            ],
            "connectors": [
                {"link": layout.graph.links[k].label, "shape": route.shape, "points": [[r(x), r(y)] for x, y in route.points]}
                for k, route in sorted(layout.routes.items())
            ],
            "labels": [
                {"key": label.key, "box": [r(label.box.x0), r(label.box.y0), r(label.box.x1), r(label.box.y1)], "lines": list(label.block.lines)}
                for label in layout.labels
            ],
            "overlaps": [{"kind": o.kind, "first": o.first, "second": o.second} for o in layout.overlaps],
            "faults": [{"kind": f.kind, "message": f.message} for f in layout.faults],
        }
        return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
