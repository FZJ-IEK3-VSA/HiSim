"""Unit tests for the pure graph-building core ``SystemChart._build_graph``.

``SystemChart.make_graphviz_chart`` interleaves the testable graph-assembly
logic with ``graph.write_png`` filesystem I/O and a live Graphviz install, so
it cannot be exercised under ``pytest -m base``. ``_build_graph`` was extracted
as a pure method that only reads ``self.ppdt`` and returns the assembled
:class:`pydot.Dot`, which these tests drive with a small stub
``PostProcessingDataTransfer`` and the real :class:`ComponentInput` /
:class:`ComponentOutput` types.
"""

# These tests deliberately exercise the private graph-assembly method ``_build_graph``.
# pylint: disable=protected-access

import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable, Optional, cast

import pandas as pd
import pydot
import pytest

from hisim.calculation_scope import CalculationScope
from hisim.component import ComponentInput, ComponentOutput
from hisim.config import ComponentID
from hisim.loadtypes import LoadTypes, OutputAggregation, Units
from hisim.postprocessing import system_chart
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.postprocessing.system_chart import SystemChart
from hisim.result_path_provider import ResultPathProvider
from hisim.simulationparameters import FigureFormat
from hisim.write_guard import GuardMode


class _FakeComponent:
    """Minimal stand-in for a :class:`Component` (only needs a name and class)."""

    def __init__(self, component_name: str) -> None:
        self.component_name = component_name


class _FakeWrapper:
    """Minimal stand-in for a :class:`ComponentWrapper`."""

    def __init__(self, component: _FakeComponent, inputs: Iterable[ComponentInput]) -> None:
        self.my_component = component
        self.component_inputs = list(inputs)


def _make_ppdt(wrapped_components, results_cumulative=None) -> PostProcessingDataTransfer:
    """Build a stub ``PostProcessingDataTransfer`` exposing only what ``_build_graph`` reads."""
    return cast(
        PostProcessingDataTransfer,
        SimpleNamespace(
            wrapped_components=wrapped_components,
            results_cumulative=results_cumulative,
        ),
    )


def _make_input(
    target_name: str,
    field_name: str,
    unit: Units,
    src_object_name: str,
    src_field_name: str,
    source_output: Optional[ComponentOutput] = None,
) -> ComponentInput:
    """Create a fully-connected :class:`ComponentInput` for the tests."""
    cinput = ComponentInput(
        object_name=target_name,
        field_name=field_name,
        load_type=LoadTypes.ANY,
        unit=unit,
        mandatory=False,
    )
    cinput.src_object_name = src_object_name
    cinput.src_field_name = src_field_name
    cinput.source_output = source_output
    return cinput


def _real_nodes(graph: pydot.Dot) -> list:
    """Return the graph nodes excluding pydot's implicit ``node`` default."""
    return [n for n in graph.get_nodes() if n.get_name() != "node"]


def _two_component_setup() -> PostProcessingDataTransfer:
    """A Source -> Controller wiring used by several tests."""
    source = _FakeComponent("Source")
    controller = _FakeComponent("ControllerThing")
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, Units.WATT, component_id=ComponentID("Source"))
    controller_input = _make_input(
        target_name="ControllerThing",
        field_name="In",
        unit=Units.WATT,
        src_object_name="Source",
        src_field_name="Out",
        source_output=output,
    )
    return _make_ppdt(
        wrapped_components=[
            _FakeWrapper(source, []),
            _FakeWrapper(controller, [controller_input]),
        ]
    )


@pytest.mark.base
def test_build_graph_returns_pydot_digraph() -> None:
    """``_build_graph`` returns a ``pydot.Dot`` of graph_type digraph."""
    chart = SystemChart(_two_component_setup())
    graph = chart._build_graph(with_labels=False, with_class_names=False, with_results=False)
    assert isinstance(graph, pydot.Dot)
    assert graph.get_graph_type() == "digraph"


@pytest.mark.base
def test_build_graph_creates_one_node_per_component() -> None:
    """Each wrapped component becomes exactly one node, named by component_name."""
    chart = SystemChart(_two_component_setup())
    graph = chart._build_graph(with_labels=False, with_class_names=False, with_results=False)
    names = sorted(n.get_name() for n in _real_nodes(graph))
    assert names == ["ControllerThing", "Source"]


@pytest.mark.base
def test_build_graph_controller_fillcolor_selection() -> None:
    """Nodes whose name contains 'Controller' are lightgray, others darkgray."""
    chart = SystemChart(_two_component_setup())
    graph = chart._build_graph(with_labels=False, with_class_names=False, with_results=False)
    fillcolors = {n.get_name(): n.get("fillcolor") for n in _real_nodes(graph)}
    assert fillcolors["Source"] == "darkgray"
    assert fillcolors["ControllerThing"] == "lightgray"


@pytest.mark.base
def test_build_graph_with_class_names_appends_class() -> None:
    """``with_class_names`` appends the Python class name to each node name."""
    chart = SystemChart(_two_component_setup())
    graph = chart._build_graph(with_labels=False, with_class_names=True, with_results=False)
    names = {n.get_name() for n in _real_nodes(graph)}
    # The class name of the fake component is appended after a newline.
    assert "Source\n_FakeComponent" in names
    assert "ControllerThing\n_FakeComponent" in names


@pytest.mark.base
def test_build_graph_edge_without_label() -> None:
    """With ``with_labels=False`` an edge is added but carries no label."""
    chart = SystemChart(_two_component_setup())
    graph = chart._build_graph(with_labels=False, with_class_names=False, with_results=False)
    edges = graph.get_edges()
    assert len(edges) == 1
    assert edges[0].get_source() == "Source"
    assert edges[0].get_destination() == "ControllerThing"
    assert edges[0].get("label") in (None, "")


@pytest.mark.base
def test_build_graph_edge_label_format_and_celsius_replacement() -> None:
    """Edge labels combine src-field, target-field and unit, and replace °C with &#8451;."""
    controller = _FakeComponent("ControllerThing")
    boiler = _FakeComponent("Boiler")
    celsius_input = _make_input(
        target_name="Boiler",
        field_name="TemperatureIn",
        unit=Units.CELSIUS,
        src_object_name="ControllerThing",
        src_field_name="TemperatureOut",
    )
    ppdt = _make_ppdt(
        wrapped_components=[
            _FakeWrapper(controller, []),
            _FakeWrapper(boiler, [celsius_input]),
        ]
    )
    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=False)
    edges = graph.get_edges()
    assert len(edges) == 1
    label = edges[0].get("label")
    assert label is not None
    assert "TemperatureOut -> TemperatureIn in" in label
    # The °C unit must have been replaced by its HTML entity, not left as a literal.
    assert "°C" not in label
    assert "&#8451;" in label


@pytest.mark.base
def test_build_graph_input_without_source_is_skipped() -> None:
    """An input with ``src_object_name is None`` produces no edge."""
    controller = _FakeComponent("Controller")
    dangling_input = ComponentInput(
        object_name="Controller",
        field_name="In",
        load_type=LoadTypes.ANY,
        unit=Units.WATT,
        mandatory=False,
    )
    # src_object_name defaults to None on ComponentInput
    assert dangling_input.src_object_name is None
    ppdt = _make_ppdt(wrapped_components=[_FakeWrapper(controller, [dangling_input])])
    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=False)
    assert not graph.get_edges()
    # but the node itself is still present
    assert [n.get_name() for n in _real_nodes(graph)] == ["Controller"]


@pytest.mark.base
def test_build_graph_with_results_appends_cumulative_value() -> None:
    """``with_results`` appends the cumulative result with its own unit and aggregation kind.

    The source output uses ``Units.WATT``, which is aggregated as a *mean* in
    ``get_std_results``, so the label must show the value together with the
    unit and a ``(mean)`` annotation rather than a bare number.
    """
    ppdt = _two_component_setup()
    output = ppdt.wrapped_components[1].component_inputs[0].source_output
    assert output is not None
    pretty_name = output.get_pretty_name()
    ppdt.results_cumulative = pd.DataFrame([{pretty_name: 1234.5678}])

    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=True)
    label = graph.get_edges()[0].get("label")
    assert label is not None
    # value is rounded to 3 decimals
    assert ": 1234.568" in label
    # WATT is a mean-aggregated unit, so the value carries its own unit and
    # a "(mean)" annotation instead of relying on the "in W" input-field clause.
    assert ": 1234.568 W (mean)" in label


def _make_two_component_ppdt(output_unit: Units) -> PostProcessingDataTransfer:
    """Build a Source -> Controller wiring whose output uses ``output_unit``."""
    source = _FakeComponent("Source")
    controller = _FakeComponent("ControllerThing")
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, output_unit, component_id=ComponentID("Source"))
    controller_input = _make_input(
        target_name="ControllerThing",
        field_name="In",
        unit=output_unit,
        src_object_name="Source",
        src_field_name="Out",
        source_output=output,
    )
    return _make_ppdt(
        wrapped_components=[
            _FakeWrapper(source, []),
            _FakeWrapper(controller, [controller_input]),
        ],
    )


@pytest.mark.base
def test_build_graph_with_results_sum_unit_annotates_sum() -> None:
    """A sum-aggregated unit (e.g. Wh) is labelled ``(sum)`` with its own unit."""
    ppdt = _make_two_component_ppdt(Units.WATT_HOUR)
    output = ppdt.wrapped_components[1].component_inputs[0].source_output
    assert output is not None
    pretty_name = output.get_pretty_name()
    ppdt.results_cumulative = pd.DataFrame([{pretty_name: 42.0}])

    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=True)
    label = graph.get_edges()[0].get("label")
    assert label is not None
    # WATT_HOUR is summed, not averaged: the value must carry the unit and a
    # "(sum)" annotation so it is not mistaken for an instantaneous value.
    assert ": 42.0 Wh (sum)" in label
    assert "(mean)" not in label


@pytest.mark.base
def test_build_graph_with_results_per_timestep_unit_strips_suffix() -> None:
    """A 'per timestep' sum unit is shown in its base unit (e.g. kWh, not 'kWh per timestep')."""
    ppdt = _make_two_component_ppdt(Units.KWH_PER_TIMESTEP)
    output = ppdt.wrapped_components[1].component_inputs[0].source_output
    assert output is not None
    pretty_name = output.get_pretty_name()
    ppdt.results_cumulative = pd.DataFrame([{pretty_name: 7.5}])

    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=True)
    label = graph.get_edges()[0].get("label")
    assert label is not None
    # "kWh per timestep" summed over timesteps yields a total in "kWh".
    assert ": 7.5 kWh (sum)" in label
    assert "per timestep" not in label.split(": 7.5")[1]


@pytest.mark.base
def test_build_graph_with_results_celsius_mean_annotation() -> None:
    """A mean-aggregated Celsius output is labelled ``(mean)`` and keeps the &#8451; entity."""
    ppdt = _make_two_component_ppdt(Units.CELSIUS)
    output = ppdt.wrapped_components[1].component_inputs[0].source_output
    assert output is not None
    pretty_name = output.get_pretty_name()
    ppdt.results_cumulative = pd.DataFrame([{pretty_name: 21.5}])

    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=True)
    label = graph.get_edges()[0].get("label")
    assert label is not None
    # The "in °C" input-field clause uses the HTML entity, and the cumulative
    # value is annotated with its own unit and "(mean)".
    assert ": 21.5" in label
    assert "(mean)" in label
    assert "&#8451;" in label
    assert "°C" not in label


@pytest.mark.base
def test_build_graph_with_results_without_source_output_omits_value() -> None:
    """An input lacking a ComponentOutput source gets no cumulative value appended."""
    controller = _FakeComponent("ControllerThing")
    boiler = _FakeComponent("Boiler")
    input_no_output = _make_input(
        target_name="Boiler",
        field_name="In",
        unit=Units.WATT,
        src_object_name="ControllerThing",
        src_field_name="Out",
        source_output=None,
    )
    ppdt = _make_ppdt(
        wrapped_components=[
            _FakeWrapper(controller, []),
            _FakeWrapper(boiler, [input_no_output]),
        ],
        results_cumulative=pd.DataFrame(),
    )
    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=True)
    label = graph.get_edges()[0].get("label")
    assert label is not None
    # No ": <number>" cumulative suffix when there is no ComponentOutput.
    assert ": " not in label


@pytest.mark.base
def test_build_graph_merges_parallel_edges_with_newline() -> None:
    r"""Two inputs sharing the same source/target node pair share one edge label joined by \n."""
    controller = _FakeComponent("Controller")
    boiler = _FakeComponent("Boiler")
    first = _make_input(
        target_name="Boiler",
        field_name="In1",
        unit=Units.WATT,
        src_object_name="Controller",
        src_field_name="Out1",
    )
    second = _make_input(
        target_name="Boiler",
        field_name="In2",
        unit=Units.WATT,
        src_object_name="Controller",
        src_field_name="Out2",
    )
    ppdt = _make_ppdt(
        wrapped_components=[
            _FakeWrapper(controller, []),
            _FakeWrapper(boiler, [first, second]),
        ]
    )
    chart = SystemChart(ppdt)
    graph = chart._build_graph(with_labels=True, with_class_names=False, with_results=False)
    edges = graph.get_edges()
    # A single edge for the shared node pair, with both labels joined by a literal \n.
    assert len(edges) == 1
    label = edges[0].get("label")
    assert label is not None
    assert "Out1 -> In1 in W" in label
    assert "Out2 -> In2 in W" in label
    assert "\\n" in label


# ---------------------------------------------------------------------------
# Direct unit tests for the edge-label concerns extracted from ``_build_graph``:
#   * ``_format_edge_label``  -- concern (3): label text + °C entity replacement
#   * ``_compute_result_annotation`` -- concern (4): cumulative value/unit/kind
# These complement the end-to-end ``_build_graph`` tests above by pinning the
# contract of each extracted method in isolation.
# ---------------------------------------------------------------------------


def _chart_with_results(output: ComponentOutput, value: float) -> SystemChart:
    """Build a ``SystemChart`` whose ``results_cumulative`` maps ``output`` to ``value``."""
    ppdt = _make_ppdt(
        wrapped_components=[],
        results_cumulative=pd.DataFrame([{output.get_pretty_name(): value}]),
    )
    return SystemChart(ppdt)


@pytest.mark.base
def test_format_edge_label_without_results_is_base_label() -> None:
    """``_format_edge_label`` with ``with_results=False`` returns only the base label."""
    chart = SystemChart(_make_ppdt(wrapped_components=[]))
    cinput = _make_input(
        target_name="Boiler",
        field_name="TemperatureIn",
        unit=Units.CELSIUS,
        src_object_name="Controller",
        src_field_name="TemperatureOut",
    )
    assert chart._format_edge_label(cinput, with_results=False) == ("TemperatureOut -> TemperatureIn in &#8451;")


@pytest.mark.base
def test_format_edge_label_with_results_appends_annotation() -> None:
    """``_format_edge_label`` with ``with_results=True`` appends the result annotation."""
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, Units.WATT, component_id=ComponentID("Source"))
    chart = _chart_with_results(output, 1234.5678)
    cinput = _make_input(
        target_name="Controller",
        field_name="In",
        unit=Units.WATT,
        src_object_name="Source",
        src_field_name="Out",
        source_output=output,
    )
    assert chart._format_edge_label(cinput, with_results=True) == ("Out -> In in W: 1234.568 W (mean)")


@pytest.mark.base
def test_format_edge_label_with_results_but_no_source_output_omits_annotation() -> None:
    """``with_results=True`` without a ComponentOutput source yields the base label only."""
    chart = SystemChart(_make_ppdt(wrapped_components=[], results_cumulative=pd.DataFrame()))
    cinput = _make_input(
        target_name="Boiler",
        field_name="In",
        unit=Units.WATT,
        src_object_name="Controller",
        src_field_name="Out",
        source_output=None,
    )
    label = chart._format_edge_label(cinput, with_results=True)
    assert label == "Out -> In in W"
    assert ": " not in label


@pytest.mark.base
def test_format_edge_label_replaces_celsius_in_annotation_too() -> None:
    """The °C -> &#8451; replacement applies to the whole label, including the annotation."""
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, Units.CELSIUS, component_id=ComponentID("Source"))
    chart = _chart_with_results(output, 21.5)
    cinput = _make_input(
        target_name="Controller",
        field_name="In",
        unit=Units.CELSIUS,
        src_object_name="Source",
        src_field_name="Out",
        source_output=output,
    )
    label = chart._format_edge_label(cinput, with_results=True)
    assert "°C" not in label
    assert "&#8451;" in label
    assert ": 21.5" in label
    assert "(mean)" in label


@pytest.mark.base
def test_compute_result_annotation_mean_unit() -> None:
    """A mean-aggregated unit keeps its unit and is tagged ``(mean)``."""
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, Units.WATT, component_id=ComponentID("Source"))
    chart = _chart_with_results(output, 1234.5678)
    assert chart._compute_result_annotation(output) == ": 1234.568 W (mean)"


@pytest.mark.base
def test_compute_result_annotation_sum_unit() -> None:
    """A sum-aggregated unit keeps its unit and is tagged ``(sum)``."""
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, Units.WATT_HOUR, component_id=ComponentID("Source"))
    chart = _chart_with_results(output, 42.0)
    assert chart._compute_result_annotation(output) == ": 42.0 Wh (sum)"


@pytest.mark.base
def test_compute_result_annotation_per_timestep_strips_suffix() -> None:
    """A 'per timestep' sum unit is shown in its base unit (e.g. kWh, not 'kWh per timestep')."""
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, Units.KWH_PER_TIMESTEP, component_id=ComponentID("Source"))
    chart = _chart_with_results(output, 7.5)
    assert chart._compute_result_annotation(output) == ": 7.5 kWh (sum)"


@pytest.mark.base
def test_compute_result_annotation_celsius_keeps_literal_degree_sign() -> None:
    r"""``_compute_result_annotation`` returns the raw suffix; °C entity replacement is ``_format_edge_label``'s job."""
    output = ComponentOutput("Source", "Out", LoadTypes.ANY, Units.CELSIUS, component_id=ComponentID("Source"))
    chart = _chart_with_results(output, 21.5)
    # The annotation keeps the literal °C; only _format_edge_label replaces it.
    assert chart._compute_result_annotation(output) == ": 21.5 °C (mean)"


@pytest.mark.base
def test_compute_result_annotation_of_a_running_total_keeps_its_unit() -> None:
    """A running total in Wh declared LAST shows its final value in Wh, tagged ``(last)``, not a sum."""
    output = ComponentOutput(
        "Source",
        "Out",
        LoadTypes.ANY,
        Units.WATT_HOUR,
        component_id=ComponentID("Source"),
        aggregation=OutputAggregation.LAST,
    )
    chart = _chart_with_results(output, 9876.5)
    assert chart._compute_result_annotation(output) == ": 9876.5 Wh (last)"


@pytest.mark.base
def test_an_output_without_aggregate_gets_no_run_value_on_its_connection() -> None:
    """An output declared NONE (a controller mode) has no run value, so its edge label carries none."""
    output = ComponentOutput(
        "Source",
        "Out",
        LoadTypes.ANY,
        Units.ANY,
        component_id=ComponentID("Source"),
        aggregation=OutputAggregation.NONE,
    )
    chart = _chart_with_results(output, float("nan"))
    cinput = _make_input(
        target_name="Target",
        field_name="In",
        unit=Units.ANY,
        src_object_name="Source",
        src_field_name="Out",
        source_output=output,
    )
    assert chart._compute_result_annotation(output) is None
    assert chart._format_edge_label(cinput, with_results=True) == "Out -> In in -"


@pytest.mark.base
def test_compute_result_annotation_none_source_output_returns_none() -> None:
    """A ``None`` source output yields no annotation (``None``)."""
    chart = SystemChart(_make_ppdt(wrapped_components=[], results_cumulative=pd.DataFrame()))
    assert chart._compute_result_annotation(None) is None


def _chart_writing_into(result_directory: Path) -> SystemChart:
    """The two-component chart, with a result directory to render into."""
    ppdt = _two_component_setup()
    ppdt.simulation_parameters = SimpleNamespace(result_directory=str(result_directory))  # type: ignore[assignment]
    return SystemChart(ppdt)


@pytest.mark.base
@pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz's dot is not installed")
def test_the_chart_is_rendered_into_the_result_directory_without_a_stray_write(tmp_path: Path) -> None:
    """``make_graphviz_chart`` writes its PNG under an enforcing write guard and nothing anywhere else.

    pydot's ``write_png`` went through a temporary file in the system temporary directory, which the
    guard refused (CI: ``open of '/tmp/<x>' by pydot/_vendor/tempfile.py``); ``dot`` now writes the PNG
    to its final path itself.
    """
    run = tmp_path / "run"
    ResultPathProvider.reset_ambient()
    try:
        with CalculationScope.open("chart", run_directory=run, mode=GuardMode.ENFORCE) as guard:
            entry = _chart_writing_into(run).make_graphviz_chart(
                with_labels=True, with_class_names=True, filename="chart.png", caption="chart", with_results=False
            )
            assert not guard.stray_writes
    finally:
        ResultPathProvider.reset_ambient()
    assert entry is not None
    assert (run / "chart.png").read_bytes().startswith(b"\x89PNG")
    assert sorted(path.name for path in run.iterdir()) == ["chart.png"]


@pytest.mark.base
def test_a_missing_graphviz_leaves_the_chart_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without ``dot`` on ``PATH`` the chart is logged as failed and left out, as it always was."""
    errors: list[str] = []
    monkeypatch.setattr(system_chart.shutil, "which", lambda _name: None)
    monkeypatch.setattr(system_chart.log, "error", errors.append)
    entry = _chart_writing_into(tmp_path).make_graphviz_chart(
        with_labels=False, with_class_names=False, filename="chart.png", caption="chart"
    )
    assert entry is None
    assert not (tmp_path / "chart.png").exists()
    assert len(errors) == 1
    assert "chart.png" in errors[0] and "Graphviz is not installed" in errors[0]


@pytest.mark.base
def test_a_failing_dot_leaves_the_chart_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When ``dot`` exits with an error, the chart is logged with what ``dot`` printed and left out."""
    errors: list[str] = []
    monkeypatch.setattr(system_chart.shutil, "which", lambda _name: "/usr/bin/dot")
    monkeypatch.setattr(
        system_chart.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stderr=b"syntax error in line 3"),
    )
    monkeypatch.setattr(system_chart.log, "error", errors.append)
    entry = _chart_writing_into(tmp_path).make_graphviz_chart(
        with_labels=False, with_class_names=False, filename="chart.png", caption="chart"
    )
    assert entry is None
    assert len(errors) == 1
    assert "chart.png" in errors[0] and "syntax error in line 3" in errors[0]


@pytest.mark.base
@pytest.mark.parametrize("failing_method", ["_build_graph", "render_png"])
def test_an_error_in_the_chart_code_reaches_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_method: str
) -> None:
    """A bug in the chart code fails the run instead of being logged as a missing Graphviz.

    ``make_graphviz_chart`` caught every exception and logged it as "Probably Graphviz is missing";
    it now catches only a missing ``dot`` and a failing one.
    """

    def raise_type_error(*_args: object, **_kwargs: object) -> None:
        raise TypeError("a bug in the chart code")

    errors: list[str] = []
    monkeypatch.setattr(system_chart.log, "error", errors.append)
    chart = _chart_writing_into(tmp_path)
    monkeypatch.setattr(chart, failing_method, raise_type_error)
    with pytest.raises(TypeError, match="a bug in the chart code"):
        chart.make_graphviz_chart(with_labels=False, with_class_names=False, filename="chart.png", caption="chart")
    assert not errors


@pytest.mark.base
def test_every_chart_variant_is_named_with_the_figure_format_extension(monkeypatch: pytest.MonkeyPatch) -> None:
    """The four chart files end in the format's extension, ``.png``, not in the enum member's name.

    The names were built with ``f"...{figure_format}"``, which formats a ``str``-mixin enum as
    ``FigureFormat.PNG``: the files were called ``System_no_Edge_labelsFigureFormat.PNG``.
    """
    requested: list = []

    def record(**spec):
        requested.append(spec["filename"])

    chart = _chart_writing_into(Path("unused"))
    chart.ppdt.simulation_parameters = SimpleNamespace(figure_format=FigureFormat.PNG)  # type: ignore[assignment]
    chart.ppdt.results_cumulative = pd.DataFrame()
    monkeypatch.setattr(chart, "make_graphviz_chart", record)
    chart.make_chart()
    assert requested == [
        "System_no_Edge_with_class_labels.png",
        "System_no_Edge_labels.png",
        "System_with_Edge_labels.png",
        "System_with_Edge_labels_and_results.png",
    ]


@pytest.mark.base
def test_the_charts_refuse_a_run_without_cumulative_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the sums and means over the run no chart is attempted, and the error names the option.

    The simulator computes them whenever ``MAKE_NETWORK_CHARTS`` is set, so their absence is a caller's
    bug. The result variant used to fail inside the guarded Graphviz call and was logged as "Graphviz is
    missing"; later it was left out quietly.
    """
    requested: list = []
    chart = _chart_writing_into(Path("unused"))
    chart.ppdt.simulation_parameters = SimpleNamespace(figure_format=FigureFormat.PNG)  # type: ignore[assignment]
    chart.ppdt.results_cumulative = None
    monkeypatch.setattr(chart, "make_graphviz_chart", lambda **spec: requested.append(spec["filename"]))
    with pytest.raises(ValueError, match="MAKE_NETWORK_CHARTS"):
        chart.make_chart()
    assert not requested


@pytest.mark.base
def test_system_chart_entry_fields() -> None:
    """Ensure SystemChartEntry stores file_path and caption by field order."""
    entry = system_chart.SystemChartEntry(file_path="/tmp/chart.png", caption="My Chart")
    assert entry.file_path == "/tmp/chart.png"
    assert entry.caption == "My Chart"
