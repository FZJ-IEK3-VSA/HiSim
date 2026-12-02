"""A building's general KPIs after a run: the oracle of Rust's port of ``kpi_preparation``'s general part (bead 4fhq.37.4).

``KpiGenerator.create_kpi_collection`` adds a building's general entries to a collection that already holds every
component's entries: it filters the result columns by their postprocessing flags, sums consumption, production and the
battery's flows, computes the ratios, self-consumption, injection, self-sufficiency, the grid exchange the electricity
meter reported, the relative demand from the grid and the two HTW Berlin rates, and then reads the cost tables
(``read_opex_and_capex_costs_from_results``, bead 4fhq.37.9, not part of this oracle).

:func:`capture` runs a golden setup in Python with ``COMPUTE_KPIS`` and records, per building, what that part reads --
the run's outputs with their flags and building labels, the results frame, the step length and the collection as it
stood when the building's turn began -- and the entries it added before the cost tables are read, in their order.
"""

import copy
import dataclasses
import json
import math
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessing.kpi_computation.compute_kpis import KpiGenerator
from hisim.postprocessing.kpi_computation.kpi_preparation import KpiPreparation
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from tests.rust_references.kpis import output_entry


@dataclasses.dataclass(frozen=True)
class BuildingReference:
    """One building's general part of one run: what it read and what it added."""

    #: The building label the collection is kept under.
    building: str
    #: The collection's entries for the building when its turn began, ``[key, KpiEntry.to_dict()]`` in order.
    prior: List[Tuple[str, Dict[str, Any]]]
    #: The entries the general part added, ``[key, KpiEntry.to_dict()]`` in the order it added them.
    added: List[Tuple[str, Dict[str, Any]]]


@dataclasses.dataclass(frozen=True)
class RunReference:
    """A run's outputs and results in the form the Rust port reads them, and every building's general part."""

    #: ``all_outputs`` as JSON text of ``output_entry``s, each with its ``building_label``.
    outputs_json: str
    #: The results frame as one column-major float64 block.
    columns: bytes
    #: The number of steps.
    timesteps: int
    #: ``simulation_parameters.seconds_per_timestep``.
    seconds_per_timestep: int
    #: Every building, in the order the generator computed them.
    buildings: List[BuildingReference]


def labelled_output_entry(output: Any) -> Dict[str, Any]:
    """:func:`tests.rust_references.kpis.output_entry` with the output's ``building_label``."""
    return {**output_entry(output), "building_label": output.building_label}


def capture(setup: str, parameters: SimulationParameters) -> RunReference:
    """Run a golden setup in Python with the KPIs switched on, and keep every building's general part."""
    if PostProcessingOptions.COMPUTE_KPIS not in parameters.post_processing_options:
        parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_KPIS)
    buildings: List[BuildingReference] = []
    frame: Dict[str, Any] = {}
    create, read_costs = KpiGenerator.create_kpi_collection, KpiPreparation.read_opex_and_capex_costs_from_results
    started: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}

    def creating(generator: Any, building_objects_in_district: str) -> None:
        if not frame:
            results = np.asfortranarray(generator.results.to_numpy(dtype=np.float64))
            frame.update(
                outputs_json=json.dumps([labelled_output_entry(output) for output in generator.all_outputs]),
                columns=results.tobytes(order="F"),
                timesteps=results.shape[0],
                seconds_per_timestep=generator.simulation_parameters.seconds_per_timestep,
            )
        collection = generator.kpi_collection_dict_unsorted.setdefault(building_objects_in_district, {})
        started[building_objects_in_district] = copy.deepcopy(list(collection.items()))
        create(generator, building_objects_in_district)

    def reading_costs(generator: Any, building_object: str) -> None:
        prior = started.pop(building_object)
        known = {key for key, _ in prior}
        collection = generator.kpi_collection_dict_unsorted[building_object]
        added = [(key, copy.deepcopy(entry)) for key, entry in collection.items() if key not in known]
        buildings.append(BuildingReference(building=building_object, prior=prior, added=added))
        read_costs(generator, building_object)

    KpiGenerator.create_kpi_collection = creating  # type: ignore[method-assign,assignment]
    KpiPreparation.read_opex_and_capex_costs_from_results = reading_costs  # type: ignore[method-assign,assignment]
    try:
        results_directory = Path(tempfile.mkdtemp(prefix=f"general_kpis_{setup}_"))
        with CalculationScope.open(label=setup, run_directory=str(results_directory)):
            parameters.result_directory = str(results_directory)
            built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
            built.simulator.run_all_timesteps()
    finally:
        KpiGenerator.create_kpi_collection = create  # type: ignore[method-assign]
        KpiPreparation.read_opex_and_capex_costs_from_results = read_costs  # type: ignore[method-assign]
    return RunReference(buildings=buildings, **frame)


def finite(value: Any) -> Any:
    """``value`` with every NaN and infinity below it written as ``None``, as strict JSON and the Rust port write them."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite(item) for item in value]
    return value


def prior_json(reference: BuildingReference) -> str:
    """The collection a building's turn began with, as the Rust port reads it."""
    return json.dumps(finite([[key, entry] for key, entry in reference.prior]), allow_nan=False)
