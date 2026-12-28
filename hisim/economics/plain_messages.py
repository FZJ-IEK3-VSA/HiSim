"""Plain messages for the faults Pydantic finds in an input file of the economics."""

from __future__ import annotations

from typing import Any, ClassVar, Mapping


class PlainMessages:
    """Says what is wrong with a stated value in words that fit an input file, in place of Pydantic's own.

    Pydantic's texts speak of dictionaries and name the classes of the code; a reader of `problems.json` states objects.
    """

    #: Pydantic's error type -> what to say after the value; ``{gt}``, ``{ge}``, ``{lt}`` and ``{le}`` are its bounds.
    AFTER_THE_VALUE: ClassVar[Mapping[str, str]] = {
        "int_type": "is not a whole number.",
        "int_from_float": "is not a whole number.",
        "bool_type": "is not true or false.",
        "float_type": "is not a number.",
        "finite_number": "is not a finite number.",
        "string_type": "is not a string.",
        "list_type": "is not a list.",
        "tuple_type": "is not a list.",
        "model_type": "is not an object.",
        "dict_type": "is not an object.",
        "greater_than": "is not above {gt}.",
        "greater_than_equal": "is below the smallest accepted value {ge}.",
        "less_than": "is not below {lt}.",
        "less_than_equal": "is above the largest accepted value {le}.",
        "enum": "is not accepted here; state {expected}.",
    }
    #: Pydantic's error type -> what to say after the key.
    AFTER_THE_KEY: ClassVar[Mapping[str, str]] = {
        "missing": "is missing.",
        "extra_forbidden": "is not an accepted key here.",
        "invalid_key": "is not an accepted key here.",
    }

    @staticmethod
    def of(err: Mapping[str, Any]) -> str:
        """Return the message for one error: the text of the check that raised it, or one built from the value and Pydantic's error type.

        Example: ``2.5`` for a whole number gives ``"2.5 is not a whole number."``.

        Args:
            err: One entry of Pydantic's ``ValidationError.errors()``.
        """
        if err["type"] in PlainMessages.AFTER_THE_KEY:
            return f"{str(err['loc'][-1])!r} {PlainMessages.AFTER_THE_KEY[err['type']]}"
        if err["type"] == "float_type" and isinstance(err["input"], int) and not isinstance(err["input"], bool):
            return f"{err['input']!r} is too large a number."  # the one whole number Pydantic takes for no number
        if err["type"] in PlainMessages.AFTER_THE_VALUE:
            return f"{err['input']!r} {PlainMessages.AFTER_THE_VALUE[err['type']].format(**(err.get('ctx') or {}))}"
        if err["type"] == "value_error":
            return str(err["ctx"]["error"])  # without the "Value error, " Pydantic puts before the text of a check
        return str(err["msg"])
