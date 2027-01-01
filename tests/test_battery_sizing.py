"""Tests for the home-battery sizing laws and ``preset_sized_to_pv``."""

import pytest

from hisim import loadtypes as lt
from hisim.components import advanced_battery_bslib
from hisim.config import (
    ComponentID,
    ConfigSizingError,
    Size,
    SizingContext,
    SizingError,
    auto_fields,
    concrete,
)


@pytest.mark.base
@pytest.mark.parametrize(
    ("consumption_in_kwh_per_year", "pv_peak_in_watt", "expected_capacity_in_kwh"),
    [
        (4_000.0, 22_000.0, 22.0),
        (3_000.0, 15_000.0, 16.5),
        (4_000.0, 10_000.0, 15.0),
        (8_000.0, 8_000.0, 12.0),
        (4_000.0, 3_000.0, 10.0),
        (1_000.0, 10_000.0, 10.0),
        (1_000.0, 1_000.0, 10.0),
    ],
)
def test_the_capacity_law_sizes_from_daily_consumption_capped_by_pv_floored_and_rounded(
    consumption_in_kwh_per_year: float, pv_peak_in_watt: float, expected_capacity_in_kwh: float
) -> None:
    """Catches the old PV-only capacity, a wrong order of cap and floor, or a wrong rounding step.

    Owner decision 2026-12-10, amended 2026-12-19 and 2026-12-20:
    ``max(min(2.0 * mean daily consumption, 1.5 kWh/kWp), 10.0)`` rounded to 0.5 kWh, the floor
    winning over the PV cap, and an inverter of 500 W per kWh of the rounded capacity.
    """
    config = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery").resolve(
        SizingContext(
            household_electricity_consumption_in_kwh_per_year=consumption_in_kwh_per_year,
            pv_peak_power_in_watt=(pv_peak_in_watt,),
            technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
        )
    )

    assert config.custom_battery_capacity_generic_in_kilowatt_hour == expected_capacity_in_kwh
    assert config.custom_pv_inverter_power_generic_in_watt == expected_capacity_in_kwh * 500.0


@pytest.mark.base
def test_the_five_sizing_constants_are_named_class_vars() -> None:
    """Catches a magic number left inline, or a constant renamed away from its owner-decided value."""
    assert advanced_battery_bslib.BatteryConfig.CAPACITY_SHARE_OF_MEAN_DAILY_CONSUMPTION == 2.0
    assert advanced_battery_bslib.BatteryConfig.PV_CAPACITY_CAP_IN_KILOWATT_HOUR_PER_KILOWATT_PEAK == 1.5
    assert advanced_battery_bslib.BatteryConfig.CAPACITY_FLOOR_IN_KILOWATT_HOUR == 10.0
    assert advanced_battery_bslib.BatteryConfig.CAPACITY_ROUNDING_STEP_IN_KILOWATT_HOUR == 0.5
    assert advanced_battery_bslib.BatteryConfig.INVERTER_POWER_PER_CAPACITY_IN_WATT_PER_KILOWATT_HOUR == 500.0


@pytest.mark.base
def test_the_inverter_law_follows_the_rounded_capacity_stored_in_the_sibling_field() -> None:
    """Catches the inverter power reading the unrounded consumption or PV fact instead of the stored capacity.

    With 4,000 kWh/a and 22 kWp the unrounded consumption term is 21.918 kWh, but the stored
    capacity is rounded to 22.0 kWh and the inverter must be 11,000 W, not 10,958.9 W.
    """
    config = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery").resolve(
        SizingContext(
            household_electricity_consumption_in_kwh_per_year=4_000.0,
            pv_peak_power_in_watt=(22_000.0,),
            technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
        )
    )

    capacity_in_kilowatt_hour = concrete(config.custom_battery_capacity_generic_in_kilowatt_hour)
    assert capacity_in_kilowatt_hour == 22.0
    assert config.custom_pv_inverter_power_generic_in_watt == 11_000.0
    assert config.custom_pv_inverter_power_generic_in_watt != (2.0 * 4_000.0 / 365.0) * 500.0


@pytest.mark.base
def test_the_sized_to_pv_preset_pins_the_device_and_leaves_the_size_open() -> None:
    """Test that the preset fixes the device's constants and nothing else.

    What the preset states is the bslib system it is, its place in the energy management
    hierarchy, its empty starting charge and its cycle life; what it deliberately does not
    state is how big it is and where it stands. The two power numbers stay unresolved until a sizing context
    supplies the household's yearly electricity and the array's peak power, the location until it
    supplies the building's technical room, and the capex fields stay ``None`` so post-processing
    looks the device up in the cost database.
    """
    config = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery")

    assert config.component_id == ComponentID(name="Battery")
    assert config.system_id == "SG1"
    assert config.source_weight == 1
    assert config.charge_in_kwh == 0
    assert config.discharge_in_kwh == 0
    assert config.lifetime_in_cycles == 5e3
    assert config.device_co2_footprint_in_kg is None
    assert config.investment_costs_in_euro is None
    assert config.lifetime_in_years is None
    assert config.maintenance_costs_in_euro_per_year is None
    assert config.subsidy_as_percentage_of_investment_costs is None
    assert set(auto_fields(config)) == {
        "custom_battery_capacity_generic_in_kilowatt_hour",
        "custom_pv_inverter_power_generic_in_watt",
        "installation_location",
    }


@pytest.mark.base
def test_a_battery_cannot_be_sized_without_its_household_and_array_facts() -> None:
    """Test that a context missing either sizing fact is refused, naming the missing fact.

    The battery has no size of its own: the capacity law reads
    ``household_electricity_consumption_in_kwh_per_year`` and ``pv_peak_power_in_watt``.
    Resolving against a context without either has to fail loudly rather than leave a battery
    of zero capacity in the system, which would divide by zero in the aging calculation and
    price a device that is not there.
    """
    preset = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery")
    with pytest.raises(ConfigSizingError, match="household_electricity_consumption_in_kwh_per_year"):
        preset.resolve(
            SizingContext(
                pv_peak_power_in_watt=(10_000.0,),
                technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
            )
        )
    with pytest.raises(ConfigSizingError, match="pv_peak_power_in_watt"):
        preset.resolve(
            SizingContext(
                household_electricity_consumption_in_kwh_per_year=4_000.0,
                technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
            )
        )


@pytest.mark.base
@pytest.mark.parametrize("bad_step", [0.0, -0.5, float("nan"), float("inf"), float("-inf"), True, False])
def test_rounded_to_refuses_non_finite_non_positive_or_bool_step(bad_step: object) -> None:
    """Catches ``rounded_to()`` silently accepting NaN, infinity, bool, zero, or negative steps."""
    with pytest.raises(SizingError, match="finite positive step"):
        Size.ROOF_AREA_IN_M2.rounded_to(bad_step)  # type: ignore[arg-type]
