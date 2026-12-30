"""The messages a reader of `problems.json` gets for a wrong value, in place of Pydantic's own."""

from __future__ import annotations

import enum
from typing import Any, Dict, List

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hisim.economics.plain_messages import PlainMessages

pytestmark = pytest.mark.base


class Colour(enum.Enum):
    """A fixed vocabulary."""

    RED = "red"
    BLUE = "blue"


class Inner(BaseModel):
    """A nested block."""

    name: str = "x"


class Sample(BaseModel):
    """One field per kind of check."""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    whole: int = Field(default=1, ge=1)
    number: float = Field(default=1.0, gt=0.0, le=2.0)
    text: str = "x"
    rows: List[str] = []
    block: Inner = Inner()
    table: Dict[str, float] = {}
    colour: Colour = Field(default=Colour.RED, strict=False)

    @field_validator("text")
    @classmethod
    def _refuse_blank(cls, value: str) -> str:
        """A check with a text of its own."""
        if not value.strip():
            raise ValueError("a quote names where it comes from.")
        return value


@pytest.mark.parametrize(
    ("stated", "message"),
    [
        pytest.param({"whole": 2.5}, "2.5 is not a whole number.", id="fraction"),
        pytest.param({"whole": 0}, "0 is below the smallest accepted value 1.", id="below an inclusive bound"),
        pytest.param({"number": True}, "True is not a number.", id="boolean"),
        pytest.param({"number": float("nan")}, "nan is not a finite number.", id="nan"),
        pytest.param({"number": 10**400}, f"{10**400} is too large a number.", id="whole number too large for a float"),
        pytest.param({"number": 0.0}, "0.0 is not above 0.0.", id="on an exclusive lower bound"),
        pytest.param({"number": 3.0}, "3.0 is above the largest accepted value 2.0.", id="above an inclusive bound"),
        pytest.param({"text": 1}, "1 is not a string.", id="number for a text"),
        pytest.param({"text": " "}, "a quote names where it comes from.", id="text of a check of our own"),
        pytest.param({"rows": 1}, "1 is not a list.", id="number for a list"),
        pytest.param({"block": 1}, "1 is not an object.", id="number for a block"),
        pytest.param({"table": 1}, "1 is not an object.", id="number for a table"),
        pytest.param({"colour": "green"}, "'green' is not accepted here; state 'red' or 'blue'.", id="outside a vocabulary"),
        pytest.param({"other": 1}, "'other' is not an accepted key here.", id="unknown key"),
        pytest.param({1: 1}, "'1' is not an accepted key here.", id="key that is no text"),
    ],
)
def test_a_wrong_value_is_named_with_what_it_is_not(stated: Dict[str, Any], message: str) -> None:
    """No text of Pydantic and no class name reaches the reader."""
    with pytest.raises(ValidationError) as caught:
        Sample.model_validate(stated)
    assert [PlainMessages.of(err) for err in caught.value.errors()] == [message]


def test_a_missing_key_is_named() -> None:
    """The message names the key and not only the block."""

    class Needed(BaseModel):
        """A block with one mandatory key."""

        amount: float

    with pytest.raises(ValidationError) as caught:
        Needed.model_validate({})
    assert [PlainMessages.of(err) for err in caught.value.errors()] == ["'amount' is missing."]


def test_shown_and_of_handle_integers_beyond_python_string_limit() -> None:
    """An integer with more than 4300 digits formats into a message instead of raising ValueError."""
    huge = 10**5000
    assert PlainMessages.shown(2.5) == "2.5"
    assert PlainMessages.shown(huge) == f"an integer of {huge.bit_length()} bits"
    assert PlainMessages.shown({"x": huge}) == "a dict with an oversized integer"
    for stated, expected in (
        ({"number": huge}, f"an integer of {huge.bit_length()} bits is too large a number."),
        ({"whole": -huge}, f"an integer of {huge.bit_length()} bits is below the smallest accepted value 1."),
        ({huge: 1}, "'<unprintable int object>' is not an accepted key here."),
    ):
        with pytest.raises(ValidationError) as caught:
            Sample.model_validate(stated)
        assert [PlainMessages.of(err) for err in caught.value.errors()] == [expected]
