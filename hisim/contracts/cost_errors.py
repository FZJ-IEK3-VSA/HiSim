"""Error contracts for lifecycle cost data and engine failures."""


class CostDataError(ValueError):
    """Raised when cost data files are missing, malformed or unsourced.

    The one error type of the data layer, so callers can tell bad data from programming errors. A `ValueError`
    subclass. Data errors are fatal, since a run continuing with a missing price would publish a wrong number.
    """


class LifecycleCostEngineError(RuntimeError):
    """The lifecycle cost engine failed in a run that cannot finish without its answer.

    Raised only when the run asked for it (`SimulationParameters.require_lifecycle_costs`); a
    plain simulation logs the engine's failure and keeps every other result. The message names the
    engine's own error by type and text, because the caller shows it as the job's error message.
    """

    def __init__(self, cause: BaseException) -> None:
        """Wrap one engine error.

        Args:
            cause: What the engine raised.
        """
        super().__init__(f"the lifecycle cost engine failed: {type(cause).__name__}: {cause}")
