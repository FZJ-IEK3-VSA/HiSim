"""A Dutch request is dated and priced by the Dutch cost rows."""

import pytest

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

    assert UnknownAge.price_basis_year("NL") == 2026
    boiler = register.find(ComponentType.GAS_HEATER)
    assert boiler is not None
    # NL GAS_HEATER@2026 has a 16-year service life: 2026 - round(16 / 2) = 2018.
    assert boiler.installation_year == 2018
    assert boiler.installation_year_origin is InstallationYearOrigin.MID_LIFE_DEFAULT
