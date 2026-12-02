"""The opex and capex tables of a run: the oracle of Rust's ``opex_calculation`` and ``capex_calculation`` (bead 4fhq.37.5).

``hisim/postprocessing/cost_and_emission_computation/opex_and_capex_cost_calculation.py`` asks every component for
its operational and capital costs, rounds them, groups them per building into the all-components, without-heat-pump
and only-heat-pump totals, puts the meters' rows after the totals, returns the table as a list of rows and writes it
as ``operational_costs_co2_footprint.csv`` and ``investment_cost_co2_footprint.csv``; ``kpi_preparation`` reads the
totals back from those files.

:func:`capture` runs a golden setup in Python with ``COMPUTE_OPEX`` and ``COMPUTE_CAPEX`` and records, at the two
calls the post-processor makes, what the functions read of every component -- its runtime name, building label, the
role its class plays in the tables (``heat_pump``, ``meter`` or ``other``, Python's ``isinstance`` tests) and the
cost data class the component answered -- beside the rows the functions return and the CSV text they write. A Rust
port is given exactly those inputs and must give exactly those rows and that text.
"""

import dataclasses
import json
import math
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from hisim.calculation_scope import CalculationScope
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.electricity_meter import ElectricityMeter
from hisim.components.fuel_meter import FuelMeter
from hisim.components.gas_meter import GasMeter
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.simple_heat_source import SimpleHeatSource
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessing.cost_and_emission_computation import opex_and_capex_cost_calculation as tables
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from tests.rust_references.kpis import cost_entry

#: The file names the two functions write into the result directory.
OPEX_FILE = "operational_costs_co2_footprint.csv"
CAPEX_FILE = "investment_cost_co2_footprint.csv"


def role_of(component: Any) -> str:
    """The role a component's class plays in the tables, as the two functions' ``isinstance`` tests decide it."""
    if isinstance(component, (MoreAdvancedHeatPumpHPLib, SimpleHeatSource)):
        return "heat_pump"
    if isinstance(component, (ElectricityMeter, GasMeter, FuelMeter, L2GenericEnergyManagementSystem)):
        return "meter"
    return "other"


def cell(value: Any) -> Any:
    """A table cell as JSON: a string, a number, or ``None`` for a missing value (a NaN included)."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


@dataclasses.dataclass(frozen=True)
class CostedComponent:
    """One component as the table functions read it, and the cost data class it answered."""

    #: ``component.component_name``.
    component_name: str
    #: ``component.component_id.building_label``.
    building_label: str
    #: :func:`role_of`.
    role: str
    #: :func:`tests.rust_references.kpis.cost_entry` of the answer, or ``None`` where the call raised.
    costs: Optional[Dict[str, Any]]


@dataclasses.dataclass(frozen=True)
class TableReference:
    """One call of ``opex_calculation`` or ``capex_calculation``: what it read and what it gave."""

    #: ``simulation_parameters.multiple_buildings``.
    multiple_buildings: bool
    #: ``building_objects_in_district_list``, in the order the post-processor passed it.
    buildings: List[str]
    #: Every component in the simulator's order, with the costs the function asked it for.
    components: List[CostedComponent]
    #: The returned table, headline first, every row as JSON cells; an empty row is ``[]``.
    rows: List[List[Any]]
    #: The CSV text the function wrote.
    csv: str


@dataclasses.dataclass(frozen=True)
class RunTables:
    """Both tables of one run."""

    opex: TableReference
    capex: TableReference


def recorded(function: Callable[..., Any], file_name: str, method_name: str, store: Dict[str, TableReference]) -> Callable[..., Any]:
    """``function`` with every component's ``method_name`` answer recorded, and its rows and CSV kept in ``store``."""

    def wrapper(**arguments: Any) -> Any:
        answers: Dict[int, Optional[Dict[str, Any]]] = {}
        originals = []
        for wrapped in arguments["components"]:
            component = wrapped.my_component
            original = getattr(component, method_name)
            originals.append((component, original))

            def answering(*args: Any, _original: Any = original, _key: int = id(component), **kwargs: Any) -> Any:
                answer = _original(*args, **kwargs)
                answers[_key] = cost_entry(answer)
                return answer

            setattr(component, method_name, answering)
        try:
            rows = function(**arguments)
        finally:
            for component, _ in originals:
                delattr(component, method_name)
        parameters = arguments["simulation_parameters"]
        store[method_name] = TableReference(
            multiple_buildings=bool(parameters.multiple_buildings),
            buildings=list(arguments["building_objects_in_district_list"]),
            components=[
                CostedComponent(
                    component_name=component.component_name,
                    building_label=component.component_id.building_label,
                    role=role_of(component),
                    costs=answers.get(id(component)),
                )
                for component, _ in originals
            ],
            rows=[[cell(value) for value in row] for row in rows],
            csv=(Path(parameters.result_directory) / file_name).read_text(encoding="utf8"),
        )
        return rows

    return wrapper


def capture(setup: str, parameters: SimulationParameters) -> RunTables:
    """Run a golden setup in Python with the opex and capex tables switched on, and keep both calls."""
    store: Dict[str, TableReference] = {}
    for option in (PostProcessingOptions.COMPUTE_OPEX, PostProcessingOptions.COMPUTE_CAPEX):
        if option not in parameters.post_processing_options:
            parameters.post_processing_options.append(option)
    opex_calculation, capex_calculation = tables.opex_calculation, tables.capex_calculation
    tables.opex_calculation = recorded(opex_calculation, OPEX_FILE, "get_cost_opex", store)  # type: ignore[assignment]
    tables.capex_calculation = recorded(capex_calculation, CAPEX_FILE, "capital_cost_data", store)  # type: ignore[assignment]
    try:
        results = Path(tempfile.mkdtemp(prefix=f"tables_{setup}_"))
        with CalculationScope.open(label=setup, run_directory=str(results)):
            parameters.result_directory = str(results)
            built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
            built.simulator.run_all_timesteps()
    finally:
        tables.opex_calculation, tables.capex_calculation = opex_calculation, capex_calculation  # type: ignore[assignment]
    return RunTables(opex=store["get_cost_opex"], capex=store["capital_cost_data"])


def inputs_json(reference: TableReference) -> str:
    """The inputs of one call as the Rust port reads them."""
    return json.dumps(
        {
            "multiple_buildings": reference.multiple_buildings,
            "buildings": reference.buildings,
            "components": [dataclasses.asdict(component) for component in reference.components],
        },
        allow_nan=False,
    )
