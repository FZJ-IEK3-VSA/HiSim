"""Tests for what the tariff contract types of `hisim/contracts/tariffs.py` refuse when they are built.

A contract that states no price for its supply kind, or prices of another length or unit, would run and publish wrong
prices without a sign of it; the constructors are the one place that stops it.
"""

import pytest

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.tariffs import (
    CapacityCharge,
    CapacityChargeKind,
    FeedIn,
    FeedInKind,
    ResolvedTariff,
    SupplyKind,
    TariffContract,
    TariffSupply,
    TimeOfUseBand,
    synthetic_test_resolved_tariff,
)
from hisim.contracts.uncertainty import UncertainValue

pytestmark = pytest.mark.base


def make_contract(supply: TariffSupply) -> TariffContract:
    """A contract with the given supply and nothing else."""
    return TariffContract(
        id="TEST_CHECKS",
        carrier=EnergyCarrier.ELECTRICITY,
        country="DE",
        region=None,
        valid_from_year=2024,
        supply=supply,
        standing_charge_in_euro_per_year=UncertainValue.exact(0.0),
    )


class TestASupplyStatesThePriceSourceOfItsKind:
    """TIME_OF_USE has bands and no other kind has; DYNAMIC names a spot series."""

    def test_time_of_use_without_bands_is_refused(self) -> None:
        """No band means no price for any kWh."""
        with pytest.raises(CostDataError, match="TIME_OF_USE supply with 0 bands"):
            TariffSupply(kind=SupplyKind.TIME_OF_USE)

    def test_a_flat_supply_with_bands_is_refused(self) -> None:
        """The bands would be ignored and every hour priced alike."""
        with pytest.raises(CostDataError, match="FLAT supply with 1 bands"):
            TariffSupply(kind=SupplyKind.FLAT, bands=[TimeOfUseBand("day", UncertainValue.exact(0.3))])

    def test_dynamic_without_a_spot_series_is_refused(self) -> None:
        """The test profile must not stand in for a series the contract does not name."""
        with pytest.raises(CostDataError, match="DYNAMIC supply needs a spot_series"):
            TariffSupply(kind=SupplyKind.DYNAMIC)


class TestKindsAndIntervals:
    """A kind given as plain text becomes the enum member, and a billing interval lasts some time."""

    def test_plain_text_kinds_become_enum_members(self) -> None:
        """A market-linked feed-in rate given as text is held fixed for no year, as the member is."""
        assert TariffSupply(kind="FLAT").kind is SupplyKind.FLAT  # type: ignore[arg-type]
        assert CapacityCharge(kind="ANNUAL_PEAK").kind is CapacityChargeKind.ANNUAL_PEAK  # type: ignore[arg-type]
        feed_in = FeedIn(kind="MARKET_LINKED")  # type: ignore[arg-type]
        assert feed_in.kind is FeedInKind.MARKET_LINKED
        assert feed_in.fixed_period_in_years == 0

    def test_an_unknown_kind_is_refused(self) -> None:
        """A misspelt kind names no member."""
        with pytest.raises(ValueError, match="MARKET_LINK"):
            FeedIn(kind="MARKET_LINK")  # type: ignore[arg-type]

    @pytest.mark.parametrize("minutes", (0, -15))
    def test_a_billing_interval_that_is_not_positive_is_refused(self, minutes: int) -> None:
        """Every timestep divides 0 and -15 minutes, so the check against the timestep lets them pass."""
        with pytest.raises(CostDataError, match="positive billing interval"):
            CapacityCharge(kind=CapacityChargeKind.ANNUAL_PEAK, billing_interval_in_minutes=minutes)


class TestAResolvedTariffCarriesOneYearOfHourlyPrices:
    """The spot prices fit the supply kind and are 8760 or 8784 values in EUR/kWh."""

    def test_the_synthetic_tariff_passes(self) -> None:
        """The shared test tariff is DYNAMIC and has a common year of prices."""
        prices = synthetic_test_resolved_tariff().hourly_spot_prices_in_euro_per_kwh
        assert prices is not None and len(prices) == 8760

    def test_prices_belong_to_dynamic_supply_and_to_no_other(self) -> None:
        """A DYNAMIC contract without prices and a FLAT one with some are refused."""
        with pytest.raises(CostDataError, match="comes with hourly spot prices"):
            ResolvedTariff(make_contract(TariffSupply(kind=SupplyKind.DYNAMIC, spot_series="custom")))
        with pytest.raises(CostDataError, match="comes with hourly spot prices"):
            ResolvedTariff(make_contract(TariffSupply(kind=SupplyKind.FLAT)), (0.1,) * 8760)

    @pytest.mark.parametrize("values", (0, 1, 8759, 35040))
    def test_another_number_of_prices_is_refused(self, values: int) -> None:
        """An empty, a cut and a 15-minute series would be read at the wrong hours."""
        with pytest.raises(CostDataError, match=f"{values} spot prices, but one year of hourly prices has 8760 or 8784"):
            ResolvedTariff(make_contract(TariffSupply(kind=SupplyKind.DYNAMIC, spot_series="custom")), (0.1,) * values)

    @pytest.mark.parametrize("price", (80.0, float("nan")))
    def test_a_price_in_euro_per_megawatt_hour_or_no_number_is_refused(self, price: float) -> None:
        """80 EUR/MWh read as EUR/kWh would make every kWh a thousand times too dear."""
        prices = (0.1,) * 8759 + (price,)
        with pytest.raises(CostDataError, match="EUR/MWh"):
            ResolvedTariff(make_contract(TariffSupply(kind=SupplyKind.DYNAMIC, spot_series="custom")), prices)
