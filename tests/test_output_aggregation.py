"""Tests for the aggregation every component output declares, and for which outputs get charts.

An output declares how its time steps are combined into monthly values and a run total
(:class:`hisim.loadtypes.OutputAggregation`); one that declares nothing follows its unit, as all
outputs did before. Outputs declared ``NONE`` and outputs constant over the run get no charts, and the report
lists each of them once, with the reason (:class:`hisim.postprocessing.chart_selection.ChartSelection`).
The resampling itself is tested in ``test_simulator_get_std_results.py``, the bar chart's axis
label in ``test_charts.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.config import ComponentID
from hisim.postprocessing import chart_singleday, charts
from hisim.postprocessing.chart_selection import ChartSelection, OutputWithoutCharts
from hisim.postprocessing.postprocessing_main import PostProcessor
from hisim.simulationparameters import SimulationParameters

pytestmark: pytest.MarkDecorator = pytest.mark.base


def _output(field_name: str, unit: lt.Units, aggregation: lt.OutputAggregation | None = None) -> cp.ComponentOutput:
    """Build one output of a component named ``Comp``."""
    return cp.ComponentOutput(
        object_name="Comp",
        field_name=field_name,
        load_type=lt.LoadTypes.ANY,
        unit=unit,
        component_id=ComponentID("Comp"),
        aggregation=aggregation,
    )


def test_the_unit_rule_is_the_rule_of_the_mean_units() -> None:
    """Every unit averaged by default is averaged and every other one summed, as before.

    The fourteen units are written out, as in ``UNITS_USING_MEAN_AGGREGATION`` before outputs declared
    their aggregation (plus ``WATT_PER_SQUARE_METER_PER_KELVIN`` and ``KELVIN_PER_WATT``), so a change to the set, which moves
    the monthly values and run totals of every output that declares none, fails here.
    """
    averaged_units = {
        lt.Units.CELSIUS,
        lt.Units.KELVIN,
        lt.Units.KELVIN_PER_WATT,
        lt.Units.ANY,
        lt.Units.METER_PER_SECOND,
        lt.Units.DEGREES,
        lt.Units.WATT,
        lt.Units.KILOWATT,
        lt.Units.WATT_PER_SQUARE_METER,
        lt.Units.WATT_PER_SQUARE_METER_PER_KELVIN,
        lt.Units.KG_PER_SEC,
        lt.Units.PERCENT,
        lt.Units.FRACTION,
        lt.Units.PASCAL,
    }
    assert lt.OutputAggregation.units_averaged_by_default() == averaged_units
    for unit in lt.Units:
        expected = lt.OutputAggregation.MEAN if unit in averaged_units else lt.OutputAggregation.SUM
        assert lt.OutputAggregation.of_unit(unit) == expected
        assert lt.OutputAggregation.of_unit(unit.value) == expected


def test_an_output_that_declares_nothing_follows_its_unit() -> None:
    """A power is averaged and an energy summed when the output declares no aggregation."""
    assert _output("Power", lt.Units.WATT).aggregation == lt.OutputAggregation.MEAN
    assert _output("Energy", lt.Units.WATT_HOUR).aggregation == lt.OutputAggregation.SUM


def test_a_declared_aggregation_overrides_the_unit() -> None:
    """A running total in Wh declared LAST stays LAST, although its unit would be summed."""
    assert _output("Total", lt.Units.WATT_HOUR, lt.OutputAggregation.LAST).aggregation == lt.OutputAggregation.LAST


def _selection_case() -> tuple[List[cp.ComponentOutput], pd.DataFrame]:
    """Four outputs over 96 time steps: a changing power, a constant, a changing mode declared NONE, a NaN column."""
    outputs = [
        _output("Power", lt.Units.WATT),
        _output("MinimumPower", lt.Units.WATT),
        _output("Mode", lt.Units.ANY, lt.OutputAggregation.NONE),
        _output("Missing", lt.Units.WATT),
    ]
    steps = np.arange(96, dtype=float)
    results = pd.DataFrame(
        {"p": steps, "c": np.full(96, -10000.0), "m": (steps % 3) - 1.0, "n": np.full(96, np.nan)},
        index=pd.date_range("2021-01-01", periods=96, freq="900s"),
    )
    return outputs, results


def test_constant_outputs_and_outputs_without_aggregate_are_not_charted() -> None:
    """Only the changing outputs with an aggregate are charted; the others are kept with their reason."""
    outputs, results = _selection_case()

    selection = ChartSelection.of_results(outputs, results)

    assert [(index, output.field_name) for index, output in selection.charted_outputs] == [(0, "Power"), (3, "Missing")]
    assert selection.outputs_without_charts == [
        OutputWithoutCharts("Comp", "MinimumPower", "W", -10000.0),
        OutputWithoutCharts("Comp", "Mode", "-", None),
    ]
    assert [output.field_name for output in selection.constant_outputs] == ["MinimumPower"]


def test_a_constant_output_declared_none_is_listed_as_constant() -> None:
    """A mode that never changes is reported with its value rather than dropped silently."""
    outputs = [_output("Mode", lt.Units.ANY, lt.OutputAggregation.NONE)]
    results = pd.DataFrame({"m": np.zeros(10)})

    selection = ChartSelection.of_results(outputs, results)

    assert selection.outputs_without_charts == [OutputWithoutCharts("Comp", "Mode", "-", 0.0)]
    assert selection.outputs_without_charts[0].reason() == "constant at 0"


def test_the_table_of_outputs_without_charts_names_the_reason_of_each() -> None:
    """The report's table names component, output, unit and why the output has no charts."""
    outputs, results = _selection_case()

    table = ChartSelection.of_results(outputs, results).outputs_without_charts_table()

    assert table == [
        ["Component", "Output", "Unit", "Reason"],
        ["Comp", "MinimumPower", "W", "constant at -10000"],
        ["Comp", "Mode", "-", "no aggregate declared"],
    ]


def test_a_negative_zero_is_reported_as_zero() -> None:
    """A storage publishing -0.0 all year is listed with the value 0, not -0."""
    storage_output = OutputWithoutCharts("Storage", "ThermalPowerFromSecondaryHeatGenerator", "W", -0.0)
    assert storage_output.reason() == "constant at 0"


class _RecordingChart:
    """Stands in for a chart class and records the outputs it was asked to draw."""

    drawn: List[str] = []

    def __init__(self, output: str, **_kwargs: Any) -> None:
        """Record the output's name."""
        self.output = output

    def plot(self, **_kwargs: Any) -> str:
        """Record the drawing and return a stand-in report entry."""
        _RecordingChart.drawn.append(self.output)
        return self.output


def test_every_chart_kind_draws_only_the_charted_outputs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The constant output and the output declared NONE get no line, bar, carpet or single-day chart.

    The single-day charts are drawn twice: by ``PLOT_SINGLE_DAYS`` and by the debugging charts of a
    one-day run (``PLOT_SPECIAL_TESTING_SINGLE_DAY``).
    """
    outputs, results = _selection_case()
    selection = ChartSelection.of_results(outputs, results)
    ppdt = SimpleNamespace(
        all_outputs=outputs,
        results=results,
        results_monthly=results.resample("ME").mean(),
        simulation_parameters=SimpleNamespace(
            result_directory="unused",
            figure_format="png",
            start_date=results.index[0].to_pydatetime(),
            end_date=results.index[-1].to_pydatetime(),
            seconds_per_timestep=900,
        ),
        time_correction_factor_in_hours_per_timestep=0.25,
    )
    for output in outputs:
        output.output_description = "description"
    monkeypatch.setattr(charts, "Line", _RecordingChart)
    monkeypatch.setattr(charts, "BarChart", _RecordingChart)
    monkeypatch.setattr(charts, "Carpet", _RecordingChart)
    monkeypatch.setattr(chart_singleday, "ChartSingleDay", _RecordingChart)
    _RecordingChart.drawn = []
    entries: List[Any] = []
    processor = PostProcessor()

    processor.make_line_plots(ppdt, selection, report_image_entries=entries)  # type: ignore[arg-type]
    processor.make_monthly_bar_charts(ppdt, selection, report_image_entries=entries)  # type: ignore[arg-type]
    processor.make_carpet_plots(ppdt, selection, report_image_entries=entries)  # type: ignore[arg-type]
    processor.make_single_day_plots(0, ppdt, selection, report_image_entries=entries)  # type: ignore[arg-type]
    processor.make_special_one_day_debugging_plots(
        ppdt, selection, report_image_entries=entries  # type: ignore[arg-type]
    )

    assert _RecordingChart.drawn == ["Comp # Power", "Comp # Missing"] * 5
    assert entries == _RecordingChart.drawn


class _RecordingReport:
    """Stands in for the report generator and records what is written into it."""

    def __init__(self) -> None:
        """Start with an empty record."""
        self.headings: List[Any] = []
        self.tables: List[Any] = []
        self.texts: List[Any] = []

    def write_heading_with_style_heading_one(self, lines: List[str]) -> None:
        """Record a chapter heading."""
        self.headings.append(lines)

    def write_tables_to_report(self, table: List[List[str]]) -> None:
        """Record a table."""
        self.tables.append(table)

    def write_with_normal_alignment(self, lines: List[str]) -> None:
        """Record a paragraph."""
        self.texts.append(lines)

    def page_break(self) -> None:
        """Ignore the page break."""


def test_the_report_lists_every_output_without_charts_once() -> None:
    """One chapter names every constant output and every output without aggregate, each with its reason."""
    outputs, results = _selection_case()
    report = _RecordingReport()
    processor = PostProcessor()
    processor.chapter_counter = 7
    selection = ChartSelection.of_results(outputs, results)

    processor.write_outputs_without_charts_to_report(report, selection)  # type: ignore[arg-type]

    assert report.headings == [["7. Outputs Without Charts"]]
    assert report.tables == [selection.outputs_without_charts_table()]
    assert "Constant over the run: 1. No aggregate declared: 1" in report.texts[0][0]


def test_no_chapter_is_written_when_every_output_is_charted() -> None:
    """A run in which every output gets charts gets no empty chapter."""
    outputs = [_output("Power", lt.Units.WATT)]
    report = _RecordingReport()

    PostProcessor().write_outputs_without_charts_to_report(
        report, ChartSelection.of_results(outputs, pd.DataFrame({"p": [1.0, 2.0]}))  # type: ignore[arg-type]
    )

    assert not report.headings and not report.tables


def _aggregations(component: Any) -> dict[str, lt.OutputAggregation]:
    """Return every output of ``component`` by field name with its resolved aggregation."""
    return {output.field_name: output.aggregation for output in component.outputs}


def test_the_unused_components_declare_the_aggregation_their_unit_rule_gets_wrong() -> None:
    """Running totals, stored states, binary flags and prices declare their real aggregation.

    Catches an output whose unit suggests the wrong rule, such as a running total in Wh that a year's
    table would add up again. A running total or counter is LAST, a stored amount or state of charge is
    MEAN, a price is MEAN, and a multi-valued mode is NONE. No system setup uses these classes.
    Every other output of each class must stay on the aggregation its unit rule gives it.
    """
    from hisim.components import (  # pylint: disable=import-outside-toplevel
        example_component,
        example_storage,
        generic_chp,
        generic_electrolyzer_and_h2_storage,
        generic_fuel_cell,
        heating_meter,
        tariff_provider,
    )
    from hisim.components import controller_l1_fuel_cell  # pylint: disable=import-outside-toplevel
    from hisim.components.controller_l2_ptx_energy_management_system import (  # pylint: disable=import-outside-toplevel
        PTXController,
        PTXControllerConfig,
        PtxOperationMode,
    )
    from tests import functions_for_testing as fft  # pylint: disable=import-outside-toplevel

    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)

    fuel_cell = generic_fuel_cell.FuelCell(
        my_simulation_parameters=parameters, config=generic_fuel_cell.FuelCellConfig.preset_pem("FuelCell")
    )
    fuel_cell_controller = controller_l1_fuel_cell.FuelCellController(
        my_simulation_parameters=parameters,
        config=controller_l1_fuel_cell.FuelCellControllerConfig.preset_pem("FuelCellController"),
    )
    hydrogen_storage = generic_electrolyzer_and_h2_storage.HydrogenStorage(
        my_simulation_parameters=parameters,
        config=generic_electrolyzer_and_h2_storage.ElectrolyzerWithHydrogenStorageConfig.preset_standard(
            "HydrogenStorage"
        ),
    )
    heat_meter = heating_meter.HeatingMeter(
        my_simulation_parameters=parameters,
        config=heating_meter.HeatingMeterConfig.preset_standard("HeatingMeter"),
    )
    simple_storage = example_storage.SimpleStorage(
        my_simulation_parameters=parameters,
        config=example_storage.SimpleStorageConfig.preset_thermal("SimpleStorage"),
    )
    example = example_component.ExampleComponent(
        my_simulation_parameters=parameters, config=fft.sized_example_component_config()
    )
    chp_controller = generic_chp.L1CHPController(
        my_simulation_parameters=parameters,
        config=generic_chp.L1CHPControllerConfig.preset_hydrogen("CHPController"),
    )
    ptx_controller = PTXController(
        my_simulation_parameters=parameters,
        config=PTXControllerConfig.for_device("PTXController", "HTecME450", PtxOperationMode.NOMINAL_LOAD),
    )
    tariff = tariff_provider.TariffProvider(
        my_simulation_parameters=parameters,
        config=tariff_provider.TariffProviderConfig.get_default_config(),
    )

    expected: list[tuple[Any, dict[str, lt.OutputAggregation]]] = [
        (
            fuel_cell,
            {
                generic_fuel_cell.FuelCell.FuelCellState: lt.OutputAggregation.NONE,
                generic_fuel_cell.FuelCell.TotalEnergyProduced: lt.OutputAggregation.LAST,
                generic_fuel_cell.FuelCell.NumberofCycles: lt.OutputAggregation.LAST,
                generic_fuel_cell.FuelCell.TotalRampUpTime: lt.OutputAggregation.LAST,
                generic_fuel_cell.FuelCell.TotalRampDownTime: lt.OutputAggregation.LAST,
                generic_fuel_cell.FuelCell.TotalHydrogenConsumed: lt.OutputAggregation.LAST,
                generic_fuel_cell.FuelCell.TotalOxygenConsumed: lt.OutputAggregation.LAST,
                generic_fuel_cell.FuelCell.TotalWaterProduced: lt.OutputAggregation.LAST,
                generic_fuel_cell.FuelCell.OperatingTime: lt.OutputAggregation.LAST,
            },
        ),
        (
            fuel_cell_controller,
            {
                controller_l1_fuel_cell.FuelCellController.CurrentMode: lt.OutputAggregation.NONE,
                controller_l1_fuel_cell.FuelCellController.ShutdownCount: lt.OutputAggregation.LAST,
                controller_l1_fuel_cell.FuelCellController.StandbyCount: lt.OutputAggregation.LAST,
                controller_l1_fuel_cell.FuelCellController.PowerNotProvided: lt.OutputAggregation.LAST,
                controller_l1_fuel_cell.FuelCellController.OffCount: lt.OutputAggregation.LAST,
            },
        ),
        (
            hydrogen_storage,
            {
                generic_electrolyzer_and_h2_storage.HydrogenStorage.CurrentHydrogenFillLevel: lt.OutputAggregation.MEAN,
            },
        ),
        (
            heat_meter,
            {
                heating_meter.HeatingMeter.CumulativeConsumption: lt.OutputAggregation.LAST,
                heating_meter.HeatingMeter.CumulativeProduction: lt.OutputAggregation.LAST,
            },
        ),
        (
            simple_storage,
            {example_storage.SimpleStorage.CurrentFillLevel: lt.OutputAggregation.MEAN},
        ),
        (
            example,
            {example_component.ExampleComponent.StoredEnergy: lt.OutputAggregation.MEAN},
        ),
        (
            chp_controller,
            {
                generic_chp.L1CHPController.CHPControllerOnOffSignal: lt.OutputAggregation.MEAN,
                generic_chp.L1CHPController.CHPControllerHeatingModeSignal: lt.OutputAggregation.MEAN,
            },
        ),
        (
            ptx_controller,
            {PTXController.EnergyToBattery: lt.OutputAggregation.LAST},
        ),
        (
            tariff,
            {
                tariff_provider.TariffProvider.PricePurchase: lt.OutputAggregation.MEAN,
                tariff_provider.TariffProvider.PriceInjection: lt.OutputAggregation.MEAN,
                tariff_provider.TariffProvider.BillingPeriodPeakSoFar: lt.OutputAggregation.LAST,
            },
        ),
    ]
    for component, declarations in expected:
        aggregations = _aggregations(component)
        assert declarations, "each case must assert at least one output"
        assert set(declarations) <= set(aggregations), (component.component_name, sorted(aggregations))
        for output in component.outputs:
            expected_aggregation = declarations.get(output.field_name, lt.OutputAggregation.of_unit(output.unit))
            assert aggregations[output.field_name] == expected_aggregation, (
                component.component_name,
                output.field_name,
                expected_aggregation,
                aggregations[output.field_name],
            )
