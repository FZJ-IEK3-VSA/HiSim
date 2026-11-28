"""A Python stand-in for the engine module ``hisim_rust_engine``, the contract of :mod:`hisim.rust_engine.rust_loop`.

``HISIM_ENGINE=rust-standin`` runs a simulation on it. It tests the Python half of the Rust loop without Rust, and it
is the executable form of the contract the Rust loop is tested against: the loop tests run every case on both and
compare what the components and the hooks saw, call by call. It runs every registered twin "natively" on the twin
stand-in (:class:`hisim.rust_engine.standin.Twin`), the Python component rebuilt from its hand-over.
"""

import array
import json
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from hisim.rust_engine import standin
from hisim.rust_engine.twins import TWINS

#: Wall time between two progress messages, in s (``Simulator.run_timestep_loop``).
PROGRESS_INTERVAL_IN_SECONDS = 5.0


def native_twins() -> List[str]:
    """Every registered twin: the stand-in runs each on the twin stand-in."""
    return list(TWINS)


class NativeComponent:
    """A component the plan runs natively: its twin, with its input sources and output slots."""

    def __init__(self, entry: Dict[str, Any]) -> None:
        self.twin = standin.Twin(json.dumps(entry["native"]["handover"]))
        self.input_sources: List[Optional[int]] = entry["input_sources"]
        self.output_slots: List[int] = entry["output_slots"]

    def call(self, timestep: int, values: List[float], force_convergence: bool) -> None:
        """Restore the twin's state, run its step on the gathered inputs, write the outputs it set."""
        self.twin.restore_state()
        inputs = [0.0 if slot is None else values[slot] for slot in self.input_sources]
        outputs = self.twin.simulate(timestep, inputs, force_convergence)
        for slot, value in zip(self.output_slots, outputs):
            if value is not None:
                values[slot] = value


class Loop:
    """The loop of a plan (``rust_loop`` module docstring)."""

    def __init__(self, plan_json: str, components: Sequence[Any], hooks: Any) -> None:
        self.plan = json.loads(plan_json)
        entries = self.plan["components"]
        if len(components) != len(entries):
            raise ValueError(f"The plan has {len(entries)} components, the loop was given {len(components)}.")
        for entry, component in zip(entries, components):
            if (entry["native"] is None) == (component is None):
                raise ValueError(f"The component {entry['name']} must be given as a callback exactly when the plan does not run it natively.")
        self.components = list(components)
        self.natives = {position: NativeComponent(entry) for position, entry in enumerate(entries) if entry["native"] is not None}
        self.hooks = hooks
        #: The slots a callback component reads: its connected input sources and its own output slots, ascending.
        self.gathered = [sorted({slot for slot in entry["input_sources"] if slot is not None} | set(entry["output_slots"])) for entry in entries]

    def run(self) -> Tuple[bytes, List[int]]:
        """Run every time step; return the rows as native float64 bytes and the passes of each step."""
        rows = array.array("d")
        pass_counts: List[int] = []
        values = [0.0] * self.plan["number_of_values"]
        last_message = time.monotonic()
        last_step = 0
        passes_since_message = 0
        for timestep in range(self.plan["timesteps"]):
            values, passes, force_convergence = self.step(timestep, values)
            rows.extend(values)
            pass_counts.append(passes)
            passes_since_message += passes
            if time.monotonic() - last_message > PROGRESS_INTERVAL_IN_SECONDS and timestep != 0:
                self.hooks.progress(timestep, passes_since_message, last_step, force_convergence)
                last_message = time.monotonic()
                last_step = timestep
                passes_since_message = 0
        return rows.tobytes(), pass_counts

    def step(self, timestep: int, converged_before: List[float]) -> Tuple[List[float], int, bool]:
        """One time step from the row the step before converged to; return its row, passes and last force flag.

        Raises:
            RuntimeError: If ``hooks.pass_limit`` returns instead of raising.
        """
        for position, component in enumerate(self.components):
            if component is None:
                self.natives[position].twin.save_state()
            else:
                component.save_state()
        values = converged_before[:]
        previous = converged_before[:]
        threshold = self.plan["convergence_threshold"]
        passes = 0
        force_convergence = False
        while True:
            for position in self.plan["evaluation_order"]:
                self.call(position, timestep, values, force_convergence)
            converged = not any(abs(before - now) > threshold for before, now in zip(previous, values))
            if passes > self.plan["forced_after_passes"]:
                force_convergence = True
            if passes > self.plan["maximum_passes"]:
                self.hooks.pass_limit(timestep, values[:], previous[:])
                raise RuntimeError(f"hooks.pass_limit returned at time step {timestep} instead of raising.")
            previous = values[:]
            passes += 1
            if converged:
                break
        self.hooks.doublecheck(timestep, values[:])
        return values, passes, force_convergence

    def call(self, position: int, timestep: int, values: List[float], force_convergence: bool) -> None:
        """One component's call in a pass: a native twin's step, or a callback with its slots gathered and scattered."""
        component = self.components[position]
        if component is None:
            self.natives[position].call(timestep, values, force_convergence)
            return
        own = component.values
        for slot in self.gathered[position]:
            own[slot] = values[slot]
        component.restore_state()
        component.simulate(timestep, force_convergence)
        for slot in self.plan["components"][position]["output_slots"]:
            values[slot] = own[slot]
