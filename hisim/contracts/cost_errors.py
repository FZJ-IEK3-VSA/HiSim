"""Error contracts for lifecycle cost data and engine failures."""

import enum


class CostDataError(ValueError):
    """Raised when cost data files are missing, malformed or unsourced.

    The one error type of the data layer, so callers can tell bad data from programming errors. A `ValueError`
    subclass. Data errors are fatal, since a run continuing with a missing price would publish a wrong number.
    """


class LifecycleCostStep(enum.Enum):
    """The two steps that lead from a finished run to its lifecycle costs, by the name a message gives them."""

    INPUT = "collecting the input of the lifecycle cost engine"
    ENGINE = "the lifecycle cost engine"


class LifecycleCostEngineError(RuntimeError):
    """The lifecycle costs failed in a run that cannot finish without them.

    Raised only when the run asked for it (`SimulationParameters.require_lifecycle_costs`); a
    plain simulation logs the failure and keeps every other result. The message names the step that failed and
    its own error by type and text, because the caller shows it as the job's error message.
    """

    def __init__(self, cause: BaseException, step: LifecycleCostStep = LifecycleCostStep.ENGINE) -> None:
        """Wrap one error.

        Args:
            cause: What the step raised.
            step: The step that failed.
        """
        super().__init__(f"{step.value} failed: {type(cause).__name__}: {cause}")
