"""Drive one component through defined inputs, as Python, as the Python stand-in of its twin, or as its Rust twin.

A harness test builds the component, wraps it in a :class:`Stepper` for one implementation and steps it. The
implementations, the values of the ``implementation`` fixture:

- ``python``: the component itself;
- ``standin``: the component in mixed mode on the Python stand-in of its twin (:mod:`hisim.rust_engine.standin`),
  which tests the twin contract and the shim without any Rust and so runs everywhere;
- ``rust``: the component in mixed mode on its Rust twin; skipped when the twin's module is not installed, unless
  ``HISIM_TWIN_REQUIRED`` is set.

Every case compares the implementation with a fresh Python reference stepped through the same sequence
(:func:`assert_same_as_python`), bit for bit by default, at D7's tolerance where a test says so; a case may also
assert physics, which then runs against Python too.
"""

import importlib
import math
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.config import ComponentID
from hisim.rust_engine import standin, trace, twins

#: The implementations every case runs as; ``HISIM_TWIN_IMPLEMENTATIONS`` (comma separated) limits them, as a gate
#: does to run only the twin's cases.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_TWIN_IMPLEMENTATIONS", "python,standin,rust").split(",") if name)

#: Set (to anything), a ``rust`` case fails instead of skipping when the twin is not installed: a gate sets it, so a
#: twin that does not build or import cannot pass by being skipped.
TWIN_REQUIRED_VARIABLE = "HISIM_TWIN_REQUIRED"

#: D7 of the spec: the goldens' own tolerance.
REL_TOL = 1e-9
ABS_TOL = 1e-12


class Stepper:
    """One component with every input fed from a fake output, stepped like the simulator steps it."""

    def __init__(self, component: Any, implementation: str, unconnected: Sequence[str] = (),
                 source_ports: Optional[Dict[str, Any]] = None) -> None:
        self.component = component
        self.implementation = implementation
        self.fakes: Dict[str, cp.ComponentOutput] = {}
        index = 0
        for component_input in component.inputs:
            # ``source_ports`` gives a fake output the energy port of the output it stands for, by input name, for a
            # component that reads its sources' ports (the electricity meter's factors); such a fake is a power in W.
            port = (source_ports or {}).get(component_input.field_name)
            fake = cp.ComponentOutput("Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY if port is None else lt.Units.WATT,
                                      component_id=ComponentID("Fake"), energy_port=port)
            fake.global_index = index
            component_input.source_output = fake
            self.fakes[component_input.field_name] = fake
            index += 1
        for output in component.outputs:
            output.global_index = index
            index += 1
        self.size = index
        for component_input in component.inputs:
            if component_input.field_name in unconnected:
                component_input.source_output = None
        component.i_prepare_simulation()
        if implementation != "python":
            spec = twins.spec_for(component)
            if spec is None:
                raise ValueError(f"No twin is registered for {type(component).__name__}.")
            if implementation == "standin":
                module: Any = standin
            else:
                try:
                    module = importlib.import_module(spec.module)
                except ModuleNotFoundError:
                    if os.environ.get(TWIN_REQUIRED_VARIABLE):
                        raise
                    pytest.skip(f"the Rust twin {spec.module} is not built")
            twins.attach(component, spec, module)

    def step(self, timestep: int, inputs: Dict[str, float], force_convergence: bool = False, passes: int = 1) -> Dict[str, float]:
        """Run one timestep as the simulator does: save, then ``passes`` times restore and simulate.

        Args:
            timestep: The timestep index.
            inputs: Input values by field name; 0.0 for the rest.
            force_convergence: Passed to every pass.
            passes: How many passes the step takes; each starts from the saved state.

        Returns:
            The outputs of the last pass by field name, NaN for one the step did not set.
        """
        self.component.i_save_state()
        outputs: Dict[str, float] = {}
        for _ in range(passes):
            self.component.i_restore_state()
            values = cp.SingleTimeStepValues(self.size)
            values.values = [math.nan] * self.size
            for name, fake in self.fakes.items():
                values.values[fake.global_index] = float(inputs.get(name, 0.0))
            self.component.i_simulate(timestep, values, force_convergence)
            outputs = {output.field_name: values.values[output.global_index] for output in self.component.outputs}
        return outputs


@dataclass
class Step:
    """One step of a sequence: its inputs, whether it is forced, how many passes it takes."""

    inputs: Dict[str, float]
    force_convergence: bool = False
    passes: int = 1


@dataclass
class SequenceResult:
    """The outputs of every step of a sequence, or the exception class name a step raised."""

    outputs: List[Dict[str, float]] = field(default_factory=list)
    raised: Optional[str] = None


def run_sequence(make: Callable[[], Any], implementation: str, steps: Sequence[Step], unconnected: Sequence[str] = (),
                 source_ports: Optional[Dict[str, Any]] = None) -> SequenceResult:
    """Build a component, step it through a sequence and collect the outputs.

    A refusal ends the sequence; its exception class name is the result (for a twin, the prefix of its message).
    ``unconnected`` names inputs left without a source, as an optional input a setup does not wire; ``source_ports``
    gives the outputs feeding the inputs energy ports, by input name (:class:`Stepper`).
    """
    stepper = Stepper(make(), implementation, unconnected, source_ports)
    result = SequenceResult()
    for timestep, step in enumerate(steps):
        try:
            result.outputs.append(stepper.step(timestep, step.inputs, step.force_convergence, step.passes))
        except ValueError as error:
            message = str(error)
            prefix = message.split(":", 1)[0]
            result.raised = prefix if implementation != "python" and prefix.isidentifier() else type(error).__name__
            break
        except Exception as error:  # pylint: disable=broad-except
            result.raised = type(error).__name__
            break
    return result


def _same(a: float, b: float, rel_tol: float, abs_tol: float) -> bool:
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    return struct.pack("<d", a) == struct.pack("<d", b) or (
        (rel_tol > 0 or abs_tol > 0) and math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol)
    )


def assert_same_as_python(make: Callable[[], Any], implementation: str, steps: Sequence[Step],
                          rel_tol: float = 0.0, abs_tol: float = 0.0, unconnected: Sequence[str] = (),
                          source_ports: Optional[Dict[str, Any]] = None) -> SequenceResult:
    """Run a sequence on the implementation and on a fresh Python reference, and assert they agree.

    Bit-identical for the stand-in, which is Python; within D7's tolerance (:data:`REL_TOL`, :data:`ABS_TOL`) for a
    Rust twin, since numpy's ``exp`` and the C library's differ in the last bit; explicit tolerances override both.

    Returns:
        The implementation's result, for further assertions.
    """
    if implementation == "rust" and rel_tol == 0.0 and abs_tol == 0.0:
        rel_tol, abs_tol = REL_TOL, ABS_TOL
    expected = run_sequence(make, "python", steps, unconnected, source_ports)
    got = expected if implementation == "python" else run_sequence(make, implementation, steps, unconnected, source_ports)
    assert got.raised == expected.raised, f"python raised {expected.raised}, {implementation} raised {got.raised}"
    for number, (want, have) in enumerate(zip(expected.outputs, got.outputs)):
        differing = {name: (want[name], have.get(name)) for name in want
                     if not _same(float(want[name]), float(have.get(name, math.nan)), rel_tol, abs_tol)}
        assert not differing, f"step {number} ({steps[number]}): python against {implementation}: {differing}"
    return got


def replay_recorded_trace(path: Path, implementation: str) -> trace.ReplayResult:
    """Replay a recorded trace on one implementation of the component its header names.

    A whole component's trace (:attr:`twins.TwinSpec.whole`) is replayed in order from the run's first timestep, the
    implementation built from the hand-over's configuration, simulation parameters and ports and carrying its own state
    (:func:`trace.replay_in_order`); ``python`` and ``standin`` both build the Python component from it. Any other trace
    is replayed call by call from its recorded state (:func:`trace.replay`). The ``rust`` case is skipped when the twin's
    module is not installed, unless ``HISIM_TWIN_REQUIRED`` is set.
    """
    header = next(trace.read(path))
    spec = twins.TWINS[header["handover"]["twin"]]
    module: Any = standin
    if implementation == "rust":
        try:
            module = importlib.import_module(spec.module)
        except ModuleNotFoundError:
            if os.environ.get(TWIN_REQUIRED_VARIABLE):
                raise
            pytest.skip(f"the Rust twin {spec.module} is not built")
    tolerances = (REL_TOL, ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    if spec.whole:
        return trace.replay_in_order(path, twins.TwinReplayTarget(module, header), *tolerances)
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]),
                                                              header["handover"]["connected_inputs"])
    else:
        target = twins.TwinReplayTarget(module, header)
    return trace.replay(path, target, *tolerances)
