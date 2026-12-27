"""Direct tests of the band below the Sankey figure and of the red note on hot water a tank did not deliver.

Every text of both is measured before it is placed, so that no text reaches into another one.
"""

from dataclasses import replace
from typing import List, Tuple

import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.postprocessing.energy_balance.figure.geometry import Box
from hisim.postprocessing.energy_balance.figure.labels import Candidate, LabelSpec, PlacedLabel, TextBlock, TextMeasure
from hisim.postprocessing.energy_balance.figure.metrics import Metrics
from hisim.postprocessing.energy_balance.figure.panel import PanelBuilder, PanelLayout
from hisim.postprocessing.energy_balance.figure.parameters import LayoutConstants
from hisim.postprocessing.energy_balance.figure.render import SankeyFigure
from hisim.postprocessing.energy_balance.figure.search import Layout, PlacementSearch
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from hisim.postprocessing.energy_balance.figure.texts import FigureTexts, TextContext
from hisim.postprocessing.energy_balance.figure.warnings import DataPanelBuilder, DataPanelSection, SankeyWarning, WarningsCollector, WarningSeverity
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from tests.sankey_test_systems import SankeySystems

pytestmark = pytest.mark.base

CONSTANTS = LayoutConstants()
MEASURE = TextMeasure(CONSTANTS)
#: Rows whose name and value do not fit a narrow column side by side.
SECTIONS = (
    DataPanelSection("District heating substation", (("Runtime", "34 h"), ("Peak on coldest day", "2.37 kW (2021-07-02, 18.2 °C)"))),
    DataPanelSection("Building and comfort", (("TABULA reference need", "128.1 kWh/(m²·a)"), ("Indoor air min / max", "20.7 / 28.9 °C"))),
)


def warning(number: int = 1, severity: WarningSeverity = WarningSeverity.ERROR) -> SankeyWarning:
    """Return a warning on a hot-water tank that did not deliver 0.4 kWh."""
    context = "Hot-water tank could not meet 0.4 kWh of domestic hot-water demand at tap temperature."
    return SankeyWarning(number, severity, "DHWStorage", "Hot-water tank", "unmet_dhw", "0.4 kWh unmet", "0 kWh", context, "KPI", "unmet:DHWStorage", 0.4)


@pytest.fixture(name="unmet_layout", scope="module")
def fixture_unmet_layout() -> Layout:
    """The heat pump house, placed automatically, with a tank that did not deliver 12.5 kWh."""
    kpis = [("BUI1", KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM, WarningsCollector.UNMET_DHW_KPI, "DHWStorage", 12.5, "kWh")]
    inputs = replace(SankeySystems.heat_pump_with_defrost_and_solar_thermal(), kpis=KpiFinder(SankeySystems.kpi_document(kpis)))
    return PlacementSearch.run(inputs, CONSTANTS)


# the panel


@pytest.mark.parametrize("width_px", [100.0, 900.0, 3000.0])
@pytest.mark.parametrize("warnings", [0, 1, 5])
def test_the_band_has_no_overlap_and_stays_inside_its_width(width_px: float, warnings: int) -> None:
    """However narrow the figure is, no text touches another, and the band asks for the width it needs."""
    panel = PanelBuilder.build(SECTIONS, [warning(k + 1) for k in range(warnings)], width_px, MEASURE)
    assert not panel.overlaps() and panel.width_px >= width_px
    assert all(0 <= text.box.x0 and text.box.x1 <= panel.width_px and -panel.height_px <= text.box.y0 and text.box.y1 <= 0 for text in panel.texts)
    assert (panel.warning_box is None) == (warnings == 0)
    if panel.warning_box is not None:
        box = panel.warning_box
        inside = [text.box for text in panel.texts if text.key.startswith(PanelBuilder.BOX_KEY)]
        assert all(box.x0 < text.x0 and text.x1 < box.x1 and box.y0 < text.y0 and text.y1 < box.y1 for text in inside)


def test_the_box_is_no_wider_than_its_texts() -> None:
    """One short warning in a wide figure gets a box around its text, not one across the figure."""
    box = PanelBuilder.build(SECTIONS, [warning()], 5000.0, MEASURE).warning_box
    assert box is not None and box.x1 - box.x0 < 1000.0


def test_an_empty_band_has_no_height() -> None:
    """A figure without sections and warnings has no band."""
    assert PanelBuilder.build([], [], 900.0, MEASURE) == PanelLayout(900.0, 0.0)


def test_the_check_sees_a_text_that_reaches_into_another_one_or_into_the_box() -> None:
    """Texts and the box drawn over each other are findings, with both keys."""

    def text(key: str, x: float) -> PlacedLabel:
        return PanelBuilder.text(key, ("Peak on coldest day", "#000000", False), 8.0, (x, 0.0), "left", MEASURE)

    found = PanelLayout(900.0, 100.0, (text("name", 0.0), text("value", 50.0))).overlaps()
    assert [(overlap.kind, {overlap.first, overlap.second}) for overlap in found] == [("label/label", {"name", "value"})]
    found = PanelLayout(900.0, 100.0, (text("name", 0.0),), Box(50.0, -50.0, 300.0, 0.0)).overlaps()
    assert [{overlap.first, overlap.second} for overlap in found] == [{"name", PanelBuilder.BOX_KEY}]


def test_widths_columns_and_wrapping() -> None:
    """A column fits its widest row; blocks go to the shorter column; a text is broken at the given width."""
    name, value = SECTIONS[0].rows[1]
    row_width = PanelBuilder.width_px(name, 8.0, False, MEASURE) + PanelBuilder.ROW_GAP_PX + PanelBuilder.width_px(value, 8.0, False, MEASURE)
    assert PanelBuilder.section_column_width(SECTIONS[:1], MEASURE) == pytest.approx(row_width)
    assert PanelBuilder.width_px(name, 8.0, True, MEASURE) > PanelBuilder.width_px(name, 8.0, False, MEASURE)
    assert PanelBuilder.split_columns(["a", "b", "c"], [5, 2, 2]) == [["a"], ["b", "c"]]
    lines = PanelBuilder.wrap(warning().context, 200.0, False, MEASURE)
    assert len(lines) > 1 and " ".join(lines) == warning().context
    assert all(PanelBuilder.width_px(line, PanelBuilder.HEADING_PT, False, MEASURE) <= 200.0 for line in lines)
    assert PanelBuilder.wrap("two words", 1.0, False, MEASURE) == ["two", "words"]


def test_lines_and_places_of_sections_and_warnings() -> None:
    """The heading has the severity's colour; the values end at the column's right edge; both helpers return the y below them."""
    assert "(3)" in PanelBuilder.warning_header(3)
    error, plausibility = (PanelBuilder.warning_lines(warning(1, severity), 5000.0, MEASURE) for severity in (WarningSeverity.ERROR, WarningSeverity.PLAUSIBILITY))
    assert len(error) == 3 and error[0][1:] == (FigureTexts.ERROR_RED, True) and plausibility[0][1:] == (PanelBuilder.WARNING_ORANGE, True)
    texts: List[PlacedLabel] = []
    below = PanelBuilder.place_sections(SECTIONS, 20.0, 400.0, MEASURE, texts)
    assert len(texts) == 10 and below < min(text.box.y0 for text in texts)
    assert {text.box.x1 for text in texts if text.key.endswith(":value")} == {420.0}
    texts = []
    below = PanelBuilder.place_warnings([warning()], (500.0, 700.0), 660.0, MEASURE, texts)
    assert len(texts) == 4 and below < min(text.box.y0 for text in texts) and {text.box.x0 for text in texts} == {520.0}


def test_a_band_wider_than_the_diagram_widens_the_canvas_and_its_overlaps_are_findings(unmet_layout: Layout) -> None:
    """The canvas grows evenly on both sides; an overlap in the band is listed with the diagram's."""
    x0, x1, y0, y1 = unmet_layout.canvas
    assert unmet_layout.panel.width_px == pytest.approx((x1 - x0) * CONSTANTS.px_per_unit)
    narrow = replace(unmet_layout, canvas=(0.0, 2.0, y0, y1), overlaps=[])
    PlacementSearch.add_panel(narrow, MEASURE, CONSTANTS)
    assert narrow.canvas[0] + narrow.canvas[1] == pytest.approx(2.0) and narrow.overlaps == []
    assert (narrow.canvas[1] - narrow.canvas[0]) * CONSTANTS.px_per_unit == pytest.approx(narrow.panel.width_px)


def test_the_panel_names_a_component_by_its_title() -> None:
    """A component is named as in the diagram, drawn or not; one without an entry keeps its name."""
    inputs = replace(SankeySystems.heat_pump_house(), class_of={"HeatDistributionSystem": "HeatDistribution"})
    assert DataPanelBuilder.title_of("HeatDistributionSystem", inputs, SankeyStyle.load()) == "Heat distribution"
    assert DataPanelBuilder.title_of("Other", inputs, SankeyStyle.load()) == "Other"


def test_every_metric_has_a_label() -> None:
    """A warning names its metric by the label of the metric's id, and no label belongs to an id that does not exist."""
    assert set(WarningsCollector.METRIC_LABELS) == set(Metrics.METRIC_UNITS)


# the note on undelivered hot water


def test_the_note_is_placed_like_a_label(unmet_layout: Layout) -> None:
    """The note stands above its tank, carries the warning's number and overlaps nothing."""
    note = next(label for label in unmet_layout.drawing.labels if label.key == "unmet:DHWStorage") if unmet_layout.drawing else None
    assert note is not None and unmet_layout.overlaps == [] and unmet_layout.faults == []
    assert note.block.lines[0] == f"not delivered {unmet_layout.warnings[0].marker}" and note.block.color == FigureTexts.ERROR_RED
    assert unmet_layout.drawing is not None and note.box.y0 > unmet_layout.drawing.drawn["DHWStorage"].centre[1]


def test_unmet_spec(unmet_layout: Layout) -> None:
    """The first place is right above the trunk's centre, with room for the arrow below the text; the trunk grows for it."""
    context = TextContext(unmet_layout.graph, SankeySystems.heat_pump_with_defrost_and_solar_thermal(), SankeyStyle.load(), MEASURE, CONSTANTS)
    title = LabelSpec("title:DHWStorage", TextBlock(("Hot-water tank",), 11.0), (Candidate(Box(3.0, -0.5, 7.0, 1.5), "center"),), (), 5.0, False, "")
    spec = FigureTexts.unmet_spec(context, warning(), Box(0.0, 0.0, 10.0, 1.0), title)
    first = spec.candidates[0].box
    assert first.centre[0] == pytest.approx(5.0) and first.y0 == pytest.approx(1.5 + FigureTexts.UNMET_LIFTS[0])
    assert first.y1 - first.y0 == pytest.approx(FigureTexts.UNMET_ARROW + MEASURE.size(spec.block)[1])
    assert spec.grows == "trunk:DHWStorage" and spec.block.lines == ("not delivered ⚠1", "0.4 kWh")


# drawing


def test_drawing_labels_arrows_and_the_band() -> None:
    """Every line of a label is one text; the note gets an arrow, other labels none; the band is drawn on axes in pixels."""
    figure = Figure()
    FigureCanvasAgg(figure)
    axes = figure.add_subplot()
    block = TextBlock(("not delivered", "0.4 kWh"), 8.5, 2, FigureTexts.ERROR_RED)
    labels: Tuple[PlacedLabel, ...] = tuple(PlacedLabel(key, block, Box(0.0, 0.0, 4.0, 2.0), "left", False, "", ()) for key in ("unmet:Tank", "flow:a"))
    SankeyFigure.draw_labels(axes, labels, 0.05)
    assert [text.get_text() for text in axes.texts] == [*block.lines, *block.lines]
    SankeyFigure.draw_unmet_arrows(labels, axes)
    assert len(axes.texts) == 5
    panel = PanelBuilder.build(SECTIONS, [warning()], 900.0, MEASURE)
    SankeyFigure.draw_panel(figure, panel, 0.1, 0.3, CONSTANTS)
    band = figure.get_axes()[-1]
    assert band.get_xlim() == (0.0, panel.width_px) and len(band.texts) == len(panel.texts) and len(band.patches) == 1
