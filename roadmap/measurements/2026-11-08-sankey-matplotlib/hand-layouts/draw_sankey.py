"""Draw one hand-tuned matplotlib Sankey of a HiSim run from its energy_sankey.json and a layout file.

Usage:
    python draw_sankey.py <run dir> <layout.yaml> <output stem>

Writes <stem>.png, <stem>.pdf and <stem>.svg. The data come from the "overall" view of the run's
energy_sankeys/energy_sankey.json (or energy_sankey.json directly in the run directory) and from its
balance_report.json (component classes, verdict); the layout (which sub-diagram attaches where, each
flow's orientation, path length and label shift, and the route of every cross-link) comes from the
layout file. A layout may `extends:` a shared style file, which supplies the canvas defaults, a
colour and title per component class (`kinds`) and a display name per port (`port_names`), so the
layouts of many energy systems read as one family.

matplotlib.sankey joins a sub-diagram to exactly one earlier one, so the sub-diagrams form a tree.
A link between two components that is not that tree connection is a cross-link. It is drawn at both
ends as a short stub, and with `cross_links: connectors` (the default) the two stubs are then joined
by a connector band of its own, routed orthogonally through the turns the layout gives.

The script fails loudly when layout and data disagree: a component without a sub-diagram, a link of
a component that no flow places, a flow that names a link the component does not have, a sub-diagram
whose flows do not balance, a cross-link without a connector or a connector on a link that is not a
cross-link. After drawing it reports every label that overlaps another label or a band, and every
connector band that crosses another band.
"""

from __future__ import annotations

import json
import math
import os
import textwrap
import sys
from dataclasses import dataclass

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import yaml  # noqa: E402
from matplotlib.patches import FancyArrow, FancyBboxPatch, PathPatch  # noqa: E402
from matplotlib.path import Path  # noqa: E402
from matplotlib.sankey import Sankey  # noqa: E402


class LayoutError(Exception):
    """The layout and the run's data disagree."""


@dataclass
class Flow:
    """One drawn flow of a sub-diagram: signed kWh (+ in, - out) and its layout entry."""

    value_kwh: float
    links: list[str]
    entry: dict
    drawn_kwh: float = 0.0  # the value the band is drawn with: at least the minimum band width


@dataclass
class Connector:
    """A drawn cross-link band: its outline, centre line, tangents, width and label."""

    link: str
    outline: Path
    centre: np.ndarray
    tangents: np.ndarray
    width: float
    label: object


DIRECTIONS = {0: np.array([1.0, 0.0]), 1: np.array([0.0, 1.0]), 2: np.array([-1.0, 0.0]), 3: np.array([0.0, -1.0])}


def incident_links(view: dict, excluded: dict[str, str]) -> tuple[dict[str, dict[str, float]], dict[tuple[str, str], str]]:
    """Return, per component, meter or undeclared node, its incident links as {link label: signed kWh},
    and the node at each link's other end as {(node, link label): other node's name}.

    A link into the node counts positive, a link out of it negative. An undeclared node (a
    component the balance knows of but that declares no energy ports) gets a sub-diagram like any
    other component; it usually does not balance, and its layout then has to show the gap as a
    `residual` flow. A component listed in
    `excluded` gets no sub-diagram; its links to other components stay with those components (as
    boundary flows there), its links to anything else drop out. Two incident links with the same
    label would make the layout ambiguous and raise LayoutError.
    """
    nodes = view["nodes"]
    components = {i: n["name"] for i, n in enumerate(nodes) if n["kind"] in ("component", "meter", "undeclared")}
    unknown = sorted(set(excluded) - set(components.values()))
    if unknown:
        raise LayoutError(f"excluded components that the run does not have: {unknown}")
    result: dict[str, dict[str, float]] = {name: {} for name in components.values() if name not in excluded}
    other_end: dict[tuple[str, str], str] = {}
    for link in view["links"]:
        for end, other, sign in (("target", "source", 1.0), ("source", "target", -1.0)):
            name = components.get(link[end])
            if name is None or name in excluded:
                continue
            if link["label"] in result[name]:
                raise LayoutError(f"{name}: two incident links share the label {link['label']!r}")
            result[name][link["label"]] = sign * link["value_kwh"]
            other_end[(name, link["label"])] = nodes[link[other]]["name"]
    return result, other_end


def display_name(link: str, value_kwh: float, other_end: str, port_names: dict) -> str:
    """Return a flow's default label name: the style's name for the link or its port, else the far node's.

    A style entry may be a plain name or {in: ..., out: ...}, chosen by the flow's direction (for
    storage changes, which flow in when the storage released energy and out when it stored some).
    Without a style entry, a flow to or from a boundary node (a supply, the sun, grid export) is
    named after that node, and anything else after its port.
    """
    port = link.rsplit(".", 1)[-1]
    entry = port_names.get(link, port_names.get(port))
    if isinstance(entry, dict):
        return entry["in" if value_kwh > 0 else "out"]
    if entry:
        return entry
    if other_end and " · " not in other_end:
        return other_end[0].upper() + other_end[1:]
    return port


def format_kwh(value_kwh: float, mwh_from_kwh: float) -> str:
    """Format a yearly energy: MWh with one decimal from `mwh_from_kwh` up, else kWh."""
    value = abs(value_kwh)
    if value >= mwh_from_kwh:
        return f"{value / 1000:,.1f} MWh"
    if value >= 10:
        return f"{value:,.0f} kWh"
    return f"{value:,.1f} kWh"


def resolve_flows(diagram: dict, links: dict[str, float], canvas: dict) -> list[Flow]:
    """Match a sub-diagram's layout flows to the component's links, refusing any mismatch.

    Every incident link must be placed exactly once (by `link`, inside a `merge`, or in `omit`
    when below `omit_below_kwh`). The placed flows must balance within `residual_kwh`, otherwise
    the layout must carry a `residual` flow, which then takes the gap.
    """
    name = diagram["component"]
    used: dict[str, str] = {}

    def claim(label: str, how: str) -> float:
        if label not in links:
            raise LayoutError(f"{name}: the layout names link {label!r}, which the component does not have; it has {sorted(links)}")
        if label in used:
            raise LayoutError(f"{name}: link {label!r} placed twice ({used[label]} and {how})")
        used[label] = how
        return links[label]

    flows: list[Flow] = []
    residual_entry = None
    cut = diagram.get("cut", {})
    cut_value = sum(claim(label, "cut") for label in cut.get("links", []))
    for entry in diagram["flows"]:
        if entry.get("residual"):
            residual_entry = entry
            continue
        if "link" in entry:
            flows.append(Flow(claim(entry["link"], "flow"), [entry["link"]], entry))
        elif "merge" in entry:
            values = [claim(label, "merge") for label in entry["merge"]]
            if len({v > 0 for v in values}) != 1:
                raise LayoutError(f"{name}: merge {entry['merge']} mixes inputs and outputs")
            flows.append(Flow(sum(values), list(entry["merge"]), entry))
        else:
            raise LayoutError(f"{name}: flow entry without link, merge or residual: {entry}")
    for label in diagram.get("omit", []):
        value = claim(label, "omit")
        if abs(value) >= canvas["omit_below_kwh"]:
            raise LayoutError(f"{name}: omitted link {label!r} carries {value} kWh, not below {canvas['omit_below_kwh']}")
    unplaced = sorted(set(links) - set(used))
    if unplaced:
        raise LayoutError(f"{name}: links of the run that the layout does not place: {unplaced}")
    if cut:
        # The cut links (e.g. the PV's sunlight split) stay out; one unlabelled input from the left
        # carries their net and is drawn as the sub-diagram's flat left edge.
        flows.insert(0, Flow(cut_value, [], {"source": True, "orientation": 0, "pathlength": 0.56, "name": ""}))
    residual = sum(f.value_kwh for f in flows)
    if abs(residual) > canvas["residual_kwh"]:
        if residual_entry is None:
            raise LayoutError(f"{name}: the flows miss by {residual:.3f} kWh and the layout has no residual flow")
        flows.append(Flow(-residual, [], residual_entry))
    return flows


def find_cross_links(layout: dict, flows_of: dict[str, list[Flow]]) -> dict[str, tuple[tuple[str, int], tuple[str, int]]]:
    """Return every cross-link as {link label: ((source id, flow index), (target id, flow index))}.

    A cross-link is a link placed as a single flow in two sub-diagrams that is not the `connect`
    of the later one, so matplotlib draws it as two separate stubs.
    """
    connects = {d["connect"] for d in layout["diagrams"] if "connect" in d}
    places: dict[str, list[tuple[str, int, float]]] = {}
    for diagram_id, flows in flows_of.items():
        for index, flow in enumerate(flows):
            if len(flow.links) == 1:
                places.setdefault(flow.links[0], []).append((diagram_id, index, flow.value_kwh))
    result = {}
    for link, where in places.items():
        if len(where) == 2 and link not in connects:
            source = next((d, i) for d, i, v in where if v < 0)
            target = next((d, i) for d, i, v in where if v > 0)
            result[link] = (source, target)
    return result


def check_cross_links(layout: dict, canvas: dict, cross_links: dict) -> str:
    """Refuse connectors that do not match the cross-links, and return the cross-link mode.

    With `cross_links: connectors` (the default) every cross-link needs exactly one connector;
    with `cross_links: stubs` there are no connectors. A connector on a link that is not a
    cross-link (unknown, a tree connection, or placed in one sub-diagram only) is always an error.
    """
    mode = canvas.get("cross_links", "connectors")
    connector_links = [c["link"] for c in layout.get("connectors", [])]
    if mode == "connectors":
        without = sorted(set(cross_links) - set(connector_links))
        if without:
            raise LayoutError(f"cross-links without a connector: {without}")
    elif connector_links:
        raise LayoutError("cross_links: stubs takes no connectors")
    not_cross = sorted(set(connector_links) - set(cross_links))
    if not_cross:
        raise LayoutError(f"connectors on links that are not cross-links (stub pairs): {not_cross}")
    if len(set(connector_links)) != len(connector_links):
        raise LayoutError("a cross-link has two connectors")
    return mode


def direction_of(angle: float) -> np.ndarray:
    """Return the unit vector of a matplotlib.sankey angle (in quarter turns)."""
    return DIRECTIONS[int(round(angle)) % 4]


def flatten_output_head(patch, tip: np.ndarray, d: np.ndarray, width: float, shoulder: float, pitch: float) -> np.ndarray:
    """Cut a stub output's arrowhead off its sub-diagram's outline and return the flat end's centre.

    The head's tip and shoulders are moved onto the head's base line, so the outline ends square
    where the connector band starts.
    """
    tipheight = (shoulder + width / 2) * pitch
    n = np.array([-d[1], d[0]])
    path = patch.get_path()
    vertices = path.vertices.copy()
    for k, v in enumerate(vertices):
        along = (v - tip) @ d
        lateral = (v - tip) @ n
        if -tipheight - 1e-6 <= along <= 1e-6 and abs(lateral) <= width / 2 + shoulder + 1e-6:
            vertices[k] = tip - d * tipheight + n * max(-width / 2, min(width / 2, lateral))
    patch.set_path(Path(vertices, path.codes))
    return tip - d * tipheight


def flatten_input_notch(patch, dip: np.ndarray, d: np.ndarray, width: float, pitch: float, back: float = 0.0) -> np.ndarray:
    """Fill an input's notch in its sub-diagram's outline and return the flat end's centre.

    The notch's inner point moves out to the line of its two outer corners; with `back` > 0 the
    corners and the point move a further `back` upstream, so the input meets a flattened arrowhead.
    """
    depth = (width / 2) * pitch
    n = np.array([-d[1], d[0]])
    path = patch.get_path()
    vertices = path.vertices.copy()
    hits = np.where(np.hypot(*(vertices - dip).T) < 1e-6)[0]
    if len(hits) == 0:
        raise LayoutError("an input notch to flatten was not found in its outline")
    for k, v in enumerate(vertices):
        along, lateral = (v - dip) @ d, (v - dip) @ n
        if k in hits or (abs(along + depth) < 1e-6 and abs(abs(lateral) - width / 2) < 1e-6):
            vertices[k] = dip - d * (depth + back) + n * (0.0 if k in hits else lateral)
    patch.set_path(Path(vertices, path.codes))
    return dip - d * (depth + back)


def route_points(start: np.ndarray, d_start: np.ndarray, end: np.ndarray, d_end: np.ndarray, turns: list, link: str) -> list[np.ndarray]:
    """Return the corner points of an orthogonal route from `start` to `end`.

    The route leaves `start` along `d_start`. Each entry of `turns` is where the current segment
    ends, on that segment's axis: a number is absolute, a string "+1.5"/"-1.5" is relative to the
    segment's start. After the turns, one more segment lines the route up with `end` if needed, and
    the last segment must arrive along `d_end`.
    """
    points = [start.copy()]
    axis = 0 if abs(d_start[0]) > 0.5 else 1
    for value in turns:
        point = points[-1].copy()
        point[axis] = point[axis] + float(value) if isinstance(value, str) else float(value)
        points.append(point)
        axis = 1 - axis
    end_axis = 0 if abs(d_end[0]) > 0.5 else 1
    if axis != end_axis:
        point = points[-1].copy()
        point[axis] = end[axis]
        points.append(point)
    points.append(end.copy())
    cleaned = [points[0]]
    for point in points[1:]:
        if np.hypot(*(point - cleaned[-1])) > 1e-9:
            cleaned.append(point)
    for a, b in zip(cleaned, cleaned[1:]):
        if abs(a[0] - b[0]) > 1e-6 and abs(a[1] - b[1]) > 1e-6:
            raise LayoutError(f"connector {link!r}: segment {a.round(3)} -> {b.round(3)} is not orthogonal; check the turns")
    if (cleaned[1] - cleaned[0]) @ d_start <= 0:
        raise LayoutError(f"connector {link!r}: the first segment does not leave the stub along its direction")
    if (cleaned[-1] - cleaned[-2]) @ d_end <= 0:
        raise LayoutError(f"connector {link!r}: the last segment does not reach the stub along its direction; check the turns")
    return cleaned


def rounded_centre_line(points: list[np.ndarray], radius: float, link: str) -> tuple[np.ndarray, np.ndarray]:
    """Return the dense centre line of an orthogonal route with rounded corners, and its tangents.

    A corner needs `radius` of straight segment on both sides (half the segment where two corners
    share it); a route that leaves less raises LayoutError.
    """
    def unit(v):
        return v / np.hypot(*v)

    line, tangents = [points[0]], [unit(points[1] - points[0])]
    for k in range(1, len(points) - 1):
        a, b = unit(points[k] - points[k - 1]), unit(points[k + 1] - points[k])
        before = np.hypot(*(points[k] - points[k - 1])) / (1 if k == 1 else 2)
        after = np.hypot(*(points[k + 1] - points[k])) / (1 if k == len(points) - 2 else 2)
        if min(before, after) < radius - 1e-9:
            raise LayoutError(f"connector {link!r}: corner {k} has room for radius {min(before, after):.2f} only, not {radius}")
        centre = points[k] - a * radius + b * radius
        for theta in np.linspace(0, math.pi / 2, 16):
            line.append(centre + radius * (math.cos(theta) * (-b) + math.sin(theta) * a))
            tangents.append(math.sin(theta) * b + math.cos(theta) * a)
    line.append(points[-1])
    tangents.append(unit(points[-1] - points[-2]))
    return np.array(line), np.array(tangents)


def band_outline(line: np.ndarray, tangents: np.ndarray, width: float) -> tuple[Path, np.ndarray, np.ndarray]:
    """Return the closed outline of a band of `width` along a centre line, and its two sides."""
    normals = np.column_stack([-tangents[:, 1], tangents[:, 0]])
    left = line + normals * width / 2
    right = line - normals * width / 2
    vertices = np.vstack([left, right[::-1], left[:1]])
    codes = [Path.MOVETO] + [Path.LINETO] * (len(vertices) - 2) + [Path.CLOSEPOLY]
    return Path(vertices, codes), left, right


def trimmed_outline(connector: Connector, trim: float):
    """Return a slightly narrower outline of a connector without its ends, to test for crossings."""
    line, tangents = connector.centre, connector.tangents
    lengths = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(line, axis=0).T))])
    keep = (lengths > trim) & (lengths < lengths[-1] - trim)
    if keep.sum() < 2:
        return None
    return band_outline(line[keep], tangents[keep], connector.width * 0.8)[0]


def dagger(flow: Flow) -> str:
    """Return the not-to-scale mark for a band drawn wider than its value."""
    return " †" if abs(flow.drawn_kwh) > abs(flow.value_kwh) + 1e-9 else ""


def flatten_parallel_connections(layout, sankey, diagrams, index_of, flows_of, cross_links) -> None:
    """Make a tree connection meet its child square where a connector runs beside it.

    A generator's second input from the same source (hot-water fuel under space-heating fuel) is a
    connector directly under the tree connection. The connection's arrowhead shoulders would cover
    the connector, so its head is cut flat and the child's notch is moved back to meet it; both
    bands then enter the generator side by side with one straight seam.
    """
    scale = 1.0 / layout["canvas"]["kwh_per_unit"]
    by_id = {d["id"]: d for d in layout["diagrams"]}
    pairs = {(cross_links[c["link"]][0][0], cross_links[c["link"]][1][0]) for c in layout.get("connectors", [])}
    for child_id, child in by_id.items():
        if "prior" not in child or (child["prior"], child_id) not in pairs:
            continue
        prior_flows, child_flows = flows_of[child["prior"]], flows_of[child_id]
        i = next(k for k, f in enumerate(prior_flows) if f.links == [child["connect"]] and f.value_kwh < 0)
        j = next(k for k, f in enumerate(child_flows) if f.links == [child["connect"]] and f.value_kwh > 0)
        drawn_p, drawn_c = diagrams[index_of[child["prior"]]], diagrams[index_of[child_id]]
        width = abs(prior_flows[i].drawn_kwh) * scale
        d = direction_of(drawn_p.angles[i])
        flatten_output_head(drawn_p.patch, np.array(drawn_p.tips[i]), d, width, sankey.shoulder, sankey.pitch)
        flatten_input_notch(drawn_c.patch, np.array(drawn_c.tips[j]), d, width, sankey.pitch, back=sankey.shoulder * sankey.pitch)


def draw_connectors(ax, layout, canvas, sankey, diagrams, index_of, flows_of, cross_links) -> list[Connector]:
    """Join every cross-link's two stubs with a routed band and label it once.

    The stubs' arrowhead and notch are cut flat so the band continues them seamlessly; the stubs'
    own labels are removed. The band takes the source sub-diagram's colour unless the connector
    sets one, and its label sits beside the route segment the layout names.
    """
    scale = 1.0 / canvas["kwh_per_unit"]
    color_of = {d["id"]: d["color"] for d in layout["diagrams"]}
    connectors = []
    for spec in layout.get("connectors", []):
        link = spec["link"]
        (source, i), (target, j) = cross_links[link]
        value = flows_of[source][i].value_kwh
        width = abs(flows_of[source][i].drawn_kwh) * scale
        drawn_s, drawn_t = diagrams[index_of[source]], diagrams[index_of[target]]
        d_s, d_t = direction_of(drawn_s.angles[i]), direction_of(drawn_t.angles[j])
        start = flatten_output_head(drawn_s.patch, np.array(drawn_s.tips[i]), d_s, width, sankey.shoulder, sankey.pitch)
        end = flatten_input_notch(drawn_t.patch, np.array(drawn_t.tips[j]), d_t, width, sankey.pitch)
        drawn_s.texts[i].set_text("")
        drawn_t.texts[j].set_text("")
        # Reach a little into both stubs, so the band's fill covers the outline's square ends.
        overlap = canvas.get("connector_overlap", 0.06)
        start, end = start - d_s * overlap, end + d_t * overlap
        points = route_points(start, d_s, end, d_t, spec.get("turns", []), link)
        line, tangents = rounded_centre_line(points, spec.get("radius", canvas.get("connector_radius", 0.4)), link)
        outline, left, right = band_outline(line, tangents, width)
        ax.add_patch(PathPatch(outline, facecolor=spec.get("color", color_of[source]), edgecolor="none", lw=0, zorder=2))
        for side in (left, right):
            ax.plot(*side.T, color="#404040", lw=0.6, zorder=2.1, solid_capstyle="butt")
        label = spec.get("label", {})
        segment = label.get("segment", 0)
        a, b = points[segment], points[segment + 1]
        at = a + (b - a) * label.get("at", 0.5)
        horizontal = abs(b[1] - a[1]) < 1e-9
        side = label.get("side", "above" if horizontal else "right")
        gap = width / 2 + 0.12
        offset = {"above": (0, gap), "below": (0, -gap), "left": (-gap, 0), "right": (gap, 0)}[side]
        dx, dy = label.get("shift", [0, 0])
        name = spec.get("name", flows_of[source][i].entry.get("name", link))
        text = ax.text(at[0] + offset[0] + dx, at[1] + offset[1] + dy, f"{name}\n{format_kwh(value, canvas['mwh_from_kwh'])}{dagger(flows_of[source][i])}",
                       ha={"left": "right", "right": "left"}.get(side, "center"), va={"above": "bottom", "below": "top"}.get(side, "center"),
                       fontsize=canvas["fontsize"], zorder=6)
        connectors.append(Connector(link, outline, line, tangents, width, text))
    return connectors


def place_trees(layout: dict, diagrams: list, index_of: dict[str, int]) -> None:
    """Move every tree of sub-diagrams that has a member with `at: [x, y]` so that member's centre sits there.

    matplotlib.sankey puts every unconnected sub-diagram at the origin. A system with two trees
    (the electricity meter's and a fuel meter's) needs the second one moved, and a tree whose root
    is a source in front of the interesting node (the PV in front of the meter) is easiest to place
    by that node. The outline, tips, title anchor and labels of the whole tree move together; one
    `at` per tree.
    """
    root_of: dict[str, str] = {}
    for diagram in layout["diagrams"]:
        root_of[diagram["id"]] = root_of[diagram["prior"]] if "prior" in diagram else diagram["id"]
    anchors: dict[str, dict] = {}
    for diagram in layout["diagrams"]:
        if "at" in diagram:
            if root_of[diagram["id"]] in anchors:
                raise LayoutError(f"{diagram['id']}: a second `at` in the tree of {root_of[diagram['id']]}")
            anchors[root_of[diagram["id"]]] = diagram
    for root, anchor in anchors.items():
        offset = np.array(anchor["at"], dtype=float) - np.array(diagrams[index_of[anchor["id"]]].text.get_position())
        for diagram in layout["diagrams"]:
            if root_of[diagram["id"]] != root:
                continue
            drawn = diagrams[index_of[diagram["id"]]]
            path = drawn.patch.get_path()
            drawn.patch.set_path(Path(path.vertices + offset, path.codes))
            drawn.tips[:] = drawn.tips + offset
            for text in [drawn.text, *drawn.texts]:
                text.set_position(np.array(text.get_position()) + offset)


def style_labels(ax, canvas, layout, diagrams, flows_of, pitch: float, metrics_of: dict[str, str]) -> list:
    """Place the sub-diagram titles (with their metric line) and style every flow label.

    Returns the titles and metric lines as (sub-diagram id, text) pairs for the overlap check.

    A label is anchored on the side of its arrow facing away from the trunk, so it never covers the
    arrow; an input's label moves out by its notch depth, since matplotlib anchors it at the notch's
    inner point.
    """
    title_texts = []
    for diagram, drawn in zip(layout["diagrams"], diagrams):
        dx, dy = diagram.get("title_offset", [0, 0])
        x, y = drawn.text.get_position()
        metric = metrics_of.get(diagram["id"])
        title_texts.append((diagram["id"], ax.text(x + dx, y + dy + (0.06 if metric else 0), diagram["title"], ha="center", va="bottom" if metric else "center",
                                                   fontsize=canvas["title_fontsize"], fontweight="bold", color="#1a1a1a", zorder=5)))
        if metric:
            title_texts.append((diagram["id"], ax.text(x + dx, y + dy - 0.06, metric, ha="center", va="top", fontsize=canvas["fontsize"], color="#1a1a1a", zorder=5)))
        drawn.text.set_visible(False)
        for flow, text, angle in zip(flows_of[diagram["id"]], drawn.texts, drawn.angles):
            dx, dy = flow.entry.get("label", [0, 0])
            x, y = text.get_position()
            text.set_position((x + dx, y + dy))
            if angle is not None and not flow.entry.get("inside"):
                # Anchor the label on the side facing away from the arrow, so it never covers it.
                away = int(round(angle + (0 if flow.value_kwh < 0 else 2))) % 4  # 0 right, 1 up, 2 left, 3 down
                text.set_ha({0: "left", 2: "right"}.get(away, "center"))
                text.set_va({1: "bottom", 3: "top"}.get(away, "center"))
                if flow.value_kwh > 0:
                    notch = abs(flow.drawn_kwh) / canvas["kwh_per_unit"] / 2 * pitch
                    text.set_position(np.array(text.get_position()) + DIRECTIONS[away] * notch)
            text.set_fontsize(canvas["fontsize"])
            text.set_zorder(6)
            if flow.entry.get("ha"):
                text.set_ha(flow.entry["ha"])
            if flow.entry.get("va"):
                text.set_va(flow.entry["va"])
            if flow.entry.get("stub"):
                text.set_style("italic")
                text.set_color("#555555")
            if flow.entry.get("inside"):
                text.set_color(flow.entry.get("color", "white"))
                text.set_fontweight("bold")
    return title_texts


def load_inputs(run_dir: str, layout_file: str) -> tuple[dict, dict, dict]:
    """Read the run's overall Sankey view and balance report and the layout, with the style applied.

    The style file named by `extends` (relative to the layout) supplies canvas defaults, which the
    layout's own canvas overrides key by key. A sub-diagram without `color` or `title` takes them
    from `kinds`, looked up by the component's class in the balance report, then by its name; a
    flow without `name` takes the display name of its port (the link label's last dotted part)
    from `port_names`. A sub-diagram without `id` is named after its component.
    """
    for candidate in (os.path.join(run_dir, "energy_sankeys", "energy_sankey.json"), os.path.join(run_dir, "energy_sankey.json")):
        if os.path.exists(candidate):
            with open(candidate, encoding="utf-8") as handle:
                view = json.load(handle)["overall"]
            break
    else:
        raise LayoutError(f"no energy_sankey.json in {run_dir}")
    with open(os.path.join(run_dir, "balance_report.json"), encoding="utf-8") as handle:
        balance = json.load(handle)
    kpis: dict = {}
    if os.path.exists(os.path.join(run_dir, "all_kpis.json")):
        with open(os.path.join(run_dir, "all_kpis.json"), encoding="utf-8") as handle:
            kpis = json.load(handle)
    configs: dict = {}
    if os.path.exists(os.path.join(run_dir, "realized.energy_system.yaml")):
        with open(os.path.join(run_dir, "realized.energy_system.yaml"), encoding="utf-8") as handle:
            realized = yaml.safe_load(handle)
        configs = {name: (spec or {}).get("config", {}) or {} for name, spec in (realized.get("components") or {}).items()}
    with open(layout_file, encoding="utf-8") as handle:
        layout = yaml.safe_load(handle)
    style: dict = {}
    if "extends" in layout:
        with open(os.path.join(os.path.dirname(layout_file), layout["extends"]), encoding="utf-8") as handle:
            style = yaml.safe_load(handle)
    canvas = {**style.get("canvas", {}), **layout.get("canvas", {})}
    canvas["sankey"] = {**style.get("canvas", {}).get("sankey", {}), **layout.get("canvas", {}).get("sankey", {})}
    layout["canvas"] = canvas
    for key in ("footnote", "title_template"):
        layout.setdefault(key, style.get(key, ""))
    layout["metrics"] = {**style.get("metrics", {}), **layout.get("metrics", {})}
    layout["_kpis"], layout["_configs"] = kpis, configs
    setup = os.path.splitext(os.path.basename(layout_file))[0]
    layout.setdefault("title", layout["title_template"].format(setup=setup))
    layout["footnote"] = f"{layout['footnote']} Balance verdict of the run: {balance['verdict']}.".strip()
    class_of = {c["component"]: c["class"] for c in balance["components"]}
    class_of.update({f"undeclared: {c['component']}": "undeclared" for c in balance.get("undeclared", [])})
    layout["_class_of"] = class_of
    kinds = style.get("kinds", {})
    layout["port_names"] = {**style.get("port_names", {}), **layout.get("port_names", {})}
    for diagram in layout["diagrams"]:
        kind = kinds.get(class_of.get(diagram["component"], ""), kinds.get(diagram["component"], {}))
        diagram.setdefault("id", diagram["component"])
        for key in ("color", "title"):
            if key not in diagram:
                if key not in kind:
                    raise LayoutError(f"{diagram['component']}: no {key} in the layout and none in the style for class {class_of.get(diagram['component'])!r}")
                diagram[key] = kind[key]
    return view, balance, layout


def render_metric(template: str, names: dict) -> str:
    """Fill a metric template: each {expression:format} is evaluated over the port values in `names`.

    Example: "SPF {(MassFlowOutputSH+MassFlowOutputDHW)/(ElectricalInputPowerSH+ElectricalInputPowerDHW):.2f}".
    Port values are absolute kWh, keyed by the port (the link label's last dotted part); `cfg` is the
    component's configuration from the run's realized energy system. A template whose ports are
    missing (or whose denominator is zero) yields no metric line.
    """
    out, pos = [], 0
    while (start := template.find("{", pos)) >= 0:
        end = template.index("}", start)
        expression, _, fmt = template[start + 1:end].rpartition(":") if ":" in template[start + 1:end] else (template[start + 1:end], "", "")
        try:
            value = eval(expression, {"__builtins__": {}}, names)  # noqa: S307 - templates come from our own style file
        except (NameError, ZeroDivisionError, KeyError, TypeError):
            return ""
        out.append(template[pos:start] + format(value, fmt))
        pos = end + 1
    return "".join(out) + template[pos:]


def node_metrics(layout: dict, flows_of: dict[str, list[Flow]], class_of: dict, configs: dict) -> dict[str, str]:
    """Return the metric line of every sub-diagram whose class has a template in the style's `metrics`.

    The values are the sub-diagram's drawn flows, including links cut from the drawing (the PV's
    sunlight), so a metric is always computed from the same numbers the picture shows.
    """
    result = {}
    for diagram in layout["diagrams"]:
        template = layout.get("metrics", {}).get(class_of.get(diagram["component"], ""))
        if not template or diagram.get("metrics_off"):
            continue
        names = {"cfg": configs.get(diagram["component"], {})}
        for flow in flows_of[diagram["id"]]:
            if len(flow.links) == 1:
                port = flow.links[0].rsplit(".", 1)[-1]
                names[port] = names.get(port, 0.0) + abs(flow.value_kwh)
        line = render_metric(template, names)
        if line:
            result[diagram["id"]] = line
    return result


def results_caption(kpis: dict, view: dict) -> str:
    """Return the caption line with the run's key results, from all_kpis.json and the drawn flows."""
    flat = {key: item.get("value") for building in kpis.values() for category in building.values() for key, item in category.items()}

    def kpi(prefix):
        return next((value for key, value in flat.items() if key.startswith(prefix)), None)

    def link(port):
        return sum(l["value_kwh"] for l in view["links"] if l["label"].endswith("." + port))

    parts = [f"grid import {format_kwh(kpi('Total energy from grid') or 0, 10000)}", f"grid export {format_kwh(kpi('Total energy to grid') or 0, 10000)}",
             f"self-consumption {kpi('Self-consumption rate of electricity') or 0:.1f} %", f"self-sufficiency {kpi('Self-sufficiency rate of electricity') or 0:.1f} %"]
    if link("HeatReceivedInWatt"):
        parts.append(f"heat delivered to the rooms {format_kwh(link('HeatReceivedInWatt'), 10000)}")
    if link("HeatDrawnForCoolingInWatt"):
        parts.append(f"heat removed by cooling {format_kwh(link('HeatDrawnForCoolingInWatt'), 10000)}")
    return "Run results: " + " · ".join(parts) + " (rates from all_kpis.json)."


def mark_errors(ax, layout, diagrams, index_of, flows_of, canvas) -> None:
    """Draw every flow with `error:` as an error marker: red label in a red box, red outline on the arrow."""
    scale = 1.0 / canvas["kwh_per_unit"]
    for diagram in layout["diagrams"]:
        drawn = diagrams[index_of[diagram["id"]]]
        for flow, text, tip, angle in zip(flows_of[diagram["id"]], drawn.texts, drawn.tips, drawn.angles):
            if not flow.entry.get("error") or angle is None:
                continue
            text.set_text(f"{flow.entry['error']}\n{format_kwh(flow.value_kwh, canvas['mwh_from_kwh'])}{dagger(flow)}")
            text.set_color("#c62828")
            text.set_bbox({"boxstyle": "round,pad=0.3", "facecolor": "white", "edgecolor": "#c62828", "linewidth": 1.2})
            d = direction_of(angle)
            n = np.array([-d[1], d[0]])
            width = abs(flow.drawn_kwh) * scale
            start = np.array(tip) - d * (width / 2 * 0.7)
            end = start + d * (flow.entry["pathlength"] + 0.3)
            corners = [start + n * (width / 2 + 0.08), end + n * (width / 2 + 0.08), end - n * (width / 2 + 0.08), start - n * (width / 2 + 0.08)]
            ax.add_patch(PathPatch(Path(corners + corners[:1], [Path.MOVETO] + [Path.LINETO] * 3 + [Path.CLOSEPOLY]),
                                   facecolor="none", edgecolor="#c62828", linewidth=1.4, linestyle="--", zorder=4))


NOTE_COLORS = {"ok": None, "warn": "#d35400", "error": "#c62828"}


def _bottom_in_data(ax, text) -> float:
    """The lower edge of a drawn text, in data coordinates."""
    renderer = ax.figure.canvas.get_renderer()
    box = text.get_window_extent(renderer)
    return ax.transData.inverted().transform((box.x0, box.y0))[1]


def _note_text(ax, x, y, note: dict, canvas: dict, ha: str, base_color: str, boxed: bool) -> list:
    """Draw one note below (x, y) and return its texts.

    A note is a value line; one that carries a warning gets a numbered marker after it ("⚠3", orange for a
    plausibility warning, red for an error) that points to its entry in the warnings box. The old style, a
    coloured line with a small `detail` line, is still drawn when a note has `detail` and no `marker`.
    """
    status = note.get("status", "ok")
    bbox = {"boxstyle": "round,pad=0.15", "facecolor": "white", "edgecolor": "none", "alpha": 0.9} if boxed else None
    if "marker" in note or status == "ok":
        color = "#1a1a1a" if (boxed or base_color == "white") else base_color
        main = ax.text(x, y, note["text"], ha=ha, va="top", fontsize=canvas["fontsize"], color=color, zorder=7, bbox=bbox)
        texts = [main]
        if "marker" in note:
            renderer = ax.figure.canvas.get_renderer()
            box = main.get_window_extent(renderer)
            right, top = ax.transData.inverted().transform((box.x1, box.y1))
            texts.append(ax.text(right + 0.12, top, f"\u26a0{note['marker']}", ha="left", va="top", fontsize=canvas["fontsize"], fontweight="bold",
                                 color=NOTE_COLORS[status] or "#d35400", zorder=7, bbox=bbox))
        return texts
    color = NOTE_COLORS[status] or base_color
    if boxed and color == "white":
        color = "#1a1a1a"
    main = ax.text(x, y, "\u26a0 " + note["text"], ha=ha, va="top", fontsize=canvas["fontsize"], color=color, zorder=7, bbox=bbox, fontweight="bold")
    texts = [main]
    if note.get("detail"):
        texts.append(ax.text(x, _bottom_in_data(ax, main) - 0.07, note["detail"], ha=ha, va="top", fontsize=canvas["fontsize"] - 1.5,
                             color=color if color != "#1a1a1a" else "#555555", zorder=7, bbox=bbox, style="italic"))
    return texts


def draw_notes(ax, fig, canvas, layout, diagrams, index_of, flows_of, title_texts) -> list:
    """Draw the `notes` of every sub-diagram under its title and metric, and the `notes` of flows under their labels.

    A note is {text, status: ok | warn | error, detail}: warn draws it orange with a marker, error red, and
    `detail` adds a small line (the plausibility range and its source). Returns (id, text) pairs, so the
    overlap check treats them like titles of their own sub-diagram.
    """
    drawn_texts = []
    for diagram in layout["diagrams"]:
        drawn = diagrams[index_of[diagram["id"]]]
        own = [t for i, t in title_texts if i == diagram["id"]]
        if diagram.get("notes"):
            x = own[0].get_position()[0]
            y = min(_bottom_in_data(ax, t) for t in own) - 0.05
            for note in diagram["notes"]:
                texts = _note_text(ax, x, y, note, canvas, "center", "#1a1a1a", boxed=True)
                drawn_texts += [(diagram["id"], t) for t in texts]
                y = _bottom_in_data(ax, texts[-1]) - 0.04
        for flow, label in zip(flows_of[diagram["id"]], drawn.texts):
            if not flow.entry.get("notes") or not label.get_text():
                continue
            x = label.get_position()[0]
            y = _bottom_in_data(ax, label) - 0.04
            for note in flow.entry["notes"]:
                texts = _note_text(ax, x, y, note, canvas, label.get_ha(), label.get_color(), boxed=bool(flow.entry.get("inside")))
                drawn_texts += [(flow.entry.get("on_bands", [diagram["id"]]), t) for t in texts] if flow.entry.get("inside") else [(None, t) for t in texts]
                y = _bottom_in_data(ax, texts[-1]) - 0.04
    return drawn_texts


def draw_unmet(ax, canvas, layout, diagrams, index_of, min_kwh: float):
    """Draw each `unmet` entry as a red stub arrow out of its sub-diagram, labelled "not delivered".

    An entry is {diagram, value_kwh, label, offset: [dx, dy] from the sub-diagram's centre, length,
    direction: right | down | up}; a zero value draws nothing. Returns the label texts (as (id, text)
    pairs) and the arrows (for the overlap check).
    """
    texts, patches = [], []
    for entry in layout.get("unmet", []):
        if entry["value_kwh"] <= 0:
            continue
        drawn = diagrams[index_of[entry["diagram"]]]
        start = np.array(drawn.text.get_position()) + np.array(entry.get("offset", [0, 0]))
        d = {"right": np.array([1.0, 0]), "down": np.array([0, -1.0]), "up": np.array([0, 1.0])}[entry.get("direction", "right")]
        width = max(entry["value_kwh"], min_kwh) / canvas["kwh_per_unit"]
        arrow = FancyArrow(*start, *(d * entry.get("length", 1.5)), width=width, head_width=width + 0.2, head_length=0.25,
                           length_includes_head=True, facecolor="#c62828", edgecolor="#c62828", zorder=4)
        ax.add_patch(arrow)
        patches.append((f"unmet {entry['diagram']}", arrow))
        tip = start + d * (entry.get("length", 1.5) + 0.15)
        ha, va = {"right": ("left", "center"), "down": ("center", "top"), "up": ("center", "bottom")}[entry.get("direction", "right")]
        dagger_mark = " \u2020" if entry["value_kwh"] < min_kwh else ""
        marker = f"  \u26a0{entry['marker']}" if "marker" in entry else ""
        texts.append((entry["diagram"], ax.text(*tip, f"{entry.get('label', 'not delivered')}{marker}\n{format_kwh(entry['value_kwh'], canvas['mwh_from_kwh'])}{dagger_mark}",
                                                ha=ha, va=va, fontsize=canvas["fontsize"], color="#c62828", fontweight="bold", zorder=7)))
    return texts, patches


WARNING_FONT_PT = 8.5
WARNING_LINE_IN = WARNING_FONT_PT * 1.32 / 72


def warning_lines(warnings: list, chars: int) -> list[list[tuple[str, str, str]]]:
    """Wrap every warning into (text, style, colour) lines: a bold heading, the context, the source.

    The heading is "⚠n  component · value (range …)"; errors are red, plausibility warnings orange.
    """
    entries = []
    for w in warnings:
        color = NOTE_COLORS[w["severity"]]
        lines = [(f"\u26a0{w['n']}  {w['component']} \u00b7 {w['title']}", "bold", color)]
        lines += [(line, "normal", "#1a1a1a") for line in textwrap.wrap(w["context"], chars)]
        lines += [(line, "italic", "#555555") for line in textwrap.wrap("Source: " + w["source"], chars)]
        entries.append(lines)
    return entries


def split_columns(entries: list, columns: int) -> list[list]:
    """Distribute whole entries over columns in order, balancing the number of lines."""
    total = sum(len(e) + 1 for e in entries)
    result, current, count = [], [], 0
    for entry in entries:
        if current and count + len(entry) / 2 > total / columns * (len(result) + 1) and len(result) < columns - 1:
            result.append(current)
            current = []
        current.append(entry)
        count += len(entry) + 1
    result.append(current)
    return result


def panel_height_in(panel: dict, width_in: float) -> float:
    """The panel height that fits its data rows and its wrapped warnings."""
    rows = max((sum(len(sec["rows"]) + 1.6 for sec in slot) for slot in panel_slots(panel)), default=0)
    need = rows * 0.19 + 0.3
    if panel.get("warnings"):
        box = panel.get("warnings_width", 0.6) * 0.98 * width_in
        chars = int(box / panel.get("warning_columns", 2) * 72 / (WARNING_FONT_PT * 0.6)) - 3
        entries = warning_lines(panel["warnings"], chars)
        cols = split_columns(entries, panel.get("warning_columns", 2))
        need = max(need, max(sum(len(e) + 0.6 for e in col) for col in cols) * WARNING_LINE_IN + 0.55)
    return max(panel.get("height_in", 1.6), need)


def panel_slots(panel: dict) -> list[list[dict]]:
    """The data sections, stacked into `data_columns` slots in order."""
    sections = panel["columns"]
    slots = panel.get("data_columns", len(sections))
    per = -(-len(sections) // slots)
    return [sections[k:k + per] for k in range(0, len(sections), per)]


def draw_panel(fig, panel: dict, height_in: float, foot_in: float, panel_in: float, width_in: float) -> None:
    """Draw the panel below the canvas: data sections on the left, the warnings box on the right.

    Data sections are a bold heading over "name  value" rows. The warnings box collects every warning of
    the figure, in the order the layout gives (by component, errors first), each with its marker number,
    value and range, context and source, wrapped to the box width in `warning_columns` columns.
    """
    top = (foot_in + panel_in - 0.1) / height_in
    line = 0.19 / height_in
    warn_frac = panel.get("warnings_width", 0.6) if panel.get("warnings") else 0.0
    data_frac = 0.98 - warn_frac * 0.98
    slots = panel_slots(panel)
    width = data_frac / len(slots)
    fig.add_artist(plt.Line2D([0.01, 0.99], [top + 0.06 / height_in] * 2, color="#bbbbbb", lw=0.8, transform=fig.transFigure))
    for k, slot in enumerate(slots):
        x = 0.01 + k * width
        y = top
        for section in slot:
            fig.text(x, y, section["title"], fontsize=10, fontweight="bold", ha="left", va="top", color="#1a1a1a")
            for r, (name, value) in enumerate(section["rows"], start=1):
                fig.text(x, y - r * line, name, fontsize=9, ha="left", va="top", color="#444444")
                fig.text(x + width - 0.015, y - r * line, value, fontsize=9, ha="right", va="top", color="#1a1a1a")
            y -= (len(section["rows"]) + 1.6) * line
    if not warn_frac:
        return
    box_x0 = 0.01 + data_frac + 0.005
    box_w = 0.99 - box_x0
    box_bottom = (foot_in + 0.05) / height_in
    fig.add_artist(FancyBboxPatch((box_x0, box_bottom), box_w, top + 0.04 / height_in - box_bottom, boxstyle="round,pad=0.004",
                                  transform=fig.transFigure, facecolor="#fff8f0", edgecolor="#d35400", linewidth=1.0, zorder=0))
    fig.text(box_x0 + 0.006, top - 0.02 / height_in, f"Warnings ({len(panel['warnings'])}) \u2014 by component, errors (red) before plausibility warnings (orange)",
             fontsize=10, fontweight="bold", ha="left", va="top", color="#1a1a1a")
    columns = panel.get("warning_columns", 2)
    chars = int(box_w * width_in / columns * 72 / (WARNING_FONT_PT * 0.6)) - 3
    wline = WARNING_LINE_IN / height_in
    for c, column in enumerate(split_columns(warning_lines(panel["warnings"], chars), columns)):
        x = box_x0 + 0.008 + c * box_w / columns
        y = top - 0.30 / height_in
        for entry in column:
            for text, style, color in entry:
                fig.text(x, y, text, fontsize=WARNING_FONT_PT, ha="left", va="top", color=color,
                         fontweight="bold" if style == "bold" else "normal", style="italic" if style == "italic" else "normal")
                y -= wline
            y -= 0.6 * wline


def draw(run_dir: str, layout_file: str, stem: str) -> int:
    """Draw the diagram, write PNG/PDF/SVG and return the number of overlaps found."""
    view, _, layout = load_inputs(run_dir, layout_file)
    canvas = layout["canvas"]
    links_by_component, other_end = incident_links(view, layout.get("exclude_components", {}))

    layout_components = [d["component"] for d in layout["diagrams"]]
    missing = sorted(set(links_by_component) - set(layout_components))
    unknown = sorted(set(layout_components) - set(links_by_component))
    if missing or unknown:
        raise LayoutError(f"components without a sub-diagram: {missing}; sub-diagrams naming no component of the run: {unknown}")

    width_in = canvas["width_in"]
    span_x = canvas["xlim"][1] - canvas["xlim"][0]
    span_y = canvas["ylim"][1] - canvas["ylim"][0]
    panel = layout.get("panel")
    if panel:
        # Inches from the top: title, the canvas (equal aspect), the data panel, the caption.
        axes_in = width_in * 0.98 * span_y / span_x
        title_in, panel_in, foot_in = 0.55, panel_height_in(panel, width_in), 0.7
        height_in = title_in + axes_in + panel_in + foot_in
        fig = plt.figure(figsize=(width_in, height_in), dpi=canvas["dpi"])
        ax = fig.add_axes([0.01, (foot_in + panel_in) / height_in, 0.98, axes_in / height_in])
    else:
        height_in = width_in * 0.98 * span_y / span_x / 0.905  # equal aspect: the figure takes the canvas's proportions
        fig = plt.figure(figsize=(width_in, height_in), dpi=canvas["dpi"])
        ax = fig.add_axes([0.01, 0.045, 0.98, 0.905])
    ax.set_aspect("equal", adjustable="box")
    ax.axis("off")
    sankey = Sankey(ax=ax, scale=1.0 / canvas["kwh_per_unit"], unit=None, format="", tolerance=1e-6, **canvas["sankey"])

    index_of: dict[str, int] = {}
    flows_of: dict[str, list[Flow]] = {}
    px_per_unit = width_in * canvas["dpi"] * 0.98 / span_x
    min_kwh = canvas.get("min_band_px", 0) / px_per_unit * canvas["kwh_per_unit"]
    for number, diagram in enumerate(layout["diagrams"]):
        flows = resolve_flows(diagram, links_by_component[diagram["component"]], canvas)
        for flow in flows:
            if "name" not in flow.entry:
                flow.entry["name"] = (display_name(flow.links[0], flow.value_kwh, other_end.get((diagram["component"], flow.links[0]), ""), layout["port_names"])
                                      if len(flow.links) == 1 else "other")
        flows_of[diagram["id"]] = flows
        kwargs = {}
        if "prior" in diagram:
            prior_id = diagram["prior"]
            if prior_id not in index_of:
                raise LayoutError(f"{diagram['id']}: prior {prior_id!r} is not an earlier sub-diagram")
            link = diagram["connect"]
            prior_flows = flows_of[prior_id]
            a = [i for i, f in enumerate(prior_flows) if f.links == [link] and f.value_kwh < 0]
            b = [i for i, f in enumerate(flows) if f.links == [link] and f.value_kwh > 0]
            if len(a) != 1 or len(b) != 1:
                raise LayoutError(f"{diagram['id']}: connect {link!r} must be an output of {prior_id} and an input here")
            kwargs = {"prior": index_of[prior_id], "connect": (a[0], b[0])}
        for flow in flows:
            flow.drawn_kwh = math.copysign(max(abs(flow.value_kwh), min_kwh), flow.value_kwh)
        labels = [f"{f.entry.get('name', f.links[0] if f.links else 'residual')}\n{format_kwh(f.value_kwh, canvas['mwh_from_kwh'])}{dagger(f)}"
                  if not f.entry.get("source") else "" for f in flows]
        if kwargs:
            labels[kwargs["connect"][1]] = ""  # the prior's output already labels a connection
        elif "rotation" in diagram:
            kwargs = {"rotation": diagram["rotation"]}
        sankey.add(
            patchlabel="",
            flows=[f.drawn_kwh for f in flows],
            orientations=[f.entry["orientation"] for f in flows],
            pathlengths=[f.entry["pathlength"] for f in flows],
            labels=labels,
            trunklength=diagram["trunklength"],
            facecolor=diagram["color"],
            edgecolor="#404040",
            linewidth=0.6,
            **kwargs,
        )
        index_of[diagram["id"]] = number

    cross_links = find_cross_links(layout, flows_of)
    mode = check_cross_links(layout, canvas, cross_links)

    diagrams = sankey.finish()  # finish() fits the axes to the drawing; the layout's canvas wins
    place_trees(layout, diagrams, index_of)
    ax.set_xlim(*canvas["xlim"])
    ax.set_ylim(*canvas["ylim"])
    for diagram in layout["diagrams"]:
        drawn = diagrams[index_of[diagram["id"]]]
        for k, flow in enumerate(flows_of[diagram["id"]]):
            if flow.entry.get("source"):
                flatten_input_notch(drawn.patch, np.array(drawn.tips[k]), direction_of(drawn.angles[k]), abs(flow.drawn_kwh) / canvas["kwh_per_unit"], sankey.pitch)
    if mode == "connectors":
        flatten_parallel_connections(layout, sankey, diagrams, index_of, flows_of, cross_links)
    metrics_of = node_metrics(layout, flows_of, layout["_class_of"], layout["_configs"])
    title_texts = style_labels(ax, canvas, layout, diagrams, flows_of, sankey.pitch, metrics_of)
    mark_errors(ax, layout, diagrams, index_of, flows_of, canvas)
    title_texts += draw_notes(ax, fig, canvas, layout, diagrams, index_of, flows_of, title_texts)
    unmet_texts, unmet_patches = draw_unmet(ax, canvas, layout, diagrams, index_of, min_kwh)
    title_texts += unmet_texts
    connectors = draw_connectors(ax, layout, canvas, sankey, diagrams, index_of, flows_of, cross_links) if mode == "connectors" else []
    fig.suptitle(layout.get("title", ""), fontsize=14, y=1 - 0.2 / height_in if panel else 0.985)
    if panel:
        draw_panel(fig, panel, height_in, foot_in, panel_in, width_in)
    footnote = layout.get("footnote", "")
    if any(dagger(f) for flows in flows_of.values() for f in flows):
        footnote += f" † drawn at the minimum width of {canvas.get('min_band_px', 0):g} px, not to scale."
    if layout["_kpis"]:
        footnote += "\n" + results_caption(layout["_kpis"], view)
    fig.text(0.01, 0.06 / height_in if panel else 0.006, footnote, fontsize=9, color="#555555", ha="left", va="bottom", linespacing=1.5)

    overlaps = report_overlaps(fig, ax, diagrams, layout["diagrams"], flows_of, title_texts, connectors, unmet_patches)
    for extension in ("png", "pdf", "svg"):
        fig.savefig(f"{stem}.{extension}", dpi=canvas["dpi"], facecolor="white")
    return overlaps


def report_overlaps(fig, ax, diagrams, layout_diagrams, flows_of, title_texts, connectors, extra_patches=()) -> int:
    """Print every overlap: label/label, label/band, connector band/band, and clipped labels.

    Flow labels are checked against all sub-diagram and connector bands except the sub-diagrams
    their layout entry lists in `on_bands` (a label drawn inside a band on purpose); a title is
    checked against the patches of the other sub-diagrams only (it sits inside its own trunk on
    purpose). A connector band is checked, without its two ends, against every sub-diagram and
    every other connector.
    """
    renderer = fig.canvas.get_renderer()
    labelled = []
    for spec, drawn in zip(layout_diagrams, diagrams):
        for number, text in enumerate(drawn.texts):
            if text.get_text():
                allowed = flows_of[spec["id"]][number].entry.get("on_bands", [])
                labelled.append((f"{spec['id']}[{number}] {text.get_text().splitlines()[0]}", text, allowed))
    for diagram_id, text in title_texts:
        own = diagram_id if isinstance(diagram_id, list) else [diagram_id]
        labelled.append((f"{own[0]} title/note: {text.get_text().splitlines()[0][:30]}", text, own))
    for connector in connectors:
        labelled.append((f"connector {connector.link} label", connector.label, []))
    boxes = [(name, text.get_window_extent(renderer).expanded(1.02, 1.05), own) for name, text, own in labelled]
    count = 0
    for i, (name_a, box_a, _) in enumerate(boxes):
        for name_b, box_b, _ in boxes[i + 1:]:
            if box_a.overlaps(box_b):
                print(f"OVERLAP label/label: {name_a} <> {name_b}")
                count += 1
    bands = [(spec["id"], drawn.patch.get_path().transformed(drawn.patch.get_transform())) for spec, drawn in zip(layout_diagrams, diagrams)]
    bands += [(f"connector {c.link}", c.outline.transformed(ax.transData)) for c in connectors]
    bands += [(name, patch.get_path().transformed(patch.get_transform())) for name, patch in extra_patches]
    for name, box, own in boxes:
        for band_id, path in bands:
            if band_id not in own and path.intersects_bbox(box, filled=True):
                print(f"OVERLAP label/band: {name} <> band {band_id}")
                count += 1
    for connector in connectors:
        trimmed = trimmed_outline(connector, trim=0.3)
        if trimmed is None:
            continue
        trimmed = trimmed.transformed(ax.transData)
        for band_id, path in bands:
            if band_id != f"connector {connector.link}" and trimmed.intersects_path(path, filled=True):
                print(f"OVERLAP band/band: connector {connector.link} <> band {band_id}")
                count += 1
    axbox = ax.get_window_extent(renderer)
    for name, box, _ in boxes:
        if not (axbox.x0 <= box.x0 and box.x1 <= axbox.x1 and axbox.y0 <= box.y0 and box.y1 <= axbox.y1):
            print(f"CLIPPED: {name}")
            count += 1
    print(f"{count} overlaps")
    return count


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    sys.exit(1 if draw(sys.argv[1], sys.argv[2], sys.argv[3]) else 0)
