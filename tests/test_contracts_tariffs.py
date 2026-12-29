"""Tests for what the tariff contract types of `hisim/contracts/tariffs.py` refuse when they are built.

A contract that states no price for its supply kind, or prices of another length or unit, would run and publish wrong
prices without a sign of it; the constructors are the one place that stops it.
"""

import dataclasses

import pytest

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass
from hisim.contracts.tariffs import (
    CapacityCharge,
    CapacityChargeKind,
    ControllabilityDiscount,
    ControllabilityKind,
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
from hisim.economics.sources import Authorship, EvidenceStatement

pytestmark = pytest.mark.base


def make_contract(supply: TariffSupply) -> TariffContract:
    """A contract with the given supply and nothing else, the one shared with the tests of the price provider.

    The standing charge is zero: it is an annual amount and belongs to no price per kWh, so a bill under the contract
    is exactly the sum of its marginal prices.
    """
    return TariffContract(
        id="TEST_CONTRACT",
        carrier=EnergyCarrier.ELECTRICITY,
        country="DE",
        region=None,
        valid_from_year=2024,
        supply=supply,
        standing_charge_in_euro_per_year=UncertainValue.exact(0.0),
        source_ids=("inline:contract of the tests",),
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

    @pytest.mark.parametrize("mask", ({"hours": [24]}, {"hours": [-1]}, {"hours": []}, {"weekdays": [7]}, {"weekdays": []}))
    def test_a_band_of_hours_or_days_that_do_not_exist_is_refused(self, mask: dict) -> None:
        """Such a mask never matches, and its hours would be priced by another band."""
        with pytest.raises(CostDataError, match="must be some of 0 to"):
            TimeOfUseBand("night", UncertainValue.exact(0.2), **mask)

    def test_two_bands_of_one_name_are_refused(self) -> None:
        """The meter reports the energy by the band's name, so both bands would bill the same kWh."""
        bands = [TimeOfUseBand("day", UncertainValue.exact(0.3), hours=[12]), TimeOfUseBand("day", UncertainValue.exact(0.2))]
        with pytest.raises(CostDataError, match="need different names"):
            TariffSupply(kind=SupplyKind.TIME_OF_USE, bands=bands)

    def test_an_hour_of_the_week_without_a_band_is_refused(self) -> None:
        """Bands for all hours of the working days leave Saturday open; a band for everything else closes the gap."""
        working_days = TimeOfUseBand("work", UncertainValue.exact(0.3), weekdays=[0, 1, 2, 3, 4])
        with pytest.raises(CostDataError, match=r"weekday 5 \(0 = Monday\), hour 0"):
            TariffSupply(kind=SupplyKind.TIME_OF_USE, bands=[working_days])
        TariffSupply(kind=SupplyKind.TIME_OF_USE, bands=[working_days, TimeOfUseBand("rest", UncertainValue.exact(0.2))])

    def test_a_built_supply_keeps_its_bands(self) -> None:
        """Neither the caller's list nor an assignment takes the bands away after the check."""
        bands = [TimeOfUseBand("all", UncertainValue.exact(0.3))]
        supply = TariffSupply(kind=SupplyKind.TIME_OF_USE, bands=bands)
        bands.clear()
        assert [band.name for band in supply.bands] == ["all"]
        with pytest.raises(dataclasses.FrozenInstanceError):
            supply.bands = []  # type: ignore[misc]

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
        contract = make_contract(TariffSupply(kind=SupplyKind.FLAT))
        assert dataclasses.replace(contract, carrier="LPG").carrier is EnergyCarrier.LPG  # type: ignore[arg-type]
        assert feed_in.fixed_period_in_years == 0

    def test_a_capacity_charge_on_another_carrier_than_electricity_is_refused(self) -> None:
        """Only electricity is billed by its peaks, so the charge of a gas contract would come to nothing on every bill."""
        contract = make_contract(TariffSupply(kind=SupplyKind.FLAT))
        charge = CapacityCharge(kind=CapacityChargeKind.ANNUAL_PEAK)
        assert dataclasses.replace(contract, capacity_charge=charge).capacity_charge is charge
        with pytest.raises(CostDataError, match="not NATURAL_GAS, so it can have no capacity charge"):
            dataclasses.replace(contract, carrier=EnergyCarrier.NATURAL_GAS, capacity_charge=charge)
        with pytest.raises(dataclasses.FrozenInstanceError):  # nor does it get one afterwards
            contract.capacity_charge = charge  # type: ignore[misc]

    def test_an_unknown_kind_is_refused(self) -> None:
        """A misspelt kind names no member."""
        with pytest.raises(ValueError, match="MARKET_LINK"):
            FeedIn(kind="MARKET_LINK")  # type: ignore[arg-type]

    @pytest.mark.parametrize("minutes", (0, -15))
    def test_a_billing_interval_that_is_not_positive_is_refused(self, minutes: int) -> None:
        """Every timestep divides 0 and -15 minutes, so the check against the timestep lets them pass."""
        with pytest.raises(CostDataError, match="positive billing interval"):
            CapacityCharge(kind=CapacityChargeKind.ANNUAL_PEAK, billing_interval_in_minutes=minutes)


class TestDiscountAndEvidence:
    """A discount takes a share between nothing and all off the grid fee, and the evidence rates the cited sources."""

    @pytest.mark.parametrize("share", (-0.2, 1.5, float("nan")))
    def test_a_share_outside_zero_to_one_is_refused(self, share: float) -> None:
        """A share of -0.2 would raise the grid fee by a fifth."""
        with pytest.raises(CostDataError, match="between 0 and 1"):
            ControllabilityDiscount(kind=ControllabilityKind.GRID_FEE_SHARE, grid_fee_reduction_share=share)

    def test_evidence_for_other_sources_than_the_cited_ones_is_refused(self) -> None:
        """The ledger would name one source and the rating of another."""
        contract = make_contract(TariffSupply(kind=SupplyKind.FLAT))
        evidence = EvidenceStatement(("src_other",), EvidenceClass.JUDGEMENT, Authorship(EvidenceAuthor.HUMAN, None), None)
        with pytest.raises(CostDataError, match="rates the sources"):
            dataclasses.replace(contract, evidence=evidence)
        assert dataclasses.replace(contract, evidence=evidence, source_ids=("src_other",)).evidence is evidence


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

    @pytest.mark.parametrize("price", (80.0, -80.0, 10.001, float("nan")))
    def test_a_price_in_euro_per_megawatt_hour_or_no_number_is_refused(self, price: float) -> None:
        """80 EUR/MWh read as EUR/kWh would make every kWh a thousand times too dear."""
        prices = (0.1,) * 8759 + (price,)
        with pytest.raises(CostDataError, match="EUR/MWh"):
            ResolvedTariff(make_contract(TariffSupply(kind=SupplyKind.DYNAMIC, spot_series="custom")), prices)

    def test_a_list_of_prices_becomes_a_tuple(self) -> None:
        """A value appended to the caller's list later does not reach the checked prices."""
        prices = [0.1] * 8760
        tariff = ResolvedTariff(make_contract(TariffSupply(kind=SupplyKind.DYNAMIC, spot_series="custom")), prices)  # type: ignore[arg-type]
        prices.append(80.0)
        assert tariff.hourly_spot_prices_in_euro_per_kwh == (0.1,) * 8760
