"""Computes a finished run's energy flows, and writes its report and Sankeys.

The balance is computed in every simulation (owner, 2026-10-02: always fail hard), and the setup rules after the run
judge it before anything else of the post-processing runs (``hisim/setup_rules/results.py`` and
``hisim/setup_rules/meters.py``): they fail the run with :class:`~hisim.setup_rules.results.EnergyBalanceError` when a
declared port is NaN or infinite, when a component's balance does not close, when the two sides of a transfer
disagree beyond the tolerance, when only one of two declared components books a transfer between them, when a fluid
loop breaks the rules of :mod:`hisim.energy_port` (two components declaring an end on one flow, an end without its
match, a loop pumping water the balance cannot see; :attr:`~.ports.DeclaredPorts.loop_breaches`), when the supplier
of a loop that may not cool removes heat from its water beyond the noise
(:attr:`~.ports.DeclaredPorts.cooling_on_heating_only_loops`), or, in a run
without undeclared components, when a meter publishes other than it reads or a metered port passes no meter
(:mod:`.meters`); the violation names every one of them. Every run but a demo's also fails on an undeclared component
(``AR-10``) and on an unlinked port (``AR-09``).

:class:`~hisim.postprocessingoptions.PostProcessingOptions` ``EXPORT_ENERGY_BALANCE`` only decides whether the
files are written: at the end of the post-processing, or, for a run whose balance the rules refuse, before the
refusal propagates (:meth:`~hisim.postprocessing.postprocessing_main.PostProcessor.judge_the_results`).
``balance_report.json`` (schema ``hisim.energy_balance/7``) lists, per
declared component, the run's consumption / production / loss / storage change in kWh (in total and per carrier), the residual in kWh
and in percent of the throughput, the worst step and the verdict; then every link between declared components (a
side that books nothing is null, and a failing link states its reason; a fluid loop is a link from its supply
owner to its receiver, and each end's port lists the loop's three outputs; an input's port names the output it
reads); every breach of the loop rules;
every meter with what it publishes, the ports it reads and whether the two agree; every unmetered port; every
unlinked port; every undeclared component; and every exempt component with its reason. Its ``statistics.loops``
lists every resolved fluid loop's flow-weighted temperatures and the hours above the emitter's design supply; its
``statistics.states`` the runtime, yield, temperatures or cycles of every output a component tagged with a
:class:`~hisim.energy_port.StatisticTag`, and its ``statistics.site`` the coldest day of the run. Beside it,
``energy_sankeys/`` holds ``energy_sankey.json`` (every view's nodes and links: ``overall``, the connected graph, and
one filter per carrier, every edge of each, and, when the run has cooling, the explicit multi-carrier
``cooling_subsystem`` view of :meth:`~.sankey.SankeyDiagram.cooling_links`, which keeps the cooling electricity and
ambient-heat rejections of every cooling device beside the ``COOLING`` links while the ``cooling`` key stays the
pure ``COOLING`` filter, and, when the run has hydrogen or CHP devices, the explicit multi-carrier
``hydrogen_subsystem`` view of :meth:`~.sankey.SankeyDiagram.hydrogen_links`, which keeps electricity, fuel, hydrogen
storage, heat, losses and residuals of those devices while the ``hydrogen`` key stays the pure ``HYDROGEN`` filter,
and, when the run has a car, the ``mobility`` view of :meth:`~.sankey.SankeyDiagram.mobility_links` with every flow of
the car and its battery) and one plotly HTML per per-carrier or subsystem view with a flow to draw, which share one
``plotly.min.js``. The ``overall`` view is drawn as a matplotlib figure (``overall.png``, ``overall.pdf``,
``overall.svg``, ``overall.layout.json``) under ``PLOT_SANKEY`` (owner decision D13 of
``roadmap/sankey_matplotlib_layout_spec.md``), so no plotly ``overall.html`` is written; ``energy_sankey.json`` keeps
every view including ``overall``. The per-carrier HTML draws a view made readable (:class:`~.sankey.SankeyDrawing`:
flows below 1 Wh are left out, small nodes merge into "other" nodes, labels are one line); a view with nothing left
to draw, such as a cooling view with a few mWh, gets no HTML.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Sequence, Tuple, TypedDict

import numpy as np
import pandas as pd

from hisim import loadtypes as lt, log
from hisim.component import ComponentOutput
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PortEnergies, PortEnergy
from hisim.postprocessing.energy_balance.check import BalanceCheck, ComponentBalance, LinkBalance, NonFinitePort, Tolerance
from hisim.postprocessing.energy_balance.meters import MeterCheck
from hisim.postprocessing.energy_balance.ports import DeclaredPorts
from hisim.postprocessing.energy_balance.sankey import SankeyBuilder, SankeyDiagram, SankeyDrawing
from hisim.postprocessing.energy_balance.statistics import CoolingStatisticsEntry, LoopStatistics, StateStatistics


class LoopStatisticsEntry(TypedDict):
    """The statistics of one fluid loop, as ``balance_report.json`` writes them.

    The steps and hours with flow, the flow-weighted means and the 99th percentile are those of the steps that do not cool.
    """

    supplier: str
    receiver: str
    carrier: str
    columns: Dict[str, str]
    steps_with_flow: int
    hours_with_flow: float
    supply_mean_flow_weighted_in_celsius: Optional[float]
    return_mean_flow_weighted_in_celsius: Optional[float]
    supply_p99_flow_weighted_in_celsius: Optional[float]
    supply_mean_time_average_in_celsius: Optional[float]


class LoopStatisticsEntryWithLimit(LoopStatisticsEntry, total=False):
    """A loop statistics entry with the keys only some loops have: the emitter's design supply limit and the cooling steps."""

    design_supply_limit_in_celsius: float
    design_limit_source: str
    hours_above_design_supply: float
    cooling: CoolingStatisticsEntry


class EnergyBalanceReport:
    """Computes the energy balance of one finished run and writes its report and Sankeys on request.

    The setup rules after the run read it and judge it (``hisim/setup_rules/results.py``,
    ``hisim/setup_rules/meters.py``); :attr:`fails` and :attr:`verdict` say in the report what they refuse.
    """

    #: The report's file name in the result directory.
    REPORT_FILE: ClassVar[str] = "balance_report.json"
    #: The directory of the Sankeys in the result directory.
    SANKEY_DIRECTORY: ClassVar[str] = "energy_sankeys"
    #: The file of every view's nodes and links in the Sankey directory.
    SANKEY_JSON_FILE: ClassVar[str] = "energy_sankey.json"
    #: The report's schema: 2 adds the meters, the unmetered and unlinked ports and the exempt components; 3 renames
    #: the roles ``in`` and ``out`` to ``consumption`` and ``production``, and the totals ``in_kwh`` and ``out_kwh`` to
    #: ``consumption_kwh`` and ``production_kwh``; 4 drops each port's ``peer_input`` and ``peer_output`` and adds
    #: ``reads``, the output an input port reads (decision D9 of ``roadmap/fluid_loops_spec.md``); 5 names the fluid
    #: loops and their faults; 6 adds ``statistics.loops``, the flow-weighted statistics of every resolved loop;
    #: 7 adds ``statistics.states`` and ``statistics.site`` from tagged component outputs, and gives a loop's cooling
    #: steps an entry ``cooling`` of their own.
    REPORT_SCHEMA: ClassVar[str] = "hisim.energy_balance/7"

    def __init__(
        self,
        results: pd.DataFrame,
        all_outputs: Sequence[ComponentOutput],
        components: Sequence[Any],
        seconds_per_timestep: float,
        tolerance: Tolerance = Tolerance(),
    ) -> None:
        """Collect the declared ports of the run and compute every declared component's balance, every link and every meter.

        Args:
            results: The result table, one column per output and one row per step.
            all_outputs: The run's outputs, in the order of the table's columns.
            components: The components of the run, in the order they were added, with their inputs connected.
            seconds_per_timestep: The length of one step.
            tolerance: When a balance, a link or a meter counts as closed.

        Raises:
            ValueError: As :meth:`~.ports.DeclaredPorts.collect` raises it.
        """
        self.seconds_per_timestep = seconds_per_timestep
        self.tolerance = tolerance
        #: The run's components, for the fluid loops they tag (:meth:`port_energies`).
        self.components: Tuple[Any, ...] = tuple(components)
        self._results = results
        self._all_outputs: Tuple[ComponentOutput, ...] = tuple(all_outputs)
        self.declared = DeclaredPorts.collect(results, all_outputs, components, seconds_per_timestep)
        check = BalanceCheck(tolerance)
        self.nonfinite: List[NonFinitePort] = check.nonfinite(self.declared)
        self.balances: List[ComponentBalance] = check.run(self.declared)
        self.links: List[LinkBalance] = check.links(self.declared)
        self.meter_check = MeterCheck(self.declared, tolerance)

    @property
    def failing(self) -> List[ComponentBalance]:
        """The components whose balance does not close."""
        return [balance for balance in self.balances if not balance.closes]

    @property
    def failing_links(self) -> List[LinkBalance]:
        """The transfers whose two sides disagree beyond the tolerance, or that only one side books."""
        return [link for link in self.links if not link.closes]

    @property
    def verdict(self) -> str:
        """``does_not_close`` whenever the run fails, else ``nothing_declared`` or ``closes``.

        A run in which no component declares a port can still fail, by an enforced meter or an unmetered port, and
        the report then says so rather than "nothing_declared".
        """
        if self.fails:
            return "does_not_close"
        return "nothing_declared" if not self.balances else "closes"

    @property
    def fails(self) -> bool:
        """Whether a balance, a link, a loop rule, an enforced meter balance or the enforced metering rule fails, as the report states it."""
        return bool(
            self.failing
            or self.failing_links
            or self.declared.loop_faults
            or self.meter_check.failing
            or self.meter_check.failing_unmetered
        )

    def step_time(self, step: Optional[int]) -> Optional[str]:
        """The time stamp of a step, as the result table indexes it (:meth:`~.ports.DeclaredPorts.step_time`)."""
        return None if step is None else self.declared.step_time(step)

    def component_entry(self, balance: ComponentBalance) -> Dict[str, Any]:
        """One component's entry of the report."""
        worst = balance.worst_step
        return {
            "component": balance.component,
            "class": balance.class_name,
            "verdict": "closes" if balance.closes else "does_not_close",
            **balance.totals.as_dict(),
            "throughput_kwh": balance.throughput,
            "residual_kwh": balance.residual,
            "residual_percent": balance.residual_percent,
            "failing_steps": int(balance.step_failures.sum()),
            "worst_step": None
            if worst is None
            else {
                "index": worst,
                "time": self.step_time(worst),
                "residual_kwh": float(balance.residual_per_step[worst]),
                "throughput_kwh": float(balance.throughput_per_step[worst]),
            },
            "carriers": {carrier: totals.as_dict() for carrier, totals in balance.carriers.items()},
            "ports": [series.as_dict() for series in balance.ports],
        }

    def report(self) -> Dict[str, Any]:
        """The whole report as a JSON-ready dictionary."""
        return {
            "schema": self.REPORT_SCHEMA,
            "seconds_per_timestep": self.seconds_per_timestep,
            "timesteps": 0 if self.declared.index is None else len(self.declared.index),
            "tolerance": self.tolerance.as_dict(),
            "verdict": self.verdict,
            "components": [self.component_entry(balance) for balance in self.balances],
            "links": [link.as_dict() for link in self.links],
            "loop_faults": list(self.declared.loop_faults),
            "meters": [meter.as_dict(self.step_time) for meter in self.meter_check.balances],
            "unmetered": self.meter_check.unmetered_entry(),
            "unlinked": [
                {
                    "component": series.component,
                    "output": series.port_name,
                    "role": series.port.role.value,
                    "carrier": series.port.carrier.value,
                    "total_kwh": series.annual_kilowatt_hours,
                }
                for series in self.declared.unlinked()
            ],
            "undeclared": [
                {"component": name, "class": self.declared.class_names.get(name, "")}
                for name in self.declared.undeclared
            ],
            "exempt": [
                {"component": name, "class": self.declared.class_names.get(name, ""), "reason": reason}
                for name, reason in self.declared.exempt.items()
            ],
            "statistics": {
                "loops": self.loop_statistics(),
                **self.state_and_site_statistics(),
            },
        }

    def tagged_series(self) -> List[Tuple[str, str, Any, np.ndarray]]:
        """Return the component, the name, the :class:`~hisim.energy_port.StatisticTag` and the column of every tagged output.

        A generator that publishes its heat per circuit tags each circuit's output with its whole rating. Those
        outputs are added step by step to the generator's total: a boiler's two become one series named
        "ThermalOutputPowerSh + ThermalOutputPowerDhw". A step in which it heats both circuits then counts once in
        its runtime, and its peak is that of both together.

        Raises:
            ValueError: If a component's thermal outputs state different ratings, so that no total has one.
        """
        series: List[Tuple[str, str, Any, np.ndarray]] = []
        circuits: Dict[str, List[Tuple[str, Any, np.ndarray]]] = {}
        for column, output in enumerate(self._all_outputs):
            tag = output.statistic
            if tag is None:
                continue
            values = self._results.iloc[:, column].to_numpy(dtype=float)
            if tag.role is lt.StatisticRole.THERMAL_OUTPUT_POWER:
                circuits.setdefault(output.component_name, []).append((output.field_name, tag, values))
            else:
                series.append((output.component_name, output.field_name, tag, values))
        for component, outputs in circuits.items():
            names, tags, columns = zip(*outputs, strict=True)
            if len(set(tags)) != 1:
                raise ValueError(f"{component} tags its thermal outputs {', '.join(names)} with different ratings: {[tag.rated_in_watt for tag in tags]} W.")
            series.append((component, " + ".join(names), tags[0], np.sum(columns, axis=0)))
        return series

    def state_and_site_statistics(self) -> Dict[str, Any]:
        """Compute ``statistics.states`` and ``statistics.site`` from every output with a :class:`~hisim.energy_port.StatisticTag`.

        The site's coldest day is that of the first tagged outdoor temperature, in the order the components were
        added; every heat generator's peak on the coldest day refers to it.

        Returns:
            ``states``, by component one entry per series of :meth:`tagged_series`, so a boiler's two circuits are one entry
            under their joined name; and ``site``, empty without an outdoor temperature.
        """
        tagged = self.tagged_series()
        coldest_day: Optional[str] = None
        coldest_day_mean_in_celsius: Optional[float] = None
        for _, _, tag, values in tagged:
            if tag.role is lt.StatisticRole.OUTDOOR_AIR_TEMPERATURE:
                coldest_day, coldest_day_mean_in_celsius = StateStatistics.coldest_day(values, self._results.index)
                break
        solar_by_component_in_kilowatt_hour = {
            balance.component: float(balance.carriers[lt.EnergyBalanceCarrier.SOLAR.value].consumption_in_kilowatt_hour)
            for balance in self.balances
            if lt.EnergyBalanceCarrier.SOLAR.value in balance.carriers
        }
        states: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for component, name, tag, values in tagged:
            states.setdefault(component, {})[name] = self._state_entry(
                tag, values, coldest_day, coldest_day_mean_in_celsius, solar_by_component_in_kilowatt_hour.get(component)
            )
        site: Dict[str, Any] = {}
        if coldest_day is not None:
            site = {"coldest_day": coldest_day, "coldest_day_mean_outdoor_in_celsius": coldest_day_mean_in_celsius}
        return {"states": states, "site": site}

    def _state_entry(
        self,
        tag: Any,
        values: np.ndarray,
        coldest_day: Optional[str],
        coldest_day_mean_in_celsius: Optional[float],
        solar_consumption_in_kilowatt_hour: Optional[float],
    ) -> Dict[str, Any]:
        """Return the entry of one tagged series, from the statistic function of its role."""
        role = tag.role
        if role is lt.StatisticRole.THERMAL_OUTPUT_POWER:
            return StateStatistics.thermal_output_power(
                values,
                rated_in_watt=tag.rated_in_watt,
                seconds_per_timestep=self.seconds_per_timestep,
                index=self._results.index,
                coldest_day=coldest_day,
                coldest_day_mean_outdoor_in_celsius=coldest_day_mean_in_celsius,
            )
        if role is lt.StatisticRole.ELECTRIC_OUTPUT_POWER:
            return StateStatistics.electric_output_power(
                values,
                rated_in_watt=tag.rated_in_watt,
                seconds_per_timestep=self.seconds_per_timestep,
                module_area_in_square_metre=tag.module_area_in_square_metre,
                solar_consumption_in_kilowatt_hour=solar_consumption_in_kilowatt_hour,
            )
        return self._state_entry_without_rating(tag, values)

    def _state_entry_without_rating(self, tag: Any, values: np.ndarray) -> Dict[str, Any]:
        """Return the entry of a counter, a storage, a temperature or the occupants."""
        role = tag.role
        if role is lt.StatisticRole.START_COUNTER:
            return StateStatistics.start_counter(values)
        if role is lt.StatisticRole.STORAGE_TEMPERATURE:
            return StateStatistics.storage_temperature(values, seconds_per_timestep=self.seconds_per_timestep)
        if role is lt.StatisticRole.STATE_OF_CHARGE:
            return StateStatistics.state_of_charge(values, capacity_in_kilowatt_hour=tag.capacity_in_kilowatt_hour)
        if role is lt.StatisticRole.INDOOR_AIR_TEMPERATURE:
            return StateStatistics.indoor_air_temperature(values)
        if role is lt.StatisticRole.OUTDOOR_AIR_TEMPERATURE:
            return StateStatistics.outdoor_air_temperature(values, index=self._results.index)
        if role is lt.StatisticRole.OCCUPANTS:
            return StateStatistics.occupants(values)
        raise ValueError(f"The balance report has no statistic for the role {role.value!r}.")

    def loop_statistics(self) -> Dict[str, LoopStatisticsEntryWithLimit]:
        """Return the flow-weighted statistics of every fluid loop the balance resolved, keyed by the loop's label.

        Each entry names the two ends, the carrier and the three columns the statistics are computed from. A loop
        whose receiving end declares a design supply limit also states the limit, its source and the hours with flow
        above it; a loop without one has none of those three keys. The numbers are written unrounded, as every other number of this report is.

        The step counts, the flow-weighted means and the 99th percentile leave out the steps the balance books as cooling
        (:meth:`~.ports.DeclaredPorts.cooling_steps_of`), so that water of 35 °C and water of 18 °C are not averaged; a loop
        with such steps states them under ``cooling``. For example, the loop of a heat pump into its buffer has them when the
        heat pump defrosts. A loop that only cools has 0 steps and ``None`` in those temperatures. The time average of the
        supply is over all steps, and the hours above the limit count every step with flow, whatever its direction. A loop
        without a flowing step has ``None`` in every temperature field.

        Returns:
            One entry per resolved loop, keyed by ``loop <component>.<mass flow output>``.
        """
        entries: Dict[str, LoopStatisticsEntryWithLimit] = {}
        for loop in self.declared.resolved_loops:
            mass_flow = loop.mass_flow_in_kg_per_second
            supply = loop.supply_temperature_in_celsius
            returned = loop.return_temperature_in_celsius
            heating_flow = np.where(loop.cooling_steps, 0.0, mass_flow)
            entry: LoopStatisticsEntryWithLimit = {
                "supplier": loop.supplier,
                "receiver": loop.receiver,
                "carrier": loop.carrier,
                "columns": loop.columns.as_dict(),
                "steps_with_flow": LoopStatistics.steps_with_flow(heating_flow),
                "hours_with_flow": LoopStatistics.hours_with_flow(heating_flow, self.seconds_per_timestep),
                "supply_mean_flow_weighted_in_celsius": LoopStatistics.supply_mean_flow_weighted_in_celsius(
                    supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=heating_flow
                ),
                "return_mean_flow_weighted_in_celsius": LoopStatistics.return_mean_flow_weighted_in_celsius(
                    return_temperature_in_celsius=returned, mass_flow_in_kg_per_second=heating_flow
                ),
                "supply_p99_flow_weighted_in_celsius": LoopStatistics.supply_p99_flow_weighted_in_celsius(
                    supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=heating_flow
                ),
                "supply_mean_time_average_in_celsius": LoopStatistics.supply_mean_time_average_in_celsius(
                    supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow
                ),
            }
            limit = loop.design_supply_temperature_in_celsius
            if limit is not None:
                source = loop.design_limit_source
                assert source is not None, f"The loop {loop.columns.label} declares a design supply limit without a source."
                entry["design_supply_limit_in_celsius"] = limit
                entry["design_limit_source"] = source
                entry["hours_above_design_supply"] = LoopStatistics.hours_above_design_supply(
                    supply_temperature_in_celsius=supply,
                    mass_flow_in_kg_per_second=mass_flow,
                    design_supply_limit_in_celsius=limit,
                    seconds_per_timestep=self.seconds_per_timestep,
                )
            cooling = LoopStatistics.cooling_summary(
                cooling_mass_flow_in_kg_per_second=np.where(loop.cooling_steps, mass_flow, 0.0),
                supply_temperature_in_celsius=supply,
                return_temperature_in_celsius=returned,
                seconds_per_timestep=self.seconds_per_timestep,
            )
            if cooling is not None:
                entry["cooling"] = cooling
            entries[loop.columns.label] = entry
        return entries

    def port_energies(self) -> PortEnergies:
        """Return the energy of every declared port, every fluid loop the components tag and every meter's exchange.

        The record the cost engine reads, built from the balance computed here, so the economics never derives an
        energy itself. A port's energy is its total over the run, with the steps kept in memory; a meter's import and
        export are its published totals, with whether they agree with the ports it reads. The loop tags list every
        loop a component tags, also one the balance does not book, since such a component still takes part in the
        heating. For example, in a run with a PV system, a
        household load and an electricity meter, the PV's electricity production and the load's consumption are ports
        whose peer is the meter, and the meter's import and export are one meter entry; a gas boiler that heats a
        buffer adds the loop tag of its space-heating loop.

        Returns:
            The run's port energies; empty for a run in which no component declares a port, tags a loop or meters.
        """
        ports = tuple(
            PortEnergy(
                subject=series.component,
                port=series.port_name,
                role=series.port.role,
                carrier=series.port.carrier,
                environment=series.port.environment,
                peer=series.peer.name,
                peer_kind=series.peer.kind,
                energy_of_simulated_period_in_kwh=series.annual_kilowatt_hours,
                energy_per_step_in_kwh=series.kilowatt_hours,
            )
            for series in self.declared.all_series()
        )
        loop_tags: List[LoopTag] = []
        for component in self.components:
            # A stand-in without the method tags no loop, as the tests build them.
            port_sets = getattr(component, "port_sets", None)
            for port_set in port_sets() if callable(port_sets) else ():
                loop = port_set.loop
                loop_tags.append(LoopTag(subject=port_set.component_name, loop=loop.name, carrier=loop.carrier, supplies=loop.supplies))
        meters = tuple(
            MeterEnergy(
                meter=balance.meter,
                carrier=balance.carrier,
                import_output=balance.reading.exchange.import_output,
                export_output=balance.reading.exchange.export_output,
                import_of_simulated_period_in_kwh=float(balance.reading.import_kilowatt_hours.sum()),
                export_of_simulated_period_in_kwh=float(balance.reading.export_kilowatt_hours.sum()),
                agrees=balance.agrees,
            )
            for balance in self.meter_check.balances
        )
        return PortEnergies(ports=ports, loop_tags=tuple(loop_tags), meters=meters)

    def sankeys(self) -> Dict[str, Dict[str, Any]]:
        """Every view of the run's Sankey graph: ``overall``, one filter per carrier, then subsystem views if any."""
        builder = SankeyBuilder(self.declared, self.balances, self.meter_check.balances, self.links)
        links = builder.build()
        return SankeyDiagram.views(links, builder.kinds)

    def write(self, result_directory: str, with_html: bool = True) -> Path:
        """Write the report and the Sankeys into ``result_directory``; this never fails the run.

        The JSON holds every view with every edge; the HTML of a view is written when its drawing has a link left.

        Returns:
            The path of ``balance_report.json``.
        """
        directory = Path(result_directory)
        report_path = directory / self.REPORT_FILE
        with open(report_path, "w", encoding="utf-8") as stream:
            json.dump(self.report(), stream, indent=2)
        diagrams = self.sankeys()
        sankey_directory = directory / self.SANKEY_DIRECTORY
        sankey_directory.mkdir(exist_ok=True)
        with open(sankey_directory / self.SANKEY_JSON_FILE, "w", encoding="utf-8") as stream:
            json.dump(diagrams, stream, indent=2)
        if with_html:
            for name, diagram in diagrams.items():
                if name == "overall":
                    continue  # retired per spec D13: overall is rendered as matplotlib overall.{png,pdf,svg}
                drawing = SankeyDrawing.of(diagram, name)
                if not drawing.links:
                    continue
                figure = drawing.figure(SankeyDiagram.title(name))
                figure.write_html(str(sankey_directory / f"{name}.html"), include_plotlyjs="directory")
        return report_path

    def conclude(self, result_directory: Optional[str] = None, with_html: bool = True) -> Optional[Path]:
        """Write the report and the Sankeys when asked, and log what the balance found; this never fails the run.

        The setup rules after the run have judged the balance before (``hisim/setup_rules/results.py``,
        ``hisim/setup_rules/meters.py``); a run that reaches this passed them.

        Args:
            result_directory: Where to write the report and the Sankeys; None writes nothing.
            with_html: Whether the Sankeys are also written as HTML.

        Returns:
            The path of ``balance_report.json`` when it was written.
        """
        report_path = None if result_directory is None else self.write(result_directory, with_html)
        meters = self.meter_check.balances
        log.information(
            f"Energy balance: {len(self.balances) - len(self.failing)} of {len(self.balances)} declared components "
            f"close, {len(self.links) - len(self.failing_links)} of {len(self.links)} links between them close, "
            f"{len(self.declared.loop_breaches)} loop faults, "
            f"{sum(meter.agrees for meter in meters)} of {len(meters)} meters publish what they read, "
            f"{len(self.meter_check.unmetered)} ports unmetered, "
            f"{len(self.declared.unlinked())} ports unlinked, {len(self.declared.undeclared)} components undeclared, "
            f"{len(self.declared.exempt)} exempt"
            + ("." if report_path is None else f"; report in {report_path}.")
        )
        return report_path
