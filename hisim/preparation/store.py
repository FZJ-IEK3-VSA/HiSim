"""The prepared results of one calculation, by prepared key, and which keys each configuration's step got."""

from typing import Any, Dict, Tuple

from hisim.preparation.step import PreparedKind, PreparedResult


class SeriesNotPreparedError(LookupError):
    """Raised when a component or a contribution looks up a result the phase did not prepare for it.

    Nothing is computed as a fallback: a component whose configuration never passed the phase fails here, naming
    itself and the kind, instead of loading its series on its own.
    """


class PreparedSeriesStore:
    """Holds the results of one calculation, by prepared key, and remembers which keys each configuration's step got.

    The executor creates one per calculation and hands it to the sizing and to the simulator; a simulator built without
    one creates its own. The simulator hands it to every component it adds, and a component reads only its own results
    in ``i_prepare_simulation``::

        series = self.prepared_series.result_for(self.component_name, PreparedKind.HOUSEHOLD_RUN_SERIES)

    A configuration is named by its component name, ``config.component_id.key``. Two configurations whose requests are
    equal share one result: it is filed once, under its key, and both are assigned that key.
    """

    def __init__(self) -> None:
        """Creates an empty store."""
        self._results: Dict[str, Any] = {}
        self._requests: Dict[str, Any] = {}
        self._keys: Dict[Tuple[str, PreparedKind], Tuple[str, ...]] = {}

    def holds(self, key: str) -> bool:
        """Return whether a result is filed under the key."""
        return key in self._results

    def file(self, key: str, result: Any, request: Any) -> None:
        """File a result and the request it answers under their key; a component later keeps a reference to the result.

        Args:
            key: the result's prepared key (:meth:`hisim.preparation.step.PreparationStep.key_of`).
            result: the result.
            request: the request the producer answered with it, for the manifest of ``hisim energy-system prepare``.
        """
        self._results[key] = result
        self._requests[key] = request

    def request_of(self, key: str) -> Any:
        """Return the request whose result is filed under the key.

        Raises:
            KeyError: if no result is filed under the key.
        """
        return self._requests[key]

    def assign(self, configuration_name: str, kind: PreparedKind, keys: Tuple[str, ...]) -> None:
        """Record which results a configuration's step of a kind got, in the order of its requests.

        Args:
            configuration_name: the configuration's component name.
            kind: the step's kind.
            keys: the keys of its requests' results, each filed already.

        Raises:
            KeyError: if a key has no result filed under it.
        """
        unfiled = [key for key in keys if key not in self._results]
        if unfiled:
            raise KeyError(f"{configuration_name} is assigned the {kind.name} keys {unfiled}, which hold no result.")
        self._keys[(configuration_name, kind)] = keys

    def is_prepared(self, configuration_name: str, kind: PreparedKind) -> bool:
        """Return whether the configuration's step of the kind was prepared, by this calculation's phase."""
        return (configuration_name, kind) in self._keys

    def prepared_results_for(self, configuration_name: str, kind: PreparedKind) -> Tuple[PreparedResult, ...]:
        """Return a configuration's results of a kind with their keys, in the order of its requests.

        Example: an occupancy of two households has two ``LPG_HOUSEHOLD_RESULT`` results; its run-series step gets
        both, with their keys, as ``upstream``.

        Args:
            configuration_name: the configuration's component name.
            kind: the kind.

        Returns:
            One prepared result per request.

        Raises:
            SeriesNotPreparedError: if the phase did not prepare that kind for that configuration.
        """
        keys = self._keys.get((configuration_name, kind))
        if keys is None:
            raise SeriesNotPreparedError(
                f"{configuration_name} has no prepared {kind.name}: its configuration did not pass the preparation phase. "
                "An energy-system run and Simulator.run_all_timesteps prepare every configuration; a Python setup that "
                "reads a prepared result before the run calls Simulator.prepare_series([...]) first, and a test that "
                "prepares a component on its own runs the phase for it."
            )
        return tuple(PreparedResult(key=key, result=self._results[key]) for key in keys)

    def results_for(self, configuration_name: str, kind: PreparedKind) -> Tuple[Any, ...]:
        """Return a configuration's results of a kind, in the order of its requests.

        Raises:
            SeriesNotPreparedError: if the phase did not prepare that kind for that configuration.
        """
        return tuple(prepared.result for prepared in self.prepared_results_for(configuration_name, kind))

    def result_for(self, configuration_name: str, kind: PreparedKind) -> Any:
        """Return the one result of a kind a configuration's step got, for a step with exactly one request.

        Raises:
            SeriesNotPreparedError: if the phase did not prepare that kind for that configuration.
            ValueError: if the step got more than one result or none.
        """
        results = self.results_for(configuration_name, kind)
        if len(results) != 1:
            raise ValueError(f"{configuration_name} has {len(results)} prepared {kind.name} results, not one.")
        return results[0]
