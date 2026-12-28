"""The usual values of a split unit against the makers' data sheets they are the medians of."""

import csv
import statistics
from datetime import date
from pathlib import Path
from typing import ClassVar, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim import utils
from hisim.components.air_conditioner import AirConditionerConfig
from hisim.subcomponents.air_conditioner_rating import TypicalSplitUnits, TypicalValue

pytestmark = pytest.mark.base


class DataSheets:
    """The rows of the data file and the quantities calculated from them."""

    FILE: ClassVar[Path] = Path(__file__).resolve().parents[1] / "hisim" / "inputs" / "split_unit_data_sheets.csv"
    COOLING: ClassVar[str] = "nominal_cooling_power_in_watt"
    COOLING_MINIMUM: ClassVar[str] = "minimum_cooling_power_in_watt"
    COOLING_ELECTRICITY: ClassVar[str] = "nominal_electrical_power_for_cooling_in_watt"
    COOLING_ELECTRICITY_MINIMUM: ClassVar[str] = "minimum_electrical_power_for_cooling_in_watt"
    HEATING: ClassVar[str] = "nominal_heating_power_in_watt"
    HEATING_MINIMUM: ClassVar[str] = "minimum_heating_power_in_watt"
    HEATING_ELECTRICITY: ClassVar[str] = "nominal_electrical_power_for_heating_in_watt"
    HEATING_ELECTRICITY_MINIMUM: ClassVar[str] = "minimum_electrical_power_for_heating_in_watt"

    #: Each table of the code with the columns that are multiplied and those they are divided by.
    QUANTITIES: ClassVar[Dict[str, Tuple[Sequence[TypicalValue], Tuple[str, ...], Tuple[str, ...]]]] = {
        "smallest cooling share": (TypicalSplitUnits.MINIMUM_COOLING_POWER_SHARE, (COOLING_MINIMUM,), (COOLING,)),
        "smallest heating share": (TypicalSplitUnits.MINIMUM_HEATING_POWER_SHARE, (HEATING_MINIMUM,), (HEATING,)),
        "cooling efficiency": (TypicalSplitUnits.COOLING_EFFICIENCY, (COOLING,), (COOLING_ELECTRICITY,)),
        "heating efficiency": (TypicalSplitUnits.HEATING_EFFICIENCY, (HEATING,), (HEATING_ELECTRICITY,)),
        "ratio of the cooling efficiencies": (
            TypicalSplitUnits.COOLING_EFFICIENCY_RATIO_AT_MINIMUM_POWER,
            (COOLING_MINIMUM, COOLING_ELECTRICITY), (COOLING_ELECTRICITY_MINIMUM, COOLING),
        ),
        "ratio of the heating efficiencies": (
            TypicalSplitUnits.HEATING_EFFICIENCY_RATIO_AT_MINIMUM_POWER,
            (HEATING_MINIMUM, HEATING_ELECTRICITY), (HEATING_ELECTRICITY_MINIMUM, HEATING),
        ),
        "heating over cooling": (TypicalSplitUnits.HEATING_OVER_COOLING_POWER, (HEATING,), (COOLING,)),
    }

    @classmethod
    def rows(cls) -> List[Dict[str, str]]:
        """Return the rows; a value the data sheet does not state is empty."""
        with cls.FILE.open(encoding="utf-8", newline="") as file:
            return list(csv.DictReader(file))

    @staticmethod
    def quotient(row: Dict[str, str], factors: Sequence[str], divisors: Sequence[str]) -> Optional[float]:
        """Return the product of some columns over that of others, or None where the data sheet lacks one of them."""
        if not all(row[name] for name in (*factors, *divisors)):
            return None
        result = 1.0
        for name in factors:
            result *= float(row[name])
        for name in divisors:
            result /= float(row[name])
        return result


@pytest.mark.parametrize("quantity", DataSheets.QUANTITIES)
def test_the_table_is_the_median_of_the_data_sheets(quantity: str) -> None:
    """For every size class the median, the lowest, the highest and the number of makers, rounded to three decimals."""
    table, factors, divisors = DataSheets.QUANTITIES[quantity]
    for size_in_watt, stated in zip(TypicalSplitUnits.SIZES_IN_WATT, table, strict=True):
        quotients = [
            DataSheets.quotient(row, factors, divisors) for row in DataSheets.rows() if float(row["size_class_in_watt"]) == size_in_watt
        ]
        known = [value for value in quotients if value is not None]
        assert stated == (round(statistics.median(known), 3), round(min(known), 3), round(max(known), 3), len(known)), size_in_watt
        assert stated.number_of_makers >= 5


def test_every_size_class_has_one_unit_of_each_maker_with_its_source() -> None:
    """Catches a maker counted twice, a unit far from its class and a row without a source."""
    rows = DataSheets.rows()
    makers = {row["maker"] for row in rows}
    assert (len(rows), len(makers)) == (TypicalSplitUnits.NUMBER_OF_UNITS, TypicalSplitUnits.NUMBER_OF_MAKERS)
    assert {(row["maker"], float(row["size_class_in_watt"])) for row in rows} == {
        (maker, size) for maker in makers for size in TypicalSplitUnits.SIZES_IN_WATT
    }
    for row in rows:
        assert float(row[DataSheets.COOLING]) == pytest.approx(float(row["size_class_in_watt"]), rel=0.1), row["indoor_unit"]
        assert row["link"].startswith("https://") and row["source"] and row["indoor_unit"]
        assert date.fromisoformat(row["read_on"])


def test_a_catalogue_unit_states_what_its_data_sheet_states() -> None:
    """Catches a product of the smart-devices catalogue whose smallest powers differ from its own row here, or are left out there."""
    catalogue = {entry["Model"]: entry for entry in utils.load_smart_appliance(AirConditionerConfig.CATALOGUE_NAME)}
    in_both = [(row, catalogue[model]) for row in DataSheets.rows() if (model := f"{row['indoor_unit']} / {row['outdoor_unit']}") in catalogue]
    assert [row["indoor_unit"] for row, _ in in_both] == ["SRK71ZR-W"]
    for row, entry in in_both:
        assert float(row[DataSheets.COOLING]) in entry["Cooling capacity W"] and float(row[DataSheets.HEATING]) in entry["Heating capacity W"]
        assert (entry["Minimum cooling capacity W"], entry["Minimum heating capacity W"]) == (
            float(row[DataSheets.COOLING_MINIMUM]), float(row[DataSheets.HEATING_MINIMUM])
        )
        assert entry["Source of the minimum capacities"] == row["link"]


@pytest.mark.parametrize(
    ("nominal_cooling_power_in_watt", "expected"),
    [(1500.0, 0.360), (2500.0, 0.360), (3000.0, 0.3105), (4250.0, 0.2555), (7100.0, 0.229), (12000.0, 0.229)],
)
def test_a_size_between_two_classes_lies_on_the_line_between_them(nominal_cooling_power_in_watt: float, expected: float) -> None:
    """Catches a jump between two classes and a value beyond the outer ones that no data sheet supports."""
    share = TypicalSplitUnits.at(TypicalSplitUnits.MINIMUM_COOLING_POWER_SHARE, nominal_cooling_power_in_watt)
    assert share == pytest.approx(expected)
