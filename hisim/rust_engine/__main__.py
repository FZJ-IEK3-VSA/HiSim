"""Replay a trace, or find where two traces part.

``python -m hisim.rust_engine replay TRACE [--twin MODULE] [--rel-tol X] [--abs-tol X]``
    replays every call of a trace on a fresh Python component built from the trace's hand-over, or, with ``--twin``,
    on the Rust twin; exit 0 when every call agrees.
``python -m hisim.rust_engine diff-traces A B [--rel-tol X] [--abs-tol X]``
    prints the first call where two traces of one component disagree; exit 0 when none does.
"""

import argparse
import dataclasses
import json
import importlib
import sys
from pathlib import Path
from typing import Any, Dict

from hisim import log
from hisim.rust_engine import audit, trace, twins


def python_component_from(header: Dict[str, Any]) -> Any:
    """Build the traced component again from the configuration and step length in the trace's hand-over."""
    from hisim.simulationparameters import SimulationParameters  # pylint: disable=import-outside-toplevel

    handover = header.get("handover")
    if handover is None:
        raise SystemExit("The trace's header carries no hand-over, so the component cannot be rebuilt from it.")
    module_name, _, class_name = handover["class"].rpartition(".")
    component_class = getattr(importlib.import_module(module_name), class_name)
    config_module, _, config_name = handover["config_class"].rpartition(".")
    config = getattr(importlib.import_module(config_module), config_name).from_dict(handover["config"])
    parameters = SimulationParameters.one_day_only(2021, handover["seconds_per_timestep"])
    return component_class(my_simulation_parameters=parameters, config=config)


def main() -> int:
    """Run the command."""
    parser = argparse.ArgumentParser(prog="python -m hisim.rust_engine", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay", help="replay a trace on the Python component or a twin")
    replay.add_argument("trace", type=Path)
    replay.add_argument("--twin", help="the twin's module, e.g. hisim_rust_heat_pump; Python's component without it")
    diff = commands.add_parser("diff-traces", help="the first call where two traces part")
    diff.add_argument("first", type=Path)
    diff.add_argument("second", type=Path)
    for command in (replay, diff):
        command.add_argument("--rel-tol", type=float, default=0.0, help="relative tolerance; 0 asks for bit-identical")
        command.add_argument("--abs-tol", type=float, default=0.0)
    passes = commands.add_parser("passes", help="the passes per step of a traced run, and what kept long steps iterating")
    passes.add_argument("traces", type=Path, help="the run's traces directory")
    passes.add_argument("--long", type=int, default=10, help="a step with at least this many passes is long (default 10)")
    scan = commands.add_parser("scan", help="the static scan of the step code of every class traced in a run")
    scan.add_argument("traces", type=Path, help="the run's traces directory")
    arguments = parser.parse_args()

    if arguments.command == "passes":
        report = audit.pass_analysis(arguments.traces, arguments.long)
        log.information(json.dumps(dataclasses.asdict(report), indent=1))
        return 0
    if arguments.command == "scan":
        classes = sorted({next(trace.read(path))["class"] for path in arguments.traces.glob("*.jsonl.gz")})
        scans = []
        for class_path in classes:
            module_name, _, class_name = class_path.rpartition(".")
            scans.append(dataclasses.asdict(audit.static_scan(getattr(importlib.import_module(module_name), class_name))))
        log.information(json.dumps(scans, indent=1))
        return 0

    if arguments.command == "diff-traces":
        divergence = trace.first_divergence(arguments.first, arguments.second, arguments.rel_tol, arguments.abs_tol)
        log.information(divergence or "The traces agree in every call.")
        return 1 if divergence else 0

    header = next(trace.read(arguments.trace))
    if arguments.twin:
        target: trace.ReplayTarget = twins.TwinReplayTarget(importlib.import_module(arguments.twin), header)
    else:
        target = trace.PythonReplayTarget(python_component_from(header), header["handover"]["connected_inputs"])
    result = trace.replay(arguments.trace, target, arguments.rel_tol, arguments.abs_tol)
    log.information(f"{result.calls} calls replayed, {result.mismatching_calls} disagree")
    for mismatch in result.mismatches:
        log.information(f"  timestep {mismatch.timestep} pass {mismatch.pass_index}: {mismatch.what}: "
                        f"recorded {mismatch.expected!r}, got {mismatch.got!r}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
