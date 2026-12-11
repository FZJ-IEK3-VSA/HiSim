#!/usr/bin/env python3
"""Drawing v5 (from v4): the components/shared box is split into subcomponents (plain device parts with behaviour) and
shared component code (types, enums, pure helpers); everything else as v4.

v4 notes: HiSim's proposed module dependency graph and today's graph in the same positions (Excalidraw + SVG + PNG).

Changes against v3: RenoVisor's four needs as separate edges; config drawn with two faces (declaration API for components,
construction API for energy_system, setup_rules and the cli) plus the shared identity types; hisim/components/shared/ as the
one place for what two or more components share (today's subcomponents merged in, a choice); physics constants stay a leaf
because energy_port and economics.database read PhysicsConfig.

Run with HiSim's local_python_env:  python make_dependency_graph.py
Reads ../modules.json (import_graph.py) and ../design.py (groups, allowed edges). Writes into this directory.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
sys.path.insert(0, PARENT)
import design  # noqa: E402
from make_layer_maps import Canvas, text_width, wrap  # noqa: E402

# v5: two modules instead of one "shared" group
design.GROUPS["subcomponents"] = design.GROUPS.pop("shared")
design.GROUPS["shared_code"] = []  # new, no code today
design.ALLOWED["subcomponents"] = {"leaves", "config", "shared_code"}
design.ALLOWED["shared_code"] = {"leaves", "config"}
design.ALLOWED["components"] = (design.ALLOWED["components"] - {"shared"}) | {"subcomponents", "shared_code"}
del design.ALLOWED["shared"]

PLAYWRIGHT_PYTHON = os.path.expanduser("~/pwenv/bin/python")
SHA, DATE = "911498220", "2026-11-09"
Y_OFF = 110
W = 240

# id -> (x, y, width, title, body lines, footer (small mono), fill, dashed); y before Y_OFF
NODES: Dict[str, Tuple[float, float, float, str, List[str], List[str], str, bool]] = {
    "callers": (40, 60, W, "outside callers", ["system_setups/*.py, scripts/, tests/", "may import anything"], [], "#f1f3f5", True),
    "renovisor": (420, 60, 480, "renovisor", ["the translation layer: request -> *.energy_system.yaml -> run -> result.json (KPIs, costs, layers, provenance)"],
                  ["+ leaves, config (identity), parameters, infrastructure, contracts"], "#ffe8e8", False),
    "cli": (40, 330, W, "cli (entry points)", ["cli, cli_*, hisim_main, hisim_with_profiler, project_code_overview_generator"],
            ["+ leaves, config (identity), parameters, infrastructure, contracts"], "#e9ecef", False),
    "energy_system": (420, 330, W, "energy_system", ["reads the YAML, binds classes, configures and sizes, plans the wiring; builds the system and hands it to the simulator; hosts the document-level rules"],
                      ["+ leaves, config (identity), parameters, infrastructure, contracts"], "#fff9db", False),
    "simulator": (820, 330, W, "simulator", ["simulator, component_wrapper, evaluation_order: runs the components; at the end freezes the DTOs; offers hook points"],
                  ["+ leaves, config (identity), parameters, infrastructure, contracts"], "#e6fcf5", False),
    "postprocessing": (1220, 200, W, "postprocessing", ["KPIs, charts, energy balance, Sankey; reads the DTO and nothing live; readers over a result directory"],
                       ["+ leaves, parameters, infrastructure, contracts"], "#f3f0ff", False),
    "economics": (1220, 470, W, "economics", ["lifecycle cost engine and reports; reads the DTO and the data files; one public API"],
                  ["+ leaves, parameters, infrastructure, contracts"], "#e7f5ff", False),
    "results": (1600, 330, 200, "result directory", ["CSV, all_kpis.json, balance_report.json, charts, run_record.json, lifecycle costs"], [], "#f8f9fa", True),
    "data": (1600, 600, 200, "cost_database, subsidy_catalog", ["JSON data files, no code"], [], "#f8f9fa", True),
    "setup_rules": (420, 600, W, "setup_rules", ["the rules engine (rule, kinds, registry, subjects, results) and the system-level rules"],
                    ["+ leaves, config (identity), parameters, contracts"], "#fff4e6", False),
    "component_model": (820, 600, W, "component model", ["component, dynamic_component, energy_port, sim_repository, part_load, explicit_state_controller, fluid_loops"],
                        ["+ leaves, config (identity), parameters, infrastructure, contracts"], "#fff4e6", False),
    "components": (820, 870, W, "components", ["hisim.components.<folder>: one folder per component; black boxes"],
                   ["+ leaves, config (identity), parameters, infrastructure, contracts"], "#fff4e6", False),
    "subcomponents": (1220, 870, W, "subcomponents", ["plain device parts with behaviour that several components embed: the pumps; DiverterValve, HotWaterPriorityLimit (+ its timer record), DualCircuitHotWater, EmitterDesign. No component class, imports no component"],
                      ["+ leaves, config (declaration, identity)"], "#fff4e6", False),
    "shared_code": (1530, 870, 240, "shared code (new, name open)", ["types, enums and pure helpers two or more components use: HeatingMode, SetTemperatureConfig, HeatDistributionSystemType, the DHW demand config, LpgLocalTime, the LPG-car handover types. No behaviour part, no component class"],
                    ["+ leaves, config (declaration, identity)"], "#fff4e6", True),
    "building_sizer_utils": (40, 870, W, "building_sizer_utils", ["+ system_setup_configuration: the interface configs of the building sizer"],
                             ["+ leaves, config (identity), parameters"], "#e9ecef", False),
    # the foundation row (y = 1040): everything may import these; their arrows are not drawn except the config faces
    "leaves": (40, 1090, 190, "leaves", ["loadtypes, units, log, utils, hydronics, physics_constants (new: PhysicsConfig, read by energy_port and economics)"], ["imports nothing"], "#ffffff", False),
    "config_identity": (250, 1090, 170, "config: identity", ["ComponentID, AddressStep, NameSyntax"], ["-> leaves; needed by all"], "#ffffff", False),
    "config_declaration": (440, 1090, 220, "config: declaration API", ["ConfigBase, DisplayConfig, @preset, @constructor, sized_field, sizing laws, channels, FactContribution"], ["-> leaves; needed by components, component model, shared"], "#ffffff", False),
    "config_construction": (680, 1090, 220, "config: construction API", ["presets_of, constructors_of, ConfigBuilder, replace_config, sizing resolution (AUTO, sizable_fields, SizingFactEngine), introspection, report"], ["-> leaves, declaration; needed by energy_system, setup_rules, cli"], "#ffffff", False),
    "parameters": (920, 1090, 200, "parameters", ["simulationparameters, postprocessingoptions, simulation_day, window_offset, hisim_commit"], ["-> leaves, infrastructure"], "#ffffff", False),
    "infrastructure": (1140, 1090, 210, "infrastructure", ["caching, write_guard, result_path_provider, calculation_scope, calculation_progress"], ["-> leaves"], "#ffffff", False),
    "contracts": (1370, 1090, 430, "contracts (new)", ["the types that cross the seams: PostProcessingInput, EconomicsInput, ComponentRunRecord, RunParameters, KpiEntry/KpiTag/KpiAddress, CostRelevance/ComponentCostFacts/EnergyFlowFacts, the port vocabulary, SetupKind"],
                  ["-> leaves, config (identity), parameters; built by the simulator"], "#ffffff", True),
}
FOUNDATION = {"leaves", "config_identity", "config_declaration", "config_construction", "parameters", "infrastructure", "contracts"}
CONFIG_FACES = {"config_identity", "config_declaration", "config_construction"}

# (source, target, label, style, route, label_side); route in pre-offset coordinates, None = straight
PROPOSED_EDGES = [
    ("callers", "cli", "hisim_main / hisim CLI", "flow", None),
    ("callers", "simulator", "Python mode: setup_function(sim, params) builds the system through the Simulator API", "flow", [(280, 45), (850, 45), (850, 327)]),
    ("renovisor", "energy_system", "EnergySystemFile: load, validate, configure, run (public API)", "seam", [(540, 170), (540, 327)]),
    ("renovisor", "components", "public API of building (TABULA data), weather (locations), heat_distribution (emitter design), LPG connector", "seam",
     [(900, 90), (1560, 90), (1560, 850), (1000, 850), (1000, 867)]),
    ("renovisor", "economics", "EconomicsResult + EconomicParameters, subsidies, staged plans (public API)", "seam", [(900, 120), (1520, 120), (1520, 500), (1463, 500)]),
    ("renovisor", "postprocessing", "KpiFinder, balance-report reader over the result directory (choice: or the raw files)", "choice", [(900, 150), (1300, 150), (1300, 197)]),
    ("cli", "energy_system", "run, record", "dep", None),
    ("cli", "setup_rules", "list / check", "dep", [(160, 450), (160, 660), (417, 660)]),
    ("cli", "postprocessing", "sankey <result dir>", "dep", [(100, 327), (100, 20), (1260, 20), (1260, 197)]),
    ("energy_system", "simulator", "BuiltSystem", "seam", None),
    ("energy_system", "setup_rules", "LOAD/BUILD/AFTER_RUN rules", "seam", [(540, 450), (540, 597)]),
    ("energy_system", "component_model", "class binding by path", "dep", [(640, 450), (640, 490), (760, 490), (760, 640), (817, 640)]),
    ("simulator", "component_model", "lifecycle; ComponentRunRecord", "seam", [(940, 450), (940, 597)], "left"),
    ("simulator", "postprocessing", "PostProcessingInput", "seam", [(1063, 350), (1100, 350), (1100, 260), (1217, 260)]),
    ("simulator", "economics", "EconomicsInput", "seam", [(1063, 420), (1100, 420), (1100, 530), (1217, 530)]),
    ("setup_rules", "component_model", "kinds, ports", "dep", None),
    ("setup_rules", "postprocessing", "EnergyBalanceReport (choice)", "choice", [(660, 760), (1190, 760), (1190, 300), (1217, 300)]),
    ("components", "component_model", "kind base classes, I/O declarations", "seam", [(940, 867), (940, 713)]),
    ("components", "subcomponents", "parts", "seam", None),
    ("components", "shared_code", "types, helpers", "seam", [(1040, 867), (1040, 862), (1650, 862), (1650, 867)]),
    ("subcomponents", "shared_code", "types", "dep", None),
    ("building_sizer_utils", "components", "interface configs", "dep", None),
    ("postprocessing", "results", "writes", "flow", [(1463, 260), (1660, 260), (1660, 327)]),
    ("economics", "results", "writes", "flow", [(1463, 520), (1660, 520), (1660, 443)]),
    ("economics", "data", "reads JSON", "flow", [(1463, 575), (1540, 575), (1540, 640), (1597, 640)]),
    # the config faces (the only foundation arrows drawn)
    ("components", "config_declaration", "ConfigBase, @preset, sized_field, channels", "dep", [(900, 1052), (550, 1052), (550, 1087)]),
    ("component_model", "config_declaration", "", "dep", [(800, 715), (800, 1052), (560, 1052), (560, 1087)]),
    ("energy_system", "config_construction", "presets_of, ConfigBuilder, sizing resolution, introspection", "dep", [(400, 455), (400, 1066), (790, 1066), (790, 1087)], "below"),
    ("setup_rules", "config_construction", "", "dep", [(620, 715), (620, 1066), (790, 1066), (790, 1087)]),
    ("cli", "config_construction", "", "dep", [(300, 560), (300, 1066), (790, 1066), (790, 1087)]),
]

NOTES = [
    ("note-hooks", 40, 700, 240, "red", [
        "Conflict with the code (simulator): it imports setup_rules (4 statements) for the BUILD hooks AddedSystem and BuiltSystem, so Python-mode",
        "setups are checked too. Drawn: neutral hook points on the simulator; energy_system (YAML) or the entry point (Python mode) registers the rules.",
    ]),
    ("note-rules", 420, 745, 240, "red", [
        "Conflict with the code: the document rules inside setup_rules import energy_system.model (13 statements). Drawn: setup_rules imports no",
        "energy_system; the document-level rules move into energy_system/rules/ and register with the engine.",
    ]),
    ("note-classes", 40, 990, 240, "red", [
        "Stays red: ~50 class imports between components (Weather 11, Building 7, HeatingCurveController 4, SimpleDHWStorage 4, ...) for default",
        "connections and data reads, + 24 importlib calls. Shared code cannot fix them (default-connections bead).",
    ]),
    ("note-dto", 1220, 700, 240, "blue", [
        "Choice: one shared record with two views (PostProcessingInput, EconomicsInput) or two records. Drawn: two named types, both defined in contracts.",
    ]),
    ("note-renovisor", 1600, 735, 200, "blue", [
        "Choice: RenoVisor reads the run's KPIs and energy balance through postprocessing's readers (drawn) or straight from the result files.",
        "Choice: RenoVisor runs through energy_system, not the simulator (today it imports the simulator once).",
    ]),
]

STYLE = {
    "seam": ("#1971c2", 2.6, False),
    "dep": ("#495057", 1.4, False),
    "flow": ("#2b8a3e", 1.6, True),
    "choice": ("#e8590c", 1.8, True),
    "ok": ("#adb5bd", 1.2, False),
    "red": ("#c92a2a", 2.4, False),
}


def box_edge_point(c: Canvas, node: str, toward: Tuple[float, float]) -> Tuple[float, float]:
    b = c.by_id[node]
    cx, cy = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    sx = (b["width"] / 2) / abs(dx) if dx else float("inf")
    sy = (b["height"] / 2) / abs(dy) if dy else float("inf")
    s = min(sx, sy)
    return cx + dx * s * 1.02, cy + dy * s * 1.02


def center(c: Canvas, node: str) -> Tuple[float, float]:
    b = c.by_id[node]
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


def draw_nodes(c: Canvas) -> None:
    for node_id, (x, y, w, title, body, footer, fill, dashed) in NODES.items():
        c.box(node_id, x, y + Y_OFF, w, "#1e1e1e", fill, title, body, footer, min_h=110 if node_id not in FOUNDATION else 90, dashed=dashed)


def label_point_for(points: List[Tuple[float, float]], label: str, side: str) -> Tuple[float, float]:
    """The label's centre: above the longest horizontal segment (if one is at least 150 px), else beside the longest segment."""
    horizontals = [i for i in range(len(points) - 1) if abs(points[i + 1][1] - points[i][1]) < 1 and abs(points[i + 1][0] - points[i][0]) >= 150]
    if side in ("vleft", "vright"):
        verticals = [i for i in range(len(points) - 1) if abs(points[i + 1][0] - points[i][0]) < 1]
        best = max(verticals, key=lambda i: abs(points[i + 1][1] - points[i][1]))
        (x1, y1), (x2, y2) = points[best], points[best + 1]
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        sign = -1 if side == "vleft" else 1
        return mx + sign * (text_width(label, 11, 3) / 2 + 8), my
    if horizontals:
        best = max(horizontals, key=lambda i: abs(points[i + 1][0] - points[i][0]))
    else:
        best = max(range(len(points) - 1), key=lambda i: abs(points[i + 1][0] - points[i][0]) + abs(points[i + 1][1] - points[i][1]))
    (x1, y1), (x2, y2) = points[best], points[best + 1]
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    if abs(x2 - x1) >= abs(y2 - y1):
        return (mx, my + 12) if side == "below" else (mx, my - 11)
    if side == "left":
        return mx - text_width(label, 11, 3) / 2 - 8, my
    return mx + text_width(label, 11, 3) / 2 + 8, my


def draw_edge(c: Canvas, edge_id: str, s: str, t: str, label: Optional[str], style: str, route, label_side: str = "right",
              opacity: int = 100, label_color: Optional[str] = None, width_scale: float = 1.0, dashed_override: Optional[bool] = None) -> None:
    color, width, dashed = STYLE[style]
    if dashed_override is not None:
        dashed = dashed_override
    if route is None:
        a = box_edge_point(c, s, center(c, t))
        b = box_edge_point(c, t, center(c, s))
        points = [a, b]
    else:
        route = [(x, y + Y_OFF) for x, y in route]
        points = [box_edge_point(c, s, route[0])] + list(route)
    label_point = label_point_for(points, label, label_side) if label else None
    c.arrow(edge_id, s, t, points, color, width * width_scale, dashed=dashed, label=label or None, label_color=label_color or color,
            label_point=label_point, opacity=opacity)


def draw_notes(c: Canvas, notes) -> None:
    for note_id, x, y, w, color, lines in notes:
        stroke = "#c92a2a" if color == "red" else "#1971c2"
        fill = "#fff5f5" if color == "red" else "#e7f5ff"
        wrapped = wrap(lines, w - 16, 10, 2)
        h = len(wrapped) * 10 * 1.15 + 12
        c.base(note_id, "rectangle", x, y + Y_OFF, w, h, strokeColor=stroke, backgroundColor=fill, strokeStyle="dashed", strokeWidth=1, roundness={"type": 3})
        c.text(f"{note_id}-text", x + 8, y + Y_OFF + 6, wrapped, 10, 2, stroke)


def header(c: Canvas, title: str, lines: List[str]) -> None:
    c.text("title", 40, 20, [title], 22, 2, "#1e1e1e", bold_lines=1)
    c.text("subtitle", 40, 52, lines, 12, 2, "#495057")


def legend(c: Canvas, entries: List[Tuple[str, str]], x: float, y: float) -> None:
    for i, (style, label) in enumerate(entries):
        color, width, dashed = STYLE[style]
        yy = y + i * 22
        c.base(f"legend-{style}", "line", x, yy + 8, 40, 0, strokeColor=color, strokeStyle="dashed" if dashed else "solid",
               strokeWidth=width, points=[[0, 0], [40, 0]], startBinding=None, endBinding=None, startArrowhead=None,
               endArrowhead=None, lastCommittedPoint=None)
        c.text(f"legend-{style}-text", x + 50, yy, [label], 12, 2, "#1e1e1e")


def proposed() -> Canvas:
    c = Canvas()
    draw_nodes(c)
    for i, edge in enumerate(PROPOSED_EDGES):
        s, t, label, style, route = edge[:5]
        draw_edge(c, f"p{i}-{s}-{t}", s, t, label, style, route, label_side=edge[5] if len(edge) > 5 else "right")
    draw_notes(c, NOTES)
    header(c, "HiSim proposed module dependencies (v5): allowed imports only, the run pipeline as the spine", [
        f"Proposal (seams spec, drawing v5, {DATE}), not an owner decision. Blue: a seam, labelled with the interface that crosses it. Grey: an allowed import. Green dashed: data or a call, not an import. Orange dashed: a design choice.",
        "Every module may import the foundation modules at the bottom (each box's footer says which); those arrows are not drawn, except the two faces of config. The graph is acyclic; the lint allows an import only if its edge is here.",
        "Pipeline: YAML -> energy_system builds the system -> simulator runs it -> PostProcessingInput and EconomicsInput (frozen, plain, serializable) -> postprocessing and economics write the result directory.",
        "Python mode: a setup builds the system through the simulator's API. RenoVisor wraps the pipeline and reads its outputs.",
    ])
    legend(c, [("seam", "seam (interface on the edge)"), ("dep", "allowed import"), ("flow", "data / call, not an import"), ("choice", "design choice")], 1560, 20)
    return c


# today's edges whose line is allowed but whose names break the public-API rule: the label gets a red remark
API_NOTES = {
    ("renovisor", "energy_system"): "10 internal modules",
    ("renovisor", "economics"): "11 internal modules",
    ("renovisor", "components"): "internals",
}


def current() -> Canvas:
    with open(os.path.join(PARENT, "modules.json"), encoding="utf-8") as handle:
        modules = json.load(handle)
    static: Counter = Counter()
    lazy: Counter = Counter()
    config_face: Counter = Counter()
    private: Counter = Counter()
    construction_names = {"presets_of", "constructors_of", "ConfigBuilder", "replace_config", "resolve_config", "resolve_all", "SizingFactEngine",
                          "sizable_fields", "describe_config", "ConfigDescription", "ResolutionReport", "introspection", "report", "engine", "PresetInfo",
                          "ConstructorInfo", "FieldInfo", "ParameterInfo", "BuilderKind", "Cardinality", "SizableFieldKind", "SizedFieldMetadata"}
    identity_names = {"ComponentID", "AddressStep", "NameSyntax", "names", "base"}
    for mod, info in modules.items():
        s = design.group_of(mod)
        for imp in info["imports"]:
            if imp["type_checking"]:
                continue
            t = design.group_of(imp["target"])
            if s == t:
                continue
            (lazy if imp["lazy"] else static)[(s, t)] += 1
            if t == "config":
                for name in imp["names"] or [imp["target"].split(".")[-1]]:
                    if name.startswith("_"):
                        private[s] += 1
                    face = "construction" if name in construction_names else ("identity" if name in identity_names else "declaration")
                    config_face[(s, face)] += 1
    c = Canvas()
    draw_nodes(c)
    red_edges = red_statements = 0
    bottom = max(c.by_id[n]["y"] + c.by_id[n]["height"] for n in FOUNDATION) - Y_OFF
    overrides = {
        ("leaves", "parameters"): [(230, 1080), (1000, 1080), (1000, 1087)],
        ("leaves", "infrastructure"): [(155, bottom + 14), (1245, bottom + 14), (1245, bottom + 2)],
        ("infrastructure", "simulator"): [(1075, 1090), (1075, 440), (1063, 440)],
        ("postprocessing", "components"): [(1200, 430), (1200, 900), (1063, 900)],
        ("economics", "components"): [(1210, 690), (1210, 950), (1063, 950)],
        ("postprocessing", "config"): [(1190, 430), (1190, 850), (560, 850), (560, 1087)],
        ("economics", "config"): [(1230, 690), (1230, 862), (600, 862), (600, 1087)],
    }
    edges = sorted(set(static) | set(lazy), key=lambda e: -(static[e] + lazy[e]))
    for (s, t) in edges:
        allowed = t in design.ALLOWED.get(s, set())
        if t == "config":
            # the config faces: components -> declaration is allowed; energy_system / setup_rules / cli -> construction is allowed;
            # postprocessing and economics -> config are not (the DTO replaces the config reads)
            if s in ("components", "component_model", "subcomponents", "shared_code", "building_sizer_utils"):
                t_node, allowed = "config_declaration", True
            elif s in ("energy_system", "setup_rules", "cli"):
                t_node, allowed = "config_construction", True
            else:
                t_node, allowed = "config_declaration", False
        else:
            t_node = t
        s_node = "config_declaration" if s == "config" else s
        if allowed and (t_node in FOUNDATION or s_node in FOUNDATION):
            continue
        n_s, n_l = static[(s, t)], lazy[(s, t)]
        label = ((f"{n_s}" if n_s else "") + (f" +{n_l} lazy" if n_l else "")).strip()
        style = "ok" if allowed else "red"
        label_color = None
        if not allowed:
            red_edges += 1
            red_statements += n_s + n_l
        elif (s, t) in API_NOTES:
            label = f"{label}: {API_NOTES[(s, t)]}"
            label_color = "#c92a2a"
        route = overrides.get((s, t))
        if route is None:
            a = box_edge_point(c, s_node, center(c, t_node))
            b = box_edge_point(c, t_node, center(c, s_node))
            if (t, s) in static or (t, s) in lazy:
                dx, dy = b[0] - a[0], b[1] - a[1]
                length = (dx * dx + dy * dy) ** 0.5 or 1.0
                ox, oy = -dy / length * 9, dx / length * 9
                a, b = (a[0] + ox, a[1] + oy), (b[0] + ox, b[1] + oy)
            points = [a, b]
            show_label = bool(label) and (not allowed or n_s + n_l >= 10 or label_color is not None)
            label_point = label_point_for(points, label, "right") if show_label else None
            color, width, dashed = STYLE[style]
            c.arrow(f"c-{s}-{t}", s_node, t_node, points, color, width if n_s else width * 0.7, dashed=n_s == 0,
                    label=label if show_label else None, label_color=label_color or color, label_point=label_point,
                    opacity=100 if not allowed else 40)
        else:
            draw_edge(c, f"c-{s}-{t}", s_node, t_node, label, style, route, opacity=100 if not allowed else 40,
                      label_color=label_color, width_scale=1.0 if n_s else 0.7, dashed_override=(n_s == 0))
    notes = [
        ("note-private", 680, 1300, 600, "red", [
            f"Today: {sum(private.values())} imports of private names of config.sizing (_AutoSize x5, _encode_sizable x1) from energy_system ({private.get('energy_system', 0)}) and setup_rules ({private.get('setup_rules', 0)}): violations of the public-API rule.",
            f"Config names imported today by face: components declaration {config_face[('components','declaration')]}, identity {config_face[('components','identity')]}, construction {config_face[('components','construction')]}; energy_system construction {config_face[('energy_system','construction')]}, declaration {config_face[('energy_system','declaration')]}, identity {config_face[('energy_system','identity')]}; setup_rules construction {config_face[('setup_rules','construction')]}, declaration {config_face[('setup_rules','declaration')]}; cli construction {config_face[('cli','construction')]}; postprocessing {config_face[('postprocessing','declaration')] + config_face[('postprocessing','identity')]} (capex_computation: cutover).",
        ]),
        ("note-inside", 40, 700, 240, "red", [
            "Inside components today, 90 statements (107 names): configuration 27 (17 cutover, 8 PhysicsConfig: leaf, 1 DHW demand: shared code), dual-circuit parts 11 (subcomponents) and types 6 (shared code),",
            "heating_curve: EmitterDesign 1 (subcomponents), HeatDistributionSystemType 2 (shared code); one family 10 (car, LPG: folders; LpgLocalTime and the handover types: shared code); another component's class 50 (stay red); + 24 importlib calls.",
        ]),
    ]
    draw_notes(c, notes)
    header(c, "HiSim module dependencies today (v5), in the positions of the proposed graph", [
        f"origin/main {SHA}, {DATE}; import statements measured by WORK_DIR/seams/import_graph.py. Grey: an import the proposed graph allows (a red remark on it: allowed line, but through internal names). Red: a violation, with its statement count (static, +lazy).",
        f"{red_edges} edges carrying {red_statements} statements violate the proposed graph. Allowed imports of the foundation modules are not drawn; config imports are split by the names they import. The contracts module does not exist yet, so its future types are counted where they live today.",
        "Not drawn: the 90 import statements and 24 importlib calls between modules inside hisim.components (classified in the red note), and the string import of hisim.economics inside postprocessing_main.",
    ])
    legend(c, [("ok", "allowed by the proposed graph"), ("red", "violation (count)")], 1560, 20)
    return c


def write(c: Canvas, stem: str) -> None:
    problems = c.overlaps()
    for p in problems:
        print(f"LAYOUT [{stem}]:", p)
    svg = c.svg()
    for e in c.elements:
        e.pop("_bold", None)
    doc = {"type": "excalidraw", "version": 2, "source": "https://excalidraw.com", "elements": c.elements,
           "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None}, "files": {}}
    with open(os.path.join(HERE, f"{stem}.excalidraw"), "w", encoding="utf-8") as h:
        json.dump(doc, h, indent=1)
    svg_path = os.path.join(HERE, f"{stem}.svg")
    with open(svg_path, "w", encoding="utf-8") as h:
        h.write(svg)
    png_path = os.path.join(HERE, f"{stem}.png")
    subprocess.run([PLAYWRIGHT_PYTHON, os.path.join(PARENT, "make_layer_maps.py"), "--screenshot", svg_path, png_path], check=True)
    print(f"wrote {stem}: {len(c.elements)} elements, {len(problems)} layout problems")


if __name__ == "__main__":
    write(proposed(), "proposed_dependency_graph")
    write(current(), "current_dependency_graph")
