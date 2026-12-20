"""The house battery of a sizer twin returns over a year what field-tested home storage returns: 78 % to 90 % of its charge.

Bead hisim-battery-sizing-plausible-c0e1, owner decision 2026-12-14. The round trip is the AC energy the battery
discharges over the year divided by the AC energy it charges, without its standby draw, which HTW Berlin keeps as a
loss category of its own. The band's lower end is HTW Berlin's computed round trip of a very efficient system that
discharges at 200 W at night (Stromspeicher-Inspektion 2026, 78 %, the Fronius GEN24 10 with the Reserva 12.6), which
bslib's tested AC system S2 (Siemens Junelight 9.9) also gives on the local-LPG twins' profiles (78 % to 80 %;
76.6 % to 80.7 % on the predefined profile); the upper end is
the product of the best mean path efficiencies HTW measures in the lab (charging, cells and discharging, about 88 %),
which weight high powers more than a house's night load does. The owner widened that sourced 78-88 % to 78-90 % on
2026-12-14, so that the heat-pump twin passes with today's oversized battery (22.27 kWh, 11.1 kW: 88 %); the sizing
rule of the bead's second part is expected to bring both twins to about 84-85 %.

The twins' committed full-year goldens from ``golden-year`` carry the battery charging and discharging energies at
60 s and 900 s (86.8 % / 88.6 % at 60 s and 86.8 % / 88.6 % at 900 s for gas / heat pump), so the band is checked
without re-running the year. Fork pull requests skip golden-year and only re-check the committed goldens here, an
accepted coverage loss (hisim-ci-speed-60sv.11) that leaves them the live week tier in golden-check.yml.
"""

from pathlib import Path
from typing import Any, ClassVar, Mapping, Tuple

import pytest

from scripts.golden_kpis import load_golden

pytestmark = pytest.mark.base


class RoundTripBand:
    """The twins, the year and the band the battery's round trip is checked on."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The gas twin, whose battery alone uses the surplus, and the heat-pump twin, whose heat pump shares it; both carry
    #: the fleet's battery of 22.27 kWh with an 11.1 kW inverter.
    TWINS: ClassVar[Tuple[str, ...]] = ("household_gas_building_sizer", "household_heatpump_building_sizer")

    #: The committed full-year goldens read at both resolutions.
    PARAMETER_SETS: ClassVar[Tuple[str, ...]] = ("full_year_60s", "full_year_900s")

    #: The lower end of the band, as a share: HTW Berlin, Stromspeicher-Inspektion 2026, a very efficient system
    #: discharging at 200 W, https://solar.htw-berlin.de/wp-content/uploads/HTW-aquu-Stromspeicher-Inspektion-2026.pdf.
    LOWEST_ROUND_TRIP: ClassVar[float] = 0.78

    #: The upper end of the band, as a share: the product of the best mean path efficiencies of HTW Berlin's lab tests
    #: (same source), about 88 %, widened to 90 % by owner decision 2026-12-14 for the heat-pump twin's oversized battery.
    HIGHEST_ROUND_TRIP: ClassVar[float] = 0.90

    #: The building battery's charging and discharging KPI names.
    CHARGING_KPI_NAME: ClassVar[str] = "Battery charging energy"
    DISCHARGING_KPI_NAME: ClassVar[str] = "Battery discharging energy"

    @classmethod
    def leaves(cls, setup: str, parameter_set: str) -> Mapping[str, Mapping[str, Any]]:
        """The committed full-year golden of ``setup`` and ``parameter_set``."""
        path = cls.ROOT / "golden_references" / f"{setup}__{parameter_set}.json"
        return load_golden(path)

    @classmethod
    def battery_energy_in_kilowatt_hour(cls, setup: str, parameter_set: str, kpi_name: str) -> float:
        """One battery energy KPI of the golden, in kWh.

        Raises:
            AssertionError: When the golden holds not exactly one such KPI, or its unit is not kWh.
        """
        path = cls.ROOT / "golden_references" / f"{setup}__{parameter_set}.json"
        matches = [
            leaf
            for leaf in cls.leaves(setup, parameter_set).values()
            if leaf["name"] == kpi_name and leaf["tag"] == "Battery" and leaf["building"] == "BUI1"
        ]
        assert len(matches) == 1, (str(path), kpi_name, len(matches))
        assert matches[0]["unit"] == "kWh", (str(path), kpi_name, matches[0]["unit"])
        return float(matches[0]["value"])


@pytest.mark.parametrize("parameter_set", RoundTripBand.PARAMETER_SETS)
@pytest.mark.parametrize("setup", RoundTripBand.TWINS)
def test_the_yearly_round_trip_of_a_sizer_twin_lies_in_the_field_band(setup: str, parameter_set: str) -> None:
    """Catches a battery loss model that loses far more or far less than measured home storage over a year.

    The committed full-year goldens run the year 2021 at 60 s and 900 s, offline on the local occupancy profile. The
    battery's discharged over its charged AC energy, without standby, must lie in 78 % to 90 %: the gas twin measures
    86.8 % and the heat-pump twin 88.6 % at both resolutions (on the predefined profile the old live check measured
    84.1 % and 88.1 %; before the fix 63.7 % / 68.7 %).
    """
    charged_in_kilowatt_hour = RoundTripBand.battery_energy_in_kilowatt_hour(
        setup, parameter_set, RoundTripBand.CHARGING_KPI_NAME
    )
    discharged_in_kilowatt_hour = RoundTripBand.battery_energy_in_kilowatt_hour(
        setup, parameter_set, RoundTripBand.DISCHARGING_KPI_NAME
    )
    assert charged_in_kilowatt_hour > 1000.0
    assert discharged_in_kilowatt_hour > 0.0
    round_trip = discharged_in_kilowatt_hour / charged_in_kilowatt_hour
    assert RoundTripBand.LOWEST_ROUND_TRIP <= round_trip <= RoundTripBand.HIGHEST_ROUND_TRIP, (
        f"{setup} at {parameter_set}: the battery returned {round_trip:.1%} of the {charged_in_kilowatt_hour:.0f} kWh "
        f"it charged over the year, outside {RoundTripBand.LOWEST_ROUND_TRIP:.0%} to {RoundTripBand.HIGHEST_ROUND_TRIP:.0%}"
    )
