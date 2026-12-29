"""Tests for `hisim/contracts/metering.py`: the columns of a meter as energy, and the exchanges a component is billed from."""

from types import SimpleNamespace
from typing import Tuple

import pandas as pd
import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import MeteredExchange
from hisim.contracts.metering import BilledExchanges, MeterColumns
from hisim.loadtypes import EnergyBalanceCarrier, Units

pytestmark = pytest.mark.base

GRID = MeteredExchange(EnergyBalanceCarrier.ELECTRICITY, "FromGrid", "ToGrid")
OIL = MeteredExchange(EnergyBalanceCarrier.HEATING_OIL, "Oil")


def columns() -> MeterColumns:
    """Two steps of a quarter of an hour: a house and a garage meter, whose outputs are out of order in the table."""
    outputs = [
        SimpleNamespace(component_name="House", field_name="ToGrid", unit=Units.WATT),
        SimpleNamespace(component_name="Garage", field_name="FromGrid", unit=Units.WATT),
        SimpleNamespace(component_name="House", field_name="FromGrid", unit=Units.WATT),
        SimpleNamespace(component_name="House", field_name="Oil", unit=Units.WATT_HOUR),
    ]
    return MeterColumns(outputs, pd.DataFrame({0: [0.0, 400.0], 1: [8000.0, 8000.0], 2: [4000.0, 2000.0], 3: [500.0, 1500.0]}), 900)


def test_each_step_of_an_exchange_is_converted_by_the_unit_of_its_output() -> None:
    """4000 W and 2000 W over a quarter of an hour are 1 and 0.5 kWh, 400 W fed in 0.1 kWh; Wh are 1/1000 kWh and never sold."""
    bought_in_kwh, sold_in_kwh = columns().kilowatt_hours("House", GRID)
    assert bought_in_kwh.tolist() == pytest.approx([1.0, 0.5]) and sold_in_kwh.tolist() == pytest.approx([0.0, 0.1])
    bought_in_kwh, sold_in_kwh = columns().kilowatt_hours("House", OIL)
    assert bought_in_kwh.tolist() == pytest.approx([0.5, 1.5]) and sold_in_kwh.tolist() == [0.0, 0.0]


def test_an_output_is_looked_up_by_the_meter_and_its_name() -> None:
    """Two meters may publish an output of one name; what a meter does not publish is named, in the order import, export."""
    read = columns()
    assert read.output("House", "ToGrid").unit is Units.WATT
    assert read.missing_outputs("House", GRID) == () == read.missing_outputs("House", OIL)
    assert read.missing_outputs("Garage", GRID) == ("ToGrid",)
    assert read.missing_outputs("Cellar", GRID) == ("FromGrid", "ToGrid")
    assert read.describe_missing_output("Garage", GRID, "ToGrid") == (
        "Garage declares that it meters electricity on its output ToGrid, which it does not have."
    )


@pytest.mark.parametrize(
    ("relevance", "exchanges"),
    [(CostRelevance.METER, (GRID, OIL)), (CostRelevance.PRICED, (OIL,)), (CostRelevance.PRICED, ()), (CostRelevance.FREE_OF_COST, ())],
)
def test_a_component_is_billed_from_what_it_declares(relevance: CostRelevance, exchanges: Tuple[MeteredExchange, ...]) -> None:
    """A meter needs an exchange, a priced device may have one, and what costs nothing has none."""
    assert BilledExchanges.of(SimpleNamespace(component_name="House", metered_exchanges=exchanges), "Meter", relevance) == exchanges


def test_exchanges_that_were_refused_or_contradict_the_cost_role_are_not_billed() -> None:
    """The refusal is a `CostDataError`, which the cost engine reports with the component's name."""
    twice = SimpleNamespace(component_name="House", metered_exchanges=(GRID, GRID))
    refused = SimpleNamespace(component_name="House", metered_exchanges=(), metered_exchanges_error="two of one carrier")
    for component, relevance, reason in (
        (twice, CostRelevance.METER, "House declares two metered exchanges of one carrier"),
        (refused, CostRelevance.METER, "two of one carrier"),
        (SimpleNamespace(component_name="House", metered_exchanges=()), CostRelevance.METER, "The class Meter declares cost_relevance METER but no"),
        (SimpleNamespace(component_name="House", metered_exchanges=(OIL,)), CostRelevance.FREE_OF_COST, "FREE_OF_COST, yet it meters heating_oil"),
    ):
        with pytest.raises(CostDataError, match=reason):
            BilledExchanges.of(component, "Meter", relevance)


def test_a_cost_role_written_as_text_is_read_as_the_role() -> None:
    """Compared as text it would match no role, and the component would vanish from the costs; an unknown text is refused."""
    assert CostRelevance.declared_by(type("Meter", (), {"cost_relevance": "METER"})) is CostRelevance.METER
    assert CostRelevance.declared_by(object) is CostRelevance.UNDECLARED
    with pytest.raises(CostDataError, match="Meter .* declares cost_relevance 'meter', which is none of UNDECLARED, PRICED, FREE_OF_COST, METER"):
        CostRelevance.declared_by(type("Meter", (), {"cost_relevance": "meter"}))
