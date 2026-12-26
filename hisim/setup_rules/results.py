"""The rules after the run: every result is finite, and the run's declared energy flows close.

The rules read the results of a run (``RunResults``): the result table, its outputs, and the energy balance the
post-processing computes from them (:class:`~hisim.postprocessing.energy_balance.EnergyBalanceReport`: the declared
ports in kWh per step, each component's balance, each link between declared components, the loops and the
meters). The balance computes; these rules judge what it computed, and the balance report and the Sankeys stay in
``hisim/postprocessing/energy_balance/``.

``AR-01`` checks every result column for NaN and infinity and ``AR-02`` that the table has a row for every step,
before anything reads the table; ``AR-01``'s faults raise ``NonFiniteResultsError``. The rules of the balance raise
``EnergyBalanceError``: ``AR-07`` (every column a port, a loop or a meter names can be read) and ``AR-08`` (no port
on an exempt component or a meter) require the two rules of the table, and ``AR-03`` (the declared ports are finite)
requires those two, since a balance that left out what it could not read is not the run's. ``AR-04`` to ``AR-06``
and the meter rules of ``hisim/setup_rules/meters.py`` require ``AR-03``: a balance read from NaN reports nothing
useful. ``AR-11`` (no supplier of a loop that may not cool removes heat from its water) requires ``AR-03`` too.
``AR-12`` (mass conservation at every member of every closed fluid loop: outgoing mass flow equals incoming mass
flow within 1e-4 kg/s) and ``AR-13`` (per-member loop energy conservation, switched off until every member's booked
heat output is declared) read the result columns directly and require ``AR-01`` and ``AR-02``; ``AR-11``, ``AR-12``
and ``AR-13`` raise ``FluidLoopConservationError``, a subclass of ``EnergyBalanceError``.
``AR-09`` (an unlinked port) and ``AR-10`` (an undeclared component) refuse every run but a demo's (the acceptance of
the complete Sankeys, bead hisim-sankey-enforcement-4f03), so ``MT-01`` and ``MT-02`` are always enforced in non-demo
runs. The codes follow the rows of the inventory. No rule raises: the balance
records what it cannot read, and the rules report it.

The balance is imported where it is read, by the subject's ``read_energy_balance``, and the fluid-loop walk is
imported lazily when a conservation rule runs, so that collecting the rules imports no module of the post-processing
or component layers.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np

from hisim import loadtypes as lt
from hisim.contracts.energy_ports import LoopQuantity
from hisim.contracts.setup_kind import SetupKind
from hisim.setup_rules.rule import Fault, RuleStage, SetupRule, SetupRuleViolation
from hisim.setup_rules.subjects import RunResults

if TYPE_CHECKING:
    import pandas as pd

    from hisim.component import ComponentOutput
    from hisim.contracts.run_record import ComponentOutputRecord
    from hisim.fluid_loops import FluidLoopWalk
    from hisim.postprocessing.energy_balance.check import ComponentBalance


class NonFiniteResultsError(SetupRuleViolation):
    """A run whose result table holds NaN or infinite values in a column that does not allow them.

    The registry of the setup rules raises it when the finite-results rule ``AR-01`` alone found faults: one fault per
    such column, naming its component, output and unit, its first bad step (index and time) and the number of bad
    steps. It is a ``ValueError``, as it was before the check moved here.
    """


class EnergyBalanceError(SetupRuleViolation):
    """A run whose declared energy flows do not hold: a port that is not finite, a balance, a link or a meter that does not close.

    The registry of the setup rules raises it when every refusing fault after the run comes from the rules of the
    energy balance (``hisim/setup_rules/results.py`` and ``hisim/setup_rules/meters.py``), each fault naming the
    component, the link, the loop or the meter. It is a ``ValueError``, as it was before the checks moved here.
    """


class FluidLoopConservationError(EnergyBalanceError):
    """A run whose fluid loop loses or gains mass at a member, cools a heating-only loop, or whose booked heat disagrees with its fluid.

    Subclasses :class:`EnergyBalanceError` so callers catching either ``FluidLoopConservationError`` or
    ``EnergyBalanceError`` handle fluid-loop conservation failures. The registry raises it when every refusing fault
    after the run comes from the fluid-loop conservation rules (``AR-11``, ``AR-12`` and ``AR-13``).
    """


@dataclass(frozen=True)
class MassMismatch:
    """First failing step, failing step count and flow values for a fluid-loop member whose flow changed beyond tolerance.

    For example, a pass-through boiler publishing 0.359 kg/s where 0.27 kg/s arrived in 592 of 672 steps, starting at
    step 4.
    """

    #: Zero-based index of the first step where outgoing and incoming mass flows disagreed beyond tolerance.
    first_step: int
    #: Total number of steps where the mass flow disagreed beyond tolerance.
    failing_steps: int
    #: Total number of steps in the result table.
    total_steps: int
    #: Mass flow published by the member at ``first_step``, in kg/s.
    sent_in_kg_per_second: float
    #: Mass flow arriving at the member at ``first_step``, in kg/s.
    arrived_in_kg_per_second: float

    def describe(self, *, loop_id: str, members: Tuple[str, ...], member: str, first_time: str) -> str:
        """Return one fault message naming the loop id, members, offending member, first failing step, count and flows.

        Args:
            loop_id: The fluid loop id, ``<pump owner>.<loop>``.
            members: All member port-set labels of the loop, in flow order.
            member: The component name whose outgoing and incoming flows disagreed.
            first_time: The timestamp of ``first_step`` as formatted from the result index.

        Returns:
            The fault message without the rule-show pointer.
        """
        return (
            f"Loop '{loop_id}' ({', '.join(members)}): member '{member}' sent {self.sent_in_kg_per_second:.6g} kg/s "
            f"in step {self.first_step} ({first_time}) where {self.arrived_in_kg_per_second:.6g} kg/s arrived, and so "
            f"in {self.failing_steps} of {self.total_steps} steps. Every member but the pump owner passes the flow "
            "through unchanged"
        )


@dataclass(frozen=True)
class EnergyMismatch:
    """First failing step, failing step count and power values for a member whose booked heat disagrees with its fluid.

    For example, a boiler booking 15,006.2 W on ``ThermalOutputPowerSh`` where its published flow and temperatures
    carried 11,286 W in 592 of 672 steps, starting at step 4.
    """

    #: Zero-based index of the first step where booked heat and carried heat disagreed beyond tolerance.
    first_step: int
    #: Total number of steps where booked heat and carried heat disagreed beyond tolerance.
    failing_steps: int
    #: Total number of steps in the result table.
    total_steps: int
    #: Thermal power booked by the member at ``first_step``, in W.
    booked_in_watt: float
    #: Thermal power carried by the member's published flow and temperatures at ``first_step``, in W.
    carried_in_watt: float

    def describe(self, *, loop_id: str, members: Tuple[str, ...], member: str, channel: str, first_time: str) -> str:
        """Return one fault message naming the loop id, members, member, output, first failing step, count and powers.

        Args:
            loop_id: The fluid loop id, ``<pump owner>.<loop>``.
            members: All member port-set labels of the loop, in flow order.
            member: The component name whose booked heat disagreed with its fluid.
            channel: The output field name holding the booked heat.
            first_time: The timestamp of ``first_step`` as formatted from the result index.

        Returns:
            The fault message without the rule-show pointer.
        """
        return (
            f"Loop '{loop_id}' ({', '.join(members)}): member '{member}' booked {self.booked_in_watt:.6g} W on "
            f"'{channel}' in step {self.first_step} ({first_time}) where its fluid carried {self.carried_in_watt:.6g} W, "
            f"and so in {self.failing_steps} of {self.total_steps} steps. Every member books the heat its own "
            "published flow and temperatures carry"
        )


@dataclass(frozen=True)
class NonFiniteColumn:
    """One result column that holds NaN or infinite values: its output, its first bad step and the bad steps' count.

    For example, the column of ``DHWStorage # WaterMeanTemperature`` with ``first_step=1234`` and ``steps=3`` is NaN
    or infinite in three steps, the first of them step 1234.
    """

    #: The output whose column it is.
    output: Union[ComponentOutput, ComponentOutputRecord]
    #: The index of the first step whose value is NaN or infinite.
    first_step: int
    #: The time of that step, as the result table's index names it.
    first_time: str
    #: The number of steps whose value is NaN or infinite.
    steps: int

    def describe(self, total_steps: int) -> str:
        """Return one line that names the column, its first bad step and the count of bad steps.

        For example, "DHWStorage # WaterMeanTemperature [°C]: NaN or infinite from step 1234 (2021-01-13 20:30:00),
        in 3 of 35040 steps".

        Args:
            total_steps: The number of steps of the run.

        Returns:
            The line, without a trailing newline.
        """
        return (
            f"{self.output.component_name} # {self.output.field_name} [{self.output.unit.value}]: NaN or infinite "
            f"from step {self.first_step} ({self.first_time}), in {self.steps} of {total_steps} steps"
        )


class Finite(SetupRule[RunResults]):
    """What it checks: every result column holds only finite values, unless its output declares ``may_be_non_finite``, and the table has one column per output.

    The components of a run do not check on every pass that the values they compute are finite: a NaN or an
    infinity passes through their arithmetic into the outputs that publish it. The rule reads the result table once,
    after the last step, with one vectorized pass over its values plus one per suspect column.

    Why: every later reader of the table, the energy balance, the KPIs and the charts, would compute from the NaN
    without saying so. A check on every call of the hydronic arithmetic cost about a tenth of a run's time; the
    column, its first bad step and the count of bad steps are enough to start looking for the cause.

    Example of a fault: ``the results of this run hold NaN or infinite values: DHWStorage # WaterMeanTemperature
    [°C]: NaN or infinite from step 1234 (2021-01-13 20:30:00), in 3 of 35040 steps``.

    How to fix: find what the component computes at that step (a division by a zero mass flow, a temperature of an
    empty tank), and clamp or guard it in the component. An output that may hold such values by its meaning declares
    it with ``add_output(..., may_be_non_finite=True)``.
    """

    CODE = "AR-01"
    NAME = "finite"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    VIOLATION = NonFiniteResultsError

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per column that holds NaN or infinite values, or one fault for a table that does not fit its outputs."""
        if subject.results.shape[1] != len(subject.outputs):
            return [self.fault(f"The result table has {subject.results.shape[1]} columns for {len(subject.outputs)} outputs.")]
        steps = len(subject.results)
        return [
            self.fault(
                f"the results of this run hold NaN or infinite values: {column.describe(steps)}. An output that may "
                "hold such values declares it with add_output(..., may_be_non_finite=True)",
                component=column.output.component_name,
                port=column.output.field_name,
            )
            for column in self.non_finite_columns(subject.results, subject.outputs)
        ]

    @staticmethod
    def non_finite_columns(
        results: pd.DataFrame, all_outputs: Sequence[Union[ComponentOutput, ComponentOutputRecord]]
    ) -> List[NonFiniteColumn]:
        """Return every column that holds a NaN or an infinity, in the order of the outputs.

        A column whose output declares ``may_be_non_finite`` is skipped. The columns are found in two stages: the sum
        of a column is NaN or infinite whenever one of its values is, so one vectorized sum over the table finds the
        suspects; each suspect column is then read value by value with ``np.isfinite``, which also clears a column
        whose finite values only sum beyond the float range. Neither stage copies the table when all its columns are
        floats, which is how the simulator builds it. For example, a column ``[1, inf, 3, -inf]`` gives its first
        bad step 1 and two bad steps.

        Args:
            results: The result table, one column per output and one row per step, as many columns as outputs.
            all_outputs: The run's outputs, in the order of the table's columns.

        Returns:
            The columns that hold NaN or infinite values, each with its first bad step and the count of bad steps.
        """
        values = results.to_numpy(dtype=float)
        with np.errstate(over="ignore", invalid="ignore"):
            suspects = np.flatnonzero(~np.isfinite(values.sum(axis=0)))
        found: List[NonFiniteColumn] = []
        for column in suspects.tolist():
            output = all_outputs[column]
            if output.may_be_non_finite:
                continue
            bad = ~np.isfinite(values[:, column])
            if not bad.any():
                continue
            first_step = int(np.argmax(bad))
            found.append(NonFiniteColumn(output=output, first_step=first_step, first_time=str(results.index[first_step]), steps=int(bad.sum())))
        return found


class AllRows(SetupRule[RunResults]):
    """What it checks: the result table has one row for every step the simulation parameters ask for.

    The simulator appends one row per step it finished; the post-processing reads the table as the whole window.

    Why: a table missing steps would make every total, every KPI and every balance a total of part of the run,
    stated as the whole of it, and the time index would no longer name the steps it labels.

    Example of a fault: ``not all lines were generated: the result table has 95 rows for 96 steps``.

    How to fix: the simulator's loop stopped early or skipped a step; find the step it left out in the log. A setup
    cannot cause it by its components alone.
    """

    CODE = "AR-02"
    NAME = "all-rows"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault when the table's row count is not the number of steps."""
        rows = len(subject.results)
        if rows == subject.timesteps:
            return []
        return [self.fault(f"not all lines were generated: the result table has {rows} rows for {subject.timesteps} steps")]


class EnergyBalanceRule(SetupRule[RunResults]):
    """The shared base of the rules of the energy balance after the run: the subject they read and the error they raise.

    It declares no ``CODE``, so it is no rule itself. Its rules read the run's energy balance
    (:attr:`~hisim.setup_rules.subjects.RunResults.energy_balance`) and raise ``EnergyBalanceError``; the meter rules
    of ``hisim/setup_rules/meters.py`` derive from it as well.
    """

    VIOLATION = EnergyBalanceError


class PortFinite(EnergyBalanceRule):
    """What it checks: every declared energy port of the run is finite in every step.

    A port's series is its column in kWh per step; an input port's is the column of the output it reads, and a
    loop end's is the heat derived from the loop's mass flow and its two temperatures. A column whose output
    declares ``may_be_non_finite`` passes the finite-results rule ``AR-01``, but not this one when it is a port.

    Why: no balance, link or meter can be read from a NaN; every residual would be NaN and every comparison false.

    Example of a fault: ``the declared energy flows of this run are not finite: energy port Pipe.In (consumption,
    space_heating_heat) is NaN or infinite at step 1 (2021-01-01T00:15:00), in 2 steps in all``.

    How to fix: find what the component publishes at that step and guard it in the component; an energy port never
    declares ``may_be_non_finite``.
    """

    CODE = "AR-03"
    NAME = "port-finite"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # A balance that left out what it could not read is not the run's; those two rules wait for the rules of the
    # table in turn, so a NaN column is reported by its column first.
    REQUIRES = frozenset({"AR-07", "AR-08"})

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per declared port that is NaN or infinite in some step, naming its first such step."""
        balance = subject.energy_balance
        return [
            self.fault(
                f"the declared energy flows of this run are not finite: energy port {port.name} "
                f"({port.series.port.role.value}, {port.series.port.carrier.value}) is NaN or infinite at step "
                f"{port.first_step} ({balance.step_time(port.first_step)}), in {port.steps} steps in all",
                component=port.series.component,
                port=port.series.channel,
            )
            for port in balance.nonfinite
        ]


class ComponentBalanceCloses(EnergyBalanceRule):
    """What it checks: every component that declares energy ports closes its balance, over the run and in every step.

    Per component and step, consumption minus production, loss and stored change over all its declared ports is the
    residual. The run's residual is at most 0.1 % of the component's throughput over the run, and every step's at most
    the larger of 1e-6 kWh and 0.1 % of the step's throughput (owner decision 6 of hisim-energy-sankeys-9uoo,
    :class:`~hisim.postprocessing.energy_balance.check.Tolerance`). The balance is the component's, not a carrier's:
    a converter turns one carrier into another, so only its total is conserved.

    Why: energy is conserved. A component that publishes more than it takes, or loses energy no port declares, makes
    every Sankey, every KPI built on its flows and every balance around it wrong.

    Example of a fault: ``component Tank (SimpleDHWStorage): residual 0.5 kWh (50 % of 1 kWh throughput); per carrier
    space_heating_heat 0.5 kWh; 1 steps beyond tolerance, worst step 0 (2021-01-01T00:00:00): residual 0.5 kWh of 1
    kWh throughput``.

    How to fix: declare the port the energy leaves or enters by (a loss, a stored change, a second carrier), or
    correct the component's arithmetic so that its published flows conserve energy in every step.
    """

    CODE = "AR-04"
    NAME = "component-balance-closes"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # A balance read from a NaN port is NaN itself, and a loop whose mass is not conserved cannot supply one flow to both ends.
    REQUIRES = frozenset({"AR-03", "AR-12"})

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per declared component whose balance does not close, with its residual and worst step."""
        balance = subject.energy_balance
        return [
            self.fault(
                self.describe(component, balance.step_time(component.worst_step)) + f" (tolerance: {balance.tolerance.describe()})",
                component=component.component,
            )
            for component in balance.failing
        ]

    @staticmethod
    def describe(component: ComponentBalance, worst_time: object) -> str:
        """Return the sentence of one component whose balance does not close: its residual, per carrier, and its worst step.

        Example: ``component Tank (SimpleDHWStorage): residual 0.5 kWh (50 % of 1 kWh throughput); per carrier
        space_heating_heat 0.5 kWh; 1 steps beyond tolerance, worst step 0 (2021-01-01T00:00:00): residual 0.5 kWh of
        1 kWh throughput``; a balance that misses only the run's tolerance has ``worst no step`` when it has no step.

        Args:
            component: The component's balance.
            worst_time: The time of its worst step, as the result table names it.

        Returns:
            The sentence.
        """
        carriers = ", ".join(f"{carrier} {totals.residual_in_kilowatt_hour:.6g} kWh" for carrier, totals in component.carriers.items())
        worst = component.worst_step
        worst_text = (
            "no step"
            if worst is None
            else f"step {worst} ({worst_time}): residual {component.residual_per_step[worst]:.6g} kWh "
            f"of {component.throughput_per_step[worst]:.6g} kWh throughput"
        )
        return (
            f"component {component.component} ({component.class_name}): residual {component.residual:.6g} kWh "
            f"({component.residual_percent:.4g} % of {component.throughput:.6g} kWh throughput); per carrier "
            f"{carriers}; {int(component.step_failures.sum())} steps beyond tolerance, worst {worst_text}"
        )


class LinkCloses(EnergyBalanceRule):
    """What it checks: every transfer between two components that declare ports is booked by both, and the two totals agree.

    A sender's ``PRODUCTION`` port whose peer is the receiver pairs with the receiver's ``CONSUMPTION`` port of the
    same carrier whose peer is the sender; the two totals over the run agree within 0.1 % of the larger. A transfer
    only one of the two books fails; one toward a component that declares no ports, a meter, a boundary node or
    nobody is no link and does not.

    Why: the two ends of one wire book one transfer. When they disagree, energy appears or vanishes on the wire, and
    the Sankey draws the difference as unaccounted.

    Example of a fault: ``link Tank -> Loop (space_heating_heat): Tank sends 0.7 kWh, Loop receives 0.6 kWh (14.29 % of
    the larger)``; ``link Tank -> Loop (space_heating_heat): Loop books 0.7 kWh of space_heating_heat from Tank, but
    Tank declares nothing sent to Loop``.

    How to fix: declare the missing port on the side that books nothing, or correct the side whose value differs, for
    example an input port that converts its column with the wrong unit.
    """

    CODE = "AR-05"
    NAME = "link-closes"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # A link's totals read from a port that is NaN are NaN.
    REQUIRES = frozenset({"AR-03"})

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per link whose two sides disagree, or that only one side books."""
        return [
            self.fault(f"link {link.sender} -> {link.receiver} ({link.carrier}): {link.reason}", component=link.sender)
            for link in subject.energy_balance.failing_links
        ]


class LoopFaults(EnergyBalanceRule):
    """What it checks: the loop rules of the energy ports hold after the run, and no loop end pumps water the balance cannot follow.

    The loop rules (``EP-01`` to ``EP-03`` of ``hisim/setup_rules/energy_ports.py``: an end pairs with its other end,
    a loop has one supplier, one flow is read by one loop end, no exempt component or meter declares an end)
    refuse the build before the first step; the balance resolves the loops again from the run's wiring, and a
    table read without that build is judged here. Besides, an end that pumps water (its own mass flow is not 0 in
    some step) while one of the quantities it reads is not connected is a fault; an open end that moves no water is
    left out.

    Why: the heat of a loop is derived once from its mass flow and its two temperatures, and both ends book it.
    An end the balance cannot pair, or water pumped into a loop whose return it cannot read, moves heat nowhere the
    balance can see.

    Example of a fault: ``loop: Boiler pumps water through its loop 'space_heating' (Flow, space_heating_heat), but
    its temperature_in input Return is not connected: the heat of that water goes nowhere the balance can see``.

    How to fix: connect the end's open input to the other end's output, or tag the loop on both ends with one
    supplier; a split of one flow needs a valve with one loop per branch.
    """

    CODE = "AR-06"
    NAME = "loop-faults"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # A loop's heat read from a mass flow that is NaN is NaN.
    REQUIRES = frozenset({"AR-03"})

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per breach of a loop rule the balance found, each at its component and output."""
        return [
            self.fault(f"loop: {breach.message}", component=breach.component, port=breach.port)
            for breach in subject.energy_balance.declared.loop_breaches
        ]


class ColumnsReadable(EnergyBalanceRule):
    """What it checks: the balance can read every column a declared port, a loop end or a meter names, and every loop's flow and step.

    An input port reads the output connected to it; a loop end the three outputs of its loop (mass flow,
    supply and return temperature); a meter the outputs it declares in ``metered_exchanges``. Each must be a column of
    the run. A loop's mass flow is never negative and the step is positive, as the hydronic arithmetic requires
    (:func:`hisim.hydronics.circuit_power_w`). What cannot be read is left out of the balance.

    Why: a port, a loop or a meter left out of the balance would make every component around it fail or pass for
    the wrong reason. A negative flow is always the caller's error: a loop's direction is its topology.

    Example of a fault: ``Meter declares that it meters electricity on its output FromGridInWatt, which it does not
    have.``; ``the loop Boiler.Flow of Tank: mass_flow_kg_per_s must be >= 0 kg/s, got -0.1 in step 1.``

    How to fix: correct the output named in the component's ``metered_exchanges`` or its loop tags, or correct the
    component that publishes a negative mass flow.
    """

    CODE = "AR-07"
    NAME = "loop-columns"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # The balance is read only from a whole table whose columns are finite.
    REQUIRES = frozenset({"AR-01", "AR-02"})

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per column, loop or meter reading the balance could not read, at its component."""
        return [
            self.fault(fault.message, component=fault.component, port=fault.port)
            for fault in subject.energy_balance.declared.column_faults
        ]


class NoPortOnANode(EnergyBalanceRule):
    """What it checks: no component that is exempt from the energy balance, and no meter, declares an energy port on an output or an input.

    A component is exempt when its kind moves no energy (a controller decides) or its class states why in
    ``ENERGY_PORTS_EXEMPT_BECAUSE``; a meter is a node that publishes what it meters (``metered_exchanges``). The
    balance leaves such a port out.

    Why: a controller or a meter that declares a port contradicts its kind; the balance never takes either as the
    peer of a port, so the port's energy would be booked on a node that moves none.

    Example of a fault: ``EMS declares the energy port Power, but it is exempt from the energy balance: an L2
    controller decides, it moves no energy.``

    How to fix: move the port to the device whose energy it is, or, if the component does move energy, remove the
    reason it is exempt.
    """

    CODE = "AR-08"
    NAME = "no-port-on-a-node"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # The balance is read only from a whole table whose columns are finite.
    REQUIRES = frozenset({"AR-01", "AR-02"})

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per energy port an exempt component or a meter declares."""
        return [
            self.fault(fault.message, component=fault.component, port=fault.port)
            for fault in subject.energy_balance.declared.node_port_faults
        ]


class PortLinked(EnergyBalanceRule):
    """What it checks: every declared port that moves energy has a peer: a meter, a component that moves energy, or its carrier's boundary node.

    A port's peer comes from the wiring; a port no meter and no such component reads, whose carrier has no boundary
    default, is unlinked. An idle port, one that moves nothing in the whole run, needs no peer.

    Why: an unlinked port's energy goes nowhere in the Sankey; the run's balance cannot say where it went, so it is a
    wiring fault (``roadmap/complete_energy_sankeys_spec.md`` §4.3, the acceptance of PR 6). A demo does not run the
    rule: it may run an occupancy without a building, whose room heat then has no receiver.

    Example of a fault: ``the energy port Household.HeatingByResidents (production, room_heat, 412 kWh) has no peer:
    no meter and no component that moves energy reads it, and its carrier has no boundary node``.

    How to fix: connect the output to the component that receives the energy (the building for room heat), or let
    that component tag its reading input with the matching port.
    """

    CODE = "AR-09"
    NAME = "port-linked"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # An idle port is told from one that moves energy by its values, which a NaN makes unreadable.
    REQUIRES = frozenset({"AR-03"})
    WAIVED_FOR = MappingProxyType(
        {
            SetupKind.DEMO: (
                "a demo may run an occupancy without a building; the room heat it does not place is reported as unlinked"
            )
        }
    )

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per declared port that moves energy and has no peer."""
        return [
            self.fault(
                f"the energy port {series.name} ({series.port.role.value}, {series.port.carrier.value}, "
                f"{series.annual_kilowatt_hours:.6g} kWh) has no peer: no meter and no component that moves energy reads "
                "it, and its carrier has no boundary node",
                component=series.component,
                port=series.port_name,
            )
            for series in subject.energy_balance.declared.unlinked()
        ]


class ComponentDeclared(EnergyBalanceRule):
    """What it checks: every component of the run declares energy ports, or is exempt from the balance with a reason, or is a meter.

    A component is exempt when its kind moves no energy (a controller decides) or its class states why in
    ``ENERGY_PORTS_EXEMPT_BECAUSE``; a meter is a node that publishes what it meters. Any other component that declares
    no port is undeclared.

    Why: the balance cannot see the flows of an undeclared component; the Sankey draws it as a node of its own, and
    while one exists, the meter rules (``MT-01``, ``MT-02``) would not know whether a meter reads an undeclared flow.
    Refusing every non-demo run with an undeclared component (bead hisim-sankey-enforcement-4f03) ensures ``MT-01``
    and ``MT-02`` are enforced in every residential and plant run. A demo does not run the rule: example setups such
    as ``simple_system_setup_one`` and ``simple_system_setup_two`` use illustrative components that declare no ports.

    Example of a fault: ``Building (Building) declares no energy port and states no reason to be exempt: the balance
    draws it as an undeclared node``.

    How to fix: declare the component's energy ports on its outputs (``add_output(..., energy_port=EnergyPort(...))``),
    or state on its class why it moves no energy (``ENERGY_PORTS_EXEMPT_BECAUSE``).
    """

    CODE = "AR-10"
    NAME = "component-declared"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # The balance is read once its ports are known to be finite; an undeclared component is found by the same read.
    REQUIRES = frozenset({"AR-03"})
    WAIVED_FOR = MappingProxyType(
        {
            SetupKind.DEMO: (
                "a demo may run illustrative components that declare no energy ports; undeclared components are still "
                "reported in the balance"
            )
        }
    )

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per component that declares no port, is not exempt and is no meter."""
        declared = subject.energy_balance.declared
        return [
            self.fault(
                f"{name} ({declared.class_names.get(name, '')}) declares no energy port and states no reason to be exempt: "
                "the balance draws it as an undeclared node",
                component=name,
            )
            for name in declared.undeclared
        ]


class FluidLoopConservationRule(EnergyBalanceRule):
    """Shared base of the post-run fluid-loop conservation rules (``AR-11``, ``AR-12`` and ``AR-13``).

    Declares no ``CODE``, so it is not collected as a rule itself. Sets ``VIOLATION`` to
    :class:`FluidLoopConservationError` and provides lazy loop-walk access and timestamp formatting shared by the
    mass and energy conservation checks.
    """

    VIOLATION = FluidLoopConservationError

    @staticmethod
    def loop_walk(components: Sequence[object]) -> FluidLoopWalk:
        """Return the fluid-loop walk of ``components``, imported lazily so collecting rules imports no component code.

        Args:
            components: Live components or frozen ``ComponentRunRecord`` snapshots from ``RunResults``.

        Returns:
            The indexed fluid-loop walk.
        """
        from hisim.fluid_loops import FluidLoopWalk  # pylint: disable=import-outside-toplevel

        return FluidLoopWalk(components)

    @staticmethod
    def step_time(index: pd.Index, step: int) -> str:
        """Return the ISO timestamp string for ``step`` from a result table's index.

        Args:
            index: The result table's row index.
            step: Zero-based step index.

        Returns:
            ISO-formatted timestamp string, or ``str(index[step])`` for non-datetime indices.
        """
        stamp = index[step]
        return str(stamp.isoformat()) if hasattr(stamp, "isoformat") else str(stamp)


class HeatingOnlyLoopNeverCools(FluidLoopConservationRule):
    """What it checks: no supplier of a fluid loop that may not cool removes heat from the loop's fluid beyond the convergence noise.

    A loop may cool only if every member's ``FluidLoop`` declares ``may_cool=True``: a boiler, a district-heating
    substation, a hot-water tank and a distribution system without ``cooling_enabled`` declare ``False``. The balance
    derives each loop's heat from its supplier's columns, ``m c (T_sup - T_ret)``; a negative heat of at most 1 W is
    convergence noise and is booked on the loop's heating carrier, never as cooling
    (``DeclaredPorts.COOLING_NOISE_IN_WATT``). Any step beyond 1 W of cooling on a heating-only loop is a fault.

    Why: the step books cooling the loop cannot deliver. A hot-water tank does not cool its heat pump, and a
    distribution system that cannot cool does not remove heat from the building to the generator; the run's heat and
    cooling flows, and every Sankey and KPI built on them, would be wrong.

    Example of a fault: ``the loop HeatPump.dhw heats only (DHWStorage.generator says may_cool=False), and its supplier
    HeatPump removed heat from the water in 3 steps, first in step 1234 (2021-01-13T20:30:00), up to 209 W``.

    How to fix: find why the supplier sends fluid colder than what returns while it runs, such as a supply temperature
    computed from a stale return or a generator in cooling mode wired to an emitter that cannot cool (enable cooling on
    the emitter or disable cooling on the generator). A loop meant to cool declares ``may_cool=True`` on every member.
    """

    CODE = "AR-11"
    NAME = "heating-only-loop-never-cools"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # A loop's heat read from a column that is NaN is NaN, and no comparison with the noise holds.
    REQUIRES = frozenset({"AR-03"})

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per heating-only loop whose supplier removed heat beyond the noise, at the supplier's flow."""
        balance = subject.energy_balance
        return [
            self.fault(loop.describe(balance.step_time(loop.first_step)), component=loop.supplier, port=loop.flow)
            for loop in balance.declared.cooling_on_heating_only_loops
        ]


class FluidLoopMassConserved(FluidLoopConservationRule):
    """What it checks: at every member of every closed fluid loop, the outgoing mass flow equals the incoming mass flow within 1e-4 kg/s in every step.

    One member of each loop is the declared pump owner and sets the loop's flow; every other member is a pass-through
    that copies its incoming flow to its outgoing flow unchanged. After the run, this rule compares each member's
    ``flow_out`` column against the upstream ``flow_out`` column wired to its ``flow_in`` input across all timesteps
    in one vectorised pass.

    Why: if a pass-through member invents a flow of its own instead of passing the pump owner's flow through, the two
    ends of the loop book different heat flows for the same temperatures and water silently appears or vanishes in the
    circuit. Checking every member names the exact component that altered the flow.

    Example of a fault: ``Loop 'hds.distribution' (hds.distribution, boiler.space_heating): member 'boiler' sent
    0.359 kg/s in step 0 (2021-01-01T00:00:00) where 0.27 kg/s arrived, and so in 96 of 96 steps. Every member but the
    pump owner passes the flow through unchanged``.

    How to fix: ensure every pass-through member (``pumps=False``) publishes its ``flow_in`` input unchanged on its
    ``flow_out`` output in every step, and verify that the component that actually drives the circuit is the one
    configured to pump the loop.
    """

    CODE = "AR-12"
    NAME = "fluid-loop-mass-conserved"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = True
    # Compare mass flows only once the result table has all steps and finite values.
    REQUIRES = frozenset({"AR-01", "AR-02"})

    #: Largest allowed difference ``|flow_out - flow_in|`` per step, in kg/s (matches pass convergence tolerance).
    MASS_TOLERANCE_IN_KG_PER_SECOND: ClassVar[float] = 1e-4

    @staticmethod
    def find_mismatch(
        *,
        flow_in_in_kg_per_second: np.ndarray,
        flow_out_in_kg_per_second: np.ndarray,
        tolerance_in_kg_per_second: float = MASS_TOLERANCE_IN_KG_PER_SECOND,
    ) -> Optional[MassMismatch]:
        """Return the first mass-flow mismatch across steps when ``|flow_out - flow_in|`` exceeds tolerance, else ``None``.

        For example, ``flow_in = [0.27, 0.27]`` kg/s and ``flow_out = [0.27, 0.359]`` kg/s with tolerance ``1e-4`` kg/s
        returns a :class:`MassMismatch` with ``first_step=1``, ``failing_steps=1``, ``sent_in_kg_per_second=0.359``,
        and ``arrived_in_kg_per_second=0.27``.

        Args:
            flow_in_in_kg_per_second: Arriving mass flow per step, in kg/s.
            flow_out_in_kg_per_second: Outgoing mass flow per step, in kg/s.
            tolerance_in_kg_per_second: Maximum allowed absolute difference, in kg/s.

        Returns:
            The mismatch summary, or ``None`` when every step is within tolerance.
        """
        failing = np.abs(flow_out_in_kg_per_second - flow_in_in_kg_per_second) > tolerance_in_kg_per_second
        if not bool(failing.any()):
            return None
        first_step = int(np.argmax(failing))
        return MassMismatch(
            first_step=first_step,
            failing_steps=int(failing.sum()),
            total_steps=len(flow_out_in_kg_per_second),
            sent_in_kg_per_second=float(flow_out_in_kg_per_second[first_step]),
            arrived_in_kg_per_second=float(flow_in_in_kg_per_second[first_step]),
        )

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per fluid-loop member whose outgoing mass flow disagrees with its incoming mass flow."""
        if not subject.components or len(subject.results) == 0 or subject.results.shape[1] != len(subject.outputs):
            return ()
        walk = self.loop_walk(subject.components)
        loops = walk.loops()
        if not loops:
            return ()
        position_of: Dict[Tuple[str, str], int] = {
            (output.component_name, output.field_name): index for index, output in enumerate(subject.outputs)
        }
        faults: List[Fault] = []
        for loop in loops:
            members = tuple(port_set.label for port_set in loop.port_sets)
            for port_set in loop.port_sets:
                flow_out_channel = port_set.channels[LoopQuantity.FLOW_OUT].field_name
                flow_out_key = (port_set.component_name, flow_out_channel)
                flow_in_source = walk.sources.get((port_set.component_name, port_set.channels[LoopQuantity.FLOW_IN].field_name))
                if flow_out_key not in position_of or flow_in_source is None or flow_in_source not in position_of:
                    continue
                flow_out = subject.results.iloc[:, position_of[flow_out_key]].to_numpy(dtype=float)
                flow_in = subject.results.iloc[:, position_of[flow_in_source]].to_numpy(dtype=float)
                mismatch = self.find_mismatch(flow_in_in_kg_per_second=flow_in, flow_out_in_kg_per_second=flow_out)
                if mismatch is not None:
                    faults.append(
                        self.fault(
                            mismatch.describe(
                                loop_id=loop.loop_id,
                                members=members,
                                member=port_set.component_name,
                                first_time=self.step_time(subject.results.index, mismatch.first_step),
                            ),
                            component=port_set.component_name,
                            port=flow_out_channel,
                        )
                    )
        return faults


class FluidLoopEnergyConserved(FluidLoopConservationRule):
    """What it checks: at every member declaring ``booked_heat_output``, booked thermal power matches ``m c dT`` within ``max(1 W, 0.1 %)`` per step.

    For a supplying member, carried heat is ``m_out * c * (T_out - T_in)``; for a receiving member, it is
    ``m_out * c * (T_in - T_out)``, where ``m_out`` and ``T_out`` are the member's own published columns, ``T_in`` is
    the upstream ``temperature_out`` wired to its ``temperature_in`` input, and ``c`` is the loop fluid's specific heat
    capacity in J/(kg K). This rule is currently non-enforced (switched off for run refusal) until every member
    declares its booked heat output.

    Why: a component whose internal thermal power output is computed with a different flow or stale temperature than
    the flow and temperatures it publishes breaks per-step physical consistency even when its own energy ports close.

    Example of a fault: ``Loop 'hds.distribution' (hds.distribution, boiler.space_heating): member 'boiler' booked
    15006.2 W on 'ThermalOutputPowerSh' in step 0 (2021-01-01T00:00:00) where its fluid carried 11286 W, and so in
    96 of 96 steps. Every member books the heat its own published flow and temperatures carry``.

    How to fix: compute the member's booked thermal power output from the same mass flow, supply temperature, return
    temperature and fluid specific heat that it publishes on its fluid-loop channels in every step.
    """

    CODE = "AR-13"
    NAME = "fluid-loop-energy-conserved"
    STAGE = RuleStage.AFTER_RUN
    ENFORCED = False
    # Compare booked and carried powers only once the result table has all steps and finite values.
    REQUIRES = frozenset({"AR-01", "AR-02"})

    #: Absolute power tolerance per step, in W.
    ENERGY_TOLERANCE_IN_WATT: ClassVar[float] = 1.0
    #: Relative power tolerance per step, dimensionless (0.1 % of carried power).
    ENERGY_TOLERANCE_RELATIVE: ClassVar[float] = 1e-3
    #: Conversion factors from supported booked-heat power units to W.
    POWER_UNIT_TO_WATT: ClassVar[Mapping[lt.Units, float]] = MappingProxyType(
        {
            lt.Units.WATT: 1.0,
            lt.Units.KILOWATT: 1000.0,
        }
    )

    @staticmethod
    def carried_heat_in_watt(
        *,
        mass_flow_in_kg_per_second: np.ndarray,
        temperature_out_in_celsius: np.ndarray,
        temperature_in_in_celsius: np.ndarray,
        specific_heat_in_joule_per_kg_kelvin: float,
        supplies: bool,
    ) -> np.ndarray:
        """Return the thermal power a loop member's published fluid stream carries per step, in W.

        Positive when heating (supplier heats fluid: ``T_out > T_in``; receiver extracts heat: ``T_in > T_out``) and
        negative when cooling. For example, a supplier publishing 0.27 kg/s of water at 60 °C from a 50 °C return
        carries ``0.27 * 4180 * 10 = 11286`` W.

        Args:
            mass_flow_in_kg_per_second: Member's published ``flow_out`` per step, in kg/s.
            temperature_out_in_celsius: Member's published ``temperature_out`` per step, in °C.
            temperature_in_in_celsius: Arriving ``temperature_in`` per step, in °C.
            specific_heat_in_joule_per_kg_kelvin: Loop fluid specific heat capacity, in J/(kg K).
            supplies: ``True`` for the supplying member, ``False`` for a receiving member.

        Returns:
            Carried thermal power per step, in W.
        """
        delta_t_in_kelvin = (
            temperature_out_in_celsius - temperature_in_in_celsius
            if supplies
            else temperature_in_in_celsius - temperature_out_in_celsius
        )
        return np.asarray(mass_flow_in_kg_per_second * specific_heat_in_joule_per_kg_kelvin * delta_t_in_kelvin, dtype=float)

    @staticmethod
    def find_mismatch(
        *,
        booked_in_watt: np.ndarray,
        carried_in_watt: np.ndarray,
        absolute_tolerance_in_watt: float = ENERGY_TOLERANCE_IN_WATT,
        relative_tolerance: float = ENERGY_TOLERANCE_RELATIVE,
    ) -> Optional[EnergyMismatch]:
        """Return the first energy mismatch across steps when ``|booked - carried|`` exceeds ``max(abs_tol, rel_tol * |carried|)``, else ``None``.

        For example, ``booked = [11286.0, 15006.2]`` W and ``carried = [11286.0, 11286.0]`` W returns an
        :class:`EnergyMismatch` at ``first_step=1`` with ``failing_steps=1``.

        Args:
            booked_in_watt: Member's booked thermal power per step, in W.
            carried_in_watt: Thermal power carried by the member's published flow and temperatures, in W.
            absolute_tolerance_in_watt: Minimum absolute tolerance per step, in W.
            relative_tolerance: Relative tolerance fraction of ``|carried_in_watt|``, dimensionless.

        Returns:
            The mismatch summary, or ``None`` when every step is within tolerance.
        """
        limit_in_watt = np.maximum(absolute_tolerance_in_watt, relative_tolerance * np.abs(carried_in_watt))
        failing = np.abs(booked_in_watt - carried_in_watt) > limit_in_watt
        if not bool(failing.any()):
            return None
        first_step = int(np.argmax(failing))
        return EnergyMismatch(
            first_step=first_step,
            failing_steps=int(failing.sum()),
            total_steps=len(booked_in_watt),
            booked_in_watt=float(booked_in_watt[first_step]),
            carried_in_watt=float(carried_in_watt[first_step]),
        )

    def check(self, subject: RunResults) -> Sequence[Fault]:
        """Return one fault per fluid-loop member whose declared ``booked_heat_output`` disagrees with its fluid."""
        if not subject.components or len(subject.results) == 0 or subject.results.shape[1] != len(subject.outputs):
            return ()
        walk = self.loop_walk(subject.components)
        loops = walk.loops()
        if not loops:
            return ()
        position_of: Dict[Tuple[str, str], int] = {
            (output.component_name, output.field_name): index for index, output in enumerate(subject.outputs)
        }
        faults: List[Fault] = []
        for loop in loops:
            members = tuple(port_set.label for port_set in loop.port_sets)
            for port_set in loop.port_sets:
                booked_channel = port_set.loop.booked_heat_output
                if booked_channel is None:
                    continue
                booked_key = (port_set.component_name, booked_channel)
                if booked_key not in position_of:
                    faults.append(
                        self.fault(
                            f"Loop '{loop.loop_id}' ({', '.join(members)}): member '{port_set.component_name}' "
                            f"declares booked_heat_output '{booked_channel}', which the run does not publish",
                            component=port_set.component_name,
                            port=booked_channel,
                        )
                    )
                    continue
                booked_output = subject.outputs[position_of[booked_key]]
                unit_factor = self.POWER_UNIT_TO_WATT.get(booked_output.unit)
                if unit_factor is None:
                    faults.append(
                        self.fault(
                            f"Loop '{loop.loop_id}' ({', '.join(members)}): member '{port_set.component_name}' "
                            f"booked_heat_output '{booked_channel}' is in {booked_output.unit.value}, expected W or kW",
                            component=port_set.component_name,
                            port=booked_channel,
                        )
                    )
                    continue
                flow_out_key = (port_set.component_name, port_set.channels[LoopQuantity.FLOW_OUT].field_name)
                temp_out_key = (port_set.component_name, port_set.channels[LoopQuantity.TEMPERATURE_OUT].field_name)
                temp_in_source = walk.sources.get((port_set.component_name, port_set.channels[LoopQuantity.TEMPERATURE_IN].field_name))
                if flow_out_key not in position_of or temp_out_key not in position_of or temp_in_source is None or temp_in_source not in position_of:
                    continue
                booked_in_watt = subject.results.iloc[:, position_of[booked_key]].to_numpy(dtype=float) * unit_factor
                carried_in_watt = self.carried_heat_in_watt(
                    mass_flow_in_kg_per_second=subject.results.iloc[:, position_of[flow_out_key]].to_numpy(dtype=float),
                    temperature_out_in_celsius=subject.results.iloc[:, position_of[temp_out_key]].to_numpy(dtype=float),
                    temperature_in_in_celsius=subject.results.iloc[:, position_of[temp_in_source]].to_numpy(dtype=float),
                    specific_heat_in_joule_per_kg_kelvin=port_set.loop.fluid.specific_heat_j_per_kg_k,
                    supplies=port_set.loop.supplies,
                )
                mismatch = self.find_mismatch(booked_in_watt=booked_in_watt, carried_in_watt=carried_in_watt)
                if mismatch is not None:
                    faults.append(
                        self.fault(
                            mismatch.describe(
                                loop_id=loop.loop_id,
                                members=members,
                                member=port_set.component_name,
                                channel=booked_channel,
                                first_time=self.step_time(subject.results.index, mismatch.first_step),
                            ),
                            component=port_set.component_name,
                            port=booked_channel,
                        )
                    )
        return faults
