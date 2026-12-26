"""How a device's price follows its size: linear, or a power law through the job its price per unit was taken from."""

import copy
import json
import shutil
from pathlib import Path
from typing import Any, Dict

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.economics.catalog_entries import DeviceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.provenance import ProvenanceLedger
from hisim.loadtypes import ComponentType

pytestmark = pytest.mark.base


class SizeLaw:
    """A copy of the shipped database whose German heat pump row of 2024 states a size law."""

    FILE = "devices_DE.json"

    @classmethod
    def database(cls, folder: Path, exponent: Any, at_size: Any, component_type: str = "HEAT_PUMP") -> CostDatabase:
        """Return the database with the exponent and the size of the reference job written into the row."""
        base = folder / "cost_database"
        shutil.copytree(CostDatabase().base_path, base)
        document: Dict[str, Any] = json.loads((base / cls.FILE).read_text(encoding="utf-8"))
        row = next(row for row in document["entries"] if row["component_type"] == component_type and row["valid_from_year"] == 2024)
        row["scaling_exponent"] = exponent
        row["specific_investment"] = {**copy.deepcopy(row["specific_investment"]), "at_size": at_size}
        (base / cls.FILE).write_text(json.dumps(document), encoding="utf-8")
        return CostDatabase(str(base))

    @classmethod
    def heat_pump(cls, database: CostDatabase) -> DeviceEntry:
        """Return the changed row."""
        return database.get_device_entry(ComponentType.HEAT_PUMP, 2024, "DE")


def test_the_price_per_unit_holds_at_the_reference_size_and_the_curve_goes_through_it(tmp_path: Path) -> None:
    """At 8 kW the job costs eight times the price per kW; twice the size costs 2^0.6 times as much, in every slot of the band."""
    entry = SizeLaw.heat_pump(SizeLaw.database(tmp_path, 0.6, 8))
    per_kilowatt = entry.specific_investment
    assert entry.investment_for_size(8.0).best_estimate == pytest.approx(8 * per_kilowatt.best_estimate)
    twice = entry.investment_for_size(16.0)
    assert twice.best_estimate == pytest.approx(8 * per_kilowatt.best_estimate * 2**0.6)
    assert (twice.minimum, twice.maximum) == pytest.approx((8 * per_kilowatt.minimum * 2**0.6, 8 * per_kilowatt.maximum * 2**0.6))


def test_the_records_say_how_the_price_follows_the_size(tmp_path: Path) -> None:
    """The price and the exponent carry the sentence; other fields and a linear row do not."""
    database = SizeLaw.database(tmp_path, 0.6, 8)
    ledger = ProvenanceLedger()
    details = {
        name: ledger.get(database.provenance_for_device(SizeLaw.heat_pump(database), ledger, name)).detail
        for name in ("specific_investment", "scaling_exponent", "service_life_in_years")
    }
    sentence = "holds for a job of 8 kW; a job of another size costs that job's price times (size / 8 kW)^0.6"
    assert details["specific_investment"] == details["scaling_exponent"] == sentence
    assert details["service_life_in_years"] is None
    shipped = CostDatabase()
    assert ledger.get(shipped.provenance_for_device(SizeLaw.heat_pump(shipped), ledger, "specific_investment")).detail is None


@pytest.mark.parametrize("exponent, at_size", [(0.0, 8), (1.2, 8), (-0.5, None), (None, 8), (0.6, None), (0.6, 0), (0.6, "8"), (0.6, True)])
def test_a_law_no_price_can_follow_is_refused(tmp_path: Path, exponent: Any, at_size: Any) -> None:
    """The exponent lies in (0, 1]; a reference size is a number above zero, and neither stands alone."""
    with pytest.raises(CostDataError, match="devices_DE.json:HEAT_PUMP@2024"):
        SizeLaw.database(tmp_path, exponent, at_size)


def test_a_misspelt_reference_size_is_refused() -> None:
    """Ignored, it would make the price that of a job of one kW."""
    with pytest.raises(CostDataError, match=r"here: specific_investment holds unknown keys \['at_sizes'\]"):
        DeviceEntry.reference_size_from({"value": 1500, "per_unit": "kW", "at_sizes": 8}, "here")


def test_a_price_per_device_has_no_size_law(tmp_path: Path) -> None:
    """A meter costs the same whatever its size."""
    with pytest.raises(CostDataError, match="needs a price per unit"):
        SizeLaw.database(tmp_path, 0.6, None, "ELECTRICITY_METER")
