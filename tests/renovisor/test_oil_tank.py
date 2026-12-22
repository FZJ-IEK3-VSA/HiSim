"""A plan that leaves oil heating pays once for taking the tank away (`hisim/renovisor/oil_tank.py`)."""

import copy
from typing import Any, Dict, List

import pytest

from hisim.loadtypes import ComponentType
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.oil_tank import OilTankRemoval
from hisim.renovisor.request import Request
from hisim.renovisor.vocabulary import HeatGenerator

from tests.renovisor.test_economics_only_costs import built

pytestmark = pytest.mark.base


class Plans:
    """The mockup's house with one generator before and, with a heating measure, another one after."""

    @staticmethod
    def subjects(before: str, measures: List[Dict[str, Any]]) -> Any:
        """Return the cost facts by subject and the assembled result."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": before}
        document["package"]["measures"] = measures
        facts, _assets, result = built(Request.parse(document))
        return facts, result

    @staticmethod
    def heating(after: str) -> List[Dict[str, Any]]:
        """Return a package that installs one generator."""
        return [{"id": "heating_system", "options": {"type_of_system": after}}]


@pytest.mark.parametrize("before", ["conventional_oil_heating", "condensing_oil_heating", "hvo_heating"])
def test_leaving_oil_buys_the_removal_once(before: str) -> None:
    """The removal is a subject of the heating measure, priced from its own class, never bought again, and explained."""
    facts, result = Plans.subjects(before, Plans.heating("air_source_heat_pump"))
    removal = facts[OilTankRemoval.SUBJECT]
    assert removal.asset_class is ComponentType.OIL_TANK_REMOVAL and removal.one_off and removal.size == 1.0
    assert result.subjects[OilTankRemoval.SUBJECT] == "heating_system"
    assert result.subject_notes[OilTankRemoval.SUBJECT] == OilTankRemoval.NOTE


@pytest.mark.parametrize("after", ["condensing_oil_heating", "hvo_heating"])
def test_a_new_boiler_on_the_same_tank_removes_nothing(after: str) -> None:
    """Oil and HVO come out of the same tank."""
    assert OilTankRemoval.SUBJECT not in Plans.subjects("conventional_oil_heating", Plans.heating(after))[0]


def test_a_plan_without_a_new_generator_and_a_gas_house_remove_nothing() -> None:
    """Nobody takes a tank away that is in use, and a gas house has none."""
    assert OilTankRemoval.SUBJECT not in Plans.subjects("conventional_oil_heating", [])[0]
    assert OilTankRemoval.SUBJECT not in Plans.subjects("conventional_gas_heating", Plans.heating("air_source_heat_pump"))[0]


def test_is_left_behind_reads_both_generators() -> None:
    """The direction matters: moving to oil removes no tank."""
    assert OilTankRemoval.is_left_behind(HeatGenerator.CONVENTIONAL_OIL_HEATING, HeatGenerator.PELLET_HEATING)
    assert not OilTankRemoval.is_left_behind(HeatGenerator.PELLET_HEATING, HeatGenerator.CONVENTIONAL_OIL_HEATING)


@pytest.mark.parametrize("country", ["AT", "DE", "IE", "NL"])
def test_every_country_has_the_price(country: str) -> None:
    """The Austrian mean of 1,900 EUR stands in where no price of the country has been read, and the row says so."""
    entry = UnknownAge.database().get_device_entry(ComponentType.OIL_TANK_REMOVAL, 2026, country)
    band = entry.specific_investment
    assert (band.minimum, band.best_estimate, band.maximum) == (500.0, 1900.0, 8200.0)
    assert entry.notes is not None and ("the Austrian one stands in" in entry.notes) == (country != "AT")
