"""The comparison of the results of two runs: whether they computed the same numbers, and where they differ most.

``scripts/midyear_oracle.py`` compares a run that starts in July with the July of a full year.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, List, Optional, Sequence

import numpy as np
import pandas as pd


@dataclass
class ResultComparison:
    """The numeric outcome of comparing two simulation result frames.

    Wiring parity proves the two systems are connected the same way; this proves they compute the
    same numbers. The comparison reports the worst absolute and relative deviation together with
    the column and timestamp where it occurred, because a migration that changes results by 1e-9 in
    one column is a very different finding from one that changes them everywhere. Structural
    problems — a column present on one side only, different row counts, different timestamps —
    are collected separately and make the comparison fail regardless of the numeric tolerance.

    Findings that are worth saying but do not make a comparison wrong go into :attr:`notes`
    instead. The one such finding today is column *order*: the two frames carry the same columns
    in a different sequence. Nothing downstream addresses a result column by position —
    postprocessing, the KPI layer, the goldens and the probes all look columns up by name — so a
    reordering is a fact about the frame, not a defect in it, and the comparison says so without
    failing. Every consumer of the deviations still gets them, because the values are matched by
    name and compared at exact equality either way.
    """

    #: Relative deviation below which two runs count as numerically identical. Identical configs on
    #: identical wiring must reproduce bit-for-bit up to floating point summation order, so the
    #: tolerance is deliberately at the noise floor rather than at an engineering tolerance.
    DEFAULT_RELATIVE_TOLERANCE: ClassVar[float] = 1e-12

    #: Absolute deviation at or below which a cell contributes no relative deviation at all. A
    #: column whose reference value is exactly zero — a battery that never discharges, a heater
    #: that never fires — has no scale to divide by, so the comparison divides by one instead and
    #: a numerically negligible 1e-15 of summation noise would be reported as a relative deviation
    #: of 1e-15/1 … which is harmless, while the same noise against a reference of 1e-15 would be
    #: reported as 100%. The floor removes both readings and leaves the true absolute deviation to
    #: :attr:`max_absolute_deviation`, which is not filtered.
    DEFAULT_ABSOLUTE_TOLERANCE: ClassVar[float] = 1e-9

    compared_columns: int = 0
    compared_rows: int = 0
    max_absolute_deviation: float = 0.0
    max_relative_deviation: float = 0.0
    worst_column: Optional[str] = None
    worst_timestamp: Optional[str] = None
    structural_problems: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def is_identical(self, relative_tolerance: float = DEFAULT_RELATIVE_TOLERANCE) -> bool:
        """Reports whether the two result frames agree within the given relative tolerance.

        Args:
            relative_tolerance: Largest relative deviation still considered identical.

        Returns:
            ``True`` when there is no structural problem and the worst relative deviation is within
            the tolerance.
        """
        return not self.structural_problems and self.max_relative_deviation <= relative_tolerance

    def describe(self) -> str:
        """Builds a one-paragraph report of the comparison, suitable for an assertion message.

        Returns:
            A multi-line description including the worst deviation and where it occurred.
        """
        lines = [
            f"compared {self.compared_columns} output columns over {self.compared_rows} timesteps",
            f"max absolute deviation: {self.max_absolute_deviation:.6g}",
            f"max relative deviation: {self.max_relative_deviation:.6g}",
        ]
        if self.worst_column is not None:
            lines.append(f"worst column: '{self.worst_column}' at {self.worst_timestamp}")
        lines.extend(f"structural problem: {problem}" for problem in self.structural_problems)
        lines.extend(f"note: {note}" for note in self.notes)
        return "\n".join(lines)

    @classmethod
    def between(cls, expected: pd.DataFrame, actual: pd.DataFrame) -> "ResultComparison":
        """Compares two result frames column by column and returns the worst deviation.

        Columns are matched by name rather than by position, so a run that produces the same
        outputs in a different order compares exactly as a run that produces them in the reference
        order does. The order difference itself is recorded as a note rather than as a structural
        problem: the two assembly paths reach the same set of columns by different registration
        routes, and no consumer of a result frame reads a column by position, so the sequence is
        worth reporting and is not a difference in the results.

        Rows, in contrast, are matched by position, which is only meaningful while both frames
        carry the same index. Two frames of equal length whose timestamps differ are therefore
        reported as a structural problem and not compared at all: subtracting row *n* of one run
        from row *n* of a run that started an hour later produces numbers, and every one of them
        would be meaningless.

        Args:
            expected: The reference result frame, e.g. ``Simulator.results_data_frame``.
            actual: The result frame of the system under test.

        Returns:
            The comparison outcome.
        """
        comparison = cls()
        expected_columns = [str(name) for name in expected.columns]
        actual_columns = [str(name) for name in actual.columns]
        missing = [name for name in expected_columns if name not in actual_columns]
        extra = [name for name in actual_columns if name not in expected_columns]
        if missing:
            comparison.structural_problems.append(f"columns missing from the actual results: {missing}")
        if extra:
            comparison.structural_problems.append(f"columns only in the actual results: {extra}")
        if not missing and not extra and expected_columns != actual_columns:
            comparison.notes.append("the result columns are in a different order")
        if len(expected.index) != len(actual.index):
            comparison.structural_problems.append(
                f"different number of timesteps: {len(expected.index)} vs {len(actual.index)}"
            )
            return comparison
        if not expected.index.equals(actual.index):
            differing = np.flatnonzero(np.asarray(expected.index != actual.index))
            first = int(differing[0]) if differing.size else 0
            comparison.structural_problems.append(
                f"the two frames cover different timesteps: row {first} is "
                f"{expected.index[first]} in the expected results and {actual.index[first]} in "
                "the actual ones"
            )
            return comparison
        cls._compare_columns(comparison, expected, actual, [n for n in expected_columns if n in actual_columns])
        return comparison

    @classmethod
    def _compare_columns(
        cls,
        comparison: "ResultComparison",
        expected: pd.DataFrame,
        actual: pd.DataFrame,
        shared: Sequence[str],
    ) -> None:
        """Fills in the numeric half of a comparison over the columns both frames carry.

        Split out of :meth:`between` so that the structural checks and the numeric sweep read as
        two separate steps: the first decides whether a comparison is meaningful at all, and only
        this one touches the values.

        Two deviations are filtered out of the relative reading rather than reported. A cell both
        runs left at NaN counts as equal, and a cell whose absolute deviation is at or below
        :attr:`ResultComparison.DEFAULT_ABSOLUTE_TOLERANCE` counts as equal too, because a column
        whose reference is exactly zero has no scale to divide by and would otherwise report
        numerically negligible noise as a large relative deviation.
        :attr:`ResultComparison.max_absolute_deviation` is not filtered and keeps reporting the
        true worst absolute difference of every column.

        Args:
            comparison: The comparison being filled in; modified in place.
            expected: The reference frame.
            actual: The frame under test.
            shared: The column names present in both, in the reference frame's order.
        """
        comparison.compared_columns = len(shared)
        comparison.compared_rows = len(expected.index)
        for name in shared:
            left = expected[name].to_numpy(dtype=float)
            right = actual[name].to_numpy(dtype=float)
            # NaN semantics: NaN==NaN counts as equal (a value both runs failed to produce is the
            # same value), while NaN on one side only can never be absorbed by any tolerance, so it
            # is a structural problem rather than a deviation — arithmetic on it would otherwise
            # propagate NaN through max() and silently report zero deviation.
            mismatched_nan = np.isnan(left) ^ np.isnan(right)
            if mismatched_nan.any():
                first = int(np.argmax(mismatched_nan))
                comparison.structural_problems.append(
                    f"column '{name}' is NaN on one side only in {int(mismatched_nan.sum())} "
                    f"row(s), first at {expected.index[first]}"
                )
                continue
            both_nan = np.isnan(left)
            absolute = np.abs(left - right)
            absolute[both_nan] = 0.0
            scale = np.maximum(np.abs(left), np.abs(right))
            scale[both_nan | (scale == 0.0)] = 1.0
            relative = absolute / scale
            relative[absolute <= cls.DEFAULT_ABSOLUTE_TOLERANCE] = 0.0
            position = int(relative.argmax()) if relative.size else 0
            if relative.size and relative[position] > comparison.max_relative_deviation:
                comparison.max_relative_deviation = float(relative[position])
                comparison.worst_column = name
                comparison.worst_timestamp = str(expected.index[position])
            if absolute.size:
                comparison.max_absolute_deviation = max(comparison.max_absolute_deviation, float(absolute.max()))
