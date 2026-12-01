"""The post-processing's reductions and KPI helpers give Python's bits in Rust (bead 4fhq.37.1).

A component's KPIs sum, average and bound result columns with numpy and pandas (``Series.sum``, ``np.mean``,
``KpiHelperClass``). ``hisim_component::numpy_reductions`` ports numpy's pairwise summation and pandas' NaN skipping,
``hisim_postprocessing::KpiHelperClass`` the helpers; ``hisim_rust_engine`` exposes both. Each case hands one column to
both sides and compares the bits: columns of every length around numpy's block sizes, a year of 900 s steps, signs that
cancel, NaN inside, NaN alone, a negative zero, and a column read from a results frame built as the simulator builds
it, which numpy reads with a stride. The module is skipped when it is not installed, unless ``HISIM_EXECUTOR_REQUIRED``
is set.
"""

import importlib
import math
import os
import struct
import warnings
from typing import Any, List

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.kpi_computation.kpi_structure import KpiHelperClass

ENGINE_MODULE = "hisim_rust_engine"
REQUIRED_VARIABLE = "HISIM_EXECUTOR_REQUIRED"


def engine() -> Any:
    """The engine module, or the case skipped when it is not installed and not required."""
    if os.environ.get(REQUIRED_VARIABLE):
        return importlib.import_module(ENGINE_MODULE)
    return pytest.importorskip(ENGINE_MODULE)


def bits(value: float) -> int:
    """The binary64 of a float; every NaN is one value, since the reductions never make a payload."""
    return 0x7FF8000000000000 if math.isnan(value) else struct.unpack("<q", struct.pack("<d", value))[0]


def column(length: int, seed: int, kind: str) -> np.ndarray:
    """A random column of one kind: power-like, cancelling signs, NaN inside or NaN alone."""
    generator = np.random.default_rng(seed)
    values = generator.normal(1500.0, 900.0, length)
    if kind == "cancelling":
        values = generator.normal(0.0, 1.0, length) * 10.0 ** generator.integers(-3, 6, length)
    if kind == "nan" and length:
        values[generator.integers(0, length, max(1, length // 50))] = np.nan
    if kind == "all_nan":
        values = np.full(length, np.nan)
    return values


LENGTHS = [0, 1, 2, 7, 8, 9, 15, 16, 17, 127, 128, 129, 130, 255, 256, 257, 1000, 1441, 35040]
CASES = [(length, seed, kind) for length in LENGTHS for seed in (1, 2) for kind in ("power", "cancelling", "nan", "all_nan")]


def python_reductions(values: np.ndarray) -> List[float]:
    """numpy's and pandas' reductions of the column, in the order ``column_reductions`` returns them."""
    series = pd.Series(values)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return [float(np.sum(values)), float(np.mean(values)), float(series.sum()), float(series.mean()), float(series.max()), float(series.min())]


@pytest.mark.base
@pytest.mark.parametrize("length,seed,kind", CASES)
def test_a_column_reduces_to_python_s_bits(length: int, seed: int, kind: str) -> None:
    """np.sum, np.mean and the NaN-skipping Series.sum, .mean, .max and .min agree bit for bit."""
    values = column(length, seed, kind)
    got = engine().column_reductions(values.tolist())
    expected = python_reductions(values)
    names = ["np.sum", "np.mean", "Series.sum", "Series.mean", "Series.max", "Series.min"]
    assert [bits(value) for value in got] == [bits(value) for value in expected], dict(zip(names, zip(expected, got)))


@pytest.mark.base
@pytest.mark.parametrize("length,seed,kind", [case for case in CASES if case[2] != "all_nan"])
def test_the_kpi_helpers_give_python_s_bits(length: int, seed: int, kind: str) -> None:
    """compute_total_energy_from_power_timeseries and compute_mean_max_min_values agree bit for bit, or both refuse."""
    values = column(length, seed, kind)
    module = engine()
    energy = KpiHelperClass.compute_total_energy_from_power_timeseries(pd.Series(values, dtype=float), 900)
    assert bits(module.compute_total_energy_from_power_timeseries(values.tolist(), 900.0)) == bits(energy)
    if length == 0:
        with pytest.raises(ValueError, match="zero-size array to reduction operation maximum"):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                KpiHelperClass.compute_mean_max_min_values(values)
        with pytest.raises(ValueError, match="zero-size array to reduction operation maximum"):
            module.compute_mean_max_min_values(values.tolist())
        return
    expected = KpiHelperClass.compute_mean_max_min_values(values)
    assert [bits(value) for value in module.compute_mean_max_min_values(values.tolist())] == [bits(value) for value in expected]


@pytest.mark.base
def test_a_negative_zero_sums_as_numpy_sums_it() -> None:
    """numpy's reduction starts from its identity, so a lone negative zero sums to a positive one; the mean follows."""
    got = engine().column_reductions([-0.0])
    assert [bits(value) for value in got] == [bits(value) for value in python_reductions(np.array([-0.0]))]


@pytest.mark.base
def test_a_column_of_a_results_frame_reduces_to_python_s_bits() -> None:
    """A column of a frame built from rows, as ``Simulator.prepare_post_processing`` builds it, which numpy reads with a
    stride, sums and averages to the bits of the same values read as one contiguous list."""
    generator = np.random.default_rng(7)
    rows = [generator.normal(800.0, 400.0, 23) for _ in range(35040)]
    frame = pd.DataFrame(data=rows, columns=[f"output {index}" for index in range(23)])
    module = engine()
    for index in (0, 11, 22):
        series = frame.iloc[:, index]
        got = module.column_reductions(series.tolist())
        assert bits(got[2]) == bits(float(series.sum())), index
        assert bits(got[3]) == bits(float(series.mean())), index
        energy = KpiHelperClass.compute_total_energy_from_power_timeseries(series.loc[series > 0.0], 900)
        positive = [value for value in series.tolist() if value > 0.0]
        assert bits(module.compute_total_energy_from_power_timeseries(positive, 900.0)) == bits(energy), index
