#!/usr/bin/env python3
"""Draw the two layer maps of the seams spec as Excalidraw files, SVGs and PNGs from one element list each.

Run with HiSim's local_python_env (Pillow for text measurement):

    python make_layer_maps.py <repo root>

Reads modules.json (written by import_graph.py beside this script) for the measured edges of the current map.
Writes <repo>/roadmap/hisim_seams/{current,proposed}_layer_map.excalidraw and, beside this script,
{current,proposed}_layer_map.svg and .png (the PNG through ~/pwenv/bin/python, Playwright Firefox). The SVG is
drawn from the very same element list as the .excalidraw file; the HTML spec inlines the SVG.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
PLAYWRIGHT_PYTHON = os.path.expanduser("~/pwenv/bin/python")
SHA = "911498220"
DATE = "2026-11-09"

FONT_FILES = {
    2: "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    3: "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
}
LINE_HEIGHT = {2: 1.15, 3: 1.2}
SVG_FONT = {2: "Liberation Sans, Helvetica, Arial, sans-serif", 3: "Liberation Mono, Cascadia Code, monospace"}
_FONT_CACHE: Dict[Tuple[int, int], object] = {}


def text_width(text: str, size: int, family: int) -> float:
    """Width of one line in px, measured with the Liberation font the preview renders with."""
    from PIL import ImageFont  # pylint: disable=import-outside-toplevel

    key = (size, family)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(FONT_FILES[family], size)
    return float(_FONT_CACHE[key].getlength(text))  # type: ignore[attr-defined]


def wrap(paragraphs: List[str], width: float, size: int, family: int) -> List[str]:
    lines: List[str] = []
    for paragraph in paragraphs:
        current = ""
        for word in paragraph.split(" "):
            candidate = word if not current else current + " " + word
            if text_width(candidate, size, family) <= width or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


# ------------------------------------------------------------------------------------------------ element factory
class Canvas:
    """One drawing: its elements, the lookup by id and the writers."""

    def __init__(self) -> None:
        self.elements: List[dict] = []
        self.by_id: Dict[str, dict] = {}

    @staticmethod
    def _seed(key: str) -> int:
        return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % 2_000_000_000

    def base(self, element_id: str, element_type: str, x: float, y: float, w: float, h: float, **extra) -> dict:
        element = {
            "id": element_id, "type": element_type, "x": round(x, 2), "y": round(y, 2),
            "width": round(w, 2), "height": round(h, 2), "angle": 0, "strokeColor": "#1e1e1e",
            "backgroundColor": "transparent", "fillStyle": "solid", "strokeWidth": 1, "strokeStyle": "solid",
            "roughness": 0, "opacity": 100, "groupIds": [], "frameId": None, "roundness": None,
            "seed": self._seed(element_id), "version": 1, "versionNonce": self._seed(element_id + "#n"),
            "isDeleted": False, "boundElements": [], "updated": 1762560000000, "link": None, "locked": False,
        }
        element.update(extra)
        self.elements.append(element)
        self.by_id[element_id] = element
        return element

    def text(self, element_id: str, x: float, y: float, lines: List[str], size: int, family: int, color: str,
             align: str = "left", container: Optional[str] = None, groups: Optional[List[str]] = None,
             bold_lines: int = 0) -> dict:
        content = "\n".join(lines)
        width = max(text_width(line, size, family) for line in lines) if lines else 0
        height = len(lines) * size * LINE_HEIGHT[family]
        element = self.base(
            element_id, "text", x, y, width, height, strokeColor=color, groupIds=list(groups or []),
            text=content, fontSize=size, fontFamily=family, textAlign=align, verticalAlign="top",
            containerId=container, originalText=content, lineHeight=LINE_HEIGHT[family], autoResize=True,
        )
        element["_bold"] = bold_lines
        return element

    def box(self, box_id: str, x: float, y: float, w: float, stroke: str, fill: str, title: str, body: List[str],
            small: List[str], min_h: float = 0, dashed: bool = False) -> dict:
        """A rounded rectangle with a centred bound label (title bold + body) and a small mono block below."""
        pad = 10
        inner = w - 2 * pad
        label_lines = wrap([title] + body, inner, 14, 2)
        title_count = len(wrap([title], inner, 14, 2))
        small_lines = wrap(small, inner, 10, 3) if small else []
        label_h = len(label_lines) * 14 * LINE_HEIGHT[2]
        small_h = len(small_lines) * 10 * LINE_HEIGHT[3]
        h = max(min_h, 5 + label_h + (6 + small_h if small_lines else 0) + 8)
        group = f"g-{box_id}"
        rect = self.base(box_id, "rectangle", x, y, w, h, strokeColor=stroke, backgroundColor=fill,
                         strokeWidth=1.5, strokeStyle="dashed" if dashed else "solid",
                         roundness={"type": 3}, groupIds=[group])
        label_w = max(text_width(line, 14, 2) for line in label_lines)
        label = self.text(f"{box_id}-label", x + (w - label_w) / 2, y + 5, label_lines, 14, 2, "#1e1e1e",
                          align="center", container=box_id, groups=[group], bold_lines=title_count)
        rect["boundElements"].append({"type": "text", "id": label["id"]})
        if small_lines:
            small_w = max(text_width(line, 10, 3) for line in small_lines)
            self.text(f"{box_id}-small", x + (w - small_w) / 2, y + 5 + label_h + 6, small_lines, 10, 3, "#343a40",
                      align="center", groups=[group])
        return rect

    def band(self, band_id: str, name: str, x: float, y: float, w: float, h: float, fill: str) -> dict:
        rect = self.base(band_id, "rectangle", x, y, w, h, strokeColor="#adb5bd", backgroundColor=fill,
                         strokeWidth=1, roundness={"type": 3})
        self.text(f"{band_id}-name", x + 10, y + 6, [name], 13, 2, "#495057", bold_lines=1)
        return rect

    def arrow(self, arrow_id: str, start_id: str, end_id: str, points_abs: List[Tuple[float, float]], color: str,
              width: float, dashed: bool = False, label: Optional[str] = None, label_color: Optional[str] = None,
              label_at: float = 0.5, opacity: int = 100, label_dy: float = 0.0,
              label_point: Optional[Tuple[float, float]] = None) -> dict:
        x0, y0 = points_abs[0]
        rel = [[round(px - x0, 2), round(py - y0, 2)] for px, py in points_abs]
        xs = [p[0] for p in rel]
        ys = [p[1] for p in rel]
        element = self.base(
            arrow_id, "arrow", x0, y0, max(xs) - min(xs), max(ys) - min(ys), strokeColor=color,
            strokeStyle="dashed" if dashed else "solid", strokeWidth=width, points=rel, opacity=opacity,
            startBinding={"elementId": start_id, "focus": 0, "gap": 3},
            endBinding={"elementId": end_id, "focus": 0, "gap": 3},
            startArrowhead=None, endArrowhead="arrow", lastCommittedPoint=None, elbowed=False,
        )
        self.by_id[start_id]["boundElements"].append({"type": "arrow", "id": arrow_id})
        self.by_id[end_id]["boundElements"].append({"type": "arrow", "id": arrow_id})
        if label:
            (ax, ay), (bx, by) = points_abs[0], points_abs[-1]
            w = text_width(label, 11, 3)
            obstacles = [e for e in self.elements if (e["type"] == "rectangle" and not e["id"].startswith("band"))
                         or (e["type"] == "text" and not e.get("containerId") and not e["id"].endswith("-small"))]
            def rect_at(at: float, dy: float):
                if label_point is not None:
                    lx, ly = label_point[0] + (at - label_at) * 400, label_point[1] + dy
                else:
                    lx = ax + (bx - ax) * at
                    ly = ay + (by - ay) * at + dy
                return (lx - w / 2 - 3, ly - 8, w + 6, 15)
            def clear(r) -> bool:
                for o in obstacles:
                    if o["id"].startswith(arrow_id):
                        continue
                    if (r[0] < o["x"] + o["width"] and o["x"] < r[0] + r[2] and r[1] < o["y"] + o["height"] and o["y"] < r[1] + r[3]):
                        return False
                return True
            chosen = None
            for at in [label_at + k * 0.04 for k in range(0, 12)] + [label_at - k * 0.04 for k in range(1, 3)]:
                if 0.02 <= at <= 0.98 and clear(rect_at(at, label_dy)):
                    chosen = rect_at(at, label_dy)
                    break
            if chosen is None:
                chosen = rect_at(label_at, label_dy)
            self.base(f"{arrow_id}-lbg", "rectangle", chosen[0], chosen[1], chosen[2], chosen[3], strokeColor="transparent",
                      backgroundColor="#ffffff", roundness=None, opacity=90)
            self.text(f"{arrow_id}-label", chosen[0] + 3, chosen[1] + 1, [label], 11, 3, label_color or color)
        return element

    # ---------------------------------------------------------------------------------------------- output
    def svg(self) -> str:
        def extent(e, axis):
            if e["type"] in ("arrow", "line"):
                return max(e[axis] + p[0 if axis == "x" else 1] for p in e["points"])
            return e[axis] + e["width" if axis == "x" else "height"]
        max_x = max(extent(e, "x") for e in self.elements) + 30
        max_y = max(extent(e, "y") for e in self.elements) + 30
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{int(max_x)}" height="{int(max_y)}" '
               f'viewBox="0 0 {int(max_x)} {int(max_y)}" font-family="{SVG_FONT[2]}">',
               '<rect width="100%" height="100%" fill="#ffffff"/>', "<defs>"]
        colors = sorted({e["strokeColor"] for e in self.elements if e["type"] in ("arrow", "line")})
        for i, color in enumerate(colors):
            out.append(f'<marker id="head{i}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" '
                       f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{color}"/></marker>')
        out.append("</defs>")
        order = {"rectangle": 0, "arrow": 1, "line": 1, "text": 2}
        # bands first (no roundness type 3 with group), then boxes, then arrows, then text
        def key(e):
            if e["type"] == "rectangle" and e["id"].startswith("band"):
                return -1
            if e["type"] == "rectangle" and e["id"].endswith("-lbg"):
                return 1.5
            return order[e["type"]]
        for e in sorted(self.elements, key=key):
            if e["type"] == "rectangle":
                radius = 6 if e["roundness"] else 0
                dash = ' stroke-dasharray="7 5"' if e["strokeStyle"] == "dashed" else ""
                opacity = f' fill-opacity="{e["opacity"] / 100}"' if e["opacity"] < 100 else ""
                out.append(f'<rect x="{e["x"]}" y="{e["y"]}" width="{e["width"]}" height="{e["height"]}" rx="{radius}" '
                           f'fill="{e["backgroundColor"]}" stroke="{e["strokeColor"]}" stroke-width="{e["strokeWidth"]}"{dash}{opacity}/>')
            elif e["type"] in ("arrow", "line"):
                pts = " ".join(f'{e["x"] + px:.1f},{e["y"] + py:.1f}' for px, py in e["points"])
                dash = ' stroke-dasharray="7 5"' if e["strokeStyle"] == "dashed" else ""
                marker = f' marker-end="url(#head{colors.index(e["strokeColor"])})"' if e["type"] == "arrow" else ""
                op = f' stroke-opacity="{e["opacity"] / 100}"' if e["opacity"] < 100 else ""
                out.append(f'<polyline points="{pts}" fill="none" stroke="{e["strokeColor"]}" '
                           f'stroke-width="{e["strokeWidth"]}"{dash}{marker}{op}/>')
            elif e["type"] == "text":
                size, family = e["fontSize"], e["fontFamily"]
                lh = size * LINE_HEIGHT[family]
                for i, line in enumerate(e["text"].split("\n")):
                    baseline = e["y"] + i * lh + (lh - size) / 2 + size * 0.8
                    if e["textAlign"] == "center":
                        x, anchor = e["x"] + e["width"] / 2, "middle"
                    else:
                        x, anchor = e["x"], "start"
                    weight = ' font-weight="bold"' if i < e.get("_bold", 0) else ""
                    out.append(f'<text x="{x:.1f}" y="{baseline:.1f}" font-family="{SVG_FONT[family]}" font-size="{size}" '
                               f'fill="{e["strokeColor"]}" text-anchor="{anchor}"{weight}>{html.escape(line)}</text>')
        out.append("</svg>")
        return "\n".join(out)

    def overlaps(self) -> List[str]:
        """Boxes that overlap other boxes, text wider than its box, small text spilling out, text under an arrow."""
        problems = []
        boxes = [e for e in self.elements if e["type"] == "rectangle" and not e["id"].startswith("band")
                 and not e["id"].endswith("-lbg") and not e["id"].startswith("legend")]
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                if (a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"]
                        and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]):
                    problems.append(f"{a['id']} overlaps {b['id']}")
        for e in self.elements:
            if e["type"] == "text" and e.get("containerId"):
                c = self.by_id[e["containerId"]]
                if e["width"] > c["width"] - 6:
                    problems.append(f"{e['id']} wider than its container")
            if e["type"] == "text" and e["id"].endswith("-small"):
                c = self.by_id[e["id"][: -len("-small")]]
                if e["y"] + e["height"] > c["y"] + c["height"]:
                    problems.append(f"{e['id']} spills out of its box")
        # arrow label boxes overlapping each other
        labels = [e for e in self.elements if e["id"].endswith("-lbg")]
        for i, a in enumerate(labels):
            for b in labels[i + 1:]:
                if (a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"]
                        and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]):
                    problems.append(f"label {a['id']} overlaps {b['id']}")
        # arrow label boxes over a node box's text
        texts = [e for e in self.elements if e["type"] == "text" and not e["id"].endswith("-label") or
                 (e["type"] == "text" and e.get("containerId"))]
        for lb in labels:
            for t in texts:
                if t["id"].endswith("-label") and t["id"].startswith(lb["id"][:-4]):
                    continue
                if (lb["x"] < t["x"] + t["width"] and t["x"] < lb["x"] + lb["width"]
                        and lb["y"] < t["y"] + t["height"] and t["y"] < lb["y"] + lb["height"]):
                    problems.append(f"label {lb['id']} covers text {t['id']}")
        return problems

    def write(self, stem: str, repo: str) -> None:
        problems = self.overlaps()
        for problem in problems:
            print(f"LAYOUT [{stem}]:", problem)
        svg = self.svg()
        for element in self.elements:
            element.pop("_bold", None)
        document = {"type": "excalidraw", "version": 2, "source": "https://excalidraw.com", "elements": self.elements,
                    "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None}, "files": {}}
        out_dir = os.path.join(repo, "roadmap", "hisim_seams")
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, f"{stem}.excalidraw"), "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=1)
        svg_path = os.path.join(HERE, f"{stem}.svg")
        with open(svg_path, "w", encoding="utf-8") as handle:
            handle.write(svg)
        png_path = os.path.join(HERE, f"{stem}.png")
        subprocess.run([PLAYWRIGHT_PYTHON, os.path.abspath(__file__), "--screenshot", svg_path, png_path], check=True)
        print(f"wrote {stem}: {len(self.elements)} elements, {len(problems)} layout problems")


# ------------------------------------------------------------------------------------------------ current map
# Grouping of the top-level modules for the current-state figure, by the place the proposed diamond gives them.
TOP_GROUPS = {
    "contracts": ["hisim.loadtypes", "hisim.units", "hisim.log", "hisim.utils", "hisim.hydronics", "hisim.window_offset",
                  "hisim.simulation_day", "hisim.hisim_commit", "hisim.postprocessingoptions", "hisim",
                  "hisim.simulationparameters", "hisim.energy_port"],
    "run_infra": ["hisim.write_guard", "hisim.result_path_provider", "hisim.calculation_scope", "hisim.calculation_progress"],
    "component_model": ["hisim.component", "hisim.dynamic_component", "hisim.sim_repository", "hisim.part_load",
                        "hisim.explicit_state_controller", "hisim.fluid_loops"],
    "simulator": ["hisim.simulator", "hisim.component_wrapper", "hisim.evaluation_order"],
    "cli": ["hisim.cli", "hisim.cli_exit", "hisim.cli_grouping", "hisim.cli_render", "hisim.cli_setup_rules",
            "hisim.hisim_main", "hisim.hisim_with_profiler", "hisim.project_code_overview_generator"],
    "building_sizer_utils": ["hisim.system_setup_configuration"],
}
# node id -> (row, column slot, column name, title, body)
CURRENT_NODES = {
    "contracts": (0, 0, "contracts", "12 contract leaf modules", ["loadtypes, units, log, utils, hydronics, simulationparameters, postprocessingoptions, energy_port, window_offset, simulation_day, hisim_commit"]),
    "config": (0, 1, "contracts", "hisim.config", ["12 modules: ConfigBase, presets, sizing laws, channels"]),
    "caching": (0, 2, "contracts", "hisim.caching", ["6 modules"]),
    "run_infra": (0, 3, "contracts", "4 run-infrastructure modules", ["write_guard, result_path_provider, calculation_scope, calculation_progress"]),
    "subcomponents": (1, 0, "components", "hisim.subcomponents", ["3 modules: Subcomponent, pumps"]),
    "component_model": (1, 1, "components", "6 component-model modules", ["component, dynamic_component, sim_repository, part_load, explicit_state_controller, fluid_loops"]),
    "components": (1, 2, "components", "hisim.components", ["48 flat modules + 5 folders; 76 static + 14 lazy imports between components, 24 importlib calls"]),
    "postprocessing": (1, 3, "postprocessing", "hisim.postprocessing", ["40 modules: KPIs, charts, energy balance, legacy opex/capex"]),
    "economics": (1, 4, "economics", "hisim.economics", ["61 modules: facts, evaluator, reports"]),
    "simulator": (2, 0, "orchestration", "simulator group", ["simulator, component_wrapper, evaluation_order"]),
    "energy_system": (2, 1, "orchestration", "hisim.energy_system", ["76 modules: format, loader, wiring, assemblies, recording, executor"]),
    "setup_rules": (2, 2, "orchestration", "hisim.setup_rules", ["16 modules: engine + the rules"]),
    "cli": (2, 3, "orchestration", "8 entry-point modules", ["cli, cli_*, hisim_main, hisim_with_profiler, project_code_overview_generator"]),
    "building_sizer_utils": (2, 4, "orchestration", "hisim.building_sizer_utils", ["6 modules + system_setup_configuration"]),
    "renovisor": (3, 2, "renovisor", "hisim.renovisor", ["29 modules: the translation layer on top"]),
}
ROW_FILL = ["#f1f3f5", "#fff4e6", "#e6fcf5", "#ffe8e8"]
ROW_NAMES = ["contracts: plain values and typed records", "siblings: components | postprocessing | economics",
             "orchestration: the run, the format, the rules, the entry points", "RenoVisor"]
# downward imports the diamond still forbids: a sibling that knows a component class, or the component model
FORBIDDEN_DOWNWARD = {("postprocessing", "components"), ("postprocessing", "component_model"), ("economics", "components"),
                      ("economics", "component_model"), ("contracts", "components"), ("contracts", "component_model")}


def group_of(mod: str, modules: dict) -> str:
    for group, members in TOP_GROUPS.items():
        if mod in members:
            return group
    package = modules[mod]["package"]
    if package == "hisim.<top>":
        raise KeyError(mod)
    return package.split(".")[1]


def current_map(repo: str) -> Canvas:
    with open(os.path.join(HERE, "modules.json"), encoding="utf-8") as handle:
        modules = json.load(handle)
    static: Counter = Counter()
    lazy: Counter = Counter()
    for mod, info in modules.items():
        src = group_of(mod, modules)
        for imp in info["imports"]:
            if imp["type_checking"]:
                continue
            dst = group_of(imp["target"], modules)
            if src == dst:
                continue
            (lazy if imp["lazy"] else static)[(src, dst)] += 1
    c = Canvas()
    width_total = 1560
    left = 30
    band_h = 215
    top = 160
    n_rows = 4
    box_w = 250
    slots_x = [left + 30 + i * (box_w + 50) for i in range(5)]

    def row_y(row: int) -> float:
        return top + (n_rows - 1 - row) * (band_h + 18)

    for row in range(n_rows):
        c.band(f"band{row}", f"{ROW_NAMES[row]}", left, row_y(row), width_total, band_h, ROW_FILL[row])
    for node_id, (row, slot, _column, title, body) in CURRENT_NODES.items():
        c.box(node_id, slots_x[slot], row_y(row) + 80, box_w, "#1e1e1e", "#ffffff", title, body, [], min_h=100)
    rows_of = {k: v[0] for k, v in CURRENT_NODES.items()}
    column_of = {k: v[2] for k, v in CURRENT_NODES.items()}
    edges = sorted(set(static) | set(lazy))
    outgoing: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    incoming: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for s, t in edges:
        outgoing[s].append((s, t))
        incoming[t].append((s, t))

    def xs_for(node: str, items: List[Tuple[str, str]], other_index: int) -> Dict[Tuple[str, str], float]:
        b = c.by_id[node]
        items = sorted(items, key=lambda e: c.by_id[e[other_index]]["x"] + c.by_id[e[other_index]]["width"] / 2)
        n = len(items)
        return {e: b["x"] + b["width"] * (i + 1) / (n + 1) for i, e in enumerate(items)}

    out_x = {node: xs_for(node, items, 1) for node, items in outgoing.items()}
    in_x = {node: xs_for(node, items, 0) for node, items in incoming.items()}
    violations = 0
    violation_edges = 0
    side_use: Counter = Counter()
    for s, t in edges:
        n_static, n_lazy = static[(s, t)], lazy[(s, t)]
        same_row = rows_of[s] == rows_of[t]
        # inside a row: the contracts and the orchestration import their siblings freely; in the sibling row only
        # the components column (model <- components <- subcomponents) may
        allowed_sideways = same_row and (rows_of[s] in (0, 2) or column_of[s] == column_of[t])
        forbidden = (s, t) in FORBIDDEN_DOWNWARD
        allowed = (rows_of[s] > rows_of[t] or allowed_sideways) and not forbidden
        sb, tb = c.by_id[s], c.by_id[t]
        sideways = same_row
        label_point = None
        if sideways:
            slot_s = CURRENT_NODES[s][1]
            slot_t = CURRENT_NODES[t][1]
            left_to_right = slot_s < slot_t
            adjacent = abs(slot_s - slot_t) == 1
            if adjacent:
                k = side_use[(min(s, t), max(s, t))]
                side_use[(min(s, t), max(s, t))] += 1
                dy = 30 + 18 * k if left_to_right else 70 + 18 * k
                start = (sb["x"] + sb["width"] + 3 if left_to_right else sb["x"] - 3, sb["y"] + dy)
                end = (tb["x"] - 3 if left_to_right else tb["x"] + tb["width"] + 3, tb["y"] + dy)
                points = [start, end]
                label_point = ((start[0] + end[0]) / 2, start[1])
            else:
                # over the top of the boxes in between: one lane per edge inside the band's header space
                lane = side_use[("lane", rows_of[s])]
                side_use[("lane", rows_of[s])] += 1
                lane_y = sb["y"] - 14 - 11 * lane
                sx = sb["x"] + sb["width"] * (0.25 if left_to_right else 0.75) + 6 * lane
                tx = tb["x"] + tb["width"] * (0.75 if left_to_right else 0.25) - 6 * lane
                points = [(sx, sb["y"] - 3), (sx, lane_y), (tx, lane_y), (tx, tb["y"] - 3)]
                label_point = ((sx + tx) / 2, lane_y)
            at = 0.5
        elif rows_of[s] > rows_of[t]:
            start = (out_x[s][(s, t)], sb["y"] + sb["height"] + 3)
            end = (in_x[t][(s, t)], tb["y"] - 3)
            points = [start, end]
            at = 0.1
        else:
            start = (out_x[s][(s, t)], sb["y"] - 3)
            end = (in_x[t][(s, t)], tb["y"] + tb["height"] + 3)
            points = [start, end]
            at = 0.12
        if allowed:
            color, width, dashed = "#adb5bd", 1, n_static == 0
            label = f"{n_static}" + (f" +{n_lazy} lazy" if n_lazy else "") if (n_static + n_lazy >= 10 or sideways) else None
            label_color = "#495057"
        else:
            violations += 1
            violation_edges += n_static + n_lazy
            color, width, dashed = "#c92a2a", 2.2 if n_static else 1.6, n_static == 0
            label = f"{n_static}" + (f" +{n_lazy} lazy" if n_lazy else "") if n_static else f"{n_lazy} lazy"
            label_color = "#c92a2a"
        c.arrow(f"e-{s}-{t}", s, t, points, color, width, dashed=dashed, label=label, label_color=label_color,
                label_at=at, opacity=45 if allowed else 100, label_point=label_point)
    c.text("title", left, 28, ["HiSim import graph today, grouped as the proposed diamond groups them"], 24, 2, "#1e1e1e", bold_lines=1)
    c.text("subtitle", left, 62, [
        f"origin/main {SHA}, {DATE}. 356 modules under hisim/ (inputs excluded), measured by WORK_DIR/seams/import_graph.py (ast, every import statement, function-local ones counted as lazy).",
        "Grey arrows are allowed by the proposed map (downward, or sideways inside the contracts, the orchestration or one sibling column). Red arrows are the violations: a sibling importing",
        f"another sibling, anything below knowing a component class, an upward import. {violations} package edges carrying {violation_edges} import statements. Numbers: import statements (static, +lazy).",
        "Not drawn: the 76 static + 14 lazy imports and 24 importlib calls between modules of hisim.components, the 36 importlib calls in all, and the string import of hisim.economics inside postprocessing_main.",
    ], 12, 2, "#495057")
    return c


# ------------------------------------------------------------------------------------------------ proposed map
# The diamond: one bottom layer, three sibling columns, one orchestration layer, RenoVisor on top.
CONTRACT_BOXES = [
    ("p-config", "hisim.config", ["configuration base, presets, sizing laws, channels"], ["public: its __all__"]),
    ("p-leaves", "leaf modules", ["loadtypes, units, log, hydronics, utils, physics_constants (new, from components/configuration)"], ["public: the module"]),
    ("p-params", "run parameters", ["simulationparameters, postprocessingoptions, window_offset, simulation_day, hisim_commit"], ["public: SimulationParameters, PostProcessingOptions"]),
    ("p-records", "hisim.contracts (new): the typed records", ["the run record (the DTO: results, outputs, components, wiring, KPI entries, cost facts; plain data, serializable), KpiEntry and tags, KpiAddress, the cost facts of the new engine (ComponentCostFacts, CostRelevance, EnergyFlowFacts), the energy-port vocabulary"], ["from postprocessing_datatransfer, kpi_structure, kpi_address, economics.facts, energy_port"]),
    ("p-infra", "run infrastructure", ["write_guard, result_path_provider, calculation_scope, calculation_progress, caching"], ["public: the module / hisim.caching"]),
]
SIBLINGS = [
    ("p-components", "components", "#fff4e6", "hisim.components (+ the component model, subcomponents)", [
        "component model: component, dynamic_component, sim_repository, part_load, explicit_state_controller, fluid_loops",
        "hisim.components.<folder>: one folder per component, its __init__ the public API; no component imports another (interim allow-list)",
        "hisim.subcomponents: plain device parts",
        "answers the orchestrator once at the end of the run: outputs, metadata, its record, KPI entries, cost facts"],
     ["public: the kind base classes, Component I/O, hisim.components.<folder>"]),
    ("p-postprocessing", "postprocessing", "#f3f0ff", "hisim.postprocessing", [
        "reads only the run record and the contracts: KPIs, charts, energy balance, Sankey, exports",
        "no import of hisim.component, hisim.components or hisim.economics; no live object",
        "runs from a result directory alone (the Sankey CLI already does), tested with synthetic records"],
     ["public: PostProcessor.run(record), KpiFinder, the balance report, the figure"]),
    ("p-economics", "economics", "#e7f5ff", "hisim.economics", [
        "the lifecycle cost engine and its reports; reads the run record's cost facts, KPI entries and energy flows, plus hisim/cost_database",
        "no import of hisim.component, hisim.components or hisim.postprocessing; the only source of cost numbers after the cutover (hisim-legacy-cost-cutover-7300)"],
     ["public: build_evaluation_inputs(record), the evaluator entry, results, exports"]),
]
ORCHESTRATION_BOXES = [
    ("p-simulator", "hisim.simulator (+ component_wrapper, evaluation_order)", ["runs the components; at the end asks each component once and freezes the run record"], ["public: Simulator"]),
    ("p-energy-system", "hisim.energy_system", ["the declarative format, loader, wiring, assemblies, recording, executor"], ["public: run_energy_system, the model, errors, recording"]),
    ("p-rules", "hisim.setup_rules", ["engine and rules; LOAD, BUILD and AFTER_RUN, the last started by the orchestrator on the run record, not from inside postprocessing"], ["public: the registry, the subjects"]),
    ("p-cli", "hisim.cli (new package) + building_sizer_utils", ["cli, cli_*, hisim_main, hisim_with_profiler, project_code_overview_generator; system_setup_configuration"], ["public: the console scripts"]),
]


def proposed_map(repo: str) -> Canvas:
    c = Canvas()
    left, top, width_total = 30, 150, 1560
    inner_w = width_total - 60
    gap = 18

    def band_with_boxes(band_id: str, name: str, fill: str, boxes, y: float, widths=None) -> float:
        n = len(boxes)
        box_gap = 24
        if widths is None:
            widths = [(inner_w - (n - 1) * box_gap) / n] * n
        temp = Canvas()
        heights = [temp.box(b[0], 0, 0, w, "#1e1e1e", "#ffffff", b[1], b[2], b[3])["height"] for b, w in zip(boxes, widths)]
        band_h = max(heights) + 40 + 8
        c.band(band_id, name, left, y, width_total, band_h, fill)
        x = left + 30
        for (box_id, title, body, small), w, _h in zip(boxes, widths, heights):
            c.box(box_id, x, y + 32, w, "#1e1e1e", "#ffffff", title, body, small, min_h=max(heights), dashed="(new" in title)
            x += w + box_gap
        return y + band_h + gap

    # top to bottom: renovisor, orchestration, siblings, contracts
    y = top
    y = band_with_boxes("band-L3", "top: RenoVisor, imports everything below", "#ffe8e8",
                        [("p-renovisor", "hisim.renovisor", ["the translation layer; nothing below imports it (unchanged)"], ["public: python -m hisim.renovisor"])], y,
                        widths=[inner_w * 0.6])
    y = band_with_boxes("band-L2", "orchestration: owns the sequence: build and wire -> run the components -> freeze the run record -> AFTER_RUN rules -> postprocessing(record) -> economics(record) -> write", "#e6fcf5",
                        ORCHESTRATION_BOXES, y)
    # the sibling row: three columns, each a tall box
    n = len(SIBLINGS)
    box_gap = 24
    w = (inner_w - (n - 1) * box_gap) / n
    temp = Canvas()
    heights = [temp.box(s[0], 0, 0, w, "#1e1e1e", "#ffffff", s[3], s[4], s[5])["height"] for s in SIBLINGS]
    band_h = max(heights) + 40 + 8
    c.band("band-L1", "siblings: never import each other; they meet only through the contracts", left, y, width_total, band_h, "#fff9db")
    x = left + 30
    for (box_id, _name, fill, title, body, small), _h in zip(SIBLINGS, heights):
        c.box(box_id, x, y + 32, w, "#1e1e1e", fill, title, body, small, min_h=max(heights))
        x += w + box_gap
    y += band_h + gap
    y = band_with_boxes("band-L0", "contracts: plain values and typed records; imports nothing above", "#f1f3f5", CONTRACT_BOXES, y,
                        widths=[200, 250, 250, 450, 250])
    # the rules at the right margin
    rule_x = left + width_total + 40
    c.base("rule-line", "arrow", rule_x, top, 0, y - gap - top, strokeColor="#2b8a3e", strokeWidth=3,
           points=[[0, 0], [0, y - gap - top]], startBinding=None, endBinding=None, startArrowhead=None,
           endArrowhead="arrow", lastCommittedPoint=None, elbowed=False)
    c.text("rule-text", rule_x + 12, top + 40, [
        "the rules of the map:", "", "1. imports go down only:", "a layer imports the layers", "below it, never above.", "",
        "2. siblings never import", "each other: components,", "postprocessing and economics", "meet only through the", "contracts layer.", "",
        "3. the orchestration imports", "every sibling and sequences", "them; nothing else does.", "",
        "4. a sibling or the contracts", "never knows a component", "class; postprocessing and", "economics read the frozen", "run record only.", "",
        "5. across a package boundary", "only the public API (__all__)", "is imported.",
    ], 12, 2, "#2b8a3e")
    c.text("title", left, 28, ["HiSim proposed layer map: a diamond, not a stack"], 24, 2, "#1e1e1e", bold_lines=1)
    c.text("subtitle", left, 62, [
        "Proposal of the seams spec (roadmap/hisim_seams_spec.html), not an owner decision. A dashed box is a new or renamed package; every other box exists today.",
        "Components, postprocessing and economics are siblings over one contracts layer; the orchestration layer owns the sequence and hands the frozen run record down to the two consumers.",
        "Data directories (hisim/inputs, hisim/cost_database, hisim/subsidy_catalog) hold no code and are outside the map.",
    ], 12, 2, "#495057")
    return c


def screenshot(svg_path: str, png_path: str) -> None:
    from playwright.sync_api import sync_playwright  # pylint: disable=import-outside-toplevel

    with open(svg_path, encoding="utf-8") as handle:
        svg = handle.read()
    width = int(svg.split('width="')[1].split('"')[0])
    height = int(svg.split('height="')[1].split('"')[0])
    with sync_playwright() as p:
        browser = p.firefox.launch()
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.set_content(f'<html><body style="margin:0;background:#fff">{svg}</body></html>')
        page.screenshot(path=png_path, timeout=180_000, animations="disabled", caret="initial")
        browser.close()


def main() -> None:
    if len(sys.argv) == 4 and sys.argv[1] == "--screenshot":
        screenshot(sys.argv[2], sys.argv[3])
        return
    repo = sys.argv[1]
    current_map(repo).write("current_layer_map", repo)
    proposed_map(repo).write("proposed_layer_map", repo)


if __name__ == "__main__":
    main()
