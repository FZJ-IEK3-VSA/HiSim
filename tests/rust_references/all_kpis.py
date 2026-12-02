"""A run's ``all_kpis.json``: the oracle of Rust's ``KpiGenerator`` and ``write_kpis_to_json_file`` (bead 4fhq.37.6).

``KpiGenerator`` (``hisim/postprocessing/kpi_computation/compute_kpis.py``) keys every component's KPI entries by its
building (``KpiPreparation.get_all_component_kpis``, ``keyed_component_entries``), runs each building's general part
and its cost part (``create_kpi_collection``), sorts every building's collection by tag, and the post-processor writes
the sorted collection with ``json.dump(..., indent=5)`` (``PostProcessor.write_kpis_to_json_file``). That file is what
the goldens compare.

:func:`capture` runs a golden setup in Python with the options the goldens use and records what the generator read --
every component's building label and the entries ``component_kpi_entries`` gave, in the simulator's order; the run's
outputs and results; the buildings; the inputs of the two cost tables whose files existed -- beside the text of
``all_kpis.json``.
"""

import dataclasses
import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessing.cost_and_emission_computation import opex_and_capex_cost_calculation as tables
from hisim.postprocessing.kpi_computation.compute_kpis import KpiGenerator
from hisim.postprocessing.kpi_computation.kpi_address import ALL_KPIS_FILE_NAME
from hisim.postprocessing.kpi_computation.kpi_preparation import KpiPreparation
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from tests.rust_references.general_kpis import finite, labelled_output_entry
from tests.rust_references.opex_capex_tables import CAPEX_FILE, OPEX_FILE, TableReference, inputs_json, recorded

#: The options the goldens run with (``golden_config.json``).
GOLDEN_OPTIONS = [
    PostProcessingOptions.COMPUTE_OPEX,
    PostProcessingOptions.COMPUTE_CAPEX,
    PostProcessingOptions.COMPUTE_KPIS,
    PostProcessingOptions.WRITE_KPIS_TO_JSON,
]


@dataclasses.dataclass(frozen=True)
class RunKpis:
    """What ``KpiGenerator`` read of one run, and the ``all_kpis.json`` it led to."""

    #: Every component in the simulator's order: ``{"building_label": ..., "entries": [KpiEntry.to_dict(), ...]}``,
    #: as JSON text, a NaN written as ``null``.
    components_json: str
    #: ``all_outputs`` as JSON text of labelled output entries.
    outputs_json: str
    #: The results frame as one column-major float64 block.
    columns: bytes
    #: The number of steps.
    timesteps: int
    #: ``simulation_parameters.seconds_per_timestep``.
    seconds_per_timestep: int
    #: ``building_objects_in_district_list``, as JSON text.
    buildings_json: str
    #: ``simulation_parameters.multiple_buildings``.
    multiple_buildings: bool
    #: The inputs of ``opex_calculation`` where ``operational_costs_co2_footprint.csv`` existed, else ``None``.
    opex_inputs_json: Optional[str]
    #: The same for ``capex_calculation`` and ``investment_cost_co2_footprint.csv``.
    capex_inputs_json: Optional[str]
    #: The text of ``all_kpis.json`` as Python wrote it.
    all_kpis_text: str


def capture(setup: str, parameters: SimulationParameters) -> RunKpis:
    """Run a golden setup in Python with the goldens' options and keep what the KPI generator read and wrote."""
    for option in GOLDEN_OPTIONS:
        if option not in parameters.post_processing_options:
            parameters.post_processing_options.append(option)
    store: Dict[str, TableReference] = {}
    read: Dict[str, Any] = {}
    get_all, post_init = KpiPreparation.get_all_component_kpis, KpiGenerator.__post_init__
    opex_calculation, capex_calculation = tables.opex_calculation, tables.capex_calculation

    def recording(original: Any, record: Dict[str, Any]) -> Any:
        def answering(*args: Any, **kwargs: Any) -> Any:
            entries = original(*args, **kwargs)
            record["entries"] = [entry.to_dict() for entry in entries]
            return entries

        return answering

    def getting_all(preparation: Any, wrapped_components: List[Any]) -> None:
        components: List[Dict[str, Any]] = []
        originals = []
        for wrapped in wrapped_components:
            component = wrapped.my_component
            record: Dict[str, Any] = {"building_label": component.component_id.building_label, "entries": []}
            components.append(record)
            component.component_kpi_entries = recording(component.component_kpi_entries, record)
            originals.append(component)
        try:
            get_all(preparation, wrapped_components)
        finally:
            for component in originals:
                del component.component_kpi_entries
        read["components_json"] = json.dumps(finite(components), allow_nan=False)

    def initialising(generator: Any) -> None:
        results = np.asfortranarray(generator.post_processing_data_transfer.results.to_numpy(dtype=np.float64))
        parameters_of_run = generator.post_processing_data_transfer.simulation_parameters
        directory = Path(parameters_of_run.result_directory)
        read.update(
            outputs_json=json.dumps(
                [labelled_output_entry(output) for output in generator.post_processing_data_transfer.all_outputs]
            ),
            columns=results.tobytes(order="F"),
            timesteps=results.shape[0],
            seconds_per_timestep=parameters_of_run.seconds_per_timestep,
            buildings_json=json.dumps(list(generator.building_objects_in_district_list)),
            multiple_buildings=bool(parameters_of_run.multiple_buildings),
            opex_inputs_json=inputs_json(store["get_cost_opex"]) if (directory / OPEX_FILE).exists() else None,
            capex_inputs_json=inputs_json(store["capital_cost_data"]) if (directory / CAPEX_FILE).exists() else None,
        )
        post_init(generator)

    KpiPreparation.get_all_component_kpis = getting_all  # type: ignore[method-assign,assignment]
    KpiGenerator.__post_init__ = initialising  # type: ignore[method-assign,assignment]
    tables.opex_calculation = recorded(opex_calculation, OPEX_FILE, "get_cost_opex", store)  # type: ignore[assignment]
    tables.capex_calculation = recorded(capex_calculation, CAPEX_FILE, "capital_cost_data", store)  # type: ignore[assignment]
    try:
        results_directory = Path(tempfile.mkdtemp(prefix=f"all_kpis_{setup}_"))
        with CalculationScope.open(label=setup, run_directory=str(results_directory)):
            parameters.result_directory = str(results_directory)
            built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
            built.simulator.run_all_timesteps()
            text = (Path(parameters.result_directory) / ALL_KPIS_FILE_NAME).read_text(encoding="utf-8")
    finally:
        KpiPreparation.get_all_component_kpis = get_all  # type: ignore[method-assign]
        KpiGenerator.__post_init__ = post_init  # type: ignore[method-assign]
        tables.opex_calculation, tables.capex_calculation = opex_calculation, capex_calculation  # type: ignore[assignment]
    return RunKpis(all_kpis_text=text, **read)
