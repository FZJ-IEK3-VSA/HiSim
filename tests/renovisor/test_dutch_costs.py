"""A Dutch request is dated and priced by the Dutch cost rows."""

import pytest

from hisim.economics.database import CostDatabase
from hisim.economics.facts import InstallationYearOrigin
from hisim.loadtypes import ComponentType
from hisim.renovisor.asset_age import UnknownAge
from tests.renovisor.test_economics_context import _mockup, _translated


@pytest.mark.base
def test_a_dutch_request_dates_its_boiler_by_the_dutch_row() -> None:
    """A boiler of unknown age in a Dutch house is at half the service life of the Dutch gas boiler row."""
    document = _mockup()
    document["home_inventory"]["location"]["country_code"] = "NL"
    del document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"]

    register = _translated(document).economic_context.existing_assets

    basis_year = UnknownAge.price_basis_year("NL")
    row = CostDatabase().get_device_entry(ComponentType.GAS_HEATER, basis_year, "NL")
    boiler = register.find(ComponentType.GAS_HEATER)
    assert row is not None and boiler is not None
    assert boiler.installation_year == basis_year - round(row.service_life_in_years / 2)
    assert boiler.installation_year_origin is InstallationYearOrigin.MID_LIFE_DEFAULT
