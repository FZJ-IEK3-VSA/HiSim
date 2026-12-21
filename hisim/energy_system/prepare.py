"""``hisim energy-system prepare``: run only the preparation phase of an energy-system file and list what it filed.

The command loads, expands and binds the file, builds its configurations, runs the preparation phase and stops
(``roadmap/preparation_phase_spec.md`` §4.8). Nothing is sized, no simulator is built and no result directory is
claimed. It writes into the cache directories only and, with ``--out DIR``, the manifest
``DIR/prepared_series.json`` (:class:`hisim.preparation.manifest.PreparationManifest`).

Example: ``hisim energy-system prepare energy_systems/household_oil_building_sizer.energy_system.yaml
simulation_parameters/one_day_15min_plain.simulation.yaml --out manifest`` computes the household's LoadProfileGenerator
profile once, so a following run of the file reads it from the cache and computes nothing.
"""

from pathlib import Path
from typing import Any, Optional

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.configure import BuiltEntries, ConfigurationOutcome
from hisim.energy_system.errors import EnergySystemCatalogueError
from hisim.energy_system.executor import EnergySystemExecutor, SimulationParametersReader
from hisim.energy_system.path_resolver import PathResolver
from hisim.preparation.manifest import PreparationManifest
from hisim.preparation.store import PreparedSeriesStore


def prepare_energy_system(energy_system_path: Any, simulation_parameters_path: Any, out_directory: Optional[str] = None) -> PreparationManifest:
    """Runs the preparation phase of one energy-system file over one simulation period, as one calculation.

    Every configuration is built from its preset or constructor and the file's overrides; an entry that cannot be built
    is refused at once, since nothing records it for the rules a run applies afterwards.

    Args:
        energy_system_path: Path of the ``*.energy_system.yaml`` file.
        simulation_parameters_path: Path of the ``*.simulation.yaml`` or ``*.simulation.json`` file; its period and
            resolution decide the requests, its cache directories where the results are filed.
        out_directory: The calculation's run directory, which receives the manifest; no manifest is written when
            ``None``.

    Returns:
        The manifest of the filed results.

    Raises:
        EnergySystemError: For a condition of the error catalogue met before the phase, and ``EF-4L`` listing every
            failed request of the first kind that failed.
        StrayWriteError: When the preparation wrote outside the cache directories and the run directory.
    """
    with CalculationScope.open(label=f"prepare {energy_system_path}", run_directory=out_directory):
        parameters = SimulationParametersReader.read(Path(simulation_parameters_path))
        executor = EnergySystemExecutor.for_file(Path(energy_system_path), parameters, simulation_parameters_path=simulation_parameters_path)
        expanded, _, imports = executor.expand()
        store = PreparedSeriesStore()
        try:
            bindings = validate_classes(expanded, file=str(energy_system_path), source_map=imports.source_map)
            built = BuiltEntries.of(expanded, bindings, PathResolver.default(), frozenset())
            ConfigurationOutcome.prepare(list(built.configs), list(built.names), parameters, store)
        except EnergySystemCatalogueError as error:
            # A refusal of a component the expansion of imports produced names where it came from, as in a run.
            imports.source_map.annotate(error)
            raise
        manifest = PreparationManifest.of(built.configs, store, parameters)
        if out_directory is not None:
            manifest.write(out_directory)
        return manifest
