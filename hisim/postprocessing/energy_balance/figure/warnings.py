"""Warnings collection, numbering, loop temperature lines and data panel rows for the matplotlib Sankey (§8).

Pure data builders with no matplotlib drawing: ``WarningsCollector`` collects errors (undeclared, balance does not
close, unmet hot water, loop hours above design supply) before plausibility warnings per component in diagram order
(§8.1, §8.2); ``DataPanelBuilder`` assembles the role-based data panel sections (§8.3); ``LoopLabels`` formats
flow-weighted loop temperatures for link bands (§7.1).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim import loadtypes as lt
from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph, DrawnNode, Flow, Role
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs
from hisim.postprocessing.energy_balance.figure.metrics import MetricFinding, Metrics, PlausibilityTable
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle


@enum.unique
class WarningSeverity(str, enum.Enum):
    """Severity of a Sankey warning: red error vs orange plausibility warning (§8.1)."""

    ERROR = "error"
    PLAUSIBILITY = "plausibility"


@dataclass(frozen=True)
class SankeyWarning:
    """One numbered entry of the bottom-right warnings box (§8.2)."""

    number: int
    severity: WarningSeverity
    component: str
    component_title: str
    kind: str
    value_text: str
    range_text: str
    context: str
    source: str
    #: What the warning is about: ``metric:<node>:<metric>``, ``loop:<the loop's key in the report>``, ``unmet:<node>`` or ``node:<node>``.
    target_key: str
    #: Unmet energy in kWh when ``kind == 'unmet_dhw'``, else None.
    unmet_kwh: Optional[float] = None

    @property
    def marker(self) -> str:
        """The inline marker placed after a warned value on the diagram."""
        return f"⚠{self.number}"

    def heading(self) -> str:
        """Bold heading line in the warnings box."""
        return f"⚠{self.number}  {self.component_title} · {self.value_text} ({self.range_text})"


@dataclass(frozen=True)
class DataPanelSection:
    """One titled section of the data panel below the diagram (§8.3): data only, no ranges or sources."""

    title: str
    rows: Tuple[Tuple[str, str], ...]


class LoopLabels:
    """Matches diagram links to schema-6 ``statistics.loops`` entries and formats band temperature lines (§7.1)."""

    @staticmethod
    def match(inputs: SankeyInputs, source: str, target: str, carrier: Optional[str]) -> Optional[Tuple[str, Mapping[str, Any]]]:
        """Return ``(loop_key, entry)`` of the loop whose water carries the energy from ``source`` to ``target``.

        The entry's temperatures belong to the link with the loop's own carrier. A loop that heats can also take some heat
        back, and that second link gets none. Example: a defrosting heat pump takes heat out of the buffer; the report books
        it as cooling in the heating loop.

        Args:
            inputs: The run's inputs with the statistics of its loops.
            source: The node the energy leaves.
            target: The node the energy enters.
            carrier: The carrier of the link; None matches every loop between the two nodes.

        Returns:
            The loop's key and its entry, or None when no loop fits.
        """
        for key, entry in inputs.loop_stats().items():
            if carrier not in (None, entry.get("carrier")):
                continue
            ends = (str(entry.get("supplier", "")), str(entry.get("receiver", "")))
            # Cold water takes energy from the loop's receiver to its supplier.
            if (source, target) == (ends[::-1] if carrier == lt.EnergyBalanceCarrier.COOLING.value else ends):
                return str(key), entry
        return None

    @staticmethod
    def hours_text(hours: float) -> str:
        """Return a number of hours for a label: whole from 10 h, else with two digits, so that one step does not read as none.

        Examples: "1,257 h", "4.5 h", "0.25 h".
        """
        return f"{hours:,.0f} h" if hours >= 10.0 else f"{hours:.2g} h"

    @staticmethod
    def excess_text(entry: Mapping[str, Any]) -> Optional[str]:
        """Return the hours a loop ran above its design supply and that limit, or None for a loop without a limit or such an hour.

        Example: "1,257 h > 35 °C".
        """
        hours, limit_in_celsius = entry.get("hours_above_design_supply"), entry.get("design_supply_limit_in_celsius")
        if not hours or limit_in_celsius is None:
            return None
        return f"{LoopLabels.hours_text(hours)} > {limit_in_celsius:.0f} °C"

    @staticmethod
    def lines_for_entry(entry: Mapping[str, Any], marker: str = "") -> List[Tuple[str, bool]]:
        """Return ``(text, is_red)`` for each line a loop adds to its band: its temperatures, then its hours above the limit.

        Example: ``[("48.2/41.5 °C · max 58.1 °C", False), ("42 h > 55 °C ⚠2", True)]``. The second line needs hours above
        a design supply; a loop without water temperatures has no line.
        """
        sup = entry.get("supply_mean_flow_weighted_in_celsius")
        ret = entry.get("return_mean_flow_weighted_in_celsius")
        p99 = entry.get("supply_p99_flow_weighted_in_celsius")
        if sup is None or ret is None:
            return []
        first = f"{float(sup):.1f}/{float(ret):.1f} °C"
        if p99 is not None:
            first += f" · max {float(p99):.1f} °C"
        lines: List[Tuple[str, bool]] = [(first, False)]
        excess = LoopLabels.excess_text(entry)
        if excess is not None:
            lines.append((f"{excess} {marker}" if marker else excess, True))
        return lines


class WarningsCollector:
    """Collects, orders and numbers every error and plausibility warning of a drawn graph (§8.1, §8.2)."""

    UNMET_DHW_KPI: ClassVar[str] = "Unmet DHW heat demand"
    #: The start of the ``target_key`` of a warning on undelivered hot water, which is also the key of its note in the diagram.
    UNMET_KEY: ClassVar[str] = "unmet:"
    METRIC_ORDER: ClassVar[Tuple[str, ...]] = tuple(Metrics.METRIC_UNITS.keys())
    METRIC_LABELS: ClassVar[Mapping[str, str]] = {
        "seasonal_performance_factor": "SPF",
        "ambient_share_percent": "share of ambient heat",
        "generator_efficiency_percent": "generator efficiency",
        "collector_efficiency_percent": "collector efficiency",
        "battery_round_trip_percent": "round-trip efficiency",
        "equivalent_full_cycles_per_a": "equivalent full cycles",
        "pv_performance_ratio": "PV performance ratio",
        "specific_heat_to_rooms_kwh_per_m2_a": "specific space heat",
        "internal_gains_wh_per_m2_d": "internal gains",
        "hot_water_per_person_kwh_per_a": "hot water per person",
        "cooler_eer": "EER",
        "underheating_degree_hours": "underheating",
        "tank_hours_below_40_celsius": "hours below 40 °C",
        "tank_hours_at_or_above_60_celsius": "hours ≥ 60 °C",
    }

    @classmethod
    def collect(
        cls,
        graph: DrawnGraph,
        inputs: SankeyInputs,
        style: SankeyStyle,
        *,
        component_order: Optional[Sequence[str]] = None,
    ) -> List[SankeyWarning]:
        """Collect all warnings by component in the given order, a component's errors before its plausibility warnings, numbered 1..n."""
        plausibility = PlausibilityTable.load()
        order = list(component_order) if component_order is not None else [n.name for n in graph.nodes]
        # Ensure every graph node appears once, preserving diagram order first.
        seen = set(order)
        for node in graph.nodes:
            if node.name not in seen:
                order.append(node.name)
                seen.add(node.name)

        raw: List[Dict[str, Any]] = []
        node_by_name = {n.name: n for n in graph.nodes}
        for name in order:
            found_node = node_by_name.get(name)
            if found_node is None:
                continue
            role = graph.roles[name]
            title = style.node_style(name, found_node.class_name, role).title_in_one_line
            raw.extend(cls._errors_for_node(found_node, role, title, inputs))
            raw.extend(cls._plausibility_for_node(graph, found_node, title, inputs, plausibility))

        return [
            SankeyWarning(
                number=idx,
                severity=entry["severity"],
                component=entry["component"],
                component_title=entry["component_title"],
                kind=entry["kind"],
                value_text=entry["value_text"],
                range_text=entry["range_text"],
                context=entry["context"],
                source=entry["source"],
                target_key=entry["target_key"],
                unmet_kwh=entry.get("unmet_kwh"),
            )
            for idx, entry in enumerate(raw, start=1)
        ]

    @classmethod
    def _errors_for_node(cls, node: DrawnNode, role: Role, title: str, inputs: SankeyInputs) -> List[Dict[str, Any]]:
        """Collect red errors on one node in §8.1 order: undeclared, balance, unmet DHW, loop above design."""
        entries: List[Dict[str, Any]] = []
        if node.kind == "undeclared":
            entries.append(
                {
                    "severity": WarningSeverity.ERROR,
                    "component": node.name,
                    "component_title": title,
                    "kind": "undeclared",
                    "value_text": "undeclared",
                    "range_text": "declared ports required",
                    "context": f"{title} declares no energy ports; flows touching it are inferred from neighbours.",
                    "source": "HiSim energy balance (AR-10)",
                    "target_key": f"node:{node.name}",
                }
            )
        if inputs.verdict_of.get(node.name) == "does_not_close":
            entries.append(
                {
                    "severity": WarningSeverity.ERROR,
                    "component": node.name,
                    "component_title": title,
                    "kind": "balance_does_not_close",
                    "value_text": "imbalance",
                    "range_text": "0 kWh residual",
                    "context": f"{title}'s energy balance does not close; the residual arrow shows the gap.",
                    "source": "HiSim energy balance",
                    "target_key": f"node:{node.name}",
                }
            )
        if role is Role.HOT_WATER_TANK:
            unmet = inputs.kpi_of_component(cls.UNMET_DHW_KPI, node.name)
            if unmet is not None and unmet > 0.0:
                entries.append(
                    {
                        "severity": WarningSeverity.ERROR,
                        "component": node.name,
                        "component_title": title,
                        "kind": "unmet_dhw",
                        "value_text": f"{Metrics.format_kwh(unmet)} unmet",
                        "range_text": "0 kWh",
                        "context": f"{title} could not meet {Metrics.format_kwh(unmet)} of domestic hot-water demand at tap temperature.",
                        "source": f"KPI '{cls.UNMET_DHW_KPI}'",
                        "target_key": cls.UNMET_KEY + node.name,
                        "unmet_kwh": float(unmet),
                    }
                )
        for loop_key, loop_entry in sorted(inputs.loop_stats().items()):
            if str(loop_entry.get("receiver", "")) != node.name:
                continue
            excess = LoopLabels.excess_text(loop_entry)
            if excess is not None:
                hours_text = LoopLabels.hours_text(loop_entry["hours_above_design_supply"])
                limit_text = f"{loop_entry['design_supply_limit_in_celsius']:.0f} °C"
                entries.append(
                    {
                        "severity": WarningSeverity.ERROR,
                        "component": node.name,
                        "component_title": title,
                        "kind": "loop_above_design_supply",
                        "value_text": excess,
                        "range_text": f"<= {limit_text}",
                        "context": (
                            f"Supply from {loop_entry['supplier']} exceeded the {limit_text} emitter design supply "
                            f"for {hours_text} ({loop_key})."
                        ),
                        "source": str(loop_entry["design_limit_source"]),
                        "target_key": f"loop:{loop_key}",
                    }
                )
        return entries

    @classmethod
    def _plausibility_for_node(
        cls, graph: DrawnGraph, node: DrawnNode, title: str, inputs: SankeyInputs, table: PlausibilityTable
    ) -> List[Dict[str, Any]]:
        """Collect orange plausibility warnings on one node in §7.1 metric order."""
        findings = [f for f in Metrics.evaluate_node(graph, node, inputs, table) if f.is_warning]
        rank = {m: i for i, m in enumerate(cls.METRIC_ORDER)}
        findings.sort(key=lambda f: rank.get(f.metric, 999))
        entries = [cls._format_finding(title, finding) for finding in findings]
        for entry in entries:
            if entry["kind"] == "pv_performance_ratio":
                entry["context"] += cls.irradiation_and_yield(node, inputs)
        return entries

    @staticmethod
    def irradiation_and_yield(node: DrawnNode, inputs: SankeyInputs) -> str:
        """Return the sentence on the two numbers a PV's performance ratio is made of, with a leading space.

        The PV's ``electric_output_power`` statistics hold both wherever they hold the ratio. Example:
        " Its modules received 1,100 kWh/(m²·a) and it yielded 550 kWh/kWp·a."
        """
        state = inputs.state_for(node.name, lt.StatisticRole.ELECTRIC_OUTPUT_POWER.value) or {}
        irradiation = Metrics.specific_value(state["irradiation_on_modules_in_kilowatt_hour_per_square_metre"], "kWh/m²", "kWh/(m²·a)", inputs)
        specific_yield = Metrics.specific_value(state["specific_yield_in_kilowatt_hour_per_kilowatt"], "kWh/kWp", "kWh/kWp·a", inputs)
        return f" Its modules received {irradiation} and it yielded {specific_yield}."

    @classmethod
    def _format_finding(cls, title: str, finding: MetricFinding) -> Dict[str, Any]:
        """Format one out-of-range :class:`MetricFinding` into a warning entry dict."""
        val_str = f"{finding.value:.2f}" if finding.unit == "-" else f"{finding.value:,.1f} {finding.unit}"
        direction = "below" if finding.status == "below" else "above"
        label = cls.METRIC_LABELS[finding.metric]
        return {
            "severity": WarningSeverity.PLAUSIBILITY,
            "component": finding.node_name,
            "component_title": title,
            "kind": finding.metric,
            "value_text": f"{label} {val_str}",
            "range_text": finding.range_entry.formatted_range(),
            "context": (
                f"{title}'s {label} ({val_str}) lies {direction} the expected range "
                f"({finding.range_entry.formatted_range()})."
            ),
            "source": finding.range_entry.formatted_source(),
            "target_key": f"metric:{finding.node_name}:{finding.metric}",
        }

    @staticmethod
    def marker_map(warnings: Sequence[SankeyWarning]) -> Dict[str, str]:
        """Return ``{target_key: '⚠n'}`` for quick inline marker lookup."""
        return {w.target_key: w.marker for w in warnings}


class DataPanelBuilder:
    """Builds the role-ordered data panel sections below the diagram (§8.3)."""

    MAX_GRID_IMPORT_KPI: ClassVar[str] = "Max power from grid"
    MAX_GRID_EXPORT_KPI: ClassVar[str] = "Max power to grid"
    OVERHEATING_KPI: ClassVar[str] = "Degree-hours of building indoor air temperature above 26.0 Celsius"
    TABULA_KPI: ClassVar[str] = "Tabula reference energy need for heating"

    @classmethod
    def build(cls, graph: DrawnGraph, inputs: SankeyInputs, style: SankeyStyle, kwh_per_unit: float) -> List[DataPanelSection]:
        """Return all non-empty data panel sections in §8.3 order."""
        sections: List[DataPanelSection] = []
        sections.extend(cls._generator_sections(graph, inputs, style))
        for sec in (
            cls._grid_and_battery_section(graph, inputs),
            cls._storages_and_loops_section(graph, inputs, style),
            cls._building_and_comfort_section(graph, inputs),
            cls._run_section(graph, inputs, kwh_per_unit),
        ):
            if sec is not None and sec.rows:
                sections.append(sec)
        return sections

    @staticmethod
    def nodes_with_prefix(graph: DrawnGraph, *roles: Role) -> List[Tuple[DrawnNode, str]]:
        """Return the nodes of the given roles, each with what its rows start with: its name when there are several, else nothing.

        Example: a house with the batteries "BatteryA" and "BatteryB" gets the rows "BatteryA: Battery capacity" and "BatteryB: ...".
        """
        nodes = [node for node in graph.nodes if graph.roles[node.name] in roles]
        return [(node, f"{node.name}: " if len(nodes) > 1 else "") for node in nodes]

    @classmethod
    def _generator_sections(cls, graph: DrawnGraph, inputs: SankeyInputs, style: SankeyStyle) -> List[DataPanelSection]:
        sections: List[DataPanelSection] = []
        for node in graph.nodes:
            if graph.roles[node.name] is not Role.GENERATOR:
                continue
            th = inputs.state_for(node.name, lt.StatisticRole.THERMAL_OUTPUT_POWER.value)
            if th is None:
                continue
            title = style.node_style(node.name, node.class_name, Role.GENERATOR).title_in_one_line
            rows: List[Tuple[str, str]] = []
            if th.get("runtime_hours") is not None:
                rows.append(("Runtime", f"{float(th['runtime_hours']):,.0f} h"))
            starts_state = inputs.state_for(node.name, lt.StatisticRole.START_COUNTER.value)
            if starts_state is not None and starts_state.get("starts") is not None:
                rows.append(("Starts", f"{float(starts_state['starts']):,.0f}"))
            if th.get("full_load_hours") is not None:
                rows.append(("Full-load hours", f"{float(th['full_load_hours']):,.0f} h"))
            peak = th.get("peak_in_watt")
            rated = th.get("rated_in_watt")
            if peak is not None and rated:
                pct = 100.0 * float(peak) / float(rated)
                rows.append(("Peak / rated", f"{float(peak) / 1000.0:.2f} / {float(rated) / 1000.0:.2f} kW ({pct:.0f} %)"))
            cold_peak = th.get("peak_on_coldest_day_in_watt")
            if cold_peak is not None and th.get("coldest_day"):
                t_out = th.get("coldest_day_mean_outdoor_in_celsius")
                t_txt = f", {float(t_out):.1f} °C" if t_out is not None else ""
                rows.append(("Peak on coldest day", f"{float(cold_peak) / 1000.0:.2f} kW ({th['coldest_day']}{t_txt})"))
            if rows:
                sections.append(DataPanelSection(title, tuple(rows)))
        return sections

    @classmethod
    def _grid_and_battery_section(cls, graph: DrawnGraph, inputs: SankeyInputs) -> Optional[DataPanelSection]:
        rows: List[Tuple[str, str]] = []
        imp = inputs.kpi_per_building(cls.MAX_GRID_IMPORT_KPI)
        if imp:
            rows.append(("Peak grid import", f"{max(imp.values()):.2f} kW"))
        exp = inputs.kpi_per_building(cls.MAX_GRID_EXPORT_KPI)
        if exp:
            rows.append(("Peak grid export", f"{max(exp.values()):.2f} kW"))
        for node, prefix in cls.nodes_with_prefix(graph, Role.ELECTRIC_STORAGE, Role.VEHICLE_STORAGE):
            soc = inputs.state_for(node.name, lt.StatisticRole.STATE_OF_CHARGE.value)
            if soc is None:
                continue
            if soc.get("capacity_in_kilowatt_hour") is not None:
                rows.append((f"{prefix}Battery capacity", f"{float(soc['capacity_in_kilowatt_hour']):.1f} kWh"))
            if soc.get("equivalent_full_cycles") is not None:
                rows.append((f"{prefix}Equivalent full cycles", f"{float(soc['equivalent_full_cycles']):.1f}"))
            if soc.get("mean_state_of_charge") is not None:
                rows.append((f"{prefix}Mean state of charge", f"{float(soc['mean_state_of_charge']) * 100.0:.1f} %"))
        return DataPanelSection("Grid and battery", tuple(rows)) if rows else None

    @classmethod
    def _storages_and_loops_section(cls, graph: DrawnGraph, inputs: SankeyInputs, style: SankeyStyle) -> Optional[DataPanelSection]:
        rows: List[Tuple[str, str]] = []
        for node, prefix in (*cls.nodes_with_prefix(graph, Role.BUFFER), *cls.nodes_with_prefix(graph, Role.HOT_WATER_TANK)):
            role = graph.roles[node.name]
            title = style.node_style(node.name, node.class_name, role).title_in_one_line
            st = inputs.state_for(node.name, lt.StatisticRole.STORAGE_TEMPERATURE.value)
            if st is not None and st.get("min_in_celsius") is not None and st.get("max_in_celsius") is not None:
                rows.append((f"{prefix}{title} range", f"{float(st['min_in_celsius']):.1f}–{float(st['max_in_celsius']):.1f} °C"))
            if role is Role.HOT_WATER_TANK:
                unmet = inputs.kpi_of_component(WarningsCollector.UNMET_DHW_KPI, node.name)
                if unmet is not None:
                    rows.append((f"{prefix}Unmet hot water", Metrics.format_kwh(unmet)))
        for loop_key, entry in sorted(inputs.loop_stats().items()):
            limit = entry.get("design_supply_limit_in_celsius")
            if limit is not None:
                receiver = str(entry.get("receiver") or loop_key)
                rows.append((f"{DataPanelBuilder.title_of(receiver, inputs, style, graph.roles.get(receiver))} design supply", f"{float(limit):.0f} °C"))
        return DataPanelSection("Storages and loops", tuple(rows)) if rows else None

    @staticmethod
    def title_of(component: str, inputs: SankeyInputs, style: SankeyStyle, role: Optional[Role] = None) -> str:
        """Return a component's title in the figure, also of one the run leaves undrawn because it moved no energy; else its name.

        Example: "HeatDistributionSystem" gives "Heat distribution". An undrawn component has no ``role``.
        """
        return style.node_style(component, inputs.class_of.get(component, ""), role).title_in_one_line

    @classmethod
    def _building_and_comfort_section(cls, graph: DrawnGraph, inputs: SankeyInputs) -> Optional[DataPanelSection]:
        rows: List[Tuple[str, str]] = []
        for node, prefix in cls.nodes_with_prefix(graph, Role.BUILDING):
            area = inputs.kpi_of_component(Metrics.FLOOR_AREA_KPI, node.name)
            if area is not None:
                rows.append((f"{prefix}Conditioned floor area", f"{area:.1f} m²"))
            tabula = inputs.kpi_of_component(cls.TABULA_KPI, node.name)
            if tabula is not None:
                rows.append((f"{prefix}TABULA reference need", f"{tabula:.1f} kWh/(m²·a)"))
            indoor = inputs.state_for(node.name, lt.StatisticRole.INDOOR_AIR_TEMPERATURE.value)
            if indoor is not None and indoor.get("min_in_celsius") is not None and indoor.get("max_in_celsius") is not None:
                rows.append((f"{prefix}Indoor air min / max", f"{float(indoor['min_in_celsius']):.1f} / {float(indoor['max_in_celsius']):.1f} °C"))
            over = inputs.kpi_of_component(cls.OVERHEATING_KPI, node.name)
            if over is not None:
                rows.append((f"{prefix}Above 26 °C", f"{over:.1f} K·h"))
            _, under = Metrics.building_comfort(node, inputs)
            if under is not None:
                rows.append((f"{prefix}Below set point (>1 K)", f"{under:.1f} K·h"))
        if inputs.realized_meta.get("building_code"):
            rows.append(("Building code", str(inputs.realized_meta["building_code"])))
        if inputs.realized_meta.get("profile_name"):
            rows.append(("Household profile", str(inputs.realized_meta["profile_name"])))
        return DataPanelSection("Building and comfort", tuple(rows)) if rows else None

    @classmethod
    def _run_section(cls, graph: DrawnGraph, inputs: SankeyInputs, kwh_per_unit: float) -> DataPanelSection:
        scale = Metrics.format_kwh(kwh_per_unit) if kwh_per_unit >= 10 else f"{kwh_per_unit:g} kWh"
        rows = [
            ("Period", f"{inputs.run_hours / 24.0:.4g} days @ {inputs.seconds_per_timestep} s"),
            ("Balance verdict", inputs.verdict or "unknown"),
            ("Components drawn", str(len(graph.nodes))),
            ("Scale", f"{scale}/u"),
        ]
        return DataPanelSection("Run", tuple(rows))


def annotate_metric_lines(node: DrawnNode, lines: Sequence[str], warnings: Sequence[SankeyWarning]) -> List[str]:
    """Return a node's metric lines, each with the ``⚠n`` marker of a warning on its metric.

    A PV's performance ratio has no line of its own; one outside its range adds one. Example: a PV with the line "10.0 kWp"
    and a warning gets "10.0 kWp" and "PV performance ratio 0.60 ⚠2".
    """
    markers = WarningsCollector.marker_map(warnings)
    prefixes = {
        "SPF ": f"metric:{node.name}:seasonal_performance_factor",
        "round trip ": f"metric:{node.name}:battery_round_trip_percent",
        "heat to the rooms ": f"metric:{node.name}:specific_heat_to_rooms_kwh_per_m2_a",
    }
    annotated: List[str] = []
    for line in lines:
        marker = ""
        for prefix, key in prefixes.items():
            if line.startswith(prefix) and key in markers:
                marker = markers[key]
                break
        annotated.append(f"{line} {marker}" if marker else line)
    pr_key = f"metric:{node.name}:pv_performance_ratio"
    return annotated + [f"{warning.value_text} {warning.marker}" for warning in warnings if warning.target_key == pr_key]


def link_loop_lines(flow: Flow, inputs: SankeyInputs, markers: Mapping[str, str]) -> List[Tuple[str, bool]]:
    """Return flow-weighted loop temperature lines (and any warning marker) for a link flow."""
    if not flow.other_end:
        return []
    source, target = (flow.other_end, flow.node) if flow.is_input else (flow.node, flow.other_end)
    matched = LoopLabels.match(inputs, source, target, flow.carrier)
    if matched is None:
        return []
    loop_key, entry = matched
    return LoopLabels.lines_for_entry(entry, marker=markers.get(f"loop:{loop_key}", ""))
