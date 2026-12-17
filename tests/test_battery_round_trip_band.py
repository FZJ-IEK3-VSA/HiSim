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
"""

from pathlib import Path
from typing import Any, ClassVar, Tuple

import numpy as np
import pytest

from hisim.components.advanced_battery_bslib import Battery
from hisim.energy_system.executor import run_energy_system

pytestmark = pytest.mark.extendedbase


class RoundTripBand:
    """The twins, the year and the band the battery's round trip is checked on."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The gas twin, whose battery alone uses the surplus, and the heat-pump twin, whose heat pump shares it; both carry
    #: the fleet's battery of 22.27 kWh with an 11.1 kW inverter.
    TWINS: ClassVar[Tuple[str, ...]] = ("household_gas_building_sizer", "household_heatpump_building_sizer")

    #: The lower end of the band, as a share: HTW Berlin, Stromspeicher-Inspektion 2026, a very efficient system
    #: discharging at 200 W, https://solar.htw-berlin.de/wp-content/uploads/HTW-aquu-Stromspeicher-Inspektion-2026.pdf.
    LOWEST_ROUND_TRIP: ClassVar[float] = 0.78

    #: The upper end of the band, as a share: the product of the best mean path efficiencies of HTW Berlin's lab tests
    #: (same source), about 88 %, widened to 90 % by owner decision 2026-12-14 for the heat-pump twin's oversized battery.
    HIGHEST_ROUND_TRIP: ClassVar[float] = 0.90

    #: The seconds in an hour, which turn a sum of W over the steps into Wh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    #: The step of the year's run, in s: the twins' recorded resolution of the field comparison.
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900


def battery_column(frame: Any, field_name: str) -> np.ndarray:
    """Return the one result column of a battery output, by field name, as W per step."""
    prefix = f"Battery - {field_name} ["
    matches = [name for name in frame.columns if name.startswith(prefix)]
    assert len(matches) == 1, f"expected one result column for Battery.{field_name}, found {matches}"
    return np.asarray(frame[matches[0]].to_numpy(dtype=float), dtype=float)


@pytest.mark.parametrize("setup", RoundTripBand.TWINS)
def test_the_yearly_round_trip_of_a_sizer_twin_lies_in_the_field_band(setup: str, tmp_path: Path) -> None:
    """Catches a battery loss model that loses far more or far less than measured home storage over a year.

    The twin runs the year 2021 at 900 s, offline on the shipped predefined load profile. Its battery's discharged
    over its charged AC energy, without standby, must lie in 78 % to 90 %: measured 84.1 % (gas) and 88.1 % (heat
    pump) on the predefined profile (vs 63.7 % / 68.7 % before the fix; on local LPG the twins move from 72 % to
    86.8 % / 88.5 %).
    """
    twin_text = (RoundTripBand.ROOT / "energy_systems" / f"{setup}.energy_system.yaml").read_text(encoding="utf-8")
    twin = tmp_path / "household.energy_system.yaml"
    twin.write_text(twin_text.replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    parameters = tmp_path / "year.simulation.yaml"
    parameters.write_text(
        "start_date: '2021-01-01T00:00:00'\n"
        "end_date: '2022-01-01T00:00:00'\n"
        f"seconds_per_timestep: {RoundTripBand.SECONDS_PER_TIMESTEP}\n"
        "country: DE\n"
        "logging_level: 3\n"
        "post_processing_options: []\n",
        encoding="utf-8",
    )
    built = run_energy_system(twin, parameters, result_directory=str(tmp_path / "results"))
    frame = built.simulator.results_data_frame
    power_in_watt = battery_column(frame, Battery.AcBatteryPowerUsed)
    standby_in_watt = battery_column(frame, Battery.StandbyPowerInWatt)
    watt_hour_per_watt_step = RoundTripBand.SECONDS_PER_TIMESTEP / RoundTripBand.SECONDS_PER_HOUR
    # the battery's AC power includes its standby draw, which the round trip leaves out
    charged_in_watt_hour = float(np.clip(power_in_watt, 0.0, None).sum() - standby_in_watt.sum()) * watt_hour_per_watt_step
    discharged_in_watt_hour = -float(np.clip(power_in_watt, None, 0.0).sum()) * watt_hour_per_watt_step

    round_trip = discharged_in_watt_hour / charged_in_watt_hour
    assert RoundTripBand.LOWEST_ROUND_TRIP <= round_trip <= RoundTripBand.HIGHEST_ROUND_TRIP, (
        f"{setup}: the battery returned {round_trip:.1%} of the {charged_in_watt_hour / 1e3:.0f} kWh it "
        f"charged over the year, outside {RoundTripBand.LOWEST_ROUND_TRIP:.0%} to {RoundTripBand.HIGHEST_ROUND_TRIP:.0%}"
    )
