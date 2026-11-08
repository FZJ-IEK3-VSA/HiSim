"""Labels of the Sankey figure: text sizes, candidate positions, greedy placement with repair, and the overlap check.

Every label is a box in canvas units. Text sizes come from ``matplotlib.textpath.TextPath`` at the label's font
size in DejaVu Sans, converted to u through the figure's fixed pixels per unit, so they need no canvas and are the
same on every machine. A label tries its candidates in order and takes the first with the lowest score: 1,000 per
overlap with a placed label or a band it is not drawn inside on purpose, plus its distance from the first candidate.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field, replace
from typing import ClassVar, Dict, List, Sequence, Tuple

from matplotlib.font_manager import FontProperties
from matplotlib.textpath import TextPath

from hisim.postprocessing.energy_balance.figure.geometry import Box, Direction
from hisim.postprocessing.energy_balance.figure.layout import Branch, Frame, LayoutConstants

Point = Tuple[float, float]


@dataclass(frozen=True)
class TextBlock:
    """Lines of text drawn as one label: the font size in pt, how many leading lines are bold, and the colour."""

    lines: Tuple[str, ...]
    font_pt: float
    bold_lines: int = 0
    color: str = "#1a1a1a"


@dataclass
class TextMeasure:
    """Measures text blocks in canvas units; caches each line's width, since a pass measures the same texts often."""

    constants: LayoutConstants
    cache: Dict[Tuple[str, float, bool], float] = field(default_factory=dict)

    #: The font of every text of the figure, matplotlib's bundled default.
    FONT_FAMILY: ClassVar[str] = "DejaVu Sans"
    #: The height of one line as a multiple of the font size (matplotlib's line spacing 1.2 plus the descent).
    LINE_HEIGHT_FACTOR: ClassVar[float] = 1.25
    #: Added to every measured width, in u: the rendered glyphs reach up to about 0.05 u past the path's advance.
    WIDTH_PAD_IN_UNITS: ClassVar[float] = 0.08

    def line_width_pt(self, text: str, font_pt: float, bold: bool) -> float:
        """Return the advance width of one line of text, in pt."""
        key = (text, font_pt, bold)
        if key not in self.cache:
            prop = FontProperties(family=TextMeasure.FONT_FAMILY, weight="bold" if bold else "normal")
            extents = TextPath((0, 0), text, size=font_pt, prop=prop).get_extents() if text.strip() else None
            self.cache[key] = float(extents.x1) if extents is not None else 0.0
        return self.cache[key]

    def size(self, block: TextBlock) -> Tuple[float, float]:
        """Return the (width, height) of a text block, in u."""
        units_per_pt = self.constants.dpi / 72.0 / self.constants.px_per_unit
        widths = [self.line_width_pt(line, block.font_pt, k < block.bold_lines) for k, line in enumerate(block.lines)]
        height = len(block.lines) * block.font_pt * TextMeasure.LINE_HEIGHT_FACTOR
        return max(widths, default=0.0) * units_per_pt + TextMeasure.WIDTH_PAD_IN_UNITS, height * units_per_pt


@dataclass(frozen=True)
class Candidate:
    """One possible position of a label: its box, the alignment of its lines, and its own lines if any.

    ``lines`` holds the text when it differs from the label's own (the name wrapped to two lines); empty means the
    label's lines.
    """

    box: Box
    align: str
    lines: Tuple[str, ...] = ()


@dataclass(frozen=True)
class LabelSpec:
    """A label to place: its key, text, candidates, the bands it may overlap and its order weight.

    Attributes:
        key: "flow:<flow id>", "link:<link id>" or "title:<node>".
        block: The text.
        candidates: The positions to try, the preferred first.
        exempt: Owner keys of bands the label may lie on (its own trunk, the band it is written inside).
        weight: Labels of wider bands are placed first.
        inside: Whether the first candidate lies inside a band (drawn white and bold there).
        grows: What the growth step lengthens when the label still overlaps: "stub:<flow id>",
            "connection:<node>" or "length:<node>".
    """

    key: str
    block: TextBlock
    candidates: Tuple[Candidate, ...]
    exempt: Tuple[str, ...]
    weight: float
    inside: bool
    grows: str


@dataclass(frozen=True)
class PlacedLabel:
    """A label at its chosen position."""

    key: str
    block: TextBlock
    box: Box
    align: str
    inside: bool
    grows: str
    exempt: Tuple[str, ...]


class Candidates:
    """The candidate positions of each kind of label."""

    @staticmethod
    def beside_point(point: Point, toward: Direction, size: Tuple[float, float], gap: float) -> Candidate:
        """Return the box of a label beside a point, ``gap`` u away in the given direction, anchored away from it.

        Example: toward east, the box's left edge is ``gap`` right of the point and the box is centred on its y.
        """
        width, height = size
        x, y = point
        if toward is Direction.E:
            return Candidate(Box(x + gap, y - height / 2, x + gap + width, y + height / 2), "left")
        if toward is Direction.W:
            return Candidate(Box(x - gap - width, y - height / 2, x - gap, y + height / 2), "right")
        if toward is Direction.N:
            return Candidate(Box(x - width / 2, y + gap, x + width / 2, y + gap + height), "center")
        return Candidate(Box(x - width / 2, y - gap - height, x + width / 2, y - gap), "center")

    @staticmethod
    def terminal(branch: Branch, variants: Sequence[Tuple[Tuple[float, float], Tuple[str, ...]]], gap: float) -> List[Candidate]:
        """Return the candidates of a terminal flow's label: beyond the tip, then beside the stub, then beside the tip.

        The list is repeated for each text variant given as (size, lines): the plain name, then the name wrapped.
        """
        result: List[Candidate] = []
        tx, ty = branch.tip
        sx, sy = branch.start
        middle = ((sx + tx) / 2, (sy + ty) / 2)
        half = branch.width / 2
        for size, lines in variants:
            variant = [Candidates.beside_point(branch.tip, branch.direction, size, gap)]
            for side in (branch.direction.turned_left(), branch.direction.turned_right()):
                offset = (middle[0] + side.vector[0] * half, middle[1] + side.vector[1] * half)
                variant.append(Candidates.beside_point(offset, side, size, gap))
            for side in (branch.direction.turned_left(), branch.direction.turned_right()):
                offset = (tx + side.vector[0] * half, ty + side.vector[1] * half)
                variant.append(Candidates.beside_point(offset, side, size, gap))
            result.extend(replace(candidate, lines=lines) for candidate in variant)
        return result

    @staticmethod
    def link(points: Sequence[Point], width: float, size: Tuple[float, float], gap: float, inside_allowed: bool) -> List[Candidate]:
        """Return the candidates of a link's label, the preferred first.

        First inside the band on its longest horizontal segment when it fits, then above, below, left and right of
        each segment's middle and beside its quarter points, from the longest segment to the shortest.
        """
        result: List[Candidate] = []
        segments = sorted(zip(points, points[1:]), key=lambda s: -(abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1])))
        label_width, label_height = size
        if inside_allowed:
            for (x_a, y_a), (x_b, y_b) in segments:
                if abs(y_a - y_b) < 1e-9 and abs(x_a - x_b) >= label_width + 2 * gap and width >= label_height + gap:
                    cx = (x_a + x_b) / 2
                    result.append(Candidate(Box(cx - label_width / 2, y_a - label_height / 2, cx + label_width / 2, y_a + label_height / 2), "center"))
                    break
        for (x_a, y_a), (x_b, y_b) in segments:
            middle = ((x_a + x_b) / 2, (y_a + y_b) / 2)
            horizontal = abs(y_a - y_b) < 1e-9
            order = (Direction.N, Direction.S, Direction.W, Direction.E) if horizontal else (Direction.E, Direction.W, Direction.N, Direction.S)
            for side in order:
                anchor = (middle[0] + side.vector[0] * width / 2, middle[1] + side.vector[1] * width / 2)
                result.append(Candidates.beside_point(anchor, side, size, gap))
            for fraction in (0.25, 0.75):
                quarter = (x_a + (x_b - x_a) * fraction, y_a + (y_b - y_a) * fraction)
                for side in order[:2]:
                    anchor = (quarter[0] + side.vector[0] * width / 2, quarter[1] + side.vector[1] * width / 2)
                    result.append(Candidates.beside_point(anchor, side, size, gap))
        return result

    @staticmethod
    def title(frame: Frame, size: Tuple[float, float], gap: float) -> List[Candidate]:
        """Return the candidates of a node's title block: centred in the trunk, then beside each of its four edges."""
        box = frame.box
        cx, cy = box.centre
        width, height = size
        result = [Candidate(Box(cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2), "center")]
        result.append(Candidates.beside_point((box.x1, cy), Direction.E, size, gap))
        result.append(Candidates.beside_point((box.x0, cy), Direction.W, size, gap))
        result.append(Candidates.beside_point((cx, box.y1), Direction.N, size, gap))
        result.append(Candidates.beside_point((cx, box.y0), Direction.S, size, gap))
        return result

    @staticmethod
    def wrapped(name: str, width_in_characters: int) -> str:
        """Return a label name wrapped to lines of at most the given characters (a name already on lines is kept)."""
        if "\n" in name:
            return name
        return "\n".join(textwrap.wrap(name, width_in_characters)) or name


@dataclass(frozen=True)
class Overlap:
    """One overlap finding: its kind ("label/label", "label/band", "band/band" or "node/node") and the two owners."""

    kind: str
    first: str
    second: str


class LabelPlacer:
    """Places labels greedily by weight, then repairs the ones that still overlap."""

    #: The score of one overlap.
    OVERLAP_SCORE: ClassVar[float] = 1000.0
    #: How many repair passes follow the greedy pass.
    REPAIR_PASSES: ClassVar[int] = 2

    @staticmethod
    def score(candidate: Candidate, first: Candidate, spec: LabelSpec, bands: Sequence[Tuple[str, Box]], placed: Sequence[PlacedLabel]) -> float:
        """Return a candidate's score: 1,000 per overlap with a placed label or a non-exempt band, plus its distance in u."""
        overlaps = sum(1 for key, box in bands if key not in spec.exempt and candidate.box.intersects(box))
        overlaps += sum(1 for label in placed if label.key != spec.key and candidate.box.intersects(label.box))
        (x_a, y_a), (x_b, y_b) = candidate.box.centre, first.box.centre
        return LabelPlacer.OVERLAP_SCORE * overlaps + abs(x_a - x_b) + abs(y_a - y_b)

    @staticmethod
    def best(spec: LabelSpec, bands: Sequence[Tuple[str, Box]], placed: Sequence[PlacedLabel]) -> PlacedLabel:
        """Return the label at its best candidate (the first of the lowest score)."""
        first = spec.candidates[0]
        chosen = min(spec.candidates, key=lambda c: LabelPlacer.score(c, first, spec, bands, placed))
        inside = spec.inside and chosen is first
        lines = chosen.lines or spec.block.lines
        if inside or spec.key.startswith(("title:", "flow:")):
            block = TextBlock(lines, spec.block.font_pt, spec.block.bold_lines, spec.block.color)
        else:
            block = TextBlock(lines, spec.block.font_pt, 0, "#1a1a1a")
        return PlacedLabel(spec.key, block, chosen.box, chosen.align, inside, spec.grows, spec.exempt if inside else LabelPlacer.outside_exempt(spec))

    @staticmethod
    def outside_exempt(spec: LabelSpec) -> Tuple[str, ...]:
        """Return the bands a label placed outside its band may still touch: a title its own trunk only."""
        return tuple(key for key in spec.exempt if spec.key.startswith("title:"))

    @staticmethod
    def place(specs: Sequence[LabelSpec], bands: Sequence[Tuple[str, Box]]) -> List[PlacedLabel]:
        """Place every label: titles first, then by weight descending; then re-place overlapping labels twice."""
        ordered = sorted(specs, key=lambda s: (0 if s.key.startswith("title:") else 1, -s.weight, s.key))
        placed: List[PlacedLabel] = []
        for spec in ordered:
            placed.append(LabelPlacer.best(spec, bands, placed))
        for _ in range(LabelPlacer.REPAIR_PASSES):
            for index, spec in enumerate(ordered):
                if LabelPlacer.count(placed[index], bands, placed) == 0:
                    continue
                placed[index] = LabelPlacer.best(spec, bands, [p for k, p in enumerate(placed) if k != index])
        return placed

    @staticmethod
    def count(label: PlacedLabel, bands: Sequence[Tuple[str, Box]], placed: Sequence[PlacedLabel]) -> int:
        """Return how many bands and other labels a placed label overlaps."""
        overlaps = sum(1 for key, box in bands if key not in label.exempt and label.box.intersects(box))
        return overlaps + sum(1 for other in placed if other.key != label.key and label.box.intersects(other.box))


class OverlapCheck:
    """The figure's overlap findings: labels over labels or bands, and bands over bands of other nodes."""

    @staticmethod
    def labels(placed: Sequence[PlacedLabel], bands: Sequence[Tuple[str, Box]]) -> List[Overlap]:
        """Return every label/label and label/band overlap, each pair once, in label order."""
        result = []
        for index, label in enumerate(placed):
            for other in placed[index + 1 :]:
                if label.box.intersects(other.box):
                    result.append(Overlap("label/label", label.key, other.key))
            for key, box in bands:
                if key not in label.exempt and label.box.intersects(box):
                    result.append(Overlap("label/band", label.key, key))
        return result

    @staticmethod
    def bands(bands: Sequence[Tuple[str, Box]], owners: Dict[str, Tuple[str, ...]]) -> List[Overlap]:
        """Return every pair of bands of different owners that share an area.

        Two bands of one node, or a band and a trunk of a node it joins, may touch but not overlap: a band that
        joins a trunk ends on its edge. ``owners`` names the nodes of each band key.
        """
        result = []
        for index, (key_a, box_a) in enumerate(bands):
            for key_b, box_b in bands[index + 1 :]:
                if key_a == key_b:
                    continue
                shared = set(owners.get(key_a, ())) & set(owners.get(key_b, ()))
                trunk_pair = key_a.startswith("trunk:") or key_b.startswith("trunk:")
                if shared and (trunk_pair or OverlapCheck.same_node_bands(key_a, key_b)):
                    continue
                if box_a.intersects(box_b):
                    result.append(Overlap("band/band", key_a, key_b))
        return result

    @staticmethod
    def same_node_bands(key_a: str, key_b: str) -> bool:
        """Return whether two band keys are parts of one connector (its segments share the key's link id)."""
        return key_a.split("#", 1)[0] == key_b.split("#", 1)[0]
