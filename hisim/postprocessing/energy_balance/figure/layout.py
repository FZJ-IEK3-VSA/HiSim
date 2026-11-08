"""The layout of the Sankey figure: the scale, the side of every flow, the size of every trunk and the placement of the trees.

Terms: a *trunk* is the rectangle of a drawn node, ``width`` u across (its throughput) and ``length`` u along its
*axis* (the compass direction its main flow runs in). Its *tail* is the upstream end, its *head* the downstream end,
its *lateral sides* the other two. A flow attaches to one side at an *offset*: across the axis for the tail and head
(positive to the left), along the axis for a lateral side (from the tail). A *terminal flow* (a loss, a boundary, a
storage change) is drawn as a *branch*: a short band ending in an arrowhead (output) or starting with a notch
(input). A link between two drawn nodes is a band of its own (a *connector*); the link by which a node hangs from
its tree's anchor is straight, every other one is routed (``routing.py``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import ClassVar, Dict, List, Mapping, Sequence, Tuple

from hisim.postprocessing.energy_balance.figure.geometry import Box, Direction, Side


@dataclass(frozen=True)
class LayoutConstants:
    """The lengths of the layout in canvas units (u) and the scale rules; one instance is the figure's style.

    The pixel scale is fixed (``px_per_unit``), so text and bands keep their proportions in every figure and the
    figure grows with its canvas instead of shrinking its text.
    """

    widest_band_in_units: float = 7.0
    px_per_unit: float = 30.0
    dpi: float = 110.0
    min_band_px: float = 2.0
    title_pad: float = 0.6
    gap: float = 0.56
    min_trunk: float = 3.0
    stub: float = 1.3
    cut_stub: float = 0.56
    lead: float = 0.9
    min_connection: float = 2.0
    shoulder: float = 0.1
    node_margin: float = 1.0
    tree_margin: float = 1.5
    slide: float = 0.5
    max_slides: int = 200
    grid: float = 0.25
    bend_cost: float = 3.0
    clearance: float = 0.3
    connector_radius: float = 0.64
    min_radius: float = 0.24
    grow: float = 0.5
    max_growth_rounds: int = 6
    canvas_margin: float = 1.0
    font_pt: float = 9.0
    title_pt: float = 11.0
    label_gap: float = 0.12


class Scale:
    """The figure's one scale: kWh per canvas unit of band width."""

    #: The mantissas of the scale series 1, 2, 5 x 10^n.
    MANTISSAS: ClassVar[Tuple[float, ...]] = (1.0, 2.0, 5.0)

    @staticmethod
    def kwh_per_unit(widest_kwh: float, widest_band_in_units: float) -> float:
        """Return the smallest value of the series 1, 2, 5 x 10^n for which the widest band is at most the limit.

        Example: a widest band of 26,315 kWh with a limit of 7 u needs at least 3,759 kWh/u, so the scale is
        5,000 kWh/u; a widest band of 600 kWh gives 100 kWh/u.

        Raises:
            ValueError: If the limit is not positive.
        """
        if widest_band_in_units <= 0:
            raise ValueError(f"the widest band must be allowed a positive width, not {widest_band_in_units} u")
        if widest_kwh <= 0:
            return 1.0
        exponent = math.floor(math.log10(widest_kwh / widest_band_in_units)) - 1
        while True:
            for mantissa in Scale.MANTISSAS:
                value = mantissa * 10.0**exponent
                if widest_kwh / value <= widest_band_in_units + 1e-12:
                    return value
            exponent += 1

    @staticmethod
    def min_band_kwh(kwh_per_unit: float, constants: LayoutConstants) -> float:
        """Return the energy the minimum drawn band width stands for, in kWh (2 px at 30 px/u and 100 kWh/u: 6.7 kWh)."""
        return constants.min_band_px / constants.px_per_unit * kwh_per_unit


@dataclass
class Adjustments:
    """What the layout's repair rounds have added to the computed sizes, in u; all start empty.

    Attributes:
        gap_before: Extra space before a flow on a lateral side, by flow id (spreads children along a parent).
        connection: Extra length of a node's tree connection, by placed node (moves its subtree away).
        stub: Extra length of a terminal branch, by flow id (moves its label out).
        length: Extra trunk length, by node.
        tree_slide: How many slide steps a further tree has been moved away from the chain, by root.
    """

    gap_before: Dict[str, float] = field(default_factory=dict)
    connection: Dict[str, float] = field(default_factory=dict)
    stub: Dict[str, float] = field(default_factory=dict)
    length: Dict[str, float] = field(default_factory=dict)
    tree_slide: Dict[str, int] = field(default_factory=dict)

    @staticmethod
    def add(table: Dict[str, float], key: str, amount: float) -> None:
        """Add an amount to one entry of a table, starting from 0."""
        table[key] = table.get(key, 0.0) + amount


@dataclass(frozen=True)
class Frame:
    """A placed trunk: its axis, the centre of its tail, its length along the axis and its width across it, in u."""

    name: str
    axis: Direction
    tail_x: float
    tail_y: float
    length: float
    width: float

    def point(self, along: float, across: float) -> Tuple[float, float]:
        """Return the page point ``along`` u from the tail centre along the axis and ``across`` u to its left."""
        ax, ay = self.axis.vector
        lx, ly = self.axis.turned_left().vector
        return self.tail_x + ax * along + lx * across, self.tail_y + ay * along + ly * across

    @property
    def box(self) -> Box:
        """The trunk's rectangle."""
        x_a, y_a = self.point(0.0, self.width / 2)
        x_b, y_b = self.point(self.length, -self.width / 2)
        return Box.around(x_a, y_a, x_b, y_b)

    def attach_point(self, side: Side, offset: float) -> Tuple[float, float]:
        """Return the point on the trunk's edge where a band of the given side and offset meets it."""
        if side is Side.TAIL:
            return self.point(0.0, offset)
        if side is Side.HEAD:
            return self.point(self.length, offset)
        return self.point(offset, self.width / 2 if side is Side.LEFT else -self.width / 2)

    @staticmethod
    def with_attach(name: str, axis: Direction, size: Tuple[float, float], side: Side, offset: float, at: Tuple[float, float]) -> "Frame":
        """Return the frame of a trunk of the given axis and (length, width) whose side point (side, offset) lies at ``at``."""
        length, width = size
        probe = Frame(name, axis, 0.0, 0.0, length, width)
        px, py = probe.attach_point(side, offset)
        return Frame(name, axis, at[0] - px, at[1] - py, length, width)

    def moved(self, dx: float, dy: float) -> "Frame":
        """Return the frame shifted by (dx, dy) u."""
        return Frame(self.name, self.axis, self.tail_x + dx, self.tail_y + dy, self.length, self.width)


@dataclass(frozen=True)
class Attachment:
    """Where one flow meets its trunk: the side, the offset, its drawn width in u and whether it was inflated."""

    flow_id: str
    side: Side
    offset: float
    width: float
    inflated: bool


@dataclass(frozen=True)
class Branch:
    """A terminal flow drawn as a short band: its start on the trunk, its outward direction, length and width, in u."""

    flow_id: str
    start: Tuple[float, float]
    direction: Direction
    length: float
    width: float
    is_input: bool
    is_cut: bool

    @property
    def tip(self) -> Tuple[float, float]:
        """The outer end of the branch: the arrow's tip, or the notch's outer edge."""
        dx, dy = self.direction.vector
        return self.start[0] + dx * self.length, self.start[1] + dy * self.length

    def box(self, shoulder: float) -> Box:
        """The rectangle the branch covers, its arrowhead's shoulders included for an output."""
        half = self.width / 2 + (0.0 if self.is_input or self.is_cut else shoulder)
        tx, ty = self.tip
        if self.direction.is_horizontal:
            return Box.around(self.start[0], self.start[1] - half, tx, ty + half)
        return Box.around(self.start[0] - half, self.start[1], tx + half, ty)


class Sizes:
    """Computes trunk widths, lengths and the offsets of the flows along each side."""

    @staticmethod
    def drawn_width(value_kwh: float, kwh_per_unit: float, min_band_kwh: float) -> Tuple[float, bool]:
        """Return a band's drawn width in u and whether it was inflated to the minimum band.

        Example: 6,000 kWh at 4,000 kWh/u is 1.5 u; 5 kWh with a minimum of 260 kWh is drawn as 0.065 u, inflated.
        """
        magnitude = abs(value_kwh)
        if magnitude < min_band_kwh:
            return min_band_kwh / kwh_per_unit, True
        return magnitude / kwh_per_unit, False

    @staticmethod
    def stack_offsets(widths: Sequence[float], gaps: Sequence[float]) -> List[float]:
        """Return the across-offsets of bands stacked on a tail or head, centred on the axis, first band leftmost.

        ``gaps[k]`` is the space between band k and band k + 1 (one fewer than the bands). Example: widths [2, 1]
        without a gap give offsets [0.5, -1.0], the stack spanning +1.5 to -1.5; with a gap of 1 they give [1.0, -1.5].
        """
        total = sum(widths) + sum(gaps)
        offsets, used = [], 0.0
        for index, width in enumerate(widths):
            offsets.append(total / 2 - used - width / 2)
            used += width + (gaps[index] if index < len(gaps) else 0.0)
        return offsets

    @staticmethod
    def stack_gaps(is_link: Sequence[bool], gap: float) -> List[float]:
        """Return the gaps between neighbours of a tail or head stack: none between two links, ``gap`` otherwise.

        Two links stacked on one side enter side by side with one seam; a branch next to anything keeps a gap, so its
        arrowhead's shoulders do not cover its neighbour. Example: [True, True, False] with gap 0.3 gives [0.0, 0.3].
        """
        return [0.0 if first and second else gap for first, second in zip(is_link, is_link[1:])]

    @staticmethod
    def lateral_offsets(widths: Sequence[float], extras: Sequence[float], gap: float, from_tail: bool, length: float) -> List[float]:
        """Return the along-offsets of bands on a lateral side, spaced by ``gap`` plus their extras, from one end.

        Inputs are placed from the tail, outputs from the head, so a side's inputs and outputs sit at its two ends.
        Example: widths [1, 2], no extras, gap 0.5 from the tail: [1.0, 3.0]; from the head of a 10 u trunk: [9.0, 7.0].
        """
        offsets, position = [], 0.0
        for width, extra in zip(widths, extras):
            position += gap + extra + width / 2
            offsets.append(position if from_tail else length - position)
            position += width / 2
        return offsets

    @staticmethod
    def side_length(widths: Sequence[float], extras: Sequence[float], gap: float) -> float:
        """Return the trunk length a lateral side needs: a gap before, between and after its bands, plus extras."""
        return gap * (len(widths) + 1) + sum(widths) + sum(extras)
