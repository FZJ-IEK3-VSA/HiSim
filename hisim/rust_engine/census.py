"""A census of what a run's components exchange through the step values, for the Rust loop that will hold them.

The Rust loop keeps the step values as one vector of 64-bit floats and calls the components that have no Rust twin
back into Python with their inputs. That reproduces the Python loop bit for bit only if every component exchanges
plain floats through its own ports. The census records, for every component of a run, where that does not hold:

- the Python type of every value a component publishes (``set_output_value``): an ``int``, a ``bool`` or a numpy
  scalar becomes a float in a Rust vector, which a reader of that output, or the dtype of its result column, may
  notice;
- an input read while unconnected: ``get_input_value`` then returns the int ``0``, not ``0.0``;
- direct access to ``stsv.values``, past the component's ports;
- a write to an output that belongs to another component.

``HISIM_LOOP_CENSUS=1`` switches it on for a run; :func:`write` puts ``<result directory>/loop_census.json`` at the
end, one entry per component. For example, ``{"HeatDistributionController": {"class": "...", "calls": 105120,
"direct_values_access": 105120, "published_types": {"State": {"int": 105120}}, ...}}`` says that the controller
reads the step values past its ports on every call and publishes its state as an int.
"""

import collections
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

#: The environment variable that switches the census on.
CENSUS_VARIABLE = "HISIM_LOOP_CENSUS"


def type_name(value: Any) -> str:
    """Return the name a census uses for a value's type: ``float``, ``int``, ``bool``, ``numpy.float64``, ..."""
    kind = type(value)
    return kind.__name__ if kind.__module__ == "builtins" else f"{kind.__module__}.{kind.__name__}"


class ComponentCensus:
    """The census of one component, wrapped around its component wrapper's ``calculate_component``."""

    def __init__(self, wrapper: Any) -> None:
        self.component = wrapper.my_component
        self.own_outputs = {id(output) for output in self.component.outputs}
        self.calls = 0
        self.direct_values_access = 0
        self.unconnected_reads: collections.Counter = collections.Counter()
        self.foreign_writes: collections.Counter = collections.Counter()
        self.published_types: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        self._calculate = wrapper.calculate_component
        wrapper.calculate_component = self.calculate_component

    def calculate_component(self, timestep: int, single_time_step_values: Any, force_convergence: bool) -> None:
        """Run the component's step on a counting stand-in of the step values."""
        self.calls += 1
        self._calculate(timestep, _CountingValues(single_time_step_values, self), force_convergence)

    def as_record(self) -> Dict[str, Any]:
        """Return the census as a JSON-ready record."""
        return {
            "class": f"{type(self.component).__module__}.{type(self.component).__qualname__}",
            "calls": self.calls,
            "direct_values_access": self.direct_values_access,
            "unconnected_reads": dict(self.unconnected_reads),
            "foreign_writes": dict(self.foreign_writes),
            "published_types": {name: dict(counts) for name, counts in sorted(self.published_types.items())},
        }


class _CountingValues:
    """A ``SingleTimeStepValues`` stand-in that counts what a component does with it and passes everything through."""

    def __init__(self, values: Any, census: ComponentCensus) -> None:
        self._values = values
        self._census = census

    def get_input_value(self, component_input: Any) -> float:
        """Read an input, noting an unconnected one."""
        if component_input.source_output is None:
            self._census.unconnected_reads[component_input.field_name] += 1
        value: float = self._values.get_input_value(component_input)
        return value

    def set_output_value(self, output: Any, value: float) -> None:
        """Set an output, noting its value's type and whether it belongs to another component."""
        if id(output) not in self._census.own_outputs:
            self._census.foreign_writes[output.get_pretty_name()] += 1
        self._census.published_types[output.field_name][type_name(value)] += 1
        self._values.set_output_value(output, value)

    @property
    def values(self) -> List[Any]:
        """The step values themselves, noting that the component reads past its ports."""
        self._census.direct_values_access += 1
        values: List[Any] = self._values.values
        return values

    def __getattr__(self, name: str) -> Any:
        return getattr(self._values, name)


_CENSUSES: List[ComponentCensus] = []


def install(wrapped_components: Sequence[Any]) -> int:
    """Wrap every component of the run when ``HISIM_LOOP_CENSUS`` is set; return how many were wrapped."""
    if not os.environ.get(CENSUS_VARIABLE):
        return 0
    _CENSUSES.extend(ComponentCensus(wrapper) for wrapper in wrapped_components)
    return len(_CENSUSES)


def write(result_directory: str) -> Optional[Path]:
    """Write the run's census to ``loop_census.json`` in the result directory and forget it; None without a census."""
    if not _CENSUSES:
        return None
    path = Path(result_directory) / "loop_census.json"
    records = {census.component.component_name: census.as_record() for census in _CENSUSES}
    path.write_text(json.dumps(records, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    _CENSUSES.clear()
    return path
