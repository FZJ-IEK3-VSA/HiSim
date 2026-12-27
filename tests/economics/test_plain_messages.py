"""The messages a reader of `problems.json` gets for a wrong value, in place of Pydantic's own."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import PydanticCustomError

from hisim.economics.plain_messages import PlainMessages

pytestmark = pytest.mark.base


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


@pytest.mark.parametrize(
    ("stated", "message"),
    [
        ({"whole": 2.5}, "2.5 is not a whole number."),
        ({"whole": "2"}, "'2' is not a whole number."),
        ({"whole": 0}, "0 is below the smallest accepted value 1."),
        ({"number": True}, "True is not a number."),
        ({"number": float("nan")}, "nan is not a finite number."),
        ({"number": 0.0}, "0.0 is not above 0.0."),
        ({"number": 3.0}, "3.0 is above the largest accepted value 2.0."),
        ({"text": 1}, "1 is not a string."),
        ({"rows": 1}, "1 is not a list."),
        ({"block": 1}, "1 is not an object."),
        ({"table": 1}, "1 is not an object."),
        ({"other": 1}, "'other' is not an accepted key here."),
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


def test_the_text_of_a_check_of_our_own_stays() -> None:
    """A check that states its own message keeps it, also under a type name Pydantic uses itself."""
    own = PydanticCustomError("missing", "{msg}", {"msg": "a quote states its stage."})
    error = ValidationError.from_exception_data("Sample", [{"type": own, "loc": ("stage",), "input": {}}])
    assert [PlainMessages.of(err) for err in error.errors()] == ["a quote states its stage."]
