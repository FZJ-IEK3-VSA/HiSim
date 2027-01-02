"""Which outputs of a run get charts, and why the others do not.

A chart of an output is worth drawing only when the output changes and its values can be read
over time. Two kinds of output get no line, carpet, single-day or monthly bar chart:

- an output with the same value in every time step of the run (a constant parameter such as
  ``MinimumChargingPowerInWatt``, or a cooling output that is 0 in a house that is never cooled):
  its charts would be flat lines and equal bars;
- an output that declares the aggregation ``NONE`` (:class:`~hisim.loadtypes.OutputAggregation`):
  a controller mode, a timer that restarts at every switch, an angle of the sun. No monthly value
  of it means anything, and by the owner's decision of 2026-10-15 it gets no charts at all.

An output that declares ``RATIO``, such as a COP, gets no monthly bar chart, since it has no monthly value, but the
others, unless it never changes.

The CSV and pickle exports are not affected: they always contain every output.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Protocol, Sequence, Tuple

import pandas as pd

from hisim.loadtypes import OutputAggregation, Units


class _ChartOutputLike(Protocol):
    """Structural view of an output record read by chart selection and plotters."""

    @property
    def component_name(self) -> str:
        """Owning component's runtime name."""

    @property
    def field_name(self) -> str:
        """Output field name."""

    @property
    def full_name(self) -> str:
        """Combined component and field name."""

    @property
    def unit(self) -> Units:
        """Physical unit of the output."""

    @property
    def aggregation(self) -> OutputAggregation:
        """Declared time-series aggregation."""

    @property
    def output_description(self) -> Optional[str]:
        """Human-readable description of the output."""


@dataclass(frozen=True)
class OutputWithoutCharts:
    """An output of the run that gets no charts, and the value it kept if it was constant.

    Examples: ``OutputWithoutCharts("Battery", "MinimumChargingPowerInWatt", "W", -10000.0)`` is
    constant; ``OutputWithoutCharts("Weather", "Azimuth", "Degrees", None)`` changes but declares no
    aggregate. The unit is the value of the output's :class:`~hisim.loadtypes.Units` member.
    """

    component_name: str
    field_name: str
    unit: str
    #: The value in every time step if the output is constant, else ``None``.
    constant_value: Optional[float]

    @property
    def is_constant(self) -> bool:
        """Return whether the output had one value over the whole run."""
        return self.constant_value is not None

    def reason(self) -> str:
        """Return why the output has no charts.

        A constant value is written with six significant digits, e.g. ``constant at -10000`` or
        ``constant at 0.123457``. A negative zero, which a component computing ``-1 * 0.0``
        publishes, is written as ``0``.

        Returns:
            ``"constant at <value>"`` or ``"no aggregate declared"``.
        """
        if self.constant_value is None:
            return "no aggregate declared"
        value_without_negative_zero = self.constant_value + 0.0
        return f"constant at {value_without_negative_zero:.6g}"


class ChartSelection:
    """The outputs of one run that get charts, and those that do not.

    Built once per run from the result table (:meth:`of_results`); the line, carpet and single-day
    charts draw all of :attr:`charted_outputs`, and the monthly bar charts those of them that have a
    monthly value.
    """

    def __init__(
        self,
        charted_outputs: List[Tuple[int, _ChartOutputLike]],
        outputs_without_charts: List[OutputWithoutCharts],
    ) -> None:
        """Hold the selection.

        Args:
            charted_outputs: The outputs that get charts, each with its column index in the result table.
            outputs_without_charts: The other outputs, in the order of the result table.
        """
        self.charted_outputs: List[Tuple[int, _ChartOutputLike]] = charted_outputs
        self.outputs_without_charts: List[OutputWithoutCharts] = outputs_without_charts

    def note_on_the_rest(self) -> str:
        """Return one line for the log that names every output without charts and why it has none.

        Example: ``No charts for 2 outputs: Battery.MinimumPower (constant at -10000 W), Weather.Azimuth (no aggregate declared)``.

        Returns:
            The line; it is meant for a run with at least one output without charts.
        """
        named = [
            f"{output.component_name}.{output.field_name} ({output.reason()}{' ' + output.unit if output.is_constant else ''})"
            for output in self.outputs_without_charts
        ]
        return f"No charts for {len(named)} outputs: {', '.join(named)}"

    @classmethod
    def of_results(cls, all_outputs: Sequence[_ChartOutputLike], results: pd.DataFrame) -> "ChartSelection":
        """Sort the outputs of a run into those that get charts and those that do not.

        An output is constant when its smallest and largest value over the run are equal. A
        column that is NaN in every time step has neither and is charted as before. A constant
        output is reported as constant whatever aggregation it declares, since its value says more
        than its declaration.

        Args:
            all_outputs: The run's outputs, in the order of the result table's columns.
            results: The result table, one column per output and one row per time step.

        Returns:
            The selection.
        """
        charted_outputs: List[Tuple[int, _ChartOutputLike]] = []
        outputs_without_charts: List[OutputWithoutCharts] = []
        for index, output in enumerate(all_outputs):
            column = results.iloc[:, index]
            minimum, maximum = column.min(), column.max()
            is_constant = not math.isnan(minimum) and minimum == maximum
            if is_constant or output.aggregation == OutputAggregation.NONE:
                unit = output.unit.value if isinstance(output.unit, Units) else str(output.unit)
                constant_value = float(minimum) if is_constant else None
                outputs_without_charts.append(
                    OutputWithoutCharts(output.component_name, output.field_name, unit, constant_value)
                )
            else:
                charted_outputs.append((index, output))
        return cls(charted_outputs, outputs_without_charts)
