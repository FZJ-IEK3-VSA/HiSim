"""The four inputs of the Sankey figure, read from a finished result directory.

A result directory holds the ``overall`` view of the energy Sankey (``energy_sankeys/energy_sankey.json``), the
balance report (``balance_report.json``), the KPIs (``all_kpis.json``) and, for a run started from an
energy-system file, the realized configuration (``realized.energy_system.yaml``). The figure needs only a few
things of each; :class:`SankeyInputs` holds exactly those, typed, so the layout engine never reads a file.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import yaml

from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder


class SankeyInputError(ValueError):
    """A result directory lacks an input of the figure, or an input is not what the figure expects."""


@dataclass(frozen=True)
class ViewNode:
    """One node of the ``overall`` view: its name and its kind (``component``, ``meter``, ``loss``, ...)."""

    name: str
    kind: str


@dataclass(frozen=True)
class ViewLink:
    """One edge of the ``overall`` view: a flow over the run, in kWh, always positive.

    Attributes:
        source: The name of the node the energy leaves.
        target: The name of the node it enters.
        value_kwh: The energy over the run, in kWh.
        carrier: The carrier's value (``electricity``, ``space_heating_heat``, ...), None for a residual.
        kind: The edge kind (``transfer``, ``metered``, ``loss``, ``storage``, ``boundary``, ``residual``, ...).
        label: The port the edge comes from, for example ``Building.HeatReceivedInWatt``.
        source_label: The source output's port label, for a link into a receiver input; empty otherwise.
    """

    source: str
    target: str
    value_kwh: float
    carrier: Optional[str]
    kind: str
    label: str
    source_label: str = ""


@dataclass(frozen=True)
class SankeyInputs:
    """What the figure reads of one run: the overall view, the balance facts, the KPIs and a few configuration fields.

    Attributes:
        nodes: The nodes of the ``overall`` view, in the order the view lists them.
        links: The edges of the ``overall`` view, in the order the view lists them.
        class_of: The component class of every declared component and of every undeclared one, by name; a meter has
            no class and is missing.
        verdict_of: The balance verdict of every declared component (``closes``, ``does_not_close``, ...), by name.
        undeclared: The names of the components that declare no energy ports.
        verdict: The verdict of the whole balance.
        run_hours: The run's length, timesteps times seconds per step, in h.
        seconds_per_timestep: The step length of the run, in s.
        kpis: The KPIs of ``all_kpis.json``, read by their address (building, tag, name, source) through a
            :class:`KpiFinder`, never by their key; None when the run wrote no KPI file.
        peak_power_in_watt: The configured ``power_in_watt`` of every component whose realized configuration has
            one, by component name; the PV's peak power is read from it. Empty without a realized record.
        title: The run's name for the figure title (the energy system's name, else the directory's).
        statistics: The report's ``statistics``: ``loops`` by loop, ``states`` by component and output, and ``site`` with
            the coldest day. Empty for a report without them.
        realized_meta: The building code and the household of the realized configuration
            (:meth:`extract_realized_meta`). Empty without a realized record.
    """

    nodes: Tuple[ViewNode, ...]
    links: Tuple[ViewLink, ...]
    class_of: Mapping[str, str]
    verdict_of: Mapping[str, str]
    undeclared: Tuple[str, ...]
    verdict: str
    run_hours: float
    seconds_per_timestep: int
    kpis: Optional[KpiFinder] = None
    peak_power_in_watt: Mapping[str, float] = field(default_factory=dict)
    title: str = ""
    statistics: Mapping[str, Any] = field(default_factory=dict)
    realized_meta: Mapping[str, str] = field(default_factory=dict)

    #: The prefix the view gives an undeclared component's node.
    UNDECLARED_PREFIX: ClassVar[str] = "undeclared: "
    #: The configuration field that holds a generator's peak power; the PV's kWp is read from it.
    PEAK_POWER_FIELD: ClassVar[str] = "power_in_watt"
    #: Where the view file may lie in a result directory, tried in this order.
    VIEW_PATHS: ClassVar[Tuple[str, ...]] = ("energy_sankeys/energy_sankey.json", "energy_sankey.json")
    #: The file names of the other three inputs in a result directory.
    BALANCE_FILE: ClassVar[str] = "balance_report.json"
    KPI_FILE: ClassVar[str] = "all_kpis.json"
    REALIZED_FILE: ClassVar[str] = "realized.energy_system.yaml"

    @staticmethod
    def from_result_directory(directory: Path) -> "SankeyInputs":
        """Read the figure's inputs from a result directory (or a directory holding the four files flat).

        Example: ``SankeyInputs.from_result_directory(Path("results/household_heatpump_building_sizer"))``.

        Args:
            directory: The result directory of a finished run.

        Returns:
            The inputs; the KPIs are None and the peak powers empty when their files are missing.

        Raises:
            SankeyInputError: If the view or the balance report is missing.
            ValueError: If ``all_kpis.json`` is not a KPI collection a :class:`KpiFinder` can read by address.
        """
        view_path = next((directory / name for name in SankeyInputs.VIEW_PATHS if (directory / name).is_file()), None)
        balance_path = directory / SankeyInputs.BALANCE_FILE
        if view_path is None or not balance_path.is_file():
            raise SankeyInputError(f"{directory} holds no energy_sankey.json or no balance_report.json")
        view = json.loads(view_path.read_text(encoding="utf-8"))["overall"]
        balance = json.loads(balance_path.read_text(encoding="utf-8"))
        kpi_path = directory / SankeyInputs.KPI_FILE
        kpis = KpiFinder(json.loads(kpi_path.read_text(encoding="utf-8"))) if kpi_path.is_file() else None
        realized_path = directory / SankeyInputs.REALIZED_FILE
        realized = yaml.safe_load(realized_path.read_text(encoding="utf-8")) if realized_path.is_file() else {}
        nodes, links = SankeyInputs.parse_view(view)
        return SankeyInputs(
            nodes=nodes,
            links=links,
            class_of=SankeyInputs.classes_from_balance(balance),
            verdict_of={entry["component"]: entry["verdict"] for entry in balance.get("components", [])},
            undeclared=tuple(entry["component"] for entry in balance.get("undeclared", [])),
            verdict=str(balance.get("verdict", "")),
            run_hours=float(balance["timesteps"]) * float(balance["seconds_per_timestep"]) / 3600.0,
            seconds_per_timestep=int(balance["seconds_per_timestep"]),
            kpis=kpis,
            peak_power_in_watt=SankeyInputs.peak_powers(realized or {}),
            title=str((realized or {}).get("name") or directory.name),
            statistics=balance.get("statistics") or {},
            realized_meta=SankeyInputs.extract_realized_meta(realized or {}),
        )

    @staticmethod
    def parse_view(view: Mapping[str, Any]) -> Tuple[Tuple[ViewNode, ...], Tuple[ViewLink, ...]]:
        """Turn one view of ``energy_sankey.json`` into typed nodes and edges, the edges naming their nodes.

        Raises:
            SankeyInputError: If an edge names a node index the view does not have.
        """
        nodes = tuple(ViewNode(str(node["name"]), str(node["kind"])) for node in view["nodes"])
        links: List[ViewLink] = []
        for link in view["links"]:
            if not (0 <= link["source"] < len(nodes) and 0 <= link["target"] < len(nodes)):
                raise SankeyInputError(f"edge {link.get('label')!r} names a node index outside the view")
            links.append(
                ViewLink(
                    source=nodes[link["source"]].name,
                    target=nodes[link["target"]].name,
                    value_kwh=float(link["value_kwh"]),
                    carrier=link.get("carrier"),
                    kind=str(link["kind"]),
                    label=str(link["label"]),
                    source_label=str(link.get("source_label", "")),
                )
            )
        return nodes, tuple(links)

    @staticmethod
    def classes_from_balance(balance: Mapping[str, Any]) -> Dict[str, str]:
        """Return the class of every declared and undeclared component by its node name in the view.

        An undeclared component's node is named with the prefix "undeclared: ", so its class is filed under that
        name too.
        """
        classes = {entry["component"]: entry["class"] for entry in balance.get("components", [])}
        for entry in balance.get("undeclared", []):
            classes[SankeyInputs.UNDECLARED_PREFIX + entry["component"]] = entry["class"]
        return classes

    @staticmethod
    def peak_powers(realized: Mapping[str, Any]) -> Dict[str, float]:
        """Return the configured ``power_in_watt`` of every component of a realized record that has one, in W."""
        result: Dict[str, float] = {}
        for name, spec in (realized.get("components") or {}).items():
            config = (spec or {}).get("config") or {}
            value = config.get(SankeyInputs.PEAK_POWER_FIELD)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                result[str(name)] = float(value)
        return result

    @staticmethod
    def extract_realized_meta(realized: Mapping[str, Any]) -> Dict[str, str]:
        """Return the two facts of a realized record the data panel shows: the buildings' codes and the households.

        A building described by its elements names its TABULA code at the start of the description's source; one with
        another source has no code. Example:
        ``{"building_code": "DE.N.SFH.05.Gen.ReEx.001.002", "profile_name": "CHR01 Couple both at Work"}``. Several
        different ones are joined by commas; a fact no component states is missing.
        """
        codes: List[str] = []
        households: List[str] = []
        for spec in (realized.get("components") or {}).values():
            config = (spec or {}).get("config") or {}
            if "building_code" in config:
                source = str((config.get("description") or {}).get("source", "")).split(",", maxsplit=1)[0]
                described = source.removeprefix("TABULA ") if source.startswith("TABULA ") else ""
                codes.append(str(config["building_code"] or described))
            if config.get("data_acquisition_mode") == "USE_PREDEFINED_PROFILE":
                households.append(str(config.get("name_of_predefined_loadprofile") or ""))
            elif "household" in config:
                references = config["household"] if isinstance(config["household"], list) else [config["household"]]
                households.extend(str(reference["Name"]) for reference in references)
        found = {"building_code": codes, "profile_name": households}
        return {key: ", ".join(dict.fromkeys(filter(None, values))) for key, values in found.items() if any(values)}

    def state_for(self, node_name: str, role: str) -> Optional[Mapping[str, Any]]:
        """Return the first ``statistics.states[node_name]`` entry matching ``role``, or None."""
        comp_states = (self.statistics.get("states") or {}).get(node_name) or {}
        for entry in comp_states.values():
            if isinstance(entry, Mapping) and entry.get("role") == role:
                return entry
        return None

    def states_of_role(self, role: str) -> List[Tuple[str, str, Mapping[str, Any]]]:
        """Return all ``(component, output, entry)`` tuples in ``statistics.states`` matching ``role``."""
        found: List[Tuple[str, str, Mapping[str, Any]]] = []
        for comp_name, outputs in (self.statistics.get("states") or {}).items():
            for out_name, entry in (outputs or {}).items():
                if isinstance(entry, Mapping) and entry.get("role") == role:
                    found.append((str(comp_name), str(out_name), entry))
        return found

    def loop_stats(self) -> Mapping[str, Mapping[str, Any]]:
        """Return ``statistics.loops`` from the balance report (empty mapping when absent)."""
        loops = self.statistics.get("loops")
        return loops if isinstance(loops, Mapping) else {}

    @staticmethod
    def number(value: Any) -> Optional[float]:
        """Return a KPI value as a float, or None for a value that is no number: a string, None or a bool.

        A string value would break the caption's number format, so such a KPI counts as missing. Example: 70 -> 70.0,
        "n/a" -> None.
        """
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        return None

    def kpi_of_component(self, name: str, node_name: str) -> Optional[float]:
        """Return the KPI ``name`` that the component drawn as ``node_name`` reports, or None when the run has none.

        The KPI is found by its name and its source, the component it is reported for, so in a run with several
        buildings every Building node reads its own floor area. An undeclared component's node carries the prefix
        "undeclared: " (:attr:`UNDECLARED_PREFIX`), which is not part of the component's name. Example:
        ``kpi_of_component("Conditioned floor area", "Building")`` gives 150.0.

        Raises:
            ValueError: If several KPIs of that name are reported for that component (:meth:`KpiFinder.one`).
        """
        if self.kpis is None:
            return None
        component = node_name.removeprefix(self.UNDECLARED_PREFIX)
        if not self.kpis.addresses(name=name, source=component):
            return None
        return self.number(self.kpis.value(name=name, source=component))

    def kpi_per_building(self, name: str) -> Dict[str, float]:
        """Return the KPI ``name`` of every building of the run that has it, by building, in the KPI file's order.

        ``all_kpis.json`` holds one group of KPIs per building object (``BUI1``, ...), each with its own meters and its
        own derived rates; a building whose value is not a number is left out. Example: a run with two buildings gives
        ``{"BUI1": 1.0, "BUI2": 999.0}`` for "Total energy from grid".

        Raises:
            ValueError: If one building has several KPIs of that name (two electricity meters, say), naming them
                (:meth:`KpiFinder.one`), rather than letting one of them stand for the building.
        """
        if self.kpis is None:
            return {}
        result: Dict[str, float] = {}
        for building in dict.fromkeys(address.building for address in self.kpis.addresses(name=name)):
            value = self.number(self.kpis.value(building=building, name=name))
            if value is not None:
                result[building] = value
        return result
