"""The static checks of a component's inspection (:mod:`tools.rust_agents.inspection`) find the lines they name."""

import textwrap
from typing import Dict, List

import pytest

from tools.rust_agents import inspection

pytestmark = pytest.mark.base

SOURCE = textwrap.dedent('''\
    import numpy as np

    CACHE = {}


    class Toy:
        @staticmethod
        def helper(x):
            return np.exp(x)

        def i_simulate(self, timestep, stsv, force_convergence):
            value = stsv.values[3]
            if value == 0.0:
                raise ValueError("zero")
            self.state.temperature = round(value, 2)
            self.memo = value
            self.cache[timestep] = value
            CACHE[timestep] = value
            for name in {"a", "b"}:
                print(name)
            if self.mode == other:
                pass
            if self.mode == "on":
                pass

            def nested():
                return np.log(2.0)

            return nested
''')


def checks_by_line() -> Dict[str, List[int]]:
    """The lines each check found in the toy's two functions (the nested one is left to its own visit)."""
    spans = [span for span in inspection.function_spans(SOURCE) if span.qualname in ("Toy.helper", "Toy.i_simulate")]
    found: Dict[str, List[int]] = {}
    for hit in inspection.static_checks("toy.py", SOURCE, spans):
        found.setdefault(hit.check, []).append(hit.line)
    return found


def test_every_check_finds_its_line() -> None:
    """Catches a check that misses its construct, or one that reads into a nested function."""
    found = checks_by_line()
    assert found["numpy"] == [9]
    assert found["step_values_past_the_ports"] == [12]
    assert found["exact_float_comparison"] == [13]
    assert found["raises"] == [14]
    assert found["rounding_and_casts"] == [15]
    assert sorted(found["instance_write_outside_the_state_record"]) == [16, 17]
    assert found["state_outside_the_instance"] == [18]
    assert found["unordered_iteration"] == [19]
    assert found["exact_comparison_to_review"] == [21]


def test_a_line_belongs_to_its_innermost_function() -> None:
    """Catches a line of a nested function counted as its outer function's."""
    spans = inspection.function_spans(SOURCE)
    nested, step = inspection.innermost(spans, 27), inspection.innermost(spans, 12)
    assert nested is not None and nested.qualname == "Toy.i_simulate.<locals>.nested"
    assert step is not None and step.qualname == "Toy.i_simulate"
    assert inspection.innermost(spans, 3) is None
