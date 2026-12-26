"""Error contract for missing, malformed, or unsourced lifecycle cost data."""


class CostDataError(ValueError):
    """Raised when cost data files are missing, malformed or unsourced.

    The one error type of the data layer, so callers can tell bad data from programming errors. A `ValueError`
    subclass. Data errors are fatal, since a run continuing with a missing price would publish a wrong number.
    """
