"""The manifest of a preparation: per configuration and kind, the prepared keys and the cache files that hold them.

``hisim energy-system prepare --out DIR`` writes it as ``DIR/prepared_series.json`` (``roadmap/preparation_phase_spec.md``
§4.8). It lists only the results a producer files in the cache (:attr:`hisim.preparation.step.PreparationStep.filed_request_types`):
for a household these are its minute-profile entries, one per calcspec in list order (D11). The run series and a shipped
profile are held in memory and are not listed. Example of one line::

    {"configuration": "UTSPConnector", "kind": "lpg_household_result",
     "entries": [{"key": "3f2a...", "cache_file": "/cache/lpg_household_result_3f2a....cache"}]}

Its readers: the cluster, which prepares once and then starts many jobs on a warm cache; CI, which warms the cache
before the test jobs start; and the Rust engine, which cannot compute a key itself, because a key holds a fingerprint of
Python code, and so reads the files the manifest names.
"""

import json
import os
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Sequence, Tuple

from hisim.caching.client import CacheClient
from hisim.preparation.step import PreparationStep, PreparedKind
from hisim.preparation.store import PreparedSeriesStore


class PreparationManifestError(LookupError):
    """Raised when a result the producer files in the cache is in no cache directory after the phase."""


@dataclass(frozen=True)
class ManifestEntry:
    """One filed result: its prepared key and the cache file that holds it."""

    #: The digest the result is filed under (:meth:`hisim.preparation.step.PreparationStep.key_of`).
    key: str
    #: The absolute path of the cache file.
    cache_file: str


@dataclass(frozen=True)
class ManifestLine:
    """The filed results of one configuration's step of one kind, in the order of its requests."""

    #: The configuration's component name, ``config.component_id.key``, as the store names it.
    configuration: str
    #: The step's kind.
    kind: PreparedKind
    #: One entry per filed request.
    entries: Tuple[ManifestEntry, ...]


@dataclass(frozen=True)
class PreparationManifest:
    """The filed results of one preparation, one line per configuration and kind, in file order and declaration order."""

    #: The name of the file :meth:`write` writes.
    FILE_NAME: ClassVar[str] = "prepared_series.json"

    lines: Tuple[ManifestLine, ...]

    @classmethod
    def of(cls, configurations: Sequence[Any], store: PreparedSeriesStore, simulation_parameters: Any) -> "PreparationManifest":
        """Collect the filed results of a preparation from its store.

        Example: a file with one occupancy of two computed households gives one line, of kind ``lpg_household_result``,
        with two entries; its run series give no line. A configuration whose results are all held in memory gives none.

        Args:
            configurations: the prepared configurations, in the order of the file's entries.
            store: the store the phase filled.
            simulation_parameters: the run's ``SimulationParameters``, for its cache directories.

        Returns:
            The manifest.

        Raises:
            SeriesNotPreparedError: if a configuration's step was not prepared in the store.
            PreparationManifestError: if a filed result is in no cache directory (:meth:`cache_file_of`).
        """
        lines: List[ManifestLine] = []
        for configuration in configurations:
            name = configuration.component_id.key
            for step in PreparationStep.steps_of(type(configuration)):
                if not step.filed_request_types:
                    continue
                requests = [(prepared.key, store.request_of(prepared.key)) for prepared in store.prepared_results_for(name, step.kind)]
                entries = tuple(
                    ManifestEntry(key=key, cache_file=cls.cache_file_of(step, request, simulation_parameters))
                    for key, request in requests
                    if step.files(request)
                )
                if entries:
                    lines.append(ManifestLine(configuration=name, kind=step.kind, entries=entries))
        return cls(lines=tuple(lines))

    @staticmethod
    def cache_file_of(step: PreparationStep, request: Any, simulation_parameters: Any) -> str:
        """Return the cache file that holds a filed request's result, from the run's cache directories in their order.

        Example: for the LPG step and the calcspec of CHR01 it is the entry :meth:`hisim.lpg.store.LpgProfileStore.entry_of`
        finds, ``<cache>/lpg_household_result_<key>.cache``.

        Args:
            step: the step whose producer filed the result.
            request: the request.
            simulation_parameters: the run's ``SimulationParameters``, for its cache directories.

        Returns:
            The absolute path of the cache file.

        Raises:
            PreparationManifestError: if no cache directory holds the result, which the producer should have filed.
        """
        entry = CacheClient.from_environment().lookup_producer(step.cache_key_of(request), simulation_parameters.cache_locations())
        if not entry.exists:
            raise PreparationManifestError(
                f"The {step.kind.name} result of {request!r} is in no cache directory, although its producer files it; "
                f"the entry would be {entry.path}."
            )
        return os.path.abspath(entry.path)

    def as_json(self) -> List[Dict[str, Any]]:
        """Return the manifest as the JSON document :meth:`write` writes: one object per line."""
        return [
            {
                "configuration": line.configuration,
                "kind": line.kind.value,
                "entries": [{"key": entry.key, "cache_file": entry.cache_file} for entry in line.entries],
            }
            for line in self.lines
        ]

    def write(self, directory: str) -> str:
        """Write the manifest into a directory as :attr:`FILE_NAME`.

        Args:
            directory: the directory, the calculation's run directory (``--out``).

        Returns:
            The path of the file.
        """
        path = os.path.join(directory, self.FILE_NAME)
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(self.as_json(), stream, indent=2)
            stream.write("\n")
        return path
