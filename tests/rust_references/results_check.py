"""What Python's checks after a run judge, and what they refuse: the oracle of Rust's ``judge_the_results`` (bead
4fhq.37.10).

After the last step, :meth:`hisim.postprocessing.postprocessing_main.PostProcessor.judge_the_results` runs every setup rule
of the stage ``AFTER_RUN`` (``hisim/setup_rules/results.py``, ``hisim/setup_rules/meters.py``) on the run's results: every
column finite, a row for every step, then the energy balance read from the declared ports
(:class:`hisim.postprocessing.energy_balance.EnergyBalanceReport`) -- every component's balance and every link closes,
every meter publishes what the ports it reads moved, no port unlinked, no fluid loop at fault. A run whose rules find a
fault is refused with one violation listing every fault (``NonFiniteResultsError``, ``EnergyBalanceError``, or the
family's ``SetupRuleViolation``).

:func:`capture` runs a setup in Python with the goldens' options and keeps what the rules judged: the results, the
outputs, the components and the run's kind. :func:`judged` judges it again, after a :func:`perturbed` change of the
results, and answers ``{"report", "port_energies", "failure"}``: the balance report as ``balance_report.json`` holds it
(:meth:`EnergyBalanceReport.report`) and the port energies the cost engine reads
(:meth:`EnergyBalanceReport.port_energies`, as ``economic_inputs.json`` holds them), or the refusal as ``"<class>:
<message>"`` with both null. :func:`perturbations` chooses the changes that break each family of rules once.

A perturbation names an output by its component and field, never by a column's text:

- ``{"kind": "none"}``: the results as the run wrote them;
- ``{"kind": "nan", "component": c, "field": f, "step": k}``: the output's value at step ``k`` is NaN;
- ``{"kind": "scale", "component": c, "field": f, "factor": x}``: every value of the output is multiplied by ``x``;
- ``{"kind": "drop_last_rows", "count": n}``: the table loses its last ``n`` rows.
"""

import dataclasses
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

from hisim.calculation_scope import CalculationScope
from hisim.contracts.port_energies import PeerKind
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessing.energy_balance import EnergyBalanceReport
from hisim.postprocessing.postprocessing_main import PostProcessor
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import RuleStage, SetupRuleViolation
from hisim.setup_rules.subjects import RunResults
from hisim.simulationparameters import SimulationParameters
from tests.rust_references.all_kpis import GOLDEN_OPTIONS


@dataclasses.dataclass(frozen=True)
class CapturedRun:
    """What the rules after one Python run judged."""

    #: The results table, one row per step and one column per output, in the outputs' order.
    results: pd.DataFrame
    #: ``all_outputs``: the outputs in the columns' order.
    outputs: Tuple[Any, ...]
    #: The run's components, in the order they were added.
    components: Tuple[Any, ...]
    #: The number of steps the parameters ask for.
    timesteps: int
    #: ``simulation_parameters.seconds_per_timestep``.
    seconds_per_timestep: int
    #: The run's setup kind, which decides the rules it waives.
    setup_kind: Any

    def column_of(self, component: str, field: str) -> int:
        """The column of an output, by its component's name and its field."""
        for index, output in enumerate(self.outputs):
            if output.component_name == component and output.field_name == field:
                return index
        raise KeyError(f"no output {component}.{field}")


def capture(setup: str, parameters: SimulationParameters) -> CapturedRun:
    """Run a setup in Python with the goldens' options and keep what the rules after the run judged."""
    for option in GOLDEN_OPTIONS:
        if option not in parameters.post_processing_options:
            parameters.post_processing_options.append(option)
    kept: Dict[str, Any] = {}
    judge = PostProcessor.judge_the_results

    def judging(ppdt: Any, subject: RunResults) -> Any:
        kept.update(
            results=subject.results.copy(),
            outputs=tuple(subject.outputs),
            components=tuple(subject.components),
            timesteps=subject.timesteps,
            seconds_per_timestep=ppdt.simulation_parameters.seconds_per_timestep,
            setup_kind=ppdt.setup_kind,
        )
        return judge(ppdt, subject)

    PostProcessor.judge_the_results = staticmethod(judging)  # type: ignore[method-assign, assignment]
    try:
        results_directory = Path(tempfile.mkdtemp(prefix=f"results_check_{setup}_"))
        with CalculationScope.open(label=setup, run_directory=str(results_directory)):
            parameters.result_directory = str(results_directory)
            built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
            built.simulator.run_all_timesteps()
    finally:
        PostProcessor.judge_the_results = staticmethod(judge)  # type: ignore[method-assign]
    return CapturedRun(**kept)


def perturbed(run: CapturedRun, perturbation: Dict[str, Any]) -> pd.DataFrame:
    """The run's results with one perturbation applied, the run's own table left as it is."""
    results = run.results.copy()
    kind = perturbation["kind"]
    if kind == "nan":
        results.iloc[perturbation["step"], run.column_of(perturbation["component"], perturbation["field"])] = np.nan
    elif kind == "scale":
        column = run.column_of(perturbation["component"], perturbation["field"])
        results.iloc[:, column] = results.iloc[:, column] * perturbation["factor"]
    elif kind == "drop_last_rows":
        results = results.iloc[: len(results) - perturbation["count"]]
    elif kind != "none":
        raise ValueError(f"unknown perturbation {kind!r}")
    return results


def table_bytes(results: pd.DataFrame) -> bytes:
    """A results table as one column-major float64 block, the columns in the outputs' order."""
    return np.asfortranarray(results.to_numpy(dtype=np.float64)).tobytes(order="F")


def judged(run: CapturedRun, perturbation: Dict[str, Any]) -> Dict[str, Any]:
    """The balance report and the port energies the rules after the run judged, or their refusal."""
    results = perturbed(run, perturbation)
    subject = RunResults(
        results=results,
        outputs=run.outputs,
        components=run.components,
        timesteps=run.timesteps,
        read_energy_balance=lambda: EnergyBalanceReport(
            results=results, all_outputs=list(run.outputs), components=list(run.components), seconds_per_timestep=run.seconds_per_timestep
        ),
    )
    try:
        SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, run.setup_kind)
    except SetupRuleViolation as error:
        return {"report": None, "port_energies": None, "failure": f"{type(error).__name__}: {error}"}
    return {"report": subject.energy_balance.report(), "port_energies": subject.energy_balance.port_energies().to_json(), "failure": None}


def perturbations(run: CapturedRun) -> List[Tuple[str, Dict[str, Any]]]:
    """One change that breaks each family of rules, chosen from the run: a NaN, a port of a component with several
    ports scaled (its balance breaks), a port whose peer is another component scaled (its link breaks as well), a
    meter's published import scaled (the meter no longer publishes what its ports moved), and a missing row; the
    unchanged results first."""
    report = EnergyBalanceReport(
        results=run.results, all_outputs=list(run.outputs), components=list(run.components), seconds_per_timestep=run.seconds_per_timestep
    )
    outputs = {(output.component_name, output.field_name) for output in run.outputs}
    series = [item for item in report.declared.all_series() if (item.component, item.port_name) in outputs and item.annual_kilowatt_hours != 0]
    counts: Dict[str, int] = {}
    for item in series:
        counts[item.component] = counts.get(item.component, 0) + 1
    port = next(item for item in series if counts[item.component] > 1)
    linked = next(item for item in series if item.peer.kind == PeerKind.COMPONENT)
    meter = report.meter_check.balances[0]
    first = run.outputs[0]
    return [
        ("unchanged", {"kind": "none"}),
        ("a NaN", {"kind": "nan", "component": first.component_name, "field": first.field_name, "step": 5}),
        ("a port scaled", {"kind": "scale", "component": port.component, "field": port.port_name, "factor": 1.5}),
        ("a linked port scaled", {"kind": "scale", "component": linked.component, "field": linked.port_name, "factor": 1.5}),
        ("a meter's import scaled", {"kind": "scale", "component": meter.meter, "field": meter.reading.exchange.import_output, "factor": 1.5}),
        ("a row missing", {"kind": "drop_last_rows", "count": 1}),
    ]
