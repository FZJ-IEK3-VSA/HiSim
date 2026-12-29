"""Tests for `MeteredExchange`: what a meter may declare, what it is billed as, and how a component's exchanges are read."""

from types import SimpleNamespace

import pytest

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.energy_ports import EnergyPort, MeteredExchange
from hisim.loadtypes import EnergyBalanceCarrier

pytestmark = pytest.mark.base


def test_the_name_of_a_carrier_is_stored_as_its_member() -> None:
    """Later code compares with the member, so a name left as text would lose the peaks of an electricity bill."""
    exchange = MeteredExchange("natural_gas", "Bought", billing_carrier="LPG")  # type: ignore[arg-type]
    assert exchange.carrier is EnergyBalanceCarrier.NATURAL_GAS
    assert exchange.billing_carrier is EnergyCarrier.LPG
    with pytest.raises(ValueError, match="'steam' is not a valid EnergyBalanceCarrier"):
        MeteredExchange("steam", "Bought")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="'town_gas' is not a valid EnergyCarrier"):
        MeteredExchange(EnergyBalanceCarrier.NATURAL_GAS, "Bought", billing_carrier="town_gas")  # type: ignore[arg-type]


def test_every_metered_carrier_has_a_usual_purchase() -> None:
    """Without a billing carrier the bill uses the price of the carrier itself; gas may state that it is bought as LPG."""
    assert {carrier: MeteredExchange(carrier, "Bought").pricing_carrier for carrier in EnergyPort.METERED_CARRIERS} == {
        EnergyBalanceCarrier.ELECTRICITY: EnergyCarrier.ELECTRICITY,
        EnergyBalanceCarrier.NATURAL_GAS: EnergyCarrier.NATURAL_GAS,
        EnergyBalanceCarrier.HYDROGEN: EnergyCarrier.HYDROGEN,
        EnergyBalanceCarrier.HEATING_OIL: EnergyCarrier.HEATING_OIL,
        EnergyBalanceCarrier.PELLETS: EnergyCarrier.PELLETS,
        EnergyBalanceCarrier.WOOD_CHIPS: EnergyCarrier.WOOD_CHIPS,
        EnergyBalanceCarrier.DIESEL: EnergyCarrier.DIESEL,
        EnergyBalanceCarrier.DISTRICT_HEAT: EnergyCarrier.DISTRICT_HEATING,
    }
    from_a_tank = MeteredExchange(EnergyBalanceCarrier.NATURAL_GAS, "Bought", billing_carrier=EnergyCarrier.LPG)
    assert from_a_tank.pricing_carrier is EnergyCarrier.LPG


@pytest.mark.parametrize(
    ("carrier", "billing_carrier", "purchases"),
    [
        (EnergyBalanceCarrier.NATURAL_GAS, EnergyCarrier.ELECTRICITY, "NATURAL_GAS or LPG"),
        (EnergyBalanceCarrier.HYDROGEN, EnergyCarrier.LPG, "HYDROGEN"),
        (EnergyBalanceCarrier.ELECTRICITY, EnergyCarrier.ELECTRICITY_FEED_IN, "ELECTRICITY"),  # a sale, no purchase
    ],
)
def test_a_carrier_is_not_billed_as_another(carrier: EnergyBalanceCarrier, billing_carrier: EnergyCarrier, purchases: str) -> None:
    """The kilowatt hours of one carrier at the price of another would be a wrong bill without a sign of it."""
    with pytest.raises(ValueError, match=f"{carrier.value} cannot be billed as {billing_carrier.value}, only as {purchases}\\."):
        MeteredExchange(carrier, "Bought", billing_carrier=billing_carrier)


def test_the_exchanges_are_read_from_a_component_or_its_record_one_per_carrier() -> None:
    """A carrier or an output declared twice would be counted and billed twice."""
    grid = MeteredExchange(EnergyBalanceCarrier.ELECTRICITY, "FromGrid", "ToGrid")
    gas = MeteredExchange(EnergyBalanceCarrier.NATURAL_GAS, "GasFromGrid")
    assert MeteredExchange.declared_by(SimpleNamespace(component_name="Record", metered_exchanges=(grid, gas))) == (grid, gas)
    assert MeteredExchange.declared_by(SimpleNamespace(component_name="Meter", metered_exchanges=lambda: [grid])) == (grid,)
    second_grid = MeteredExchange(EnergyBalanceCarrier.ELECTRICITY, "FromGarageGrid")
    with pytest.raises(ValueError, match="Meter declares two metered exchanges of one carrier"):
        MeteredExchange.declared_by(SimpleNamespace(component_name="Meter", metered_exchanges=(grid, second_grid)))
    same_output = MeteredExchange(EnergyBalanceCarrier.NATURAL_GAS, "GasFromGrid", "ToGrid")
    with pytest.raises(ValueError, match=r"Meter names an output in two metered exchanges \(FromGrid, ToGrid, GasFromGrid, ToGrid\)"):
        MeteredExchange.declared_by(SimpleNamespace(component_name="Meter", metered_exchanges=(grid, same_output)))
