"""A building's cost and emission entries after a run: the oracle of Rust's ``read_opex_and_capex_costs_from_results``
(bead 4fhq.37.9).

``KpiPreparation.read_opex_and_capex_costs_from_results`` ends ``KpiGenerator.create_kpi_collection``: it sums the
meters' cost, emission and energy entries out of the building's collection, computes the total energy
self-sufficiency, reads the totals back from the two cost tables ``opex_calculation`` and ``capex_calculation`` wrote
(``operational_costs_co2_footprint.csv``, ``investment_cost_co2_footprint.csv``; a missing file gives zeros) and adds
28 entries.

:func:`capture` runs a golden setup in Python with ``COMPUTE_KPIS`` -- and, unless told not to, ``COMPUTE_OPEX`` and
``COMPUTE_CAPEX`` -- and records, per building, the collection as the method found it, whether each table file
existed, the inputs the two table functions read (:mod:`tests.rust_references.opex_capex_tables`) and the entries the
method added. A Rust port rebuilds the tables from those inputs, reads them as the method reads the files and must add
the same entries.
"""

import copy
import dataclasses
import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessing.cost_and_emission_computation import opex_and_capex_cost_calculation as tables
from hisim.postprocessing.kpi_computation.kpi_preparation import KpiPreparation
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from tests.rust_references.general_kpis import finite
from tests.rust_references.opex_capex_tables import CAPEX_FILE, OPEX_FILE, TableReference, inputs_json, recorded


@dataclasses.dataclass(frozen=True)
class BuildingCosts:
    """One building's call of ``read_opex_and_capex_costs_from_results``: what it read and what it added."""

    #: The building label the collection is kept under.
    building: str
    #: The building's collection when the method began, ``[key, KpiEntry.to_dict()]`` in order.
    collection: List[Tuple[str, Dict[str, Any]]]
    #: The inputs of ``opex_calculation`` as :func:`opex_capex_tables.inputs_json` writes them, or ``None`` where
    #: ``operational_costs_co2_footprint.csv`` did not exist when the method read it.
    opex_inputs_json: Optional[str]
    #: The same for ``capex_calculation`` and ``investment_cost_co2_footprint.csv``.
    capex_inputs_json: Optional[str]
    #: The entries the method added, ``[key, KpiEntry.to_dict()]`` in the order it added them.
    added: List[Tuple[str, Dict[str, Any]]]


@dataclasses.dataclass(frozen=True)
class RunCosts:
    """Every building's cost and emission entries of one run."""

    #: ``simulation_parameters.multiple_buildings``.
    multiple_buildings: bool
    #: Every building, in the order the generator computed them.
    buildings: List[BuildingCosts]


def capture(setup: str, parameters: SimulationParameters, with_tables: bool = True) -> RunCosts:
    """Run a golden setup in Python with the KPIs (and, ``with_tables``, the two cost tables) and keep every building."""
    options = [PostProcessingOptions.COMPUTE_KPIS]
    if with_tables:
        options += [PostProcessingOptions.COMPUTE_OPEX, PostProcessingOptions.COMPUTE_CAPEX]
    else:
        parameters.post_processing_options = [
            option
            for option in parameters.post_processing_options
            if option not in (PostProcessingOptions.COMPUTE_OPEX, PostProcessingOptions.COMPUTE_CAPEX)
        ]
    for option in options:
        if option not in parameters.post_processing_options:
            parameters.post_processing_options.append(option)
    store: Dict[str, TableReference] = {}
    buildings: List[BuildingCosts] = []
    opex_calculation, capex_calculation = tables.opex_calculation, tables.capex_calculation
    read_costs = KpiPreparation.read_opex_and_capex_costs_from_results

    def reading_costs(generator: Any, building_object: str) -> None:
        collection = generator.kpi_collection_dict_unsorted[building_object]
        before = copy.deepcopy(list(collection.items()))
        directory = Path(generator.simulation_parameters.result_directory)
        present = {name: (directory / name).exists() for name in (OPEX_FILE, CAPEX_FILE)}
        read_costs(generator, building_object)
        known = {key for key, _ in before}
        buildings.append(
            BuildingCosts(
                building=building_object,
                collection=before,
                opex_inputs_json=inputs_json(store["get_cost_opex"]) if present[OPEX_FILE] else None,
                capex_inputs_json=inputs_json(store["capital_cost_data"]) if present[CAPEX_FILE] else None,
                added=[(key, copy.deepcopy(entry)) for key, entry in collection.items() if key not in known],
            )
        )

    tables.opex_calculation = recorded(opex_calculation, OPEX_FILE, "get_cost_opex", store)  # type: ignore[assignment]
    tables.capex_calculation = recorded(capex_calculation, CAPEX_FILE, "capital_cost_data", store)  # type: ignore[assignment]
    KpiPreparation.read_opex_and_capex_costs_from_results = reading_costs  # type: ignore[method-assign,assignment]
    try:
        results = Path(tempfile.mkdtemp(prefix=f"cost_kpis_{setup}_"))
        with CalculationScope.open(label=setup, run_directory=str(results)):
            parameters.result_directory = str(results)
            built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
            built.simulator.run_all_timesteps()
    finally:
        tables.opex_calculation, tables.capex_calculation = opex_calculation, capex_calculation  # type: ignore[assignment]
        KpiPreparation.read_opex_and_capex_costs_from_results = read_costs  # type: ignore[method-assign]
    return RunCosts(multiple_buildings=bool(parameters.multiple_buildings), buildings=buildings)


def collection_json(reference: BuildingCosts) -> str:
    """The collection the method began with, as the Rust port reads it, a NaN written as ``null``."""
    return json.dumps(finite([[key, entry] for key, entry in reference.collection]), allow_nan=False)
