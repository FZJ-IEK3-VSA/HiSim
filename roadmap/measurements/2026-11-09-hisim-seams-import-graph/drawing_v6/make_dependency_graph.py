#!/usr/bin/env python3
"""Drawing v6: the merged system_docs/module_graph.yaml drawn in drawing v5's layout, every difference to v5 in magenta.

Copied from ../drawing_v5/make_dependency_graph.py and changed so that the design comes from the YAML, not from
../design.py: the groups, the footers (the foundation each box may import) and the registries are generated from the
YAML's `groups`, `may_import` and `registries`; only the positions, the arrow routes and the box texts are layout. The
generator refuses a YAML edge that is neither an arrow nor in a footer, and an arrow that is not a YAML edge.

The differences to v5 are computed, not typed: the v5 generator is imported unchanged (its NODES, PROPOSED_EDGES and
the v5-modified design.ALLOWED), its edge set is diffed against the YAML's, and every box, footer and arrow whose text
or target differs from its v5 counterpart is drawn magenta. The numbered list in the legend is checked against that
diff (an unexplained difference fails the run).

Writes, beside this script:
  proposed_dependency_graph_v6.{excalidraw,svg,png}  the YAML as the design
  v5_marked.{svg,png}                                 drawing v5 with the same numbered markers
  side_by_side.png                                    v5_marked left, v6 right

Run with HiSim's local_python_env:  python make_dependency_graph.py [module_graph.yaml]
(default: ./module_graph.yaml, a copy of `git show origin/main:system_docs/module_graph.yaml`).

`python make_dependency_graph.py --decided [module_graph.yaml]` writes the decided drawing instead, for the spec and
roadmap/hisim_seams/: proposed_dependency_graph.{excalidraw,svg,png}, the same graph with no magenta, no numbered
markers and no differences legend; the two orange choice edges and the two blue choice notes of v5 are drawn as
decided (owner, 2026-11-25); the header says the yaml is approved. The registry table stays, over the full width.
"""
from __future__ import annotations

import html
import importlib.util
import json
import os
import subprocess
import sys
from typing import Dict, List, Optional, Set, Tuple

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
sys.path.insert(0, PARENT)
from make_layer_maps import LINE_HEIGHT, SVG_FONT, Canvas, text_width, wrap  # noqa: E402


def load_v5():
    """The v5 generator, imported unchanged from ../drawing_v5 (it also applies its two-module change to design)."""
    spec = importlib.util.spec_from_file_location("v5gen", os.path.join(PARENT, "drawing_v5", "make_dependency_graph.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


V5 = load_v5()
DECIDED = "--decided" in sys.argv
_ARGS = [a for a in sys.argv[1:] if a != "--decided"]
YAML_PATH = _ARGS[0] if _ARGS else os.path.join(HERE, "module_graph.yaml")
with open(YAML_PATH, encoding="utf-8") as _handle:
    GRAPH = yaml.safe_load(_handle)
GROUPS: Dict[str, dict] = GRAPH["groups"]
REGISTRIES: Dict[str, dict] = GRAPH["registries"]
SOURCE = "origin/main 5c275925e (module_graph.yaml last changed in 48eee86f2, 2026-11-19)"
DATE = "2026-11-25"
MAGENTA = "#d6008f"
MAGENTA_FILL = "#fde8f6"
PLAYWRIGHT_PYTHON = V5.PLAYWRIGHT_PYTHON
Y_OFF, W = V5.Y_OFF, V5.W

# the groups every box may import without an arrow, in footer order; physics_constants is stated once, in the header
FOUNDATION_GROUPS = ["leaves", "config", "parameters", "infrastructure", "contracts"]
DISPLAY = {"component_model": "component model", "shared_code": "shared code", "physics_constants": "physics_constants"}

# ------------------------------------------------------------------------------------------------ the boxes (layout)
# v6 nodes: v5's nodes with the three config faces replaced by one config box and a new physics_constants box in the
# identity face's place. Footers are generated from the YAML (None here).
NODES: Dict[str, Tuple[float, float, float, str, List[str], str, bool]] = {}
for _node, (_x, _y, _w, _title, _body, _footer, _fill, _dashed) in V5.NODES.items():
    if _node in V5.CONFIG_FACES:
        continue
    NODES[_node] = (_x, _y, _w, _title, list(_body), _fill, _dashed)
NODES["leaves"] = (40, 1090, 190, "leaves", ["loadtypes, units, log, utils, hydronics"], "#ffffff", False)
NODES["physics_constants"] = (250, 1090, 170, "physics_constants (new)",
                              ["PhysicsConfig moves here from the configuration module of components; empty today"],
                              "#ffffff", True)
NODES["config"] = (440, 1090, 460, "config (one group: hisim.config)", [
    "identity: ComponentID, AddressStep, NameSyntax; declaration API: ConfigBase, DisplayConfig, @preset, @constructor, "
    "sized_field, sizing laws, channels, FactContribution; construction API: presets_of, constructors_of, ConfigBuilder, "
    "replace_config, sizing resolution, introspection, report. The yaml does not tell the three apart."], "#ffffff", False)
NODES["shared_code"] = (1530, 870, 240, "shared code (new: hisim.components.shared)", list(V5.NODES["shared_code"][4]), "#fff4e6", True)
FOUNDATION_NODES = {"leaves", "physics_constants", "config", "parameters", "infrastructure", "contracts"}
NOT_GROUPS = {"callers", "results", "data"}  # boxes that are not module groups
FOOTER_SUFFIX = {"contracts": "; built by the simulator"}

# v6 arrows: v5's arrows with the face targets replaced by config, plus the registry load config -> components
FACE_TO_GROUP = {face: "config" for face in V5.CONFIG_FACES}
EDGES = []
for _edge in V5.PROPOSED_EDGES:
    _s, _t = FACE_TO_GROUP.get(_edge[0], _edge[0]), FACE_TO_GROUP.get(_edge[1], _edge[1])
    EDGES.append((_s, _t) + tuple(_edge[2:]))

STYLE = dict(V5.STYLE)
STYLE["load"] = (MAGENTA, 1.6, "dotted")
STYLE["load_decided"] = ("#495057", 1.6, "dotted")

# the owner's decisions of 2026-11-25 on the two orange choice edges: (label, style) per (source, target)
DECIDED_EDGES = {
    ("renovisor", "postprocessing"): ("KpiFinder, balance-report reader over the result directory (decided 2026-11-25)", "seam"),
    ("setup_rules", "postprocessing"): ("EnergyBalanceReport for the AFTER_RUN rules (decided 2026-11-25)", "dep"),
}
# the notes of the decided drawing: v5's three red conflict notes (the third now names its bead), the two blue choice notes decided
DECIDED_NOTES = [
    V5.NOTES[0],
    V5.NOTES[1],
    ("note-classes", 40, 990, 240, "red", [
        "Stays red: ~50 class imports between components (Weather 11, Building 7, HeatingCurveController 4, ...) for default connections "
        "and data reads, + 24 importlib calls. They go with hisim-default-connection-names-497c (partner named by string, decided 2026-11-25).",
    ]),
    ("note-dto", 1220, 700, 240, "green", [
        "Decided 2026-11-25: two records, PostProcessingInput and EconomicsInput, both defined in contracts; the simulator freezes both at the end "
        "of the run and calls post-processing and economics itself.",
    ]),
    ("note-renovisor", 1600, 735, 200, "green", [
        "Decided 2026-11-25: RenoVisor reads the run's KPIs and energy balance through postprocessing's readers (KpiFinder, the balance-report "
        "reader). It runs through energy_system, not the simulator.",
    ]),
]


def draw_notes_decided(c: Canvas, notes) -> None:
    """V5.draw_notes plus a green (decided) colour."""
    colours = {"red": ("#c92a2a", "#fff5f5"), "blue": ("#1971c2", "#e7f5ff"), "green": ("#2b8a3e", "#ebfbee")}
    for note_id, x, y, w, color, lines in notes:
        stroke, fill = colours[color]
        wrapped = wrap(lines, w - 16, 10, 2)
        h = len(wrapped) * 10 * 1.15 + 12
        c.base(note_id, "rectangle", x, y + Y_OFF, w, h, strokeColor=stroke, backgroundColor=fill, strokeStyle="dashed", strokeWidth=1, roundness={"type": 3})
        c.text(f"{note_id}-text", x + 8, y + Y_OFF + 6, wrapped, 10, 2, stroke)


# ------------------------------------------------------------------------------------------------ the diff against v5
def v5_design_edges() -> Set[Tuple[str, str]]:
    """The edge set of v5's design: design.ALLOWED as the v5 generator modified it (subcomponents, shared_code)."""
    return {(s, t) for s, targets in V5.design.ALLOWED.items() for t in targets}


def yaml_edges() -> Set[Tuple[str, str]]:
    return {(s, t) for s, group in GROUPS.items() for t in group["may_import"]}


def v5_drawn_edges() -> Set[Tuple[str, str]]:
    """What drawing v5 shows as allowed: its non-flow arrows (faces read as config) plus the groups its footers list."""
    drawn = set()
    for edge in V5.PROPOSED_EDGES:
        if edge[3] != "flow":
            drawn.add((FACE_TO_GROUP.get(edge[0], edge[0]), FACE_TO_GROUP.get(edge[1], edge[1])))
    for node, spec in V5.NODES.items():
        for line in spec[5]:
            head = line.split(";")[0]
            if not (head.startswith("+ ") or head.startswith("-> ")):
                continue
            plain = "".join(part.split(")")[-1] for part in head.lstrip("+-> ").split("("))
            for token in plain.split(","):
                if token.strip() in FOUNDATION_GROUPS:
                    drawn.add((FACE_TO_GROUP.get(node, node), token.strip()))
    return {(s, t) for s, t in drawn if s != t and s not in NOT_GROUPS and t not in NOT_GROUPS}


def fold_physics(edges: Set[Tuple[str, str]]) -> Set[Tuple[str, str]]:
    """The YAML's edges as v5 would draw them: physics_constants is a module inside leaves."""
    return {(s, "leaves" if t == "physics_constants" else t) for s, t in edges if s != "physics_constants"}


def report_diff() -> Dict[str, object]:
    """Diff the YAML against v5's design and against what v5 draws; returns the findings, printed by main."""
    ymls, v5d, v5s = yaml_edges(), v5_design_edges(), v5_drawn_edges()
    physics = {(s, t) for s, t in ymls if t == "physics_constants"}
    result = {
        "groups only in the yaml": sorted(set(GROUPS) - set(V5.design.ALLOWED)),
        "groups only in v5": sorted(set(V5.design.ALLOWED) - set(GROUPS)),
        "yaml edges to physics_constants": len(physics),
        "groups that may not import physics_constants": sorted(g for g in GROUPS if ("physics_constants" not in GROUPS[g]["may_import"])),
        "yaml-only edges (physics_constants folded into leaves) vs v5 design": sorted(fold_physics(ymls) - v5d),
        "v5-design-only edges": sorted(v5d - fold_physics(ymls)),
        "yaml edges v5 does not draw (no arrow, no footer)": sorted(fold_physics(ymls) - v5s),
        "edges v5 draws that the yaml lacks": sorted(v5s - fold_physics(ymls)),
        "v5 registries (design.REGISTRIES)": sorted(V5.design.REGISTRIES),
        "yaml registries": {module: (group_of(module), spec["may_load"]) for module, spec in REGISTRIES.items()},
    }
    return result


def group_of(module: str) -> str:
    """The YAML's rule: the group of the longest module prefix."""
    best: Optional[Tuple[str, str]] = None
    for group, spec in GROUPS.items():
        for root in spec["modules"]:
            if (module == root or module.startswith(root + ".")) and (best is None or len(root) > len(best[1])):
                best = (group, root)
    if best is None:
        raise KeyError(module)
    return best[0]


V5_REGISTRY_MODULES = {"hisim.energy_system.classes": ("energy_system", "components"), "hisim.setup_rules.registry": ("setup_rules", "setup_rules"),
                       "hisim.cli": ("cli", "components")}

# ------------------------------------------------------------------------------------------------ numbered differences
DIFFERENCES = [
    (1, "physics_constants is a group of its own (hisim.physics_constants, empty until PhysicsConfig moves); every group but leaves may "
        "import it. v5: a module inside the leaves box."),
    (2, "8 registries (modules allowed to load by a name known at run time) instead of 3, listed per module. New: config.base "
        "(loads components by MAIN_CLASS: a load from config up to components, no import edge), hisim_main, energy_system.schema_classes, "
        "energy_system.recording.probes, components.weather (lazy facade)."),
    (3, "config is one group: the identity, declaration and construction faces are gone, each importer has one edge to config, and "
        "every footer that said 'config (identity)' or '(declaration, identity)' now allows all of config."),
    (4, "Allowed, but neither an arrow nor in a footer in v5: cli -> simulator, component model, economics; renovisor -> component model. "
        "design.py allowed them too, so only the v5 picture missed them."),
    (5, "Label only: shared code is named hisim.components.shared (v5: 'name open'; owner decision of 2026-11-25)."),
]


# ------------------------------------------------------------------------------------------------ canvas with markers
class MarkedCanvas(Canvas):
    """Canvas plus ellipses (the numbered markers) and dotted lines in the SVG writer."""

    def marker(self, number: int, cx: float, cy: float, key: str) -> None:
        r = 10
        self.base(f"marker-{number}-{key}", "ellipse", cx - r, cy - r, 2 * r, 2 * r, strokeColor=MAGENTA, backgroundColor=MAGENTA, strokeWidth=1)
        label = str(number)
        tw = text_width(label, 13, 2)
        element = self.text(f"marker-{number}-{key}-num", cx - tw / 2, cy - 13 * LINE_HEIGHT[2] / 2, [label], 13, 2, "#ffffff")
        element["_bold"] = 1

    def svg(self) -> str:  # noqa: C901 - the v5 writer plus ellipses and dotted strokes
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
        dashes = {"dashed": ' stroke-dasharray="7 5"', "dotted": ' stroke-dasharray="2 4"'}

        def key(e):
            if e["type"] == "rectangle" and e["id"].startswith("band"):
                return -1
            if e["type"] == "rectangle" and e["id"].endswith("-lbg"):
                return 1.5
            if e["type"] == "ellipse":
                return 3
            if e["type"] == "text" and e["id"].startswith("marker-"):
                return 4
            return {"rectangle": 0, "arrow": 1, "line": 1, "text": 2}[e["type"]]
        for e in sorted(self.elements, key=key):
            dash = dashes.get(e["strokeStyle"], "")
            if e["type"] == "rectangle":
                radius = 6 if e["roundness"] else 0
                opacity = f' fill-opacity="{e["opacity"] / 100}"' if e["opacity"] < 100 else ""
                out.append(f'<rect x="{e["x"]}" y="{e["y"]}" width="{e["width"]}" height="{e["height"]}" rx="{radius}" '
                           f'fill="{e["backgroundColor"]}" stroke="{e["strokeColor"]}" stroke-width="{e["strokeWidth"]}"{dash}{opacity}/>')
            elif e["type"] == "ellipse":
                out.append(f'<ellipse cx="{e["x"] + e["width"] / 2}" cy="{e["y"] + e["height"] / 2}" rx="{e["width"] / 2}" ry="{e["height"] / 2}" '
                           f'fill="{e["backgroundColor"]}" stroke="#ffffff" stroke-width="1.5"/>')
            elif e["type"] in ("arrow", "line"):
                pts = " ".join(f'{e["x"] + px:.1f},{e["y"] + py:.1f}' for px, py in e["points"])
                marker = f' marker-end="url(#head{colors.index(e["strokeColor"])})"' if e["type"] == "arrow" else ""
                op = f' stroke-opacity="{e["opacity"] / 100}"' if e["opacity"] < 100 else ""
                out.append(f'<polyline points="{pts}" fill="none" stroke="{e["strokeColor"]}" stroke-width="{e["strokeWidth"]}"{dash}{marker}{op}/>')
            elif e["type"] == "text":
                size, family = e["fontSize"], e["fontFamily"]
                lh = size * LINE_HEIGHT[family]
                for i, line in enumerate(e["text"].split("\n")):
                    baseline = e["y"] + i * lh + (lh - size) / 2 + size * 0.8
                    x, anchor = (e["x"] + e["width"] / 2, "middle") if e["textAlign"] == "center" else (e["x"], "start")
                    weight = ' font-weight="bold"' if i < e.get("_bold", 0) else ""
                    out.append(f'<text x="{x:.1f}" y="{baseline:.1f}" font-family="{SVG_FONT[family]}" font-size="{size}" '
                               f'fill="{e["strokeColor"]}" text-anchor="{anchor}"{weight}>{html.escape(line)}</text>')
        out.append("</svg>")
        return "\n".join(out)


def box_with_extra(c: Canvas, node: str, x: float, y: float, w: float, fill: str, title: str, body: List[str], footer: List[str],
                   footer_color: str, extra: List[str], min_h: float, dashed: bool, stroke: str, stroke_width: float) -> dict:
    """Canvas.box, plus the footer's colour and a magenta extra block under the footer (difference 4)."""
    rect = c.box(node, x, y, w, stroke, fill, title, body, footer, min_h=0, dashed=dashed)
    rect["strokeWidth"] = stroke_width
    if footer and footer_color != "#343a40":
        c.by_id[f"{node}-small"]["strokeColor"] = footer_color
    bottom = (c.by_id[f"{node}-small"]["y"] + c.by_id[f"{node}-small"]["height"]) if footer else (c.by_id[f"{node}-label"]["y"] + c.by_id[f"{node}-label"]["height"])
    if extra:
        lines = wrap(extra, w - 20, 10, 3)
        lw = max(text_width(line, 10, 3) for line in lines)
        t = c.text(f"{node}-extra", x + (w - lw) / 2, bottom + 3, lines, 10, 3, MAGENTA, align="center", groups=[f"g-{node}"])
        bottom = t["y"] + t["height"]
    rect["height"] = round(max(min_h, bottom - y + 8), 2)
    return rect


# ------------------------------------------------------------------------------------------------ v6
def footer_for(node: str) -> Tuple[List[str], List[str]]:
    """The footer (foundation groups the box may import) and the extra line (allowed groups with no arrow), from the YAML."""
    if node == "physics_constants":
        return ["imports nothing; needed by every group but leaves"], []
    may = GROUPS[node]["may_import"]
    foundation = [DISPLAY.get(g, g) for g in FOUNDATION_GROUPS if g in may]
    arrows = {(s, t) for s, t, *_ in EDGES}
    no_arrow = [DISPLAY.get(g, g) for g in may if g not in FOUNDATION_GROUPS and g != "physics_constants" and (node, g) not in arrows]
    extra = [f"also may import, no arrow: {', '.join(no_arrow)}"] if no_arrow else []
    if node in FOUNDATION_NODES:
        if node == "config":
            needed = [DISPLAY.get(g, g) for g, spec in GROUPS.items() if "config" in spec["may_import"]]
            return [f"-> {', '.join(foundation)}; needed by {', '.join(needed)}"], extra
        head = f"-> {', '.join(foundation)}" if foundation else "imports nothing"
        return [head + FOOTER_SUFFIX.get(node, "")], extra
    return ([f"+ {', '.join(foundation)}"] if foundation else []), extra


def check_coverage() -> None:
    """Every YAML edge is an arrow or in a footer; every import arrow is a YAML edge; every group has a box."""
    missing = set(GROUPS) - set(NODES)
    assert not missing, f"groups without a box: {missing}"
    covered = set()
    for s, t, _label, style, *_ in EDGES:
        if style in ("flow", "load"):
            continue
        assert t in GROUPS[s]["may_import"], f"arrow {s} -> {t} is not a yaml edge"
        covered.add((s, t))
    for node in GROUPS:
        for t in GROUPS[node]["may_import"]:
            if t in FOUNDATION_GROUPS or t == "physics_constants":
                covered.add((node, t))  # footer or header
    extra = {(n, t) for n in GROUPS for t in GROUPS[n]["may_import"]} - covered
    for s, t in extra:
        assert t not in FOUNDATION_GROUPS
    # the leftovers go into the magenta extra line; they must be exactly v5's undrawn edges (difference 4)
    assert fold_physics(extra) == set(report_diff()["yaml edges v5 does not draw (no arrow, no footer)"]), extra


def v6_registry_load_edge(c: Canvas):
    """config -> components, dotted magenta: the config.base registry loads a component class by MAIN_CLASS."""
    comp = c.by_id["components"]
    bottom = comp["y"] + comp["height"] - Y_OFF
    return ("config", "components", "registry: load by MAIN_CLASS", "load", [(880, 1087), (880, bottom + 3)], "vright")


def registry_band(c: MarkedCanvas, top: float) -> None:
    """The decided drawing's bottom band: the registries table alone, over the full width, nothing magenta."""
    rx, rw = 40, 1760
    c.base("band-reg-decided", "rectangle", rx, top, rw, 10, strokeColor="#495057", backgroundColor="#ffffff", strokeWidth=1.2, roundness={"type": 3})
    c.text("reg-title-decided", rx + 12, top + 8, ["Registries (yaml `registries`): modules that may load by a name known at run time, and the groups they may load"],
           12, 2, "#1e1e1e", bold_lines=1)
    y = top + 30
    for i, (module, spec) in enumerate(REGISTRIES.items()):
        loads = ", ".join(spec["may_load"]) if spec["may_load"] else "own group only"
        wrapped = wrap([f"{module[len('hisim.'):]} [{group_of(module)}] -> {loads}: {spec['reason']}"], rw - 40, 10, 3)
        c.text(f"reg-{i}-decided", rx + 16, y, wrapped, 10, 3, "#1e1e1e")
        y += len(wrapped) * 10 * LINE_HEIGHT[3] + 5
    c.by_id["band-reg-decided"]["height"] = y - top + 4


def bottom_band(c: MarkedCanvas, top: float, version: str) -> None:
    """The differences legend (left) and the registries table (right) under the foundation row."""
    # differences
    x, w = 40, 960
    lines_y = top + 30
    c.base(f"band-diffs-{version}", "rectangle", x, top, w, 10, strokeColor=MAGENTA, backgroundColor="#ffffff", strokeWidth=1.5, roundness={"type": 3})
    title = "Differences to drawing v5 (magenta; checked mechanically against the yaml)" if version == "v6" else \
        "What changes in v6 (the merged module_graph.yaml); magenta / dashed magenta here = changes"
    c.text(f"diffs-title-{version}", x + 12, top + 8, [title], 13, 2, MAGENTA, bold_lines=1)
    y = lines_y
    for number, text in DIFFERENCES:
        wrapped = wrap([text], w - 60, 12, 2)
        c.marker(number, x + 24, y + 8, f"legend-{version}")
        c.text(f"diffs-{number}-{version}", x + 42, y, wrapped, 12, 2, "#1e1e1e")
        y += len(wrapped) * 12 * LINE_HEIGHT[2] + 8
    c.by_id[f"band-diffs-{version}"]["height"] = y - top + 4
    # registries
    rx, rw = 1020, 780
    c.base(f"band-reg-{version}", "rectangle", rx, top, rw, 10, strokeColor="#495057", backgroundColor="#ffffff", strokeWidth=1.2, roundness={"type": 3})
    if version == "v6":
        rtitle = "Registries (yaml `registries`): modules that may load by a run-time name, and the groups they may load"
        rows = []
        for module, spec in REGISTRIES.items():
            new = module not in V5_REGISTRY_MODULES
            loads = ", ".join(spec["may_load"]) if spec["may_load"] else "own group only"
            rows.append((f"{module[len('hisim.'):]} [{group_of(module)}] -> {loads}: {spec['reason']}", MAGENTA if new else "#1e1e1e", new))
    else:
        rtitle = "Registries in v5 (design.REGISTRIES; v5 draws none of them): group -> group it may load by name"
        rows = [(f"{s} -> {t}: {reason}", "#1e1e1e", False) for (s, t), reason in V5.design.REGISTRIES.items()]
        rows.append(("v6 lists them per module and adds config.base, hisim_main, energy_system.schema_classes, energy_system.recording.probes, "
                     "components.weather", MAGENTA, True))
    c.text(f"reg-title-{version}", rx + 12, top + 8, [rtitle], 12, 2, "#1e1e1e", bold_lines=1)
    y = top + 30
    for i, (text, color, new) in enumerate(rows):
        wrapped = wrap([text], rw - 50, 10, 3)
        if new:
            c.marker(2, rx + 18, y + 6, f"reg-{version}-{i}")
        c.text(f"reg-{i}-{version}", rx + 32, y, wrapped, 10, 3, color)
        y += len(wrapped) * 10 * LINE_HEIGHT[3] + 5
    c.by_id[f"band-reg-{version}"]["height"] = y - top + 4
    # equalise the two boxes
    h = max(c.by_id[f"band-diffs-{version}"]["height"], c.by_id[f"band-reg-{version}"]["height"])
    c.by_id[f"band-diffs-{version}"]["height"] = h
    c.by_id[f"band-reg-{version}"]["height"] = h


def band_top(c: Canvas) -> float:
    return max(c.by_id[n]["y"] + c.by_id[n]["height"] for n in c.by_id if c.by_id[n]["type"] == "rectangle" and not n.startswith("band")
               and not n.endswith("-lbg") and not n.startswith("legend") and not n.startswith("note")) + 22


def proposed_v6() -> MarkedCanvas:
    check_coverage()
    c = MarkedCanvas()
    changed_boxes, changed_footers = [], []
    for node, (x, y, w, title, body, fill, dashed) in NODES.items():
        footer, extra = footer_for(node) if node not in NOT_GROUPS else (list(V5.NODES[node][5]), [])
        old = V5.NODES.get(node)
        box_changed = old is None or old[3] != title or list(old[4]) != body
        footer_changed = old is not None and list(old[5]) != footer
        if box_changed:
            changed_boxes.append(node)
        if footer_changed:
            changed_footers.append(node)
        if DECIDED:
            box_changed = footer_changed = False
        box_with_extra(c, node, x, y + Y_OFF, w, MAGENTA_FILL if old is None and not DECIDED else fill, title, body, footer,
                       MAGENTA if footer_changed else "#343a40", extra,
                       min_h=110 if node not in FOUNDATION_NODES else 90, dashed=dashed,
                       stroke=MAGENTA if box_changed else "#1e1e1e", stroke_width=2.6 if box_changed else 1.5)
        if DECIDED and extra:
            c.by_id[f"{node}-extra"]["strokeColor"] = "#343a40"
    edges = list(EDGES) + [v6_registry_load_edge(c)]
    changed_edges = []
    for i, edge in enumerate(edges):
        s, t, label, style, route = edge[:5]
        old = V5.PROPOSED_EDGES[i] if i < len(V5.PROPOSED_EDGES) else None
        changed = old is None or (old[0], old[1]) != (s, t)
        if changed:
            changed_edges.append((s, t))
        if DECIDED:
            changed = False
            if style == "load":
                style = "load_decided"
            if (s, t) in DECIDED_EDGES:
                label, style = DECIDED_EDGES[(s, t)]
            assert style != "choice", (s, t)
        color, width, dashed = STYLE[style]
        draw_edge_v6(c, f"p{i}-{s}-{t}", s, t, label, MAGENTA if changed else color, width * (1.3 if changed and style != "load" else 1.0),
                     dashed, route, edge[5] if len(edge) > 5 else "right")
    if DECIDED:
        draw_notes_decided(c, DECIDED_NOTES)
        V5.header(c, "HiSim module dependencies v6: system_docs/module_graph.yaml, approved by the owner on 2026-11-25", [
            f"{SOURCE}; generated from the yaml's groups, may_import and registries. Approved by the owner on 2026-11-25 (seams spec, "
            "roadmap/hisim_seams_spec.html); the decisions of that day are drawn as decided.",
            "Blue: a seam, labelled with the interface that crosses it. Grey: an allowed import. Green dashed: data or a call, not an import. "
            "Grey dotted: a load by name in a registry.",
            "Every box's footer lists the foundation groups it may import (generated from may_import); those arrows are not drawn, except config's. "
            "Every group but leaves may also import physics_constants.",
            "Pipeline: YAML -> energy_system builds the system -> simulator runs it -> PostProcessingInput and EconomicsInput -> postprocessing and economics write the result directory.",
        ])
        legend_decided(c)
        registry_band(c, band_top(c))
        print("decided drawing: no magenta, no markers;", len(edges), "edges")
        return c
    V5.draw_notes(c, V5.NOTES)
    V5.header(c, "HiSim module dependencies v6: system_docs/module_graph.yaml as merged, drawn in v5's layout", [
        f"{SOURCE}; generated from the yaml's groups, may_import and registries. Magenta: differs from drawing v5; the numbers refer to the list at the bottom. "
        "The yaml's status: a first draft, not yet approved.",
        "Blue: a seam, labelled with the interface that crosses it. Grey: an allowed import. Green dashed: data or a call, not an import. Orange dashed: a design choice "
        "(kept from v5; the yaml has no choices). Magenta dotted: a load by name in a registry.",
        "Every box's footer lists the foundation groups it may import (generated from may_import); those arrows are not drawn, except config's. "
        "Every group but leaves may also import physics_constants (1).",
        "Pipeline: YAML -> energy_system builds the system -> simulator runs it -> PostProcessingInput and EconomicsInput -> postprocessing and economics write the result directory.",
    ])
    legend_v6(c)
    place_markers_v6(c)
    bottom_band(c, band_top(c), "v6")
    print("v6 changed boxes:", changed_boxes, "footers:", changed_footers, "edges:", changed_edges)
    return c


def draw_edge_v6(c: Canvas, edge_id: str, s: str, t: str, label: str, color: str, width: float, dashed, route, label_side: str) -> None:
    if route is None:
        points = [V5.box_edge_point(c, s, V5.center(c, t)), V5.box_edge_point(c, t, V5.center(c, s))]
    else:
        route = [(x, y + Y_OFF) for x, y in route]
        points = [V5.box_edge_point(c, s, route[0])] + list(route)
    label_point = V5.label_point_for(points, label, label_side) if label else None
    element = c.arrow(edge_id, s, t, points, color, width, dashed=bool(dashed), label=label or None, label_color=color, label_point=label_point)
    if dashed == "dotted":
        element["strokeStyle"] = "dotted"


def legend_v6(c: Canvas) -> None:
    entries = [("seam", "seam (interface on the edge)"), ("dep", "allowed import"), ("flow", "data / call, not an import"),
               ("choice", "design choice (from v5)"), ("load", "load by name (registry)")]
    x, y = 1560, 20
    for i, (style, label) in enumerate(entries):
        color, width, dashed = STYLE[style]
        yy = y + i * 20
        c.base(f"legend-{style}", "line", x, yy + 8, 40, 0, strokeColor=color, strokeStyle="dotted" if dashed == "dotted" else ("dashed" if dashed else "solid"),
               strokeWidth=width, points=[[0, 0], [40, 0]], startBinding=None, endBinding=None, startArrowhead=None, endArrowhead=None, lastCommittedPoint=None)
        c.text(f"legend-{style}-text", x + 50, yy, [label], 12, 2, "#1e1e1e")
    yy = y + len(entries) * 20
    c.base("legend-magenta", "rectangle", x + 8, yy + 2, 24, 12, strokeColor=MAGENTA, backgroundColor=MAGENTA_FILL, strokeWidth=2.6)
    c.text("legend-magenta-text", x + 50, yy, ["differs from drawing v5 (numbered)"], 12, 2, MAGENTA)


def legend_decided(c: Canvas) -> None:
    """The decided drawing's legend: no choice entry, no magenta entry."""
    entries = [("seam", "seam (interface on the edge)"), ("dep", "allowed import"), ("flow", "data / call, not an import"),
               ("load_decided", "load by name (registry)")]
    x, y = 1560, 20
    for i, (style, label) in enumerate(entries):
        color, width, dashed = STYLE[style]
        yy = y + i * 20
        c.base(f"legend-{style}", "line", x, yy + 8, 40, 0, strokeColor=color, strokeStyle="dotted" if dashed == "dotted" else ("dashed" if dashed else "solid"),
               strokeWidth=width, points=[[0, 0], [40, 0]], startBinding=None, endBinding=None, startArrowhead=None, endArrowhead=None, lastCommittedPoint=None)
        c.text(f"legend-{style}-text", x + 50, yy, [label], 12, 2, "#1e1e1e")


def corner(c: Canvas, node: str, where: str, dx: float = 0, dy: float = 0) -> Tuple[float, float]:
    b = c.by_id[node]
    x = b["x"] + (b["width"] if "r" in where else 0)
    y = b["y"] + (b["height"] if "b" in where else 0)
    return x + dx, y + dy


def place_markers_v6(c: MarkedCanvas) -> None:
    c.marker(1, *corner(c, "physics_constants", "tl", 2, -2), key="v6-physics")
    c.marker(1, *corner(c, "leaves", "tl", 2, -2), key="v6-leaves")
    c.marker(3, *corner(c, "config", "bl", 2, 2), key="v6-config")
    c.marker(2, *corner(c, "config", "tr", -2, -2), key="v6-config-reg")
    c.marker(2, *corner(c, "energy_system", "tr", -2, -2), key="v6-es")
    c.marker(2, *corner(c, "cli", "tr", -2, -2), key="v6-cli")
    c.marker(2, *corner(c, "components", "tl", 2, -2), key="v6-components")
    # difference 4 sits on the magenta extra lines of cli and renovisor
    for node in ("cli", "renovisor"):
        e = c.by_id[f"{node}-extra"]
        c.marker(4, e["x"] - 14, e["y"] + e["height"] / 2, key=f"v6-{node}")
    c.marker(3, 300, 960, key="v6-faces-edges")
    c.marker(5, *corner(c, "shared_code", "tr", -2, -2), key="v6-shared")
    c.marker(3, *corner(c, "contracts", "tl", 2, -2), key="v6-contracts")


# ------------------------------------------------------------------------------------------------ v5 marked
def v5_marked() -> MarkedCanvas:
    """Drawing v5 as its generator draws it, then the changes marked: magenta dashed outlines and recoloured edges."""
    base = V5.proposed()
    c = MarkedCanvas()
    c.elements, c.by_id = base.elements, base.by_id
    for node in ("leaves", "config_identity", "config_declaration", "config_construction", "shared_code"):
        c.by_id[node]["strokeColor"] = MAGENTA
        c.by_id[node]["strokeStyle"] = "dashed"
        c.by_id[node]["strokeWidth"] = 2.4
    for e in c.elements:
        if e["type"] == "arrow" and e["endBinding"] and e["endBinding"]["elementId"] in V5.CONFIG_FACES:
            e["strokeColor"], e["strokeStyle"], e["strokeWidth"] = MAGENTA, "dashed", 1.8
            if e["id"] + "-label" in c.by_id:
                c.by_id[e["id"] + "-label"]["strokeColor"] = MAGENTA
    for node, spec in V5.NODES.items():
        if any("config (" in line for line in spec[5]):
            c.by_id[f"{node}-small"]["strokeColor"] = MAGENTA
    c.marker(1, *corner(c, "leaves", "tl", 2, -2), key="v5-leaves")
    c.marker(3, *corner(c, "config_identity", "bl", 2, 2), key="v5-identity")
    c.marker(3, *corner(c, "config_declaration", "bl", 2, 2), key="v5-declaration")
    c.marker(3, *corner(c, "config_construction", "bl", 2, 2), key="v5-construction")
    c.marker(2, *corner(c, "config_declaration", "br", -2, 2), key="v5-config-reg")
    c.marker(2, *corner(c, "energy_system", "tr", -2, -2), key="v5-es")
    c.marker(2, *corner(c, "cli", "tr", -2, -2), key="v5-cli")
    c.marker(2, *corner(c, "components", "tl", 2, -2), key="v5-components")
    c.marker(3, 300, 960, key="v5-faces-edges")
    c.marker(3, *corner(c, "contracts", "tl", 2, -2), key="v5-contracts")
    c.marker(5, *corner(c, "shared_code", "tr", -2, -2), key="v5-shared")
    for node in ("cli", "renovisor"):
        s = c.by_id[f"{node}-small"]
        c.marker(4, s["x"] - 16, s["y"] + 7, key=f"v5-{node}")
    bottom_band(c, band_top(c), "v5")
    return c


# ------------------------------------------------------------------------------------------------ output
def write(c: Canvas, stem: str, excalidraw: bool) -> str:
    problems = c.overlaps()
    for p in problems:
        print(f"LAYOUT [{stem}]:", p)
    svg = c.svg()
    if excalidraw:
        elements = [dict(e) for e in c.elements]
        for e in elements:
            e.pop("_bold", None)
        doc = {"type": "excalidraw", "version": 2, "source": "https://excalidraw.com", "elements": elements,
               "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None}, "files": {}}
        with open(os.path.join(HERE, f"{stem}.excalidraw"), "w", encoding="utf-8") as h:
            json.dump(doc, h, indent=1)
    svg_path = os.path.join(HERE, f"{stem}.svg")
    with open(svg_path, "w", encoding="utf-8") as h:
        h.write(svg)
    png_path = os.path.join(HERE, f"{stem}.png")
    subprocess.run([PLAYWRIGHT_PYTHON, os.path.join(PARENT, "make_layer_maps.py"), "--screenshot", svg_path, png_path], check=True)
    print(f"wrote {stem}: {len(c.elements)} elements, {len(problems)} layout problems")
    return png_path


def side_by_side(left: str, right: str) -> None:
    from PIL import Image, ImageDraw, ImageFont  # pylint: disable=import-outside-toplevel

    a, b = Image.open(left).convert("RGB"), Image.open(right).convert("RGB")
    gap, head = 40, 50
    out = Image.new("RGB", (a.width + gap + b.width, max(a.height, b.height) + head), "#ffffff")
    out.paste(a, (0, head))
    out.paste(b, (a.width + gap, head))
    draw = ImageDraw.Draw(out)
    font = ImageFont.truetype("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", 28)
    draw.text((40, 10), "OLD: drawing v5 (2026-11-10), changes marked", fill=MAGENTA, font=font)
    draw.text((a.width + gap + 40, 10), "NEW: drawing v6 = system_docs/module_graph.yaml (origin/main, 2026-11-25)", fill=MAGENTA, font=font)
    draw.line([(a.width + gap / 2, 0), (a.width + gap / 2, out.height)], fill="#868e96", width=3)
    out.save(os.path.join(HERE, "side_by_side.png"))
    print("wrote side_by_side.png", out.size)


if __name__ == "__main__":
    for key, value in report_diff().items():
        print(f"DIFF {key}: {value}")
    if DECIDED:
        write(proposed_v6(), "proposed_dependency_graph", excalidraw=True)
        sys.exit(0)
    v6_png = write(proposed_v6(), "proposed_dependency_graph_v6", excalidraw=True)
    v5_png = write(v5_marked(), "v5_marked", excalidraw=False)
    side_by_side(v5_png, v6_png)
