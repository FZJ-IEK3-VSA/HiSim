"""Test for the advanced battery lib."""

import dataclasses
from typing import List, Tuple

import pandas as pd
import pytest
from hisim import component as cp
from hisim.components import advanced_battery_bslib
from hisim import loadtypes as lt
from hisim.simulationparameters import SimulationParameters
from hisim import log
from hisim.postprocessing.kpi_computation.kpi_preparation import KpiPreparation
from hisim.config import ComponentID, ConfigSizingError, SizingContext, auto_fields, concrete
from tests import functions_for_testing as fft


@pytest.mark.base
def test_advanced_battery_bslib() -> None:
    """Performs a basic test for a single calculation of the battery lib."""
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)

    # ===================================================================================================================
    # Set Advanced Battery
    system_id = "SG1"  # Generic ac coupled battery storage system
    p_inv_custom = 5000  # W
    e_bat_custom = 10  # kWh
    name = "Battery"
    source_weight = 1
    charge_in_kwh = 0
    discharge_in_kwh = 0
    co2_footprint = e_bat_custom * 130.7
    cost = e_bat_custom * 535.81
    lifetime = 10
    lifetime_in_cycles = 5e3
    maintenance_costs_in_euro_per_year = 0.02 * cost
    subsidy_as_percentage_of_investment_costs = 0.0

    my_advanced_battery_config = advanced_battery_bslib.BatteryConfig(
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        system_id=system_id,
        custom_pv_inverter_power_generic_in_watt=p_inv_custom,
        custom_battery_capacity_generic_in_kilowatt_hour=e_bat_custom,
        component_id=ComponentID(name=name),
        source_weight=source_weight,
        charge_in_kwh=charge_in_kwh,
        discharge_in_kwh=discharge_in_kwh,
        device_co2_footprint_in_kg=co2_footprint,
        investment_costs_in_euro=cost,
        lifetime_in_years=lifetime,
        lifetime_in_cycles=lifetime_in_cycles,
        maintenance_costs_in_euro_per_year=maintenance_costs_in_euro_per_year,
        subsidy_as_percentage_of_investment_costs=subsidy_as_percentage_of_investment_costs,
    )
    my_advanced_battery = advanced_battery_bslib.Battery(
        config=my_advanced_battery_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Set Fake Input
    loading_power_input = cp.ComponentOutput(
        "FakeLoadingPowerInput",
        "LoadingPowerInput",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID("FakeLoadingPowerInput"),
    )

    number_of_outputs = fft.get_number_of_outputs([my_advanced_battery, loading_power_input])
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    my_advanced_battery.loading_power_input_channel.source_output = loading_power_input

    # Add Global Index and set values for fake Inputs
    fft.add_global_index_of_components([my_advanced_battery, loading_power_input])

    stsv.values[loading_power_input.global_index] = 4000

    timestep = 1000

    # Simulate
    my_advanced_battery.i_simulate(timestep, stsv, False)
    log.information(str(stsv.values))

    # Check if set power is charged
    assert stsv.values[my_advanced_battery.ac_battery_power_channel.global_index] == 4000  # noqa B101
    # SG1's curve at 80 % of the 5 kW rating loses 101.304 W, plus the fixed 30 W idle loss.
    assert stsv.values[my_advanced_battery.dc_battery_power_channel.global_index] == pytest.approx(3868.696, rel=1e-12)  # noqa B101
    # The battery starts half charged, and one minute at 3868.696 W DC adds 0.0062846 to its state of charge.
    assert stsv.values[my_advanced_battery.state_of_charge_channel.global_index] == pytest.approx(  # noqa B101
        advanced_battery_bslib.Battery.INITIAL_STATE_OF_CHARGE + 0.00628456404909751, rel=1e-12
    )


@pytest.mark.base
def test_advanced_battery_bslib_get_cost_capex_zero_lifetime_in_cycles() -> None:
    """Regression test: get_cost_capex must not raise NameError when lifetime_in_cycles <= 0.

    When ``lifetime_in_cycles`` is zero (or negative), the original code logged a warning but
    then fell through to lines that referenced ``capex_per_simulated_period`` and
    ``device_co2_footprint_per_simulated_period`` which were only defined in the ``if`` branch,
    causing a ``NameError``. The fix adds an early ``return capex_cost_data_class`` in the
    ``else`` branch so that the base capex data (computed from ``lifetime_in_years``) is
    returned unchanged.

    Expected behaviour: the returned ``CapexCostDataClass`` has all fields populated from the
    ``compute_capex_costs_and_emissions`` helper (scaled by simulation duration, rounded to 2 dp).
    It must NOT have zero/None per-simulated-period fields, which would indicate the return
    statement was accidentally removed.
    """
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)

    # Set Advanced Battery with lifetime_in_cycles = 0
    system_id = "SG1"  # Generic ac coupled battery storage system
    p_inv_custom = 5000  # W
    e_bat_custom = 10  # kWh
    name = "Battery"
    source_weight = 1
    charge_in_kwh = 0
    discharge_in_kwh = 0
    co2_footprint = e_bat_custom * 130.7
    cost = e_bat_custom * 535.81
    lifetime = 10
    lifetime_in_cycles = 0  # This should trigger the warning path
    maintenance_costs_in_euro_per_year = 0.02 * cost
    subsidy_as_percentage_of_investment_costs = 0.0

    my_advanced_battery_config = advanced_battery_bslib.BatteryConfig(
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        system_id=system_id,
        custom_pv_inverter_power_generic_in_watt=p_inv_custom,
        custom_battery_capacity_generic_in_kilowatt_hour=e_bat_custom,
        component_id=ComponentID(name=name),
        source_weight=source_weight,
        charge_in_kwh=charge_in_kwh,
        discharge_in_kwh=discharge_in_kwh,
        device_co2_footprint_in_kg=co2_footprint,
        investment_costs_in_euro=cost,
        lifetime_in_years=lifetime,
        lifetime_in_cycles=lifetime_in_cycles,
        maintenance_costs_in_euro_per_year=maintenance_costs_in_euro_per_year,
        subsidy_as_percentage_of_investment_costs=subsidy_as_percentage_of_investment_costs,
    )

    # Call get_cost_capex - should not raise NameError
    result = advanced_battery_bslib.Battery.get_cost_capex(
        config=my_advanced_battery_config, simulation_parameters=my_simulation_parameters
    )

    # Result should be a CapexCostDataClass
    assert result is not None

    # Verify base fields are set correctly (values are rounded to 2 decimal places by the helper)
    assert result.capex_investment_cost_in_euro == pytest.approx(round(cost, 2), rel=1e-9)
    assert result.device_co2_footprint_in_kg == pytest.approx(round(co2_footprint, 2), rel=1e-9)
    assert result.lifetime_in_years == pytest.approx(round(lifetime, 2), rel=1e-9)

    # Verify per-simulated-period fields are sensible (derived from lifetime_in_years, not zeroed).
    # compute_capex_costs_and_emissions scales by (simulation_duration / seconds_per_year).
    # For a 1-day simulation starting Jan 1, duration.total_seconds() == 86400 exactly,
    # so the scale factor is 86400 / 31536000 == 1/365.
    seconds_per_year = 365 * 24 * 60 * 60
    scale_factor = my_simulation_parameters.duration.total_seconds() / seconds_per_year
    expected_capex_per_simulated_period = round(cost / lifetime * scale_factor, 2)
    expected_co2_per_simulated_period = round(co2_footprint / lifetime * scale_factor, 2)

    assert result.capex_investment_cost_for_simulated_period_in_euro == pytest.approx(
        expected_capex_per_simulated_period, rel=1e-9
    ), (
        f"Expected capex_per_simulated_period to be {expected_capex_per_simulated_period}, "
        f"got {result.capex_investment_cost_for_simulated_period_in_euro}"
    )
    assert result.device_co2_footprint_for_simulated_period_in_kg == pytest.approx(
        expected_co2_per_simulated_period, rel=1e-9
    ), (
        f"Expected co2_footprint_per_simulated_period to be {expected_co2_per_simulated_period}, "
        f"got {result.device_co2_footprint_for_simulated_period_in_kg}"
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("consumption_in_kwh_per_year", "pv_peak_in_watt", "expected_capacity_in_kwh"),
    [
        (4_000.0, 10_000.0, 6.5),
        (8_000.0, 10_000.0, 13.0),
        (4_000.0, 22_000.0, 6.5),
        (4_000.0, 3_000.0, 5.0),
        (1_000.0, 1_000.0, 5.0),
        (8_000.0, 5_000.0, 7.5),
    ],
)
def test_the_capacity_law_sizes_from_daily_consumption_capped_by_pv_floored_and_rounded(
    consumption_in_kwh_per_year: float, pv_peak_in_watt: float, expected_capacity_in_kwh: float
) -> None:
    """Catches the old PV-only capacity, a wrong order of cap and floor, or a wrong rounding step.

    Owner decision 2026-12-10, amended 2026-12-19 (Option A):
    ``max(min(0.6 * mean daily consumption, 1.5 kWh/kWp), 5.0)`` rounded to 0.5 kWh, the floor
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
    assert advanced_battery_bslib.BatteryConfig.CAPACITY_SHARE_OF_MEAN_DAILY_CONSUMPTION == 0.6
    assert advanced_battery_bslib.BatteryConfig.PV_CAPACITY_CAP_IN_KILOWATT_HOUR_PER_KILOWATT_PEAK == 1.5
    assert advanced_battery_bslib.BatteryConfig.CAPACITY_FLOOR_IN_KILOWATT_HOUR == 5.0
    assert advanced_battery_bslib.BatteryConfig.CAPACITY_ROUNDING_STEP_IN_KILOWATT_HOUR == 0.5
    assert advanced_battery_bslib.BatteryConfig.INVERTER_POWER_PER_CAPACITY_IN_WATT_PER_KILOWATT_HOUR == 500.0


@pytest.mark.base
def test_the_inverter_law_follows_the_rounded_capacity_stored_in_the_sibling_field() -> None:
    """Catches the inverter power reading the unrounded consumption or PV fact instead of the stored capacity.

    With 4,000 kWh/a and 10 kWp the unrounded consumption term is 6.575 kWh, but the stored
    capacity is rounded to 6.5 kWh and the inverter must be 3,250 W, not 3,287.5 W.
    """
    config = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery").resolve(
        SizingContext(
            household_electricity_consumption_in_kwh_per_year=4_000.0,
            pv_peak_power_in_watt=(10_000.0,),
            technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
        )
    )

    capacity_in_kilowatt_hour = concrete(config.custom_battery_capacity_generic_in_kilowatt_hour)
    assert capacity_in_kilowatt_hour == 6.5
    assert config.custom_pv_inverter_power_generic_in_watt == 3_250.0
    assert config.custom_pv_inverter_power_generic_in_watt != (0.6 * 4_000.0 / 365.0) * 500.0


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


class TestTheChargingLimits:
    """The battery publishes, from its state at the step's start, the largest and smallest power it charges with."""

    #: A generic bslib battery of 11.1 kWh with an inverter of 11.1 kW, whose minimum is the 30 W idle loss.
    PARAMETERS = advanced_battery_bslib.BslibChargingParameters(
        capacity_in_watt_hour=11100.0,
        rated_charging_power_in_watt=11100.0,
        minimum_charging_power_in_watt=30.0,
        recharge_threshold_state_of_charge=0.98,
    )

    #: State of charge, whether the recharge hysteresis blocks, step length in s, and the maximum in W.
    MAXIMA = [
        (0.0, False, 60, 11100.0),
        (0.5, False, 60, 11100.0),
        (0.999, False, 60, 666.0),
        (0.999, False, 900, 44.4),
        (0.9995, False, 900, 0.0),
        (0.995, False, 900, 222.0),
        (1.0, False, 60, 0.0),
        (1.0000001, False, 60, 0.0),
        (0.99, True, 60, 0.0),
        (0.98, True, 60, 0.0),
        (0.97, True, 60, 11100.0),
        (0.97, False, 3600, 333.0),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(("state_of_charge", "blocked", "seconds_per_timestep", "expected_in_watt"), MAXIMA)
    def test_every_maximum_of_the_table(self, state_of_charge: float, blocked: bool, seconds_per_timestep: int, expected_in_watt: float) -> None:
        """Catches a maximum beyond the rated power or what fills the battery in the step, or one it refuses.

        The battery refuses any power while it is full and any power at or below its minimum charging power: 0.9995 at
        900 s could fill at 22.2 W, below the minimum of 30 W, so the maximum is 0 W there.
        """
        maximum_in_watt = advanced_battery_bslib.Battery.maximum_charging_power_in_watt(
            self.PARAMETERS, state_of_charge=state_of_charge, recharging_is_blocked=blocked, seconds_per_timestep=seconds_per_timestep
        )
        assert maximum_in_watt == pytest.approx(expected_in_watt)

    @pytest.mark.base
    def test_a_step_length_that_is_not_positive_is_refused(self) -> None:
        """Catches a zero step length turning into an infinite filling power."""
        with pytest.raises(ValueError, match="positive"):
            advanced_battery_bslib.Battery.maximum_charging_power_in_watt(
                self.PARAMETERS, state_of_charge=0.5, recharging_is_blocked=False, seconds_per_timestep=0
            )

    @pytest.mark.base
    def test_the_adapter_reads_the_bslib_battery(self) -> None:
        """Catches an adapter that reads the wrong bslib attributes: the generic system's minimum is the 30 W idle loss."""
        battery = battery_with_set_point_input()[0]
        assert battery.charging_parameters.capacity_in_watt_hour == 10000.0
        assert battery.charging_parameters.rated_charging_power_in_watt == 5000.0
        assert battery.charging_parameters.minimum_charging_power_in_watt == pytest.approx(30.0)
        assert battery.charging_parameters.recharge_threshold_state_of_charge == 0.98

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("field_name", "value"),
        [
            ("capacity_in_watt_hour", float("nan")),
            ("rated_charging_power_in_watt", float("inf")),
            ("minimum_charging_power_in_watt", float("nan")),
            ("minimum_charging_power_in_watt", -1.0),
            ("recharge_threshold_state_of_charge", -0.5),
        ],
    )
    def test_a_parameter_that_is_not_finite_or_is_negative_is_refused(self, field_name: str, value: float) -> None:
        """Catches a NaN bound that would reach the energy manager in the first step instead of failing construction."""
        with pytest.raises(ValueError, match=rf"{field_name} must be a finite number (?:above|of at least) 0, got {value!r}"):
            dataclasses.replace(self.PARAMETERS, **{field_name: value})

    @pytest.mark.base
    def test_a_recharge_threshold_above_1_is_refused(self) -> None:
        """Catches a recharge threshold above a full battery, which would let a blocked battery charge past full."""
        with pytest.raises(ValueError, match=r"recharge_threshold_state_of_charge must be a state of charge of at"):
            dataclasses.replace(self.PARAMETERS, recharge_threshold_state_of_charge=1.5)

    @pytest.mark.base
    def test_a_dc_coupled_bslib_system_is_refused_when_the_battery_is_built(self) -> None:
        """S3 gives NaN charging powers; the battery refuses it at construction, naming the system and the field."""
        config = advanced_battery_bslib.BatteryConfig(
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
            component_id=ComponentID(name="Battery"),
            system_id="S3",
            custom_pv_inverter_power_generic_in_watt=5000.0,
            custom_battery_capacity_generic_in_kilowatt_hour=10.0,
        )
        with pytest.raises(ValueError, match=r"bslib system 'S3' .*rated_charging_power_in_watt .* got nan"):
            advanced_battery_bslib.Battery(
                config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
            )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("capacity_in_kilowatt_hour", "inverter_power_in_watt", "field_name", "unit", "value"),
        [
            (0.0, 5000.0, "custom_battery_capacity_generic_in_kilowatt_hour", "kWh", 0.0),
            (-10.0, 5000.0, "custom_battery_capacity_generic_in_kilowatt_hour", "kWh", -10.0),
            (float("nan"), 5000.0, "custom_battery_capacity_generic_in_kilowatt_hour", "kWh", float("nan")),
            (10.0, 0.0, "custom_pv_inverter_power_generic_in_watt", "W", 0.0),
            (10.0, -5000.0, "custom_pv_inverter_power_generic_in_watt", "W", -5000.0),
            (10.0, float("inf"), "custom_pv_inverter_power_generic_in_watt", "W", float("inf")),
        ],
    )
    def test_a_size_that_is_not_finite_or_not_above_0_is_refused_when_the_battery_is_built(
        self, capacity_in_kilowatt_hour: float, inverter_power_in_watt: float, field_name: str, unit: str, value: float
    ) -> None:
        """Catches a stated size that builds: 0 kWh divides by zero in the first step, 0 W never charges.

        A size stated in the configuration replaces the sizing law, so the battery checks it when it is built.
        """
        config = advanced_battery_bslib.BatteryConfig(
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
            component_id=ComponentID(name="Battery"),
            custom_pv_inverter_power_generic_in_watt=inverter_power_in_watt,
            custom_battery_capacity_generic_in_kilowatt_hour=capacity_in_kilowatt_hour,
        )
        with pytest.raises(
            ValueError, match=rf"Battery: the bslib battery's {field_name} must be a finite number above 0 {unit}, "
            rf"got {value!r} {unit}"
        ):
            advanced_battery_bslib.Battery(
                config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
            )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("capacity_in_kilowatt_hour", "inverter_power_in_watt"), [(10.0, 5000.0), (0.001, 0.001)]
    )
    def test_a_battery_is_built_at_its_stated_sizes(
        self, capacity_in_kilowatt_hour: float, inverter_power_in_watt: float
    ) -> None:
        """Catches a guard that refuses a valid size or changes it: bslib is given both sizes as stated.

        0.001 kWh with 0.001 W lies just above the bound of 0, so a bound moved above it fails here.
        """
        config = advanced_battery_bslib.BatteryConfig(
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
            component_id=ComponentID(name="Battery"),
            custom_pv_inverter_power_generic_in_watt=inverter_power_in_watt,
            custom_battery_capacity_generic_in_kilowatt_hour=capacity_in_kilowatt_hour,
        )
        battery = advanced_battery_bslib.Battery(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
        )
        assert battery.charging_parameters.capacity_in_watt_hour == pytest.approx(capacity_in_kilowatt_hour * 1e3)
        assert battery.charging_parameters.rated_charging_power_in_watt == pytest.approx(inverter_power_in_watt)

    @pytest.mark.base
    def test_a_battery_offered_its_maximum_takes_it(self) -> None:
        """Catches a published maximum the battery does not take: the energy manager's share would then be wrong."""
        battery, set_point, stsv = battery_with_set_point_input()
        for state_of_charge in (0.1, 0.9995):
            battery.state = advanced_battery_bslib.BatteryState(state_of_charge=state_of_charge)
            battery.i_save_state()
            battery.i_restore_state()
            battery.i_simulate(0, stsv, False)
            maximum_in_watt = stsv.values[battery.maximum_charging_power_channel.global_index]
            stsv.values[set_point.global_index] = maximum_in_watt + 1000.0
            battery.i_restore_state()
            battery.i_simulate(0, stsv, False)
            assert stsv.values[battery.ac_battery_power_channel.global_index] == pytest.approx(maximum_in_watt)

    @pytest.mark.base
    def test_the_battery_publishes_the_minimum_charging_power_it_reads_from_bslib(self) -> None:
        """Catches a minimum-charging-power output that is never set or carries another value than the adapter's.

        The energy manager takes nothing from a share at or below this output, so a wrong value there changes the
        manager's distribution of the surplus. The generic system's minimum is its fixed idle loss, 30 W at any rating.
        """
        battery, _, stsv = battery_with_set_point_input()
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.5)
        battery.i_simulate(0, stsv, False)
        assert stsv.values[battery.minimum_charging_power_channel.global_index] == pytest.approx(30.0)

    @pytest.mark.base
    def test_a_battery_that_could_take_no_more_than_its_minimum_publishes_0_watt_and_takes_nothing(self) -> None:
        """Catches a published maximum below the minimum, a power the battery refuses.

        At a state of charge of 0.99996 the 10 kWh battery has 0.4 Wh left, which fill within 60 s at 24 W, below its
        minimum of 30 W. bslib then charges nothing even when offered 1,000 W and idles on its standby draw, so the
        published maximum is 0 W.
        """
        battery, set_point, stsv = battery_with_set_point_input()
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.99996)
        stsv.values[set_point.global_index] = 1000.0
        battery.i_simulate(0, stsv, False)
        assert stsv.values[battery.maximum_charging_power_channel.global_index] == 0.0
        assert stsv.values[battery.ac_battery_power_channel.global_index] == pytest.approx(4.0)
        assert stsv.values[battery.standby_power_channel.global_index] == pytest.approx(4.0)
        assert stsv.values[battery.dc_battery_power_channel.global_index] == 0.0

    @pytest.mark.base
    def test_the_battery_is_safe_to_iterate(self) -> None:
        """Catches limits that depend on an earlier pass of the step or on the set point of the pass.

        The iteration-safety test: save, run passes with other set points, restore and run with set point X; every
        output must equal that of a fresh save followed by one pass with X. The state of charge stays away from full,
        where bslib's own recharge hysteresis changes from pass to pass.
        """

        def outputs_after(earlier_set_points_in_watt: List[float]) -> List[float]:
            battery, set_point, stsv = battery_with_set_point_input()
            battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.5)
            battery.i_save_state()
            for set_point_in_watt in earlier_set_points_in_watt:
                stsv.values[set_point.global_index] = set_point_in_watt
                battery.i_restore_state()
                battery.i_simulate(0, stsv, False)
            stsv.values[set_point.global_index] = 1200.0
            battery.i_restore_state()
            battery.i_simulate(0, stsv, False)
            return list(stsv.values)

        assert outputs_after([4000.0, -3000.0, 50.0]) == outputs_after([])


def battery_with_set_point_input(
    *, inverter_power_in_watt: float = 5000.0, system_id: str = "SG1"
) -> Tuple[advanced_battery_bslib.Battery, cp.ComponentOutput, cp.SingleTimeStepValues]:
    """Build a bslib battery, by default a generic 10 kWh, 5 kW one, at 60 s steps whose set point a stand-in output feeds.

    Args:
        inverter_power_in_watt: The inverter's rated power, in W.
        system_id: The bslib system.

    Returns:
        The battery, the set-point output and the step values.
    """
    parameters = SimulationParameters.one_day_only(2021, 60)
    config = advanced_battery_bslib.BatteryConfig(
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        component_id=ComponentID(name="Battery"),
        system_id=system_id,
        custom_pv_inverter_power_generic_in_watt=inverter_power_in_watt,
        custom_battery_capacity_generic_in_kilowatt_hour=10.0,
    )
    battery = advanced_battery_bslib.Battery(config=config, my_simulation_parameters=parameters)
    set_point = cp.ComponentOutput(
        "SetPoint", "LoadingPowerInput", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, component_id=ComponentID("SetPoint")
    )
    battery.loading_power_input_channel.source_output = set_point
    fft.add_global_index_of_components([battery, set_point])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([battery, set_point]))
    return battery, set_point, stsv


class TestStoredEnergyAndLosses:
    """The battery publishes the change of its stored energy, and its OPEX losses subtract it."""

    #: The capacity of the battery of :func:`battery_with_set_point_input`, in Wh.
    CAPACITY_IN_WATT_HOUR = 10_000.0

    @staticmethod
    def run_steps(set_points_in_watt: List[float], state_of_charge_at_start: float) -> Tuple[
        advanced_battery_bslib.Battery, List[cp.ComponentOutput], pd.DataFrame
    ]:
        """Step the battery once per set point, from the given start, and collect every output per step.

        Args:
            set_points_in_watt: The AC set point of each step, in W; positive charges.
            state_of_charge_at_start: The state of charge before the first step.

        Returns:
            The battery, its outputs in column order, and one row of output values per step.
        """
        battery, set_point, stsv = battery_with_set_point_input()
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=state_of_charge_at_start)
        rows = []
        for timestep, set_point_in_watt in enumerate(set_points_in_watt):
            stsv.values[set_point.global_index] = set_point_in_watt
            battery.i_save_state()
            battery.i_simulate(timestep, stsv, False)
            battery.i_save_state()
            rows.append([stsv.values[output.global_index] for output in battery.outputs])
        return battery, list(battery.outputs), pd.DataFrame(rows)

    @pytest.mark.base
    def test_the_stored_energy_increase_sums_to_the_change_of_the_state_of_charge(self) -> None:
        """Catches a stored-energy output that is not the step's state-of-charge change times the capacity.

        One hour of charging at 4 kW from 0.2, then half an hour of discharging at 3 kW: summed over the run the output
        must be the final minus the initial state of charge times the 10 kWh capacity, read from the published state
        of charge.
        """
        battery, outputs, frame = self.run_steps([4000.0] * 60 + [-3000.0] * 30, state_of_charge_at_start=0.2)
        state_of_charge_column = outputs.index(battery.state_of_charge_channel)
        increase_column = outputs.index(battery.stored_energy_increase_channel)
        assert len(frame) == 90
        expected_in_watt_hour = (frame.iloc[-1, state_of_charge_column] - 0.2) * self.CAPACITY_IN_WATT_HOUR
        assert expected_in_watt_hour > 1000.0  # the run must leave the battery clearly fuller
        # The per-step increases add up exactly to the state-of-charge change; 1e-9 absorbs float summation only.
        assert frame.iloc[:, increase_column].sum() == pytest.approx(expected_in_watt_hour, rel=1e-9)

    @pytest.mark.base
    def test_energy_the_battery_still_holds_at_the_end_is_not_booked_as_a_loss(self) -> None:
        """Catches the OPEX losses booking the charge the battery ends with as lost electricity.

        Two hours of charging at 4 kW from empty and nothing discharged: the old formula, charged minus discharged,
        reports all of the charged energy as lost. The losses are what was charged minus what the cells hold more at
        the end, which for bslib's SG1 at 4 kW is a few percent of the charge, not all of it.
        """
        battery, outputs, frame = self.run_steps([4000.0] * 120, state_of_charge_at_start=0.0)
        ac_power_column = outputs.index(battery.ac_battery_power_channel)
        charged_in_kilowatt_hour = round(frame.iloc[:, ac_power_column].sum() * 60 / 3.6e6, 1)
        stored_in_kilowatt_hour = round(
            frame.iloc[-1, outputs.index(battery.state_of_charge_channel)] * self.CAPACITY_IN_WATT_HOUR / 1e3, 1
        )
        opex = battery.get_cost_opex(all_outputs=outputs, postprocessing_results=frame)
        assert charged_in_kilowatt_hour == pytest.approx(8.0, abs=0.05)
        # Both sides are rounded to 0.1 kWh, so the expected losses are exact up to that rounding.
        expected_losses_in_kilowatt_hour = charged_in_kilowatt_hour - stored_in_kilowatt_hour
        assert opex.total_consumption_in_kwh == pytest.approx(expected_losses_in_kilowatt_hour, abs=0.11)
        assert 0.0 < opex.total_consumption_in_kwh < 0.2 * charged_in_kilowatt_hour

    @staticmethod
    def bare_kpi_preparation(battery: advanced_battery_bslib.Battery) -> KpiPreparation:
        """Build a KPI preparation that knows only the battery's simulation parameters.

        ``KpiPreparation.__init__`` needs a finished simulation; the filter and the battery KPIs read only the time
        step, so the object is created without the constructor.

        Args:
            battery: The battery whose simulation parameters the preparation reads.

        Returns:
            The preparation, ready for direct calls of its filter and its battery KPIs.
        """
        preparation = KpiPreparation.__new__(KpiPreparation)
        preparation.simulation_parameters = battery.my_simulation_parameters
        return preparation

    @pytest.mark.base
    def test_the_battery_kpis_subtract_the_stored_energy_the_filter_collects(self) -> None:
        """Catches the KPI filter not collecting the battery's stored-energy output into the losses.

        The battery's real outputs go through ``filter_results_according_to_postprocessing_flags`` and then
        ``compute_battery_kpis``: one hour of charging at 4 kW from empty, then half an hour of discharging at 3 kW.
        The losses must be charged minus discharged minus the state-of-charge change times the capacity, a few percent
        of the charge, not the energy the battery still holds.
        """
        battery, outputs, frame = self.run_steps([4000.0] * 60 + [-3000.0] * 30, state_of_charge_at_start=0.0)
        preparation = self.bare_kpi_preparation(battery)
        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=outputs, results=frame, building_objects_in_district=battery.component_id.building_label
        )
        charged, discharged, losses = preparation.compute_battery_kpis(result_dataframe=filtered)
        stored_increase_in_kilowatt_hour = (
            frame.iloc[-1, outputs.index(battery.state_of_charge_channel)] * self.CAPACITY_IN_WATT_HOUR / 1e3
        )
        assert stored_increase_in_kilowatt_hour > 1.0  # the run must leave the battery clearly fuller
        assert losses == pytest.approx(charged - discharged - stored_increase_in_kilowatt_hour, rel=1e-9)
        assert 0.0 < losses < 0.2 * charged

    @pytest.mark.base
    def test_the_kpi_filter_refuses_a_battery_without_its_stored_energy_output(self) -> None:
        """Catches a battery whose stored energy is missing from the KPIs silently booking what it holds as lost."""
        battery, outputs, frame = self.run_steps([4000.0] * 10, state_of_charge_at_start=0.0)
        increase_column = outputs.index(battery.stored_energy_increase_channel)
        increase = battery.stored_energy_increase_channel
        outputs_without_increase = [output for output in outputs if output is not increase]
        frame_without_increase = frame.drop(columns=frame.columns[increase_column])
        preparation = self.bare_kpi_preparation(battery)
        with pytest.raises(ValueError, match="STORED_ENERGY_INCREASE"):
            preparation.filter_results_according_to_postprocessing_flags(
                all_outputs=outputs_without_increase,
                results=frame_without_increase,
                building_objects_in_district=battery.component_id.building_label,
            )

    @pytest.mark.base
    def test_the_opex_refuses_outputs_without_the_stored_energy_output(self) -> None:
        """Catches the OPEX falling back to charged minus discharged when its stored-energy output is not passed."""
        battery, outputs, frame = self.run_steps([4000.0] * 10, state_of_charge_at_start=0.0)
        increase_column = outputs.index(battery.stored_energy_increase_channel)
        increase = battery.stored_energy_increase_channel
        outputs_without_increase = [output for output in outputs if output is not increase]
        frame_without_increase = frame.drop(columns=frame.columns[increase_column])
        with pytest.raises(ValueError, match="STORED_ENERGY_INCREASE"):
            battery.get_cost_opex(all_outputs=outputs_without_increase, postprocessing_results=frame_without_increase)

    @pytest.mark.base
    def test_a_battery_that_barely_cycles_books_its_small_loss_and_the_opex_equals_the_kpi(self) -> None:
        """Catches the OPEX losses rounding each energy before subtracting, which books a negative loss.

        Six minutes of charging at 1.4 kW from half full, then four minutes of discharging at 1 kW: about 0.14 kWh
        charged, 0.067 kWh discharged and 0.051 kWh more stored, a loss of about 0.02 kWh. Rounding the three terms to
        0.1 kWh first gives 0.1 - 0.1 - 0.1 = -0.1 kWh, a negative consumption, cost and CO2. The OPEX loss must be the
        KPI "Battery losses" rounded to the OPEX table's 0.01 kWh, and above zero.
        """
        battery, outputs, frame = self.run_steps([1400.0] * 6 + [-1000.0] * 4, state_of_charge_at_start=0.5)
        preparation = self.bare_kpi_preparation(battery)
        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=outputs, results=frame, building_objects_in_district=battery.component_id.building_label
        )
        _, _, kpi_losses_in_kilowatt_hour = preparation.compute_battery_kpis(result_dataframe=filtered)
        opex = battery.get_cost_opex(all_outputs=outputs, postprocessing_results=frame)
        assert 0.01 < kpi_losses_in_kilowatt_hour < 0.05  # the scenario must stay a nearly idle battery
        assert opex.total_consumption_in_kwh == round(kpi_losses_in_kilowatt_hour, 2)
        assert opex.opex_energy_cost_in_euro > 0.0
        assert opex.co2_footprint_in_kg > 0.0
        # The config keeps the energies rounded to 0.1 kWh for the aging count.
        assert battery.battery_config.charge_in_kwh == pytest.approx(0.1)
        assert battery.battery_config.discharge_in_kwh == pytest.approx(0.1)


@pytest.mark.base
@pytest.mark.parametrize(
    "ac_power_in_watt, dc_power_in_watt, stored_energy_increase_in_watt_hour, expected",
    [
        (1000.0, 950.0, 930.0, (50.0, 20.0)),  # charging for an hour
        (-1000.0, -1060.0, -1080.0, (60.0, 20.0)),  # discharging for an hour
        (0.0, 0.0, 0.0, (0.0, 0.0)),  # idle
    ],
)
def test_the_losses_are_the_differences_of_the_three_published_numbers(
    ac_power_in_watt: float,
    dc_power_in_watt: float,
    stored_energy_increase_in_watt_hour: float,
    expected: Tuple[float, float],
) -> None:
    """Catches a sign or a unit error between the battery's AC, DC and stored-energy outputs in its two losses.

    The inverter loss is the AC power minus the DC power, the cell loss the DC power minus the stored energy's
    increase divided by the step's duration; with both, the battery's balance closes in W. An error would show in the
    energy balance as a battery that does not close.
    """
    seconds_per_timestep = 3600.0
    inverter_loss_in_watt, cell_loss_in_watt = advanced_battery_bslib.Battery.losses_in_watt(
        ac_power_in_watt=ac_power_in_watt,
        dc_power_in_watt=dc_power_in_watt,
        stored_energy_increase_in_watt_hour=stored_energy_increase_in_watt_hour,
        seconds_per_timestep=seconds_per_timestep,
    )
    assert (inverter_loss_in_watt, cell_loss_in_watt) == pytest.approx(expected)
    charging_in_watt, discharging_in_watt = max(ac_power_in_watt, 0.0), max(-ac_power_in_watt, 0.0)
    stored_energy_increase_in_watt = stored_energy_increase_in_watt_hour * 3600.0 / seconds_per_timestep
    residual_in_watt = (
        charging_in_watt - discharging_in_watt - inverter_loss_in_watt - cell_loss_in_watt - stored_energy_increase_in_watt
    )
    assert residual_in_watt == pytest.approx(0.0)
    quarter_hour_losses_in_watt = advanced_battery_bslib.Battery.losses_in_watt(
        ac_power_in_watt=ac_power_in_watt,
        dc_power_in_watt=dc_power_in_watt,
        stored_energy_increase_in_watt_hour=stored_energy_increase_in_watt_hour / 4.0,
        seconds_per_timestep=900.0,
    )
    assert quarter_hour_losses_in_watt == pytest.approx(expected)


class TestMeasuredIdleLosses:
    """The generic battery loses a fixed idle loss whatever its rating and draws a standby power while it idles."""

    @staticmethod
    def discharge_efficiency(inverter_power_in_watt: float, ac_output_in_watt: float) -> float:
        """Return the battery's AC output over the DC power it takes from its cells in one 60 s step, half charged.

        Args:
            inverter_power_in_watt: The inverter's rated power, in W.
            ac_output_in_watt: The AC power the battery is asked to discharge, in W; positive.

        Returns:
            The discharge efficiency, as a share.
        """
        battery, set_point, stsv = battery_with_set_point_input(inverter_power_in_watt=inverter_power_in_watt)
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.5)
        stsv.values[set_point.global_index] = -ac_output_in_watt
        battery.i_simulate(0, stsv, False)
        ac_in_watt = stsv.values[battery.ac_battery_power_channel.global_index]
        dc_in_watt = stsv.values[battery.dc_battery_power_channel.global_index]
        assert ac_in_watt == pytest.approx(-ac_output_in_watt)
        return ac_in_watt / dc_in_watt

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("inverter_power_in_watt", "ac_output_in_watt", "lowest", "highest"),
        [
            # HTW Berlin and aquu, Stromspeicher-Inspektion 2026, p. 22: at 100 W the 10 kW inverters reach 66 % to 86 %,
            (10_000.0, 100.0, 0.66, 0.86),
            # the 4.6 kW inverters 75 % to 84 %,
            (4_600.0, 100.0, 0.75, 0.84),
            # and at 300 W the 10 kW inverters lose 6 % to 21 %.
            (10_000.0, 300.0, 0.79, 0.94),
        ],
    )
    def test_the_part_load_efficiency_lies_in_the_measured_range(
        self, inverter_power_in_watt: float, ac_output_in_watt: float, lowest: float, highest: float
    ) -> None:
        """Catches an idle loss that scales with the rating again: SG1's own 193 W at 10 kW could not discharge 100 W.

        With the fixed 30 W idle loss both classes discharge 100 W at about 77 % and 300 W at about 91 %.
        """
        efficiency = self.discharge_efficiency(inverter_power_in_watt, ac_output_in_watt)
        assert lowest <= efficiency <= highest

    @pytest.mark.base
    @pytest.mark.parametrize("inverter_power_in_watt", [2500.0, 5000.0, 11136.14])
    def test_the_minimum_power_is_the_idle_loss_at_any_rating(self, inverter_power_in_watt: float) -> None:
        """Catches a minimum power that still scales with the rating, which sends small night loads to the grid.

        The battery discharges 31 W and charges 31 W, just above the 30 W idle loss, and idles at 29 W, just below it:
        then its AC power is its standby draw alone.
        """
        for set_point_in_watt, expected_in_watt in ((-31.0, -31.0), (31.0, 31.0), (-29.0, 0.0), (29.0, 0.0)):
            battery, set_point, stsv = battery_with_set_point_input(inverter_power_in_watt=inverter_power_in_watt)
            battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.5)
            stsv.values[set_point.global_index] = set_point_in_watt
            battery.i_simulate(0, stsv, False)
            ac_in_watt = stsv.values[battery.ac_battery_power_channel.global_index]
            standby_in_watt = stsv.values[battery.standby_power_channel.global_index]
            assert ac_in_watt - standby_in_watt == pytest.approx(expected_in_watt)

    @pytest.mark.base
    @pytest.mark.parametrize(("state_of_charge", "expected_standby_in_watt"), [(0.0, 16.0), (0.5, 4.0), (1.0, 4.0)])
    def test_an_idle_battery_draws_its_standby_power_on_its_own_output(
        self, state_of_charge: float, expected_standby_in_watt: float
    ) -> None:
        """Catches a standby draw that misses its port, its own output or the heat it ends as where the battery stands.

        Asked for nothing, the generic battery draws 16 W when empty and 4 W when charged (HTW 2025 §2.6) from the
        house through its charging port, tells so on its standby output, moves nothing into its cells, loses nothing
        in its inverter or cells, and releases that standby power as heat out of the house from its unheated space.
        """
        battery, set_point, stsv = battery_with_set_point_input()
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=state_of_charge)
        stsv.values[set_point.global_index] = 0.0
        battery.i_simulate(0, stsv, False)

        def value(channel: cp.ComponentOutput) -> float:
            return float(stsv.values[channel.global_index])

        assert value(battery.standby_power_channel) == pytest.approx(expected_standby_in_watt)
        assert value(battery.ac_battery_power_channel) == pytest.approx(expected_standby_in_watt)
        assert value(battery.charging_power_channel) == pytest.approx(expected_standby_in_watt)
        assert value(battery.dc_battery_power_channel) == 0.0
        assert value(battery.inverter_loss_channel) == 0.0
        assert value(battery.cell_loss_channel) == 0.0
        assert value(battery.heat_loss_channel) == pytest.approx(expected_standby_in_watt)
        assert value(battery.heat_to_heated_zone_channel) == 0.0
        assert value(battery.state_of_charge_channel) == state_of_charge

    @pytest.mark.base
    def test_a_running_battery_draws_no_standby_power(self) -> None:
        """Catches a standby draw added to a step in which the battery charges or discharges."""
        for set_point_in_watt in (2000.0, -2000.0):
            battery, set_point, stsv = battery_with_set_point_input()
            battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.5)
            stsv.values[set_point.global_index] = set_point_in_watt
            battery.i_simulate(0, stsv, False)
            assert stsv.values[battery.standby_power_channel.global_index] == 0.0
            assert stsv.values[battery.ac_battery_power_channel.global_index] == pytest.approx(set_point_in_watt)

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("inverter_power_in_watt", "expected_coefficient_in_watt_per_kilowatt"), [(5000.0, 6.0), (10_000.0, 3.0), (2500.0, 12.0)]
    )
    def test_the_generic_system_gets_the_fixed_idle_loss_and_the_standby_draw(
        self, inverter_power_in_watt: float, expected_coefficient_in_watt_per_kilowatt: float
    ) -> None:
        """Catches a constant coefficient that bslib does not scale back to 30 W, or a standby draw left at SG1's 0 W.

        bslib multiplies the coefficient by the rating in kW, so 30 W needs 6 W per kW at 5 kW and 3 W per kW at 10 kW.
        """
        battery = advanced_battery_bslib.BslibMeasuredIdleLosses.ac_battery(
            system_id="SG1", inverter_power_in_watt=inverter_power_in_watt, capacity_in_kilowatt_hour=10.0
        )
        # pylint: disable=protected-access  # the adapter's whole job is these private bslib attributes
        assert battery._AC2BAT_C_IN == pytest.approx(expected_coefficient_in_watt_per_kilowatt)
        assert battery._BAT2AC_C_OUT == pytest.approx(expected_coefficient_in_watt_per_kilowatt)
        assert battery._P_AC2BAT_MIN == battery._P_BAT2AC_MIN == 30.0
        assert battery._P_SYS_SOC0_AC == 16.0
        assert battery._P_SYS_SOC1_AC == 4.0
        assert battery._ETA_BAT == pytest.approx(0.95)  # SG1's cell efficiency stays
        # pylint: enable=protected-access

    @pytest.mark.base
    def test_ac_battery_refuses_non_positive_inverter_power_for_generic_system(self) -> None:
        """Catches a zero or negative generic inverter rating causing ZeroDivisionError or inverted scaling."""
        for bad_power in (0.0, -500.0, float("nan")):
            with pytest.raises(ValueError, match="inverter_power_in_watt"):
                advanced_battery_bslib.BslibMeasuredIdleLosses.ac_battery(
                    system_id="SG1", inverter_power_in_watt=bad_power, capacity_in_kilowatt_hour=10.0
                )

    @pytest.mark.base
    def test_a_tested_system_keeps_its_own_lab_parameters(self) -> None:
        """Catches the generic idle loss and standby written over a lab-measured system such as S2 (Siemens Junelight)."""
        battery = advanced_battery_bslib.BslibMeasuredIdleLosses.ac_battery(
            system_id="S2", inverter_power_in_watt=5000.0, capacity_in_kilowatt_hour=10.0
        )
        # pylint: disable=protected-access  # the adapter's whole job is these private bslib attributes
        assert battery._P_AC2BAT_MIN == pytest.approx(35.85)
        assert battery._P_SYS_SOC0_AC == pytest.approx(12.1)
        assert battery._P_SYS_SOC1_AC == pytest.approx(14.9)
        # pylint: enable=protected-access


@pytest.mark.base
@pytest.mark.parametrize(
    ("ac_power_in_watt", "dc_power_in_watt", "expected_in_watt"),
    [
        (16.0, 0.0, 16.0),  # the generic system idling
        (14.9, -0.1, 14.9),  # S2 full: its battery management takes 0.1 W from the cells
        (1000.0, 950.0, 0.0),  # charging
        (-1000.0, -1060.0, 0.0),  # discharging
        (0.0, 0.0, 0.0),  # idle without a standby draw
    ],
)
def test_the_standby_power_is_a_positive_ac_power_without_dc_power_into_the_cells(
    ac_power_in_watt: float, dc_power_in_watt: float, expected_in_watt: float
) -> None:
    """Catches a standby draw taken for charging, or a charging or discharging step taken for standby."""
    assert advanced_battery_bslib.Battery.standby_power_in_watt(
        ac_power_in_watt=ac_power_in_watt, dc_power_in_watt=dc_power_in_watt
    ) == pytest.approx(expected_in_watt)


class TestStandbyInTheKpisAndTheOpex:
    """The battery reports its standby energy as a KPI of its own; the charging KPI leaves it out, the OPEX prices it."""

    @pytest.mark.base
    def test_the_standby_energy_is_reported_apart_and_not_counted_in_the_charging(self) -> None:
        """Catches a standby draw booked as charging, which lowers the round trip, or one the KPIs' consumption misses.

        Two hours of charging at 2 kW, twenty-five hours of charged idling (4 W = 0.10 kWh), and an hour and a half
        of discharging at 2 kW: the standby KPI is 0.1 kWh, the building's battery KPIs count 4 kWh charged and 3 kWh
        discharged (round trip 75 %), and the 0.10 kWh count with the building's consumption.
        """
        battery, outputs, frame = TestStoredEnergyAndLosses.run_steps([2000.0] * 120 + [0.0] * 1500 + [-2000.0] * 90, 0.2)
        entries = {entry.name: entry.value for entry in battery.get_component_kpi_entries(outputs, frame)}
        assert entries == {advanced_battery_bslib.Battery.STANDBY_ENERGY_KPI: pytest.approx(0.1)}
        standby_in_kilowatt_hour = frame.iloc[:, outputs.index(battery.standby_power_channel)].sum() * 60 / 3.6e6
        assert standby_in_kilowatt_hour == pytest.approx(0.10)
        preparation = TestStoredEnergyAndLosses.bare_kpi_preparation(battery)
        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=outputs, results=frame, building_objects_in_district=battery.component_id.building_label
        )
        charged, discharged, _ = preparation.compute_battery_kpis(result_dataframe=filtered)
        assert (charged, discharged) == pytest.approx((4.0, 3.0))
        assert filtered["total_consumption"].sum() * 60 / 3.6e6 == pytest.approx(standby_in_kilowatt_hour)

    @pytest.mark.base
    def test_get_component_kpi_entries_refuses_missing_standby_output(self) -> None:
        """Catches missing StandbyPowerInWatt silently reporting 0.0 kWh instead of failing loudly."""
        battery, outputs, frame = TestStoredEnergyAndLosses.run_steps([0.0] * 10, 0.5)
        without_standby = [out for out in outputs if out is not battery.standby_power_channel]
        with pytest.raises(ValueError, match="StandbyPowerInWatt"):
            battery.get_component_kpi_entries(without_standby, frame)

    @pytest.mark.base
    def test_the_opex_prices_the_standby_with_the_round_trip_loss_and_excludes_it_from_cycle_aging(self) -> None:
        """Catches OPEX omitting standby or billing idle standby as cell cycling in ``config.charge_in_kwh``.

        An hour of charging at 2 kW (2.0 kWh) and twenty-five hours of charged idling (4 W = 0.10 kWh):
        the lost electricity priced in OPEX includes the 0.10 kWh standby (~0.19 kWh total), while
        ``battery.battery_config.charge_in_kwh`` excludes standby and stays at 2.0 kWh so idle hours do not
        inflate virtual full charge cycles.
        """
        battery, outputs, frame = TestStoredEnergyAndLosses.run_steps([2000.0] * 60 + [0.0] * 1500, 0.5)
        opex = battery.get_cost_opex(all_outputs=outputs, postprocessing_results=frame)
        assert battery.battery_config.charge_in_kwh == pytest.approx(2.0)
        assert opex.total_consumption_in_kwh == pytest.approx(0.20, abs=0.005)


class TestTheDischargeStopsAtEmpty:
    """The battery caps a discharge at what its cells hold, so it never goes below empty (bead 4g9.82)."""

    #: SG1 with 10 kWh and 5 kW and the 30 W idle loss, as the adapter reads it.
    PARAMETERS = advanced_battery_bslib.BslibDischargingParameters(
        capacity_in_watt_hour=10_000.0,
        quadratic_loss_coefficient_per_watt=37.57 * 5 / 5000.0**2,
        linear_loss_coefficient=-3.56 * 5 / 5000.0,
        constant_loss_in_watt=30.0,
        cell_round_trip_efficiency=0.95,
        peripheral_power_in_watt=0.0,
    )

    @pytest.mark.base
    def test_the_adapter_reads_the_discharge_loss_of_the_generic_system(self) -> None:
        """Catches a loss read without the generic system's scaling by the rating, or the old size-scaled idle loss."""
        battery = battery_with_set_point_input()[0]
        assert battery.discharging_parameters == pytest.approx(self.PARAMETERS)

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("state_of_charge", "seconds_per_timestep", "expected_in_watt"),
        [
            (0.001, 900, 9.0187),  # 38.99 W of DC, less the 30 W idle loss and the small part-load terms
            (0.5, 60, 141_797.71),  # far above the 5 kW rating: the rating limits, not the content
            (0.0, 900, 0.0),
            (-0.001, 900, 0.0),
            (0.00076, 900, 0.0),  # 29.6 W of DC do not cover the idle loss
        ],
    )
    def test_every_largest_discharge_of_the_table(self, state_of_charge: float, seconds_per_timestep: int, expected_in_watt: float) -> None:
        """Catches a cap that lets the DC withdrawal exceed the content, or that cuts a discharge the content allows."""
        largest_in_watt = advanced_battery_bslib.Battery.largest_discharging_power_in_watt(
            self.PARAMETERS, state_of_charge=state_of_charge, seconds_per_timestep=seconds_per_timestep
        )
        assert largest_in_watt == pytest.approx(expected_in_watt, rel=1e-5)

    @pytest.mark.base
    def test_the_largest_discharge_empties_the_cells_exactly(self) -> None:
        """Catches a root of the wrong sign or scale: the DC power of the cap draws exactly the stored energy."""
        parameters = self.PARAMETERS
        largest_in_watt = advanced_battery_bslib.Battery.largest_discharging_power_in_watt(
            parameters, state_of_charge=0.01, seconds_per_timestep=900
        )
        dc_in_watt = (
            largest_in_watt
            + parameters.quadratic_loss_coefficient_per_watt * largest_in_watt**2
            + parameters.linear_loss_coefficient * largest_in_watt
            + parameters.constant_loss_in_watt
        )
        assert dc_in_watt * 900 / 3600 / 0.95**0.5 == pytest.approx(100.0)

    @pytest.mark.base
    def test_a_loss_without_a_quadratic_term_has_a_linear_cap(self) -> None:
        """Catches a division by a zero quadratic coefficient."""
        parameters = dataclasses.replace(self.PARAMETERS, quadratic_loss_coefficient_per_watt=0.0, linear_loss_coefficient=0.0)
        largest_in_watt = advanced_battery_bslib.Battery.largest_discharging_power_in_watt(
            parameters, state_of_charge=0.01, seconds_per_timestep=3600
        )
        assert largest_in_watt == pytest.approx(100.0 * 0.95**0.5 - 30.0)

    @pytest.mark.base
    def test_a_step_length_that_is_not_positive_is_refused(self) -> None:
        """Catches a zero step length turning into an infinite discharge."""
        with pytest.raises(ValueError, match="positive"):
            advanced_battery_bslib.Battery.largest_discharging_power_in_watt(
                self.PARAMETERS, state_of_charge=0.5, seconds_per_timestep=0
            )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("field_name", "value"),
        [
            ("capacity_in_watt_hour", 0.0),
            ("cell_round_trip_efficiency", 1.2),
            ("quadratic_loss_coefficient_per_watt", -1e-6),
            ("linear_loss_coefficient", -1.0),
            ("constant_loss_in_watt", float("nan")),
        ],
    )
    def test_parameters_without_a_meaningful_cap_are_refused(self, field_name: str, value: float) -> None:
        """Catches a NaN or a falling loss that would give the cap no root, or the wrong one."""
        with pytest.raises(ValueError, match="bslib battery"):
            dataclasses.replace(self.PARAMETERS, **{field_name: value})

    @pytest.mark.base
    def test_a_battery_discharged_hard_at_900_s_stops_at_empty_and_takes_nothing_from_the_grid(self) -> None:
        """Catches the bead's case: SG1 with 10 kWh at 900 s went below 0 (e.g. -0.000376 from soc=0.005) without the cap.

        From 0.5 % (where un-clamped bslib's 90 % AC cap would drive soc negative on step 0) the battery is asked
        for 5 kW, then 300 W, for twenty steps of 900 s each: the clamp engages on step 0, state_of_charge never
        falls below 0, and once empty it takes nothing beyond its standby draw.
        """
        parameters = SimulationParameters.one_day_only(2021, 900)
        config = advanced_battery_bslib.BatteryConfig(
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
            component_id=ComponentID(name="Battery"),
            custom_pv_inverter_power_generic_in_watt=5000.0,
            custom_battery_capacity_generic_in_kilowatt_hour=10.0,
        )
        battery = advanced_battery_bslib.Battery(config=config, my_simulation_parameters=parameters)
        set_point = cp.ComponentOutput(
            "SetPoint", "LoadingPowerInput", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, component_id=ComponentID("SetPoint")
        )
        battery.loading_power_input_channel.source_output = set_point
        fft.add_global_index_of_components([battery, set_point])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([battery, set_point]))
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.005)
        for timestep, set_point_in_watt in enumerate([-5000.0] * 2 + [-300.0] * 18):
            stsv.values[set_point.global_index] = set_point_in_watt
            battery.i_save_state()
            battery.i_simulate(timestep, stsv, False)
            battery.i_save_state()
            assert stsv.values[battery.state_of_charge_channel.global_index] >= 0.0
            standby_in_watt = stsv.values[battery.standby_power_channel.global_index]
            assert stsv.values[battery.ac_battery_power_channel.global_index] <= standby_in_watt
        assert battery.state.state_of_charge < 1e-4

    @pytest.mark.base
    @pytest.mark.parametrize("system_id", ["SG1", "S2"])
    def test_hard_charging_near_full_never_exceeds_state_of_charge_one(self, system_id: str) -> None:
        """Confirms bead 4g9.82 AC2: neither generic SG1 nor tested S2 can overcharge past soc = 1.0."""
        for start_soc in (0.99, 0.999, 1.0):
            battery, set_point, stsv = battery_with_set_point_input(system_id=system_id)
            battery.state = advanced_battery_bslib.BatteryState(state_of_charge=start_soc)
            stsv.values[set_point.global_index] = 10_000.0
            battery.i_simulate(0, stsv, False)
            assert stsv.values[battery.state_of_charge_channel.global_index] <= 1.0

    @pytest.mark.base
    def test_tested_system_s2_keeps_its_parameters_stops_at_empty_and_handles_dc_standby_near_zero(self) -> None:
        """Covers is_generic=False, peripheral_power_in_watt, and S2's 0.1 W DC standby near empty."""
        battery, set_point, stsv = battery_with_set_point_input(system_id="S2")
        assert battery.discharging_parameters.peripheral_power_in_watt == pytest.approx(1.0)

        # Idle empty vs charged standby from S2's lab row
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.0)
        stsv.values[set_point.global_index] = 0.0
        battery.i_simulate(0, stsv, False)
        assert stsv.values[battery.standby_power_channel.global_index] == pytest.approx(12.1)

        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.5)
        battery.i_simulate(1, stsv, False)
        assert stsv.values[battery.standby_power_channel.global_index] == pytest.approx(14.9)

        # Hard discharge near empty stays >= 0
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=0.005)
        stsv.values[set_point.global_index] = -5000.0
        battery.i_simulate(2, stsv, False)
        assert stsv.values[battery.state_of_charge_channel.global_index] >= 0.0

        # Idling at tiny SOC where S2's _P_SYS_SOC1_DC = 0.1 W crosses 0 in 60 s clamps cleanly with closed balance
        battery.state = advanced_battery_bslib.BatteryState(state_of_charge=1e-7)
        stsv.values[set_point.global_index] = 0.0
        battery.i_simulate(3, stsv, False)
        assert stsv.values[battery.state_of_charge_channel.global_index] == 0.0
        ac_w = stsv.values[battery.ac_battery_power_channel.global_index]
        stored_w = stsv.values[battery.stored_energy_increase_channel.global_index] * 3600.0 / 60.0
        heat_w = stsv.values[battery.heat_loss_channel.global_index]
        assert ac_w - stored_w == pytest.approx(heat_w, abs=1e-9)
