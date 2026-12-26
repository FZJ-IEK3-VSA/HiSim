"""The values written on the Sankey figure: flow values, node metrics and the caption's key results.

Every value is computed from the drawn flows, the KPIs and the realized configuration; a metric whose input the
run lacks is left out, never estimated. Values over the run are scaled to a year by 8,760 h over the run's hours
where the metric is per year (kWh/kWp, kWh/(m²a)).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Tuple

import yaml

from hisim import loadtypes as lt
from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph, DrawnNode, FlowKind, GraphBuilder, Role
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs


@dataclass(frozen=True)
class PlausibilitySource:
    """Bibliographic citation for a plausibility range (§7.3)."""

    organisation: str
    title: str
    year: int
    where: str


@dataclass(frozen=True)
class CheckedRecord:
    """Human review attestation for a non-estimate plausibility range (D9, D21)."""

    by: str
    on: str
    against: str


@dataclass(frozen=True)
class PlausibilityRange:
    """One plausibility range entry from ``plausibility_ranges.yaml`` (§7.3)."""

    range_id: str
    metric: str
    role: Role
    consumes: Tuple[str, ...]
    low: float
    high: float
    unit: str
    basis: str
    estimate: bool
    reference: Optional[float] = None
    source: Optional[PlausibilitySource] = None
    checked: Optional[CheckedRecord] = None

    def matches(self, role: Role, consumed_carriers: FrozenSet[str]) -> bool:
        """Whether this range applies to a node of ``role`` consuming ``consumed_carriers``."""
        return self.role is role and set(self.consumes).issubset(consumed_carriers)

    def judge(self, value: float) -> str:
        """Return ``'below'``, ``'above'``, or ``'ok'`` for ``value`` against ``[low, high]``."""
        if value < self.low:
            return "below"
        if value > self.high:
            return "above"
        return "ok"

    def formatted_range(self) -> str:
        """Return a concise human-readable range string with unit."""
        if self.unit == "-":
            return f"{self.low:g}–{self.high:g}"
        return f"{self.low:g}–{self.high:g} {self.unit}"

    def formatted_source(self) -> str:
        """Return the source line for the warnings box (D9: estimates always read 'estimate, unsourced')."""
        if self.estimate or self.checked is None or self.source is None:
            return f"estimate, unsourced; basis: {self.basis}"
        return f"{self.source.organisation}, {self.source.title}, {self.source.year}, {self.source.where}"


@dataclass(frozen=True)
class MetricFinding:
    """Evaluation of one node's metric against its applicable plausibility range (§7.1, §7.3)."""

    node_name: str
    metric: str
    value: float
    unit: str
    range_entry: PlausibilityRange
    status: str  # "ok", "below", "above"

    @property
    def is_warning(self) -> bool:
        """Whether the metric lies outside its plausibility range."""
        return self.status != "ok"


class PlausibilityTable:
    """Loads and validates ``plausibility_ranges.yaml`` against every rule of spec §7.3."""

    SCHEMA: ClassVar[str] = "hisim.plausibility_ranges/1"
    DEFAULT_PATH: ClassVar[Path] = Path(__file__).resolve().parents[1] / "plausibility_ranges.yaml"

    def __init__(self, version: str, ranges: Tuple[PlausibilityRange, ...]) -> None:
        """Keep the version of the file and its ranges."""
        self.version = version
        self.ranges = ranges

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "PlausibilityTable":
        """Load and validate a plausibility-range YAML file."""
        target = cls.DEFAULT_PATH if path is None else path
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
        return cls.from_mapping(raw)

    @classmethod
    def from_mapping(cls, data: Any) -> "PlausibilityTable":
        """Validate a parsed YAML mapping against every §7.3 rule and return a :class:`PlausibilityTable`."""
        if not isinstance(data, Mapping):
            raise ValueError("Plausibility table must be a YAML mapping.")
        if data.get("schema") != cls.SCHEMA:
            raise ValueError(f"Expected plausibility schema {cls.SCHEMA!r}, got {data.get('schema')!r}.")
        version = str(data.get("version", "")).strip()
        if not version:
            raise ValueError("Plausibility table requires a non-empty version date.")
        raw_ranges = data.get("ranges")
        if not isinstance(raw_ranges, list) or not raw_ranges:
            raise ValueError("Plausibility table requires a non-empty 'ranges' list.")

        valid_carriers = {c.value for c in lt.EnergyBalanceCarrier}
        seen_ids: set[str] = set()
        parsed: List[PlausibilityRange] = []
        for raw_entry in raw_ranges:
            entry = cls._parse_entry(raw_entry, valid_carriers, seen_ids)
            parsed.append(entry)

        cls._check_no_overlapping_ranges(parsed)
        return cls(version=version, ranges=tuple(parsed))

    @classmethod
    def _parse_entry(cls, raw: Any, valid_carriers: set[str], seen_ids: set[str]) -> PlausibilityRange:
        """Validate and parse one entry from ``ranges``."""
        if not isinstance(raw, Mapping):
            raise ValueError("Each plausibility entry must be a mapping.")
        range_id = str(raw.get("id", "")).strip()
        if not range_id or range_id in seen_ids:
            raise ValueError(f"Plausibility entry has missing or duplicate id {range_id!r}.")
        seen_ids.add(range_id)

        metric = str(raw.get("metric", ""))
        if metric not in Metrics.METRIC_UNITS:
            raise ValueError(f"Entry {range_id!r} names unknown metric {metric!r}.")

        applies = raw.get("applies_to")
        if not isinstance(applies, Mapping) or "role" not in applies:
            raise ValueError(f"Entry {range_id!r} requires applies_to with a role.")
        forbidden = set(applies) - {"role", "consumes"}
        if forbidden:
            raise ValueError(f"Entry {range_id!r} applies_to has forbidden keys {sorted(forbidden)} (never class names).")
        role = Role(str(applies["role"]).lower())
        consumes_raw = applies.get("consumes") or []
        if not isinstance(consumes_raw, list):
            raise ValueError(f"Entry {range_id!r} applies_to.consumes must be a list of carriers.")
        consumes = tuple(str(c).lower() for c in consumes_raw)
        for carrier in consumes:
            if carrier not in valid_carriers:
                raise ValueError(f"Entry {range_id!r} names unknown carrier {carrier!r}.")

        low = float(raw["low"])
        high = float(raw["high"])
        if not low < high:
            raise ValueError(f"Entry {range_id!r} must satisfy low < high, got {low} >= {high}.")
        reference = float(raw["reference"]) if raw.get("reference") is not None else None
        if reference is not None and not low <= reference <= high:
            raise ValueError(f"Entry {range_id!r} reference {reference} lies outside [{low}, {high}].")

        unit = str(raw.get("unit", ""))
        expected_unit = Metrics.METRIC_UNITS[metric]
        if unit != expected_unit:
            raise ValueError(f"Entry {range_id!r} unit {unit!r} does not match metric {metric!r} unit {expected_unit!r}.")

        basis = str(raw.get("basis", "")).strip()
        if not basis:
            raise ValueError(f"Entry {range_id!r} requires a non-empty basis.")

        estimate = raw.get("estimate")
        if not isinstance(estimate, bool):
            raise ValueError(f"Entry {range_id!r} must state estimate as a boolean.")
        checked_raw = raw.get("checked")
        checked: Optional[CheckedRecord] = None
        if checked_raw is not None:
            if not isinstance(checked_raw, Mapping) or not all(str(checked_raw.get(k, "")).strip() for k in ("by", "on", "against")):
                raise ValueError(f"Entry {range_id!r} checked block requires non-empty by, on, against.")
            checked = CheckedRecord(
                by=str(checked_raw["by"]).strip(),
                on=str(checked_raw["on"]).strip(),
                against=str(checked_raw["against"]).strip(),
            )
        if estimate == (checked is not None):
            raise ValueError(f"Entry {range_id!r} must have either checked with estimate: false, or estimate: true without checked.")

        source_raw = raw.get("source")
        source: Optional[PlausibilitySource] = None
        if source_raw is not None:
            if not isinstance(source_raw, Mapping):
                raise ValueError(f"Entry {range_id!r} source must be a mapping.")
            for key in ("organisation", "title", "year", "where"):
                if not str(source_raw.get(key, "")).strip():
                    raise ValueError(f"Entry {range_id!r} source is missing required field {key!r}.")
            source = PlausibilitySource(
                organisation=str(source_raw["organisation"]).strip(),
                title=str(source_raw["title"]).strip(),
                year=int(source_raw["year"]),
                where=str(source_raw["where"]).strip(),
            )
        if not estimate and source is None:
            raise ValueError(f"Checked entry {range_id!r} requires a complete source block.")

        return PlausibilityRange(
            range_id=range_id,
            metric=metric,
            role=role,
            consumes=consumes,
            low=low,
            high=high,
            unit=unit,
            basis=basis,
            estimate=estimate,
            reference=reference,
            source=source,
            checked=checked,
        )

    @staticmethod
    def _check_no_overlapping_ranges(entries: List[PlausibilityRange]) -> None:
        """Refuse two entries for the same metric and role where one's consumes set could overlap the other's."""
        for i, first in enumerate(entries):
            for second in entries[i + 1 :]:
                if first.metric == second.metric and first.role is second.role:
                    # Two entries for the same metric and role can match the same node whenever a node consumes
                    # the union of both consumes sets; spec §7.3 allows at most one applicable range per node.
                    raise ValueError(
                        f"Entries {first.range_id!r} and {second.range_id!r} both apply to "
                        f"metric {first.metric!r} on role {first.role.value!r}."
                    )

    def range_for(self, metric: str, role: Role, consumed_carriers: FrozenSet[str]) -> Optional[PlausibilityRange]:
        """Return the one applicable range for ``(metric, role, consumed_carriers)``, or None."""
        matches = [r for r in self.ranges if r.metric == metric and r.matches(role, consumed_carriers)]
        if len(matches) > 1:
            raise ValueError(f"Multiple plausibility ranges match {metric!r} on {role.value!r}.")
        return matches[0] if matches else None


class Metrics:
    """Formats energies and computes the metric lines of the drawn nodes."""

    #: The hours of a year, for scaling a run's values to a year.
    HOURS_PER_YEAR: ClassVar[float] = 8760.0
    #: Energies from this many kWh up are written in MWh.
    MWH_FROM_KWH: ClassVar[float] = 10_000.0
    #: An electric heater's efficiency is 100 % by construction; from this many percent up it is not written.
    TRIVIAL_EFFICIENCY_PERCENT: ClassVar[float] = 99.95
    #: The name of the Building's KPI of its conditioned floor area, in m².
    FLOOR_AREA_KPI: ClassVar[str] = "Conditioned floor area"
    #: The name of the Battery's KPI of its idle standby energy, in kWh.
    BATTERY_STANDBY_KPI: ClassVar[str] = "Battery standby energy"
    #: The caption's energy KPIs over the run, in kWh, each with its label.
    GRID_KPIS: ClassVar[Tuple[Tuple[str, str], ...]] = (("Total energy from grid", "grid import"), ("Total energy to grid", "grid export"))
    #: The caption's rate KPIs, in %, each with its label.
    RATE_KPIS: ClassVar[Tuple[Tuple[str, str], ...]] = (
        ("Self-consumption rate of electricity", "self-consumption"),
        ("Self-sufficiency rate of electricity", "self-sufficiency"),
    )
    #: Comfort KPIs read on a Building node (§7.1).
    MIN_INDOOR_TEMP_KPI: ClassVar[str] = "Minimum building indoor air temperature reached"
    UNDERHEATING_DEGREE_HOURS_KPI: ClassVar[str] = "Degree-hours of building indoor air temperature more than 1.0 K below its heating set temperature"
    #: Canonical unit of every §7.1 metric id that can carry a plausibility range (§7.3).
    METRIC_UNITS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "seasonal_performance_factor": "-",
            "ambient_share_percent": "%",
            "generator_efficiency_percent": "%",
            "collector_efficiency_percent": "%",
            "battery_round_trip_percent": "%",
            "equivalent_full_cycles_per_a": "1/a",
            "pv_performance_ratio": "-",
            "specific_heat_to_rooms_kwh_per_m2_a": "kWh/(m²·a)",
            "internal_gains_wh_per_m2_d": "Wh/(m²·d)",
            "hot_water_per_person_kwh_per_a": "kWh/(person·a)",
            "cooler_eer": "-",
            "tank_hours_below_40_celsius": "h",
            "tank_hours_at_or_above_60_celsius": "h",
            "underheating_degree_hours": "K·h",
        }
    )
    #: Metrics whose plausibility ranges apply only to full-year runs (§7.1 no-extrapolation rule).
    ANNUAL_METRICS: ClassVar[FrozenSet[str]] = frozenset(
        {
            "equivalent_full_cycles_per_a",
            "specific_heat_to_rooms_kwh_per_m2_a",
            "hot_water_per_person_kwh_per_a",
            "tank_hours_below_40_celsius",
            "tank_hours_at_or_above_60_celsius",
            "underheating_degree_hours",
        }
    )

    @staticmethod
    def is_full_year(run_hours: float, seconds_per_timestep: float) -> bool:
        """Whether the simulated run covers a full year (within one step of 8,760 h; §7.1)."""
        return run_hours >= Metrics.HOURS_PER_YEAR - seconds_per_timestep / 3600.0

    @staticmethod
    def seasonal_performance_factor(node: DrawnNode) -> Optional[float]:
        """Return a heat pump's SPF (heat out / electricity in), or None if it does not take ambient heat."""
        heat_out, electricity, ambient, _, _ = Metrics.sums(node)
        return Metrics.ratio(heat_out, electricity) if ambient > 0 and electricity > 0 else None

    @staticmethod
    def ambient_share_percent(node: DrawnNode) -> Optional[float]:
        """Return a heat pump's ambient heat share (ambient in / heat out * 100), or None."""
        heat_out, electricity, ambient, _, _ = Metrics.sums(node)
        share = Metrics.ratio(ambient, heat_out) if ambient > 0 and electricity > 0 else None
        return None if share is None else share * 100.0

    @staticmethod
    def generator_efficiency_percent(node: DrawnNode) -> Optional[float]:
        """Return a non-HP generator's efficiency in % (None for trivially 100 % electric resistance)."""
        heat_out, electricity, ambient, _, other = Metrics.sums(node)
        if ambient > 0 and electricity > 0:
            return None
        eff = Metrics.ratio(heat_out, electricity + other)
        if eff is None or (other == 0 and eff * 100.0 >= Metrics.TRIVIAL_EFFICIENCY_PERCENT):
            return None
        return eff * 100.0

    @staticmethod
    def collector_efficiency_percent(node: DrawnNode) -> Optional[float]:
        """Return a solar collector's efficiency (heat out / solar in * 100), or None."""
        heat_out, _, _, solar, _ = Metrics.sums(node)
        eff = Metrics.ratio(heat_out, solar)
        return None if eff is None else eff * 100.0

    @staticmethod
    def battery_round_trip_percent(node: DrawnNode, inputs: Optional[SankeyInputs] = None) -> Optional[float]:
        """Return a battery's standby-free AC-to-AC round trip efficiency in %."""
        raw_charge = sum(f.value_kwh for f in node.flows_where(is_input=True, kind=FlowKind.LINK))
        standby = inputs.kpi_of_component(Metrics.BATTERY_STANDBY_KPI, node.name) or 0.0 if inputs is not None else 0.0
        charge = max(0.0, raw_charge - standby)
        discharge = -sum(f.value_kwh for f in node.flows_where(is_input=False, kind=FlowKind.LINK))
        stored = sum(f.value_kwh for f in node.flows if f.kind is FlowKind.STORAGE)
        rt = Metrics.ratio(discharge, charge + stored)
        return None if rt is None else rt * 100.0

    @staticmethod
    def cooler_eer(node: DrawnNode) -> Optional[float]:
        """Return a cooler's energy efficiency ratio (cooling removed / electricity in)."""
        _, electricity, _, _, _ = Metrics.sums(node)
        removed = sum(f.value_kwh for f in node.flows_where(is_input=True, kind=FlowKind.LINK, carrier=lt.EnergyBalanceCarrier.COOLING.value))
        return Metrics.ratio(removed, electricity)

    @staticmethod
    def pv_performance_ratio(node: DrawnNode, inputs: SankeyInputs) -> Optional[float]:
        """Return a PV array's performance ratio from its schema-7 ``electric_output_power`` state (§7.1, D20)."""
        state = inputs.state_for(node.name, lt.StatisticRole.ELECTRIC_OUTPUT_POWER.value)
        if state is None:
            return None
        return SankeyInputs.number(state.get("performance_ratio"))

    @staticmethod
    def specific_heat_to_rooms(node: DrawnNode, inputs: SankeyInputs) -> Optional[float]:
        """Return space-heating heat received by ``node`` divided by its conditioned floor area (over the run)."""
        area = inputs.kpi_of_component(Metrics.FLOOR_AREA_KPI, node.name)
        heat = sum(f.value_kwh for f in node.flows_where(is_input=True, kind=FlowKind.LINK, carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT.value))
        if not area or heat <= 0.0:
            return None
        return heat / area

    @staticmethod
    def internal_gains_wh_per_m2_d(node: DrawnNode, inputs: SankeyInputs) -> Optional[float]:
        """Return a household's internal heat gains to buildings in Wh/(m²·d) (§7.1)."""
        room_heat_out = -sum(
            f.value_kwh
            for f in node.flows_where(is_input=False, kind=FlowKind.LINK, carrier=lt.EnergyBalanceCarrier.ROOM_HEAT.value)
        )
        if room_heat_out <= 0.0 or inputs.run_hours <= 0.0:
            return None
        areas = inputs.kpi_per_building(Metrics.FLOOR_AREA_KPI)
        total_area = sum(areas.values())
        if total_area <= 0.0:
            return None
        run_days = inputs.run_hours / 24.0
        return room_heat_out / total_area / run_days * 1000.0

    @staticmethod
    def hot_water_per_person(node: DrawnNode, inputs: SankeyInputs) -> Optional[float]:
        """Return a hot-water tank's heat to the taps per person of the household over the run, in kWh, or None without either.

        The household counts with its size, not with the people at home on average: who is out draws hot water as well. The size is
        the most people at home at once. Example: 1,500 kWh in a household of two, 1.3 of them at home on average, are 750 kWh each.
        """
        taps_kwh = -sum(
            f.value_kwh
            for f in node.flows_where(is_input=False, kind=FlowKind.BOUNDARY, carrier=lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT.value)
        )
        occ_entries = inputs.states_of_role(lt.StatisticRole.OCCUPANTS.value)
        persons = sum(float(e.get("maximum_occupants") or 0.0) for _, _, e in occ_entries)
        if taps_kwh <= 0.0 or persons <= 0.0:
            return None
        return taps_kwh / persons

    @staticmethod
    def equivalent_full_cycles(node: DrawnNode, inputs: SankeyInputs) -> Optional[float]:
        """Return a battery's equivalent full cycles over the run from its schema-7 ``state_of_charge`` state."""
        state = inputs.state_for(node.name, lt.StatisticRole.STATE_OF_CHARGE.value)
        if state is None:
            return None
        return SankeyInputs.number(state.get("equivalent_full_cycles"))

    @staticmethod
    def tank_hours(node: DrawnNode, inputs: SankeyInputs) -> Tuple[Optional[float], Optional[float]]:
        """Return ``(hours_below_40_celsius, hours_at_or_above_60_celsius)`` from schema-7 ``storage_temperature``."""
        state = inputs.state_for(node.name, lt.StatisticRole.STORAGE_TEMPERATURE.value)
        if state is None:
            return None, None
        return (
            SankeyInputs.number(state.get("hours_below_40_celsius")),
            SankeyInputs.number(state.get("hours_at_or_above_60_celsius")),
        )

    @staticmethod
    def building_comfort(node: DrawnNode, inputs: SankeyInputs) -> Tuple[Optional[float], Optional[float]]:
        """Return ``(min_indoor_air_c, underheating_degree_hours)`` for a Building node."""
        min_temp = inputs.kpi_of_component(Metrics.MIN_INDOOR_TEMP_KPI, node.name)
        if min_temp is None:
            state = inputs.state_for(node.name, lt.StatisticRole.INDOOR_AIR_TEMPERATURE.value)
            min_temp = None if state is None else SankeyInputs.number(state.get("min_in_celsius"))
        underheating = inputs.kpi_of_component(Metrics.UNDERHEATING_DEGREE_HOURS_KPI, node.name)
        return min_temp, underheating

    @staticmethod
    def node_metric_values(graph: DrawnGraph, node: DrawnNode, inputs: SankeyInputs) -> Dict[str, float]:
        """Return every computed §7.1 metric id and numeric value for ``node`` (omitting unavailable inputs)."""
        role = graph.roles[node.name]
        values: Dict[str, float] = {}
        if role is Role.GENERATOR:
            for key, val in (
                ("seasonal_performance_factor", Metrics.seasonal_performance_factor(node)),
                ("ambient_share_percent", Metrics.ambient_share_percent(node)),
                ("generator_efficiency_percent", Metrics.generator_efficiency_percent(node)),
            ):
                if val is not None:
                    values[key] = val
        elif role is Role.SOLAR_COLLECTOR:
            val = Metrics.collector_efficiency_percent(node)
            if val is not None:
                values["collector_efficiency_percent"] = val
        elif role is Role.ELECTRIC_STORAGE:
            for key, val in (
                ("battery_round_trip_percent", Metrics.battery_round_trip_percent(node, inputs)),
                ("equivalent_full_cycles_per_a", Metrics.equivalent_full_cycles(node, inputs)),
            ):
                if val is not None:
                    values[key] = val
        elif role is Role.PV:
            val = Metrics.pv_performance_ratio(node, inputs)
            if val is not None:
                values["pv_performance_ratio"] = val
        elif role is Role.BUILDING:
            val = Metrics.specific_heat_to_rooms(node, inputs)
            if val is not None:
                values["specific_heat_to_rooms_kwh_per_m2_a"] = val
            _, underheating = Metrics.building_comfort(node, inputs)
            if underheating is not None:
                values["underheating_degree_hours"] = underheating
        elif role is Role.HOUSEHOLD:
            val = Metrics.internal_gains_wh_per_m2_d(node, inputs)
            if val is not None:
                values["internal_gains_wh_per_m2_d"] = val
        elif role is Role.HOT_WATER_TANK:
            val = Metrics.hot_water_per_person(node, inputs)
            if val is not None:
                values["hot_water_per_person_kwh_per_a"] = val
            h_below, h_above = Metrics.tank_hours(node, inputs)
            if h_below is not None:
                values["tank_hours_below_40_celsius"] = h_below
            if h_above is not None:
                values["tank_hours_at_or_above_60_celsius"] = h_above
        elif role is Role.COOLER:
            val = Metrics.cooler_eer(node)
            if val is not None:
                values["cooler_eer"] = val
        return values

    @staticmethod
    def evaluate_node(
        graph: DrawnGraph, node: DrawnNode, inputs: SankeyInputs, table: PlausibilityTable
    ) -> List[MetricFinding]:
        """Evaluate every applicable plausibility range on ``node`` (skipping annual ranges on sub-year runs)."""
        role = graph.roles[node.name]
        consumed = frozenset(f.carrier for f in node.flows_where(is_input=True) if f.carrier is not None)
        full_year = Metrics.is_full_year(inputs.run_hours, inputs.seconds_per_timestep)
        findings: List[MetricFinding] = []
        for metric_id, value in Metrics.node_metric_values(graph, node, inputs).items():
            if metric_id in Metrics.ANNUAL_METRICS and not full_year:
                continue
            range_entry = table.range_for(metric_id, role, consumed)
            if range_entry is None:
                continue
            findings.append(
                MetricFinding(
                    node_name=node.name,
                    metric=metric_id,
                    value=value,
                    unit=range_entry.unit,
                    range_entry=range_entry,
                    status=range_entry.judge(value),
                )
            )
        return findings

    @staticmethod
    def evaluate_graph(graph: DrawnGraph, inputs: SankeyInputs, table: PlausibilityTable) -> List[MetricFinding]:
        """Evaluate every node of ``graph`` against ``table`` in graph node order."""
        findings: List[MetricFinding] = []
        for node in graph.nodes:
            findings.extend(Metrics.evaluate_node(graph, node, inputs, table))
        return findings

    @staticmethod
    def format_kwh(value_kwh: float) -> str:
        """Return an energy for a label: MWh with one decimal from 10 MWh, whole kWh from 10 kWh, else one decimal.

        Thousands get separators and the sign is dropped. Example: 26,315.1 -> "26.3 MWh", 1,805.1 -> "1,805 kWh",
        -1.84 -> "1.8 kWh".
        """
        magnitude = abs(value_kwh)
        if magnitude >= Metrics.MWH_FROM_KWH:
            return f"{magnitude / 1000:,.1f} MWh"
        if magnitude >= 10:
            return f"{magnitude:,.0f} kWh"
        return f"{magnitude:,.1f} kWh"

    @staticmethod
    def ratio(numerator: float, denominator: float) -> Optional[float]:
        """Return numerator / denominator, or None when the denominator is not positive (the metric is left out)."""
        if denominator <= 0:
            return None
        return numerator / denominator

    @staticmethod
    def per_year(value: float, run_hours: float) -> float:
        """Return a run's value scaled to a year: value x 8,760 h / run hours (a week's 100 kWh -> 5,214 kWh/a).

        Raises:
            ValueError: If the run hours are not positive.
        """
        if run_hours <= 0:
            raise ValueError(f"a run must last a positive number of hours, not {run_hours}")
        return value * Metrics.HOURS_PER_YEAR / run_hours

    @staticmethod
    def sums(node: DrawnNode) -> Tuple[float, float, float, float, float]:
        """Return a node's heat out to drawn nodes, electricity in, ambient heat in, solar in and other non-heat input, in kWh."""
        carrier = lt.EnergyBalanceCarrier
        heat_out = -sum(f.value_kwh for f in node.flows_where(is_input=False, kind=FlowKind.LINK) if f.carrier in GraphBuilder.HEAT_CARRIERS)
        inputs = node.flows_where(is_input=True)
        electricity = sum(f.value_kwh for f in inputs if f.carrier == carrier.ELECTRICITY.value)
        ambient = sum(f.value_kwh for f in inputs if f.carrier == carrier.AMBIENT_HEAT.value)
        solar = sum(f.value_kwh for f in inputs if f.carrier == carrier.SOLAR.value)
        other = sum(
            f.value_kwh
            for f in inputs
            if f.carrier not in GraphBuilder.HEAT_CARRIERS
            and f.carrier not in (carrier.ELECTRICITY.value, carrier.AMBIENT_HEAT.value, carrier.SOLAR.value)
            and f.kind is not FlowKind.STORAGE
        )
        return heat_out, electricity, ambient, solar, other

    @staticmethod
    def node_lines(graph: DrawnGraph, node: DrawnNode, inputs: SankeyInputs) -> List[str]:
        """Return the metric lines under a node's title, by its role; empty when the role has none or inputs lack.

        Example: a heat pump with 14,644 kWh of heat out from 3,780 kWh of electricity and 11,864 kWh of ambient heat
        gives ["SPF 3.87 · ambient 81 %"].
        """
        role = graph.roles[node.name]
        if role is Role.PV:
            return Metrics.pv_lines(node, inputs)
        if role is Role.BUILDING:
            return Metrics.building_lines(node, inputs)
        if role is Role.ELECTRIC_STORAGE:
            line = Metrics.storage_line(node, inputs)
            return [line] if line else []
        line = {
            Role.GENERATOR: Metrics.generator_line,
            Role.SOLAR_COLLECTOR: Metrics.collector_line,
            Role.COOLER: Metrics.cooler_line,
        }.get(role, lambda _: None)(node)
        return [line] if line else []

    @staticmethod
    def pv_lines(node: DrawnNode, inputs: SankeyInputs) -> List[str]:
        """Return a PV's peak power and its specific yield per year, or nothing without a realized peak power."""
        peak_in_watt = inputs.peak_power_in_watt.get(node.name)
        if not peak_in_watt:
            return []
        produced = -sum(f.value_kwh for f in node.flows_where(is_input=False, kind=FlowKind.LINK))
        specific = Metrics.per_year(produced, inputs.run_hours) / (peak_in_watt / 1000)
        return [f"{peak_in_watt / 1000:.1f} kWp", f"{specific:,.0f} kWh/kWp·a"]

    @staticmethod
    def building_lines(node: DrawnNode, inputs: SankeyInputs) -> List[str]:
        """Return a building's space heating per conditioned floor area and year, or nothing without the floor area.

        The floor area is the one this Building component reports, so in a run with several buildings each node is
        divided by its own area.
        """
        area = inputs.kpi_of_component(Metrics.FLOOR_AREA_KPI, node.name)
        heat = sum(f.value_kwh for f in node.flows_where(is_input=True, kind=FlowKind.LINK, carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT.value))
        if not area or heat <= 0:
            return []
        return [f"heat to the rooms {Metrics.per_year(heat, inputs.run_hours) / area:.0f} kWh/(m²·a)"]

    @staticmethod
    def generator_line(node: DrawnNode) -> Optional[str]:
        """Return a heat pump's SPF and ambient share, or another generator's efficiency (none when trivially 100 %)."""
        heat_out, electricity, ambient, _, other = Metrics.sums(node)
        if ambient > 0 and electricity > 0:
            spf, share = Metrics.ratio(heat_out, electricity), Metrics.ratio(ambient, heat_out)
            return f"SPF {spf:.2f} · ambient {share * 100:.0f} %" if spf is not None and share is not None else None
        efficiency = Metrics.ratio(heat_out, electricity + other)
        if efficiency is None or (other == 0 and efficiency * 100 >= Metrics.TRIVIAL_EFFICIENCY_PERCENT):
            return None
        return f"efficiency {efficiency * 100:.1f} %"

    @staticmethod
    def collector_line(node: DrawnNode) -> Optional[str]:
        """Return a solar collector's efficiency: heat out over sunlight in."""
        heat_out, _, _, solar, _ = Metrics.sums(node)
        efficiency = Metrics.ratio(heat_out, solar)
        return f"collector efficiency {efficiency * 100:.0f} %" if efficiency is not None else None

    @staticmethod
    def storage_line(node: DrawnNode, inputs: Optional[SankeyInputs] = None) -> Optional[str]:
        """Return a battery's AC round trip without standby: discharge over charge less standby plus storage drawdown.

        Over a week a battery may give back more than it took; without the storage change the round trip could read
        194 %. Example: 16 kWh discharged from 8.3 kWh charged and 11 kWh drawn from storage is 83 %. When ``inputs``
        carries the battery's ``Battery standby energy`` KPI, standby is subtracted from ``charge`` so the Sankey
        caption matches the standby-free round trip reported by the KPIs and economics balance.
        """
        raw_charge = sum(f.value_kwh for f in node.flows_where(is_input=True, kind=FlowKind.LINK))
        standby = (
            inputs.kpi_of_component(Metrics.BATTERY_STANDBY_KPI, node.name) or 0.0
            if inputs is not None
            else 0.0
        )
        charge = max(0.0, raw_charge - standby)
        discharge = -sum(f.value_kwh for f in node.flows_where(is_input=False, kind=FlowKind.LINK))
        stored = sum(f.value_kwh for f in node.flows if f.kind is FlowKind.STORAGE)
        round_trip = Metrics.ratio(discharge, charge + stored)
        return f"round trip {round_trip * 100:.0f} %" if round_trip is not None else None

    @staticmethod
    def cooler_line(node: DrawnNode) -> Optional[str]:
        """Return a cooler's energy efficiency ratio: heat removed from the building over electricity in."""
        _, electricity, _, _, _ = Metrics.sums(node)
        removed = sum(f.value_kwh for f in node.flows_where(is_input=True, kind=FlowKind.LINK, carrier=lt.EnergyBalanceCarrier.COOLING.value))
        eer = Metrics.ratio(removed, electricity)
        return f"EER {eer:.1f}" if eer is not None else None

    @staticmethod
    def per_building(values: Mapping[str, float], formatted: Callable[[float], str]) -> str:
        """Return one KPI's values for the caption: the value alone for one building, else each with its building.

        Example: ``{"BUI1": 50.0}`` gives "50 kWh"; ``{"BUI1": 50.0, "BUI2": 999.0}`` gives "50 kWh (BUI1), 999 kWh
        (BUI2)". A rate cannot be added over buildings, and whether one building's meter already counts another's is
        not known here, so no value is summed.
        """
        if len(values) == 1:
            return formatted(next(iter(values.values())))
        return ", ".join(f"{formatted(value)} ({building})" for building, value in values.items())

    @staticmethod
    def results_line(graph: DrawnGraph, inputs: SankeyInputs) -> str:
        """Return the caption's line of key results: grid exchange, self-consumption and self-sufficiency, heat delivered.

        A KPI the run lacks is left out; when the result directory holds no ``all_kpis.json`` at all, the line says so
        instead of silently showing only the heat (a run with ``PLOT_SANKEY`` always writes the file; a directory
        redrawn from an older run may lack it). The heat to the rooms is the space-heating heat the buildings receive,
        the heat removed the cooling the buildings give off, both from the drawn flows. The KPIs are read per building
        (:meth:`SankeyInputs.kpi_per_building`); a run with several buildings names each building's value
        (:meth:`per_building`).
        """
        parts = [] if inputs.kpis is not None else ["grid exchange and self-consumption unavailable: the result directory has no all_kpis.json"]
        for name, label in Metrics.GRID_KPIS:
            values = inputs.kpi_per_building(name)
            if values:
                parts.append(f"{label} {Metrics.per_building(values, Metrics.format_kwh)}")
        for name, label in Metrics.RATE_KPIS:
            values = inputs.kpi_per_building(name)
            if values:
                parts.append(f"{label} {Metrics.per_building(values, lambda rate: f'{rate:.1f} %')}")
        heat = cooling = 0.0
        for node in graph.nodes:
            if graph.roles[node.name] is Role.BUILDING:
                heat += sum(f.value_kwh for f in node.flows_where(is_input=True, kind=FlowKind.LINK, carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT.value))
                cooling -= sum(f.value_kwh for f in node.flows_where(is_input=False, kind=FlowKind.LINK, carrier=lt.EnergyBalanceCarrier.COOLING.value))
        if heat > 0:
            parts.append(f"heat delivered to the rooms {Metrics.format_kwh(heat)}")
        if cooling > 0:
            parts.append(f"heat removed by cooling {Metrics.format_kwh(cooling)}")
        return "Run results: " + " · ".join(parts) + "." if parts else ""
