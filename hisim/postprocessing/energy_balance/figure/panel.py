"""The layout of the band below the diagram: the data panel on the left and the box of warnings on the right.

Every text's width is measured before it gets its place: a column of the panel is as wide as its widest row, the box of
warnings as wide as its texts or the room that is left, and the band asks for a wider figure when both do not fit. The
positions are in pixels, x from the figure's left edge, y upwards from the band's top edge (so every y is negative).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, List, Optional, Sequence, Tuple, TypeVar

import numpy as np

from hisim.postprocessing.energy_balance.figure.geometry import Box
from hisim.postprocessing.energy_balance.figure.labels import Candidates, Overlap, OverlapCheck, PlacedLabel, Shape, TextBlock, TextMeasure
from hisim.postprocessing.energy_balance.figure.texts import FigureTexts
from hisim.postprocessing.energy_balance.figure.warnings import DataPanelSection, SankeyWarning, WarningSeverity

#: One line of text: the text, its colour, whether it is bold.
Line = Tuple[str, str, bool]
#: What the columns are filled with: sections of the panel, or warnings.
Block = TypeVar("Block")


@dataclass(frozen=True)
class PanelLayout:
    """The placed texts of the band below the diagram.

    Attributes:
        width_px: The width the band needs, at least the figure's.
        height_px: The band's height; 0 for a figure without a panel and without warnings.
        texts: Every text at its position, one line each.
        warning_box: The outline of the box of warnings, None without a warning.
    """

    width_px: float
    height_px: float
    texts: Tuple[PlacedLabel, ...] = ()
    warning_box: Optional[Box] = None

    def overlaps(self) -> List[Overlap]:
        """Return every pair of texts that overlap and every text of the data panel that lies on the box of warnings."""
        shapes = []
        if self.warning_box is not None:
            shapes.append(Shape.of(PanelBuilder.BOX_KEY, np.array(self.warning_box.corners), ()))
        return OverlapCheck.labels(self.texts, shapes)


class PanelBuilder:
    """Places the texts of the data panel and of the box of warnings."""

    #: The key of the box of warnings in the overlap findings.
    BOX_KEY: ClassVar[str] = "panel:warnings"
    #: The font sizes, in pt.
    HEADING_PT: ClassVar[float] = 8.5
    ROW_PT: ClassVar[float] = 8.0
    WARNING_HEADER_PT: ClassVar[float] = 9.0
    #: The distance between two lines and, as a share of it, the gap after a block of lines.
    LINE_PITCH_PX: ClassVar[float] = 18.0
    BLOCK_GAP_SHARE: ClassVar[float] = 0.6
    #: The distance of the texts from the figure's and the box's edges, half of it at their upper edges.
    MARGIN_PX: ClassVar[float] = 20.0
    #: The smallest distance between a row's name and its value.
    ROW_GAP_PX: ClassVar[float] = 24.0
    #: The distance between two columns, in the data panel and in the box, and between the panel and the box.
    COLUMN_GAP_PX: ClassVar[float] = 32.0
    #: The distance of the box's upper edge from the band's, which keeps its outline inside the band.
    BOX_TOP_PX: ClassVar[float] = 2.0
    #: The narrowest column of the box of warnings; a narrower rest makes the figure wider.
    MIN_WARNING_COLUMN_PX: ClassVar[float] = 300.0
    #: The colours of a row's name, of a warning's source and of a plausibility warning's heading.
    ROW_NAME_GREY: ClassVar[str] = "#444444"
    SOURCE_GREY: ClassVar[str] = "#555555"
    WARNING_ORANGE: ClassVar[str] = "#e65100"
    #: The columns of the data panel, and the most columns of the box of warnings.
    COLUMNS: ClassVar[int] = 2

    @staticmethod
    def build(sections: Sequence[DataPanelSection], warnings: Sequence[SankeyWarning], width_px: float, measure: TextMeasure) -> PanelLayout:
        """Return the band below the diagram for a figure of the given width.

        Args:
            sections: The sections of the data panel, in order.
            warnings: The numbered warnings.
            width_px: The figure's width.
            measure: Measures the texts.

        Returns:
            The placed texts, the box and the width and height the band needs.
        """
        texts: List[PlacedLabel] = []
        x, lowest = PanelBuilder.MARGIN_PX, 0.0
        for column in PanelBuilder.split_columns(sections, [len(section.rows) + 1 for section in sections]):
            if not column:
                continue
            column_width = PanelBuilder.section_column_width(column, measure)
            lowest = min(lowest, PanelBuilder.place_sections(column, x, column_width, measure, texts))
            x += column_width + PanelBuilder.COLUMN_GAP_PX
        width_px = max(width_px, x - PanelBuilder.COLUMN_GAP_PX + PanelBuilder.MARGIN_PX)
        if not warnings:
            return PanelLayout(width_px, PanelBuilder.MARGIN_PX - lowest if texts else 0.0, tuple(texts))
        columns = min(PanelBuilder.COLUMNS, len(warnings))
        inner_edges = 2 * PanelBuilder.MARGIN_PX + (columns - 1) * PanelBuilder.COLUMN_GAP_PX
        header = PanelBuilder.warning_header(len(warnings))
        header_width = PanelBuilder.width_px(header, PanelBuilder.WARNING_HEADER_PT, True, measure) + 2 * PanelBuilder.MARGIN_PX
        parts = [(text, bold) for warning in warnings for text, _, bold in PanelBuilder.warning_parts(warning)]
        widest = max(PanelBuilder.width_px(text, PanelBuilder.HEADING_PT, bold, measure) for text, bold in parts)
        # A word is never broken, so a column is at least as wide as the widest one.
        widest_word = max(PanelBuilder.width_px(word, PanelBuilder.HEADING_PT, bold, measure) for text, bold in parts for word in text.split())
        narrowest_column = max(PanelBuilder.MIN_WARNING_COLUMN_PX, widest_word)
        available = max(width_px - x - PanelBuilder.MARGIN_PX, columns * narrowest_column + inner_edges, header_width)
        box_width = min(available, max(columns * widest + inner_edges, header_width))
        width_px = max(width_px, x + box_width + PanelBuilder.MARGIN_PX)
        box_bottom = PanelBuilder.place_warnings(warnings, (x, box_width), (box_width - inner_edges) / columns, measure, texts)
        box = Box(x, box_bottom, x + box_width, -PanelBuilder.BOX_TOP_PX)
        return PanelLayout(width_px, PanelBuilder.MARGIN_PX - min(lowest, box_bottom), tuple(texts), box)

    @staticmethod
    def warning_header(count: int) -> str:
        """Return the first line of the box of warnings."""
        return f"Warnings ({count}) — by component, errors (red) before plausibility warnings (orange)"

    @staticmethod
    def width_px(text: str, font_pt: float, bold: bool, measure: TextMeasure) -> float:
        """Return the width of a line, in px, with the pad that ``TextMeasure`` adds to every text."""
        return measure.size(TextBlock((text,), font_pt, int(bold)))[0] * measure.constants.px_per_unit

    @staticmethod
    def split_columns(blocks: Sequence[Block], line_counts: Sequence[int]) -> List[List[Block]]:
        """Distribute blocks over the columns, each to the column with the fewest lines so far (the left one of equals).

        Example: blocks of 5, 2 and 2 lines give the columns [5] and [2, 2].
        """
        columns: List[List[Block]] = [[] for _ in range(PanelBuilder.COLUMNS)]
        lines = [0] * PanelBuilder.COLUMNS
        for block, count in zip(blocks, line_counts, strict=True):
            shortest = lines.index(min(lines))
            columns[shortest].append(block)
            lines[shortest] += count + 1
        return columns

    @staticmethod
    def section_column_width(sections: Sequence[DataPanelSection], measure: TextMeasure) -> float:
        """Return the width of a column of the data panel: its widest heading, or its widest row with the gap between name and value."""
        widths = [PanelBuilder.width_px(section.title, PanelBuilder.HEADING_PT, True, measure) for section in sections]
        for section in sections:
            for name, value in section.rows:
                name_width, value_width = (PanelBuilder.width_px(text, PanelBuilder.ROW_PT, False, measure) for text in (name, value))
                widths.append(name_width + PanelBuilder.ROW_GAP_PX + value_width)
        return max(widths)

    @staticmethod
    def text(
        key: str, line: Line, font_pt: float, position: Tuple[float, float], align: str, measure: TextMeasure, exempt: Tuple[str, ...] = ()
    ) -> PlacedLabel:
        """Return one line of text whose left or right edge (``align``) and top edge are at a position; it may lie on the shapes in ``exempt``."""
        content, color, bold = line
        width = PanelBuilder.width_px(content, font_pt, bold, measure)
        height = measure.size(TextBlock((content,), font_pt))[1] * measure.constants.px_per_unit
        box = Candidates.anchored(position, align, "top", (width, height)).box
        return PlacedLabel(key, TextBlock((content,), font_pt, int(bold), color), box, align, False, "", exempt)

    @staticmethod
    def place_sections(sections: Sequence[DataPanelSection], x: float, width: float, measure: TextMeasure, texts: List[PlacedLabel]) -> float:
        """Append a column's headings and rows to ``texts``, names at its left edge and values at its right; return the y below them."""
        y = -PanelBuilder.MARGIN_PX / 2
        for section in sections:
            key = f"panel:{section.title}"
            texts.append(PanelBuilder.text(key, (section.title, FigureTexts.TEXT, True), PanelBuilder.HEADING_PT, (x, y), "left", measure))
            y -= PanelBuilder.LINE_PITCH_PX
            for number, (name, value) in enumerate(section.rows):
                texts.append(PanelBuilder.text(f"{key}:{number}:name", (name, PanelBuilder.ROW_NAME_GREY, False), PanelBuilder.ROW_PT, (x, y), "left", measure))
                texts.append(PanelBuilder.text(f"{key}:{number}:value", (value, FigureTexts.TEXT, False), PanelBuilder.ROW_PT, (x + width, y), "right", measure))
                y -= PanelBuilder.LINE_PITCH_PX
            y -= PanelBuilder.LINE_PITCH_PX * PanelBuilder.BLOCK_GAP_SHARE
        return y

    @staticmethod
    def wrap(text: str, width_px: float, bold: bool, measure: TextMeasure) -> List[str]:
        """Return a warning's text in lines no wider than the given width; a single word wider than that keeps a line of its own.

        Example: "Hot-water tank could not meet 0.4 kWh" at 200 px becomes "Hot-water tank could not" and "meet 0.4 kWh".
        """
        words = text.split()
        if words and PanelBuilder.width_px(" ".join(words), PanelBuilder.HEADING_PT, bold, measure) <= width_px:
            return [" ".join(words)]
        lines: List[str] = []
        for word in words:
            longer = f"{lines[-1]} {word}" if lines else word
            if lines and PanelBuilder.width_px(longer, PanelBuilder.HEADING_PT, bold, measure) <= width_px:
                lines[-1] = longer
            else:
                lines.append(word)
        return lines

    @staticmethod
    def warning_parts(warning: SankeyWarning) -> Tuple[Line, ...]:
        """Return a warning's texts, unwrapped: its heading in the colour of its severity, what it means, and the source of the range."""
        color = FigureTexts.ERROR_RED if warning.severity is WarningSeverity.ERROR else PanelBuilder.WARNING_ORANGE
        return ((warning.heading(), color, True), (warning.context, FigureTexts.TEXT, False), (f"Source: {warning.source}", PanelBuilder.SOURCE_GREY, False))

    @staticmethod
    def warning_lines(warning: SankeyWarning, width_px: float, measure: TextMeasure) -> List[Line]:
        """Return the lines of a warning's texts (:meth:`warning_parts`), each wrapped to the given width."""
        return [(line, color, bold) for part, color, bold in PanelBuilder.warning_parts(warning) for line in PanelBuilder.wrap(part, width_px, bold, measure)]

    @staticmethod
    def place_warnings(warnings: Sequence[SankeyWarning], box: Tuple[float, float], column_width: float, measure: TextMeasure, texts: List[PlacedLabel]) -> float:
        """Append the header and every warning to ``texts``, inside the box given as (left edge, width); return the box's lower edge."""
        first_x = box[0] + PanelBuilder.MARGIN_PX
        header = (PanelBuilder.warning_header(len(warnings)), FigureTexts.TEXT, True)
        place = (first_x, -PanelBuilder.MARGIN_PX / 2)
        exempt = (PanelBuilder.BOX_KEY,)
        texts.append(PanelBuilder.text(PanelBuilder.BOX_KEY + ":header", header, PanelBuilder.WARNING_HEADER_PT, place, "left", measure, exempt))
        blocks = [(warning.number, PanelBuilder.warning_lines(warning, column_width, measure)) for warning in warnings]
        lowest = 0.0
        for index, column in enumerate(PanelBuilder.split_columns(blocks, [len(lines) for _, lines in blocks])):
            x = first_x + index * (column_width + PanelBuilder.COLUMN_GAP_PX)
            y = -PanelBuilder.MARGIN_PX / 2 - 1.5 * PanelBuilder.LINE_PITCH_PX
            for number, lines in column:
                for position, line in enumerate(lines):
                    key = f"{PanelBuilder.BOX_KEY}:{number}:{position}"
                    texts.append(PanelBuilder.text(key, line, PanelBuilder.HEADING_PT, (x, y), "left", measure, exempt))
                    y -= PanelBuilder.LINE_PITCH_PX
                y -= PanelBuilder.LINE_PITCH_PX * PanelBuilder.BLOCK_GAP_SHARE
            lowest = min(lowest, y)
        return lowest
