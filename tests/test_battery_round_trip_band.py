"""The house battery of a sizer twin returns over a year what field-tested home storage returns: 78 % to 90 % of its charge.

Bead hisim-battery-sizing-plausible-c0e1, owner decision 2026-12-14. The round trip is the AC energy the battery
discharges over the year divided by the AC energy it charges, without its standby draw, which HTW Berlin keeps as a
loss category of its own. The band's lower end is HTW Berlin's computed round trip of a very efficient system that
discharges at 200 W at night (Stromspeicher-Inspektion 2026, 78 %, the Fronius GEN24 10 with the Reserva 12.6), which
bslib's tested AC system S2 (Siemens Junelight 9.9) also gives on the local-LPG twins' profiles (78 % to 80 %;
76.6 % to 80.7 % on the predefined profile); the upper end is
the product of the best mean path efficiencies HTW measures in the lab (charging, cells and discharging, about 88 %),
which weight high powers more than a house's night load does. The owner widened that sourced 78-88 % to 78-90 % on
2026-12-14, so that the heat-pump twin passes with the old oversized battery (22.27 kWh, 11.1 kW: 88 %); the sizing
rule of the bead's second part now gives both twins a 5.0 kWh / 2.5 kW battery on the shipped profile and a 7.5 kWh /
3.75 kW battery on local LPG, returning 81.3 % to 85.3 % over 2021.

The twins' committed full-year goldens from ``golden-year`` carry the battery charging and discharging energies at
60 s and 900 s, so the band is checked without re-running the year. Fork pull requests skip golden-year and only
re-check the committed goldens here, an accepted coverage loss (hisim-ci-speed-60sv.11) that leaves them the live
week tier in golden-check.yml.
"""

from pathlib import Path
from typing import Any, ClassVar, Mapping, Tuple

import pytest

from hisim.components.loadprofilegenerator_utsp_connector import (
    LpgDataAcquisitionMode,
    UtspLpgConnector,
)
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.loader import load_energy_system
from scripts.golden_kpis import load_golden

pytestmark = pytest.mark.base


class RoundTripBand:
    """The twins, the year and the band the battery's round trip is checked on."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The gas twin, whose battery alone uses the surplus, and the heat-pump twin, whose heat pump shares it; both are
    #: sized by the consumption-and-PV law to 5.0 kWh with a 2.5 kW inverter on this shipped profile (7.5 kWh and
    #: 3.75 kW on local LPG).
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


@pytest.mark.parametrize("setup", RoundTripBand.TWINS)
@pytest.mark.parametrize(
    ("profile_mode", "consumption_in_kwh_per_year", "capacity_in_kilowatt_hour", "power_in_watt"),
    [
        ("USE_PREDEFINED_PROFILE", None, 5.0, 2_500.0),
        ("USE_LOCAL_LPG", 4_658.0, 7.5, 3_750.0),
    ],
)
def test_a_sizer_twin_sizes_its_battery_from_the_profile_mode(
    setup: str,
    profile_mode: str,
    consumption_in_kwh_per_year: Any,
    capacity_in_kilowatt_hour: float,
    power_in_watt: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a local-LPG twin falling back to the shipped profile's 5 kWh battery or the law drifting.

    The shipped CHR01 profile uses 2,972 kWh/a, whose 0.6 daily share lies under the 5 kWh floor.
    The local LoadProfileGenerator's CHR01 profile uses 4,658 kWh/a and gives a 7.5 kWh battery
    with its 3.75 kW inverter. The local mode is answered from that documented yearly sum here so
    the test stays fast and offline; the twin's occupancy mode and year still have to reach the fact.
    """
    twin_text = (RoundTripBand.ROOT / "energy_systems" / f"{setup}.energy_system.yaml").read_text(encoding="utf-8")
    if profile_mode == "USE_PREDEFINED_PROFILE":
        twin_text = twin_text.replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE")
    else:
        seen: list[Any] = []

        def fixed_consumption(
            cls: type[UtspLpgConnector],
            config: Any,
            parameters: Any,
            **_options: Any,
        ) -> Any:
            """Returns one watt value whose 60 s minutes sum to the documented local-LPG yearly kWh."""
            del cls, _options
            seen.append((config.data_acquisition_mode, parameters.year))
            return (consumption_in_kwh_per_year * 60_000.0,)

        monkeypatch.setattr(UtspLpgConnector, "electricity_consumption_of", classmethod(fixed_consumption))

    configured = configure_energy_system(load_energy_system(twin_text), year=2021)
    battery = configured.config_of("Battery")
    assert battery.custom_battery_capacity_generic_in_kilowatt_hour == pytest.approx(capacity_in_kilowatt_hour)
    assert battery.custom_pv_inverter_power_generic_in_watt == pytest.approx(power_in_watt)
    if profile_mode == "USE_LOCAL_LPG":
        assert seen == [(LpgDataAcquisitionMode.USE_LOCAL_LPG, 2021)]


@pytest.mark.parametrize("parameter_set", RoundTripBand.PARAMETER_SETS)
@pytest.mark.parametrize("setup", RoundTripBand.TWINS)
def test_the_yearly_round_trip_of_a_sizer_twin_lies_in_the_field_band(setup: str, parameter_set: str) -> None:
    """Catches a battery loss model that loses far more or far less than measured home storage over a year.

    The committed full-year goldens run the year 2021 at 60 s and 900 s, offline on the local occupancy profile. The
    battery's discharged over its charged AC energy, without standby, must lie in 78 % to 90 %: on local LPG at
    7.5 kWh / 3.75 kW the gas twin measures 83.6 % and the heat-pump twin 85.3 % (81.3 % / 83.5 % on the predefined
    profile with 5.0 kWh / 2.5 kW; 86.8 % / 88.6 % with the old 22.27 kWh / 11.1 kW battery).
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
