"""Airing is a ventilation heat flow the building books, open for the share of the step that ends at the closing temperature.

Open windows raise the indoor air node's ventilation conductance by an air-change rate for the open share of the step,
solved from the 5R1C equations so the air cools toward ``BuildingConfig.window_closing_temperature_in_celsius`` (or
saturates at a fully open step); the removed heat leaves on its own loss port, the published air temperature is the
solve's, and 60 s and 900 s steps agree on the airing heat and the overheating hours
(hisim-airing-books-no-heat-uws3). When the windows open is tested in ``tests/test_building_window_opening.py``.
"""

import dataclasses
import math
from typing import Dict, List, NamedTuple, Optional

import pytest

from hisim import component as cp
from hisim.caching import CacheSettings
from hisim.components.air_conditioner import (
    AirConditionerController,
    AirConditionerControllerConfig,
    AirConditionerControllerMode,
    AirConditionerControllerState,
)
from hisim.components.building import Building, BuildingConfig, BuildingInformation
from hisim.components.weather import Weather
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_building_one_day_snapshot import OneDaySnapshot, SyntheticDayProfiles


@pytest.fixture(name="redirected_solar_gain_cache")
def fixture_redirected_solar_gain_cache(tmp_path, monkeypatch) -> None:
    """Send the building's solar-gain cache into a temporary directory, so the test writes nothing into the tree."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))



class SingleAiringStep:
    """Drives one building through one step of the synthetic day after placing its state at a chosen temperature."""

    @staticmethod
    def config(
        *,
        variant_name: str = OneDaySnapshot.DEFAULT_VARIANT_NAME,
        initial_internal_temperature_in_celsius: float = 19.0,
        window_closing_temperature_in_celsius: float = 22.0,
        enable_opening_windows: bool = True,
    ) -> BuildingConfig:
        """Return the snapshot config with the initial, closing and opening fields set."""
        return dataclasses.replace(
            OneDaySnapshot.config_for(variant_name),
            initial_internal_temperature_in_celsius=initial_internal_temperature_in_celsius,
            window_closing_temperature_in_celsius=window_closing_temperature_in_celsius,
            enable_opening_windows=enable_opening_windows,
        )

    @staticmethod
    def run(
        config,
        *,
        timestep: int,
        indoor_air_temperature_in_celsius: float,
        thermal_mass_temperature_in_celsius: float,
        delivered_heat_in_watt: float,
        is_heating_season: bool = False,
        variant_name: str = OneDaySnapshot.DEFAULT_VARIANT_NAME,
        force_convergence: bool = False,
        outside_temperature_in_celsius: Optional[float] = None,
    ) -> Dict[str, float]:
        """Simulate one step and return every output, with the state placed before save and restore."""
        building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())
        building.set_sim_repo(OneDaySnapshot.repository_with_synthetic_weather())
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, variant_name)
        fft.add_global_index_of_components([*source_outputs.values(), building])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))
        building.i_prepare_simulation()
        input_vectors = OneDaySnapshot.input_vectors_for(variant_name)
        for channel_name, source_output in source_outputs.items():
            stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
        stsv.values[source_outputs["heating_season_channel"].global_index] = 1.0 if is_heating_season else 0.0
        stsv.values[source_outputs["thermal_power_delivered_channel"].global_index] = delivered_heat_in_watt
        if outside_temperature_in_celsius is not None:
            stsv.values[source_outputs["temperature_outside_channel"].global_index] = outside_temperature_in_celsius
        building.state.indoor_air_temperature_in_celsius = indoor_air_temperature_in_celsius
        building.state.thermal_mass_temperature_in_celsius = thermal_mass_temperature_in_celsius
        building.i_save_state()
        building.i_restore_state()
        building.i_simulate(timestep, stsv, force_convergence)
        return OneDaySnapshot.read_outputs(building, stsv)


@pytest.mark.base
def test_the_airing_conductance_is_the_air_change_rate_times_the_air_volume() -> None:
    """Eight air changes an hour over 300 m3 is 0.34 * 8 * 300 = 816 W/K, on the same air capacity as ventilation."""
    assert Building.AIRING_AIR_CHANGE_RATE_PER_HOUR == 8.0
    assert BuildingInformation.airing_conductance_in_watt_per_kelvin(
        air_change_rate_per_hour=8.0, air_volume_in_m3=300.0
    ) == pytest.approx(816.0)
    building = Building(
        config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
    )
    information = building.my_building_information
    expected_air_volume_in_m3 = float(information.buildingdata_ref["h_room"].values[0]) * information.scaled_conditioned_floor_area_in_m2
    assert information.air_volume_in_m3 == pytest.approx(expected_air_volume_in_m3)
    assert building.airing_conductance_in_watt_per_kelvin == pytest.approx(
        BuildingInformation.HEAT_CAPACITY_OF_AIR_PER_VOLUME_IN_WATT_HOUR_PER_M3_PER_KELVIN
        * Building.AIRING_AIR_CHANGE_RATE_PER_HOUR
        * information.air_volume_in_m3
    )


@pytest.mark.base
def test_the_window_closing_temperature_is_its_own_config_field() -> None:
    """The closing temperature defaults to 22 C, and changing the initial temperature leaves it and the opening rule alone."""
    config = OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    assert config.window_closing_temperature_in_celsius == 22.0
    with_other_start = dataclasses.replace(config, initial_internal_temperature_in_celsius=19.0)
    assert with_other_start.window_closing_temperature_in_celsius == 22.0
    assert Building.occupants_open_the_windows(
        is_heating_season=False,
        window_closing_temperature_in_celsius=with_other_start.window_closing_temperature_in_celsius,
        set_cooling_temperature_in_celsius=25.0,
        indoor_air_temperature_in_celsius=25.5,
        outside_temperature_in_celsius=18.0,
    )
    assert not Building.occupants_open_the_windows(
        is_heating_season=False,
        window_closing_temperature_in_celsius=25.5,
        set_cooling_temperature_in_celsius=25.0,
        indoor_air_temperature_in_celsius=25.5,
        outside_temperature_in_celsius=18.0,
    )


@pytest.mark.base
@pytest.mark.parametrize("closing_temperature_in_celsius", [math.nan, math.inf, -math.inf])
def test_a_non_finite_window_closing_temperature_is_refused_at_config_construction(
    closing_temperature_in_celsius: float,
) -> None:
    """Non-finite closing temperatures would silently disable airing, so the config refuses them."""
    config = OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    with pytest.raises(ValueError, match="window_closing_temperature_in_celsius.*finite"):
        dataclasses.replace(
            config, window_closing_temperature_in_celsius=closing_temperature_in_celsius
        )


@pytest.mark.base
def test_the_initial_temperature_no_longer_sizes_the_building_heating_load() -> None:
    """Changing the startup temperature for a mid-year run leaves the design heating load unchanged."""
    config = OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    information = BuildingInformation(config=config)
    baseline = information.max_thermal_building_demand_in_watt
    midyear = BuildingInformation(
        config=dataclasses.replace(config, initial_internal_temperature_in_celsius=19.0)
    ).max_thermal_building_demand_in_watt
    assert BuildingInformation.INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS == 22.0
    assert midyear == pytest.approx(baseline)
    assert baseline == pytest.approx(
        (
            information.total_heat_conductance_transmission
            + information.total_heat_conductance_ventilation
        )
        * (
            BuildingInformation.INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS
            - information.heating_reference_temperature_in_celsius
        )
    )


@pytest.mark.base
def test_the_opening_decision_reads_the_start_of_step_air_temperature_not_the_pass_solved_air(
    redirected_solar_gain_cache,
) -> None:
    """A 20.0 C start below the 20.01 C threshold never opens, even when 20 kW drives the pass's solved air far above it."""
    del redirected_solar_gain_cache
    config = SingleAiringStep.config(
        variant_name=OneDaySnapshot.SCALED_VARIANT_NAME,
        initial_internal_temperature_in_celsius=20.0,
        window_closing_temperature_in_celsius=19.0,
    )
    unheated = SingleAiringStep.run(
        config,
        timestep=72,
        indoor_air_temperature_in_celsius=20.0,
        thermal_mass_temperature_in_celsius=20.0,
        delivered_heat_in_watt=0.0,
        variant_name=OneDaySnapshot.SCALED_VARIANT_NAME,
    )
    heated = SingleAiringStep.run(
        config,
        timestep=72,
        indoor_air_temperature_in_celsius=20.0,
        thermal_mass_temperature_in_celsius=20.0,
        delivered_heat_in_watt=20000.0,
        variant_name=OneDaySnapshot.SCALED_VARIANT_NAME,
    )
    assert heated[Building.TemperatureIndoorAir] > OneDaySnapshot.SCALED_VARIANT_SET_COOLING_TEMPERATURE_IN_CELSIUS + Building.WINDOW_OPENING_MARGIN_IN_KELVIN
    assert heated[Building.OpenWindow] == 0.0
    assert unheated[Building.OpenWindow] == 0.0


@pytest.mark.base
def test_the_airing_open_share_brackets_the_closing_temperature() -> None:
    """The solver returns the exact half share, full opening, no opening, and refuses a non-finite or stuck evaluation."""
    half_share = Building.solve_airing_open_share(lambda share: 25.0 - 6.0 * share, 22.0)
    assert half_share == pytest.approx(0.5, abs=1e-4 / 6.0)
    assert 22.0 <= 25.0 - 6.0 * half_share <= 22.0 + 1e-4
    assert Building.solve_airing_open_share(lambda share: 25.0 - 1.0 * share, 22.0) == 1.0
    assert Building.solve_airing_open_share(lambda share: 21.0 - 1.0 * share, 22.0) == 0.0
    with pytest.raises(ValueError, match="did not reach the closing temperature"):
        Building.solve_airing_open_share(lambda share: math.nan, 22.0)
    with pytest.raises(ValueError, match="did not reach the closing temperature"):
        Building.solve_airing_open_share(lambda share: 30.0 if share < 0.5 else 20.0, 25.0)


@pytest.mark.base
def test_the_airing_open_share_converges_in_a_few_evaluations_and_never_undershoots() -> None:
    """A smooth rational air-temperature curve converges in a handful of evaluations and returns the side at or above target."""
    evaluations: List[float] = []

    def rational_air_temperature_in_celsius(share: float) -> float:
        evaluations.append(share)
        return 20.0 + 8.0 / (1.0 + 3.0 * share)

    share = Building.solve_airing_open_share(rational_air_temperature_in_celsius, 24.0)
    assert 0.0 < share < 1.0
    solved_temperature_in_celsius = 20.0 + 8.0 / (1.0 + 3.0 * share)
    assert 24.0 <= solved_temperature_in_celsius <= 24.0 + 1e-4
    assert len(set(evaluations)) <= 8


@pytest.mark.base
def test_an_airing_step_cools_through_the_solve_books_heat_and_stays_above_outdoors(
    redirected_solar_gain_cache,
) -> None:
    """An airing step cools to the closing temperature, books positive heat, closes its balance and stays above outdoors."""
    del redirected_solar_gain_cache
    config = SingleAiringStep.config()
    outputs = SingleAiringStep.run(
        config,
        timestep=72,
        indoor_air_temperature_in_celsius=26.0,
        thermal_mass_temperature_in_celsius=26.0,
        delivered_heat_in_watt=0.0,
    )
    outside_in_celsius = SyntheticDayProfiles.outdoor_temperature_in_celsius(72)
    assert config.window_closing_temperature_in_celsius == 22.0
    assert outputs[Building.OpenWindow] == 1.0
    assert 0.0 < outputs[Building.WindowOpenShareOfStep] <= 1.0
    assert outputs[Building.TemperatureIndoorAir] >= config.window_closing_temperature_in_celsius
    assert outputs[Building.TemperatureIndoorAir] <= config.window_closing_temperature_in_celsius + 1e-4
    assert outputs[Building.TemperatureIndoorAir] >= outside_in_celsius
    assert outputs[Building.AiringLossInWatt] > 0.0
    assert outputs[Building.VentilationLossInWatt] > 0.0
    path_losses_in_watt = sum(
        outputs[name]
        for name in (
            Building.VentilationLossInWatt,
            Building.AiringLossInWatt,
            Building.TransmissionLossWindowsAndDoorsInWatt,
            Building.TransmissionLossOpaqueInWatt,
            Building.GainsLostThroughWindowsInWatt,
        )
    )
    stored_in_watt = outputs[Building.ThermalMassStoredEnergyIncreaseInWattHour] * 3600.0 / SyntheticDayProfiles.SECONDS_PER_TIMESTEP
    assert outputs[Building.TotalThermalPowerToResidence] == pytest.approx(path_losses_in_watt + stored_in_watt, rel=1e-9, abs=1e-6)


@pytest.mark.base
def test_a_thermostat_reading_the_air_sees_no_reason_to_heat_in_an_airing_step(redirected_solar_gain_cache) -> None:
    """With the heating set point at the 22 C closing target, a real air-conditioner controller asks for no heat."""
    del redirected_solar_gain_cache
    config = SingleAiringStep.config()
    outputs = SingleAiringStep.run(
        config,
        timestep=72,
        indoor_air_temperature_in_celsius=26.0,
        thermal_mass_temperature_in_celsius=26.0,
        delivered_heat_in_watt=0.0,
    )
    published_air_in_celsius = outputs[Building.TemperatureIndoorAir]
    closing_temperature_in_celsius = config.window_closing_temperature_in_celsius
    assert outputs[Building.OpenWindow] == 1.0
    assert published_air_in_celsius >= closing_temperature_in_celsius

    simulation_parameters = OneDaySnapshot.simulation_parameters()
    controller = AirConditionerController(
        simulation_parameters,
        AirConditionerControllerConfig.preset_standard("AirConditionerController"),
    )
    controller_inputs: Dict[str, float] = {
        controller.indoor_air_temperature_channel.field_name: published_air_in_celsius,
        controller.effective_set_heating_temperature_channel.field_name: closing_temperature_in_celsius,
        controller.effective_set_cooling_temperature_channel.field_name: SyntheticDayProfiles.SET_COOLING_TEMPERATURE_IN_CELSIUS,
    }
    source_outputs: List[cp.ComponentOutput] = []
    for channel in (
        controller.indoor_air_temperature_channel,
        controller.effective_set_heating_temperature_channel,
        controller.effective_set_cooling_temperature_channel,
    ):
        source_output = cp.ComponentOutput(
            OneDaySnapshot.SYNTHETIC_SOURCE_NAME,
            channel.field_name,
            channel.loadtype,
            channel.unit,
            component_id=ComponentID(name=OneDaySnapshot.SYNTHETIC_SOURCE_NAME),
        )
        channel.source_output = source_output
        source_outputs.append(source_output)
    fft.add_global_index_of_components([*source_outputs, controller])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs, controller]))
    for source_output, value in zip(source_outputs, controller_inputs.values()):
        stsv.values[source_output.global_index] = value
    controller.state = AirConditionerControllerState(
        AirConditionerControllerMode.OFF,
        activation_time_step=0,
        deactivation_time_step=-controller.minimum_resting_time_in_timesteps,
        power_fraction=0.0,
        indoor_air_temperature_deg_c=published_air_in_celsius,
    )
    controller.i_save_state()
    controller.i_restore_state()
    controller.i_simulate(72, stsv, False)
    assert stsv.values[controller.operation_modulating_signal_channel.global_index] == 0.0


@pytest.mark.base
def test_airing_saturates_at_a_fully_open_step_when_outdoors_lies_above_the_closing_temperature(
    redirected_solar_gain_cache,
) -> None:
    """With 24 C outdoors between the 22 C closing target and the 26 C room, the windows run the whole step."""
    del redirected_solar_gain_cache
    config = SingleAiringStep.config(window_closing_temperature_in_celsius=22.0)
    outputs = SingleAiringStep.run(
        config,
        timestep=72,
        indoor_air_temperature_in_celsius=26.0,
        thermal_mass_temperature_in_celsius=26.0,
        delivered_heat_in_watt=0.0,
        outside_temperature_in_celsius=24.0,
    )
    assert outputs[Building.OpenWindow] == 1.0
    assert outputs[Building.WindowOpenShareOfStep] == 1.0
    assert outputs[Building.TemperatureIndoorAir] > config.window_closing_temperature_in_celsius
    assert outputs[Building.TemperatureIndoorAir] >= 24.0
    assert outputs[Building.AiringLossInWatt] > 0.0


@pytest.mark.base
def test_the_theoretical_cooling_demand_uses_the_airing_conductance_of_the_step(
    redirected_solar_gain_cache,
) -> None:
    """An airing step cooling to the closing temperature below the cooling set asks for zero theoretical cooling."""
    del redirected_solar_gain_cache
    config = SingleAiringStep.config()
    outputs = SingleAiringStep.run(
        config,
        timestep=72,
        indoor_air_temperature_in_celsius=26.0,
        thermal_mass_temperature_in_celsius=26.0,
        delivered_heat_in_watt=0.0,
    )
    assert outputs[Building.OpenWindow] == 1.0
    assert outputs[Building.TemperatureIndoorAir] < SyntheticDayProfiles.SET_COOLING_TEMPERATURE_IN_CELSIUS
    assert outputs[Building.TheoreticalCoolingDemand] == 0.0
    assert outputs[Building.TheoreticalHeatingDemand] == 0.0


@pytest.mark.base
@pytest.mark.parametrize("force_convergence", [False, True])
def test_a_restored_and_repeated_airing_step_reproduces_its_outputs(
    force_convergence: bool, redirected_solar_gain_cache
) -> None:
    """Saving, restoring and re-simulating an airing step reproduces every output bit-for-bit and moves the mass."""
    del redirected_solar_gain_cache
    config = SingleAiringStep.config()
    building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())
    building.set_sim_repo(OneDaySnapshot.repository_with_synthetic_weather())
    source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, OneDaySnapshot.DEFAULT_VARIANT_NAME)
    fft.add_global_index_of_components([*source_outputs.values(), building])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))
    building.i_prepare_simulation()
    input_vectors = OneDaySnapshot.input_vectors_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    for channel_name, source_output in source_outputs.items():
        stsv.values[source_output.global_index] = input_vectors[channel_name][72]
    stsv.values[source_outputs["heating_season_channel"].global_index] = 0.0
    stsv.values[source_outputs["thermal_power_delivered_channel"].global_index] = 0.0
    building.state.indoor_air_temperature_in_celsius = 26.0
    building.state.thermal_mass_temperature_in_celsius = 26.0
    building.i_save_state()
    start_mass_in_celsius = building.state.thermal_mass_temperature_in_celsius
    building.i_restore_state()
    building.i_simulate(72, stsv, force_convergence)
    first_outputs = OneDaySnapshot.read_outputs(building, stsv)
    mass_after_first_pass_in_celsius = building.state.thermal_mass_temperature_in_celsius
    building.i_restore_state()
    building.i_simulate(72, stsv, force_convergence)
    second_outputs = OneDaySnapshot.read_outputs(building, stsv)
    assert first_outputs[Building.WindowOpenShareOfStep] > 0.0
    assert first_outputs[Building.AiringLossInWatt] > 0.0
    assert first_outputs == second_outputs
    assert building.state.thermal_mass_temperature_in_celsius == mass_after_first_pass_in_celsius
    assert mass_after_first_pass_in_celsius != start_mass_in_celsius


class HotWeekResult(NamedTuple):
    """The hot-week totals and trajectory a run produced at one step length."""

    airing_heat_in_kwh: float
    overheating_hours: float
    airing_open_hours: float
    minimum_indoor_air_in_celsius: float
    maximum_indoor_air_in_celsius: float
    partially_open_steps: int
    fully_open_steps: int


class HotWeekResolution:
    """Simulates one physical hot-July week at a chosen step length with the same weather and gains.

    The forcing is one continuous seven-day series sampled at 60 s; a coarser run averages blocks of those
    60 s values, so the 60 s and 900 s runs see the same outdoor temperature, solar irradiance and internal gains.
    Overheating hours integrate the temperature trajectory linearly over each step from the start-of-step to the
    published end-of-step air, and airing-open hours integrate :attr:`Building.WindowOpenShareOfStep`, so neither
    metric ignores the airing step itself.
    """

    #: Base resolution of the shared physical forcing, in seconds.
    BASE_SECONDS_PER_TIMESTEP: int = 60
    #: Length of the simulated hot July week, in days.
    WEEK_DAYS: int = 7
    #: Full-day constants for the continuous forcing, in seconds.
    SECONDS_PER_DAY: int = 86400
    SUNRISE_IN_SECONDS: int = 6 * 3600
    SUNSET_IN_SECONDS: int = 20 * 3600
    #: Outdoor temperature mean and diurnal amplitude, in °C: a hot summer week, 19 to 31 °C.
    OUTDOOR_TEMPERATURE_MEAN_IN_CELSIUS: float = 25.0
    OUTDOOR_TEMPERATURE_AMPLITUDE_IN_CELSIUS: float = 6.0
    #: Peak irradiance values, in W/m2, over the daylight half-sine.
    DIRECT_NORMAL_IRRADIANCE_PEAK_IN_WATT_PER_M2: float = 700.0
    DIFFUSE_HORIZONTAL_IRRADIANCE_PEAK_IN_WATT_PER_M2: float = 120.0
    GLOBAL_HORIZONTAL_IRRADIANCE_PEAK_IN_WATT_PER_M2: float = 500.0
    DIRECT_NORMAL_IRRADIANCE_EXTRA_IN_WATT_PER_M2: float = 1361.0
    #: Internal gains, in W: a base plus a daytime occupancy/device block.
    OCCUPANCY_HEAT_GAIN_BASE_IN_WATT: float = 200.0
    OCCUPANCY_HEAT_GAIN_DAYTIME_IN_WATT: float = 300.0
    DEVICE_HEAT_GAIN_BASE_IN_WATT: float = 200.0
    DEVICE_HEAT_GAIN_DAYTIME_IN_WATT: float = 200.0
    DAYTIME_FIRST_SECOND: int = 7 * 3600
    DAYTIME_LAST_SECOND: int = 23 * 3600
    #: Cooling set temperature above which overheating hours are counted, in °C.
    OVERHEATING_THRESHOLD_IN_CELSIUS: float = SyntheticDayProfiles.SET_COOLING_TEMPERATURE_IN_CELSIUS
    #: Relative tolerance between the 60 s and 900 s totals.
    RELATIVE_TOLERANCE: float = 0.05
    #: Unique weather artifact key prefix for this synthetic week; the resolution suffixes it.
    ARTIFACT_KEY_PREFIX: str = "synthetic-hot-july-week"

    @classmethod
    def forcing_at_seconds(cls, seconds: float) -> Dict[str, float]:
        """Return the continuous hot-week forcing at one instant, in its physical units."""
        day_seconds = seconds % cls.SECONDS_PER_DAY
        phase = 2.0 * math.pi * (day_seconds - 5.0 * 3600.0) / cls.SECONDS_PER_DAY
        outdoor_temperature_in_celsius = (
            cls.OUTDOOR_TEMPERATURE_MEAN_IN_CELSIUS
            - cls.OUTDOOR_TEMPERATURE_AMPLITUDE_IN_CELSIUS * math.cos(phase)
        )
        if cls.SUNRISE_IN_SECONDS <= day_seconds < cls.SUNSET_IN_SECONDS:
            position = (day_seconds - cls.SUNRISE_IN_SECONDS) / (cls.SUNSET_IN_SECONDS - cls.SUNRISE_IN_SECONDS)
            solar_shape = math.sin(math.pi * position)
            azimuth_in_degrees = 90.0 + 180.0 * position
            apparent_zenith_in_degrees = 88.0 - 50.0 * solar_shape
        else:
            solar_shape = 0.0
            azimuth_in_degrees = 180.0
            apparent_zenith_in_degrees = 95.0
        daytime = cls.DAYTIME_FIRST_SECOND <= day_seconds < cls.DAYTIME_LAST_SECOND
        return {
            "temperature_outside": outdoor_temperature_in_celsius,
            "azimuth": azimuth_in_degrees,
            "apparent_zenith": apparent_zenith_in_degrees,
            "altitude": 90.0 - apparent_zenith_in_degrees,
            "direct_normal_irradiance": cls.DIRECT_NORMAL_IRRADIANCE_PEAK_IN_WATT_PER_M2 * solar_shape,
            "direct_normal_irradiance_extra": (
                cls.DIRECT_NORMAL_IRRADIANCE_EXTRA_IN_WATT_PER_M2 if solar_shape > 0.0 else 0.0
            ),
            "diffuse_horizontal_irradiance": cls.DIFFUSE_HORIZONTAL_IRRADIANCE_PEAK_IN_WATT_PER_M2 * solar_shape,
            "global_horizontal_irradiance": cls.GLOBAL_HORIZONTAL_IRRADIANCE_PEAK_IN_WATT_PER_M2 * solar_shape,
            "occupancy_heat_gain": cls.OCCUPANCY_HEAT_GAIN_BASE_IN_WATT
            + (cls.OCCUPANCY_HEAT_GAIN_DAYTIME_IN_WATT if daytime else 0.0),
            "device_heat_gain": cls.DEVICE_HEAT_GAIN_BASE_IN_WATT
            + (cls.DEVICE_HEAT_GAIN_DAYTIME_IN_WATT if daytime else 0.0),
        }

    @classmethod
    def base_forcing_60s(cls) -> Dict[str, List[float]]:
        """Return the shared seven-day forcing sampled at the base 60 s resolution."""
        count = cls.WEEK_DAYS * cls.SECONDS_PER_DAY // cls.BASE_SECONDS_PER_TIMESTEP
        series: Dict[str, List[float]] = {
            name: [] for name in cls.forcing_at_seconds(0.0)
        }
        for index in range(count):
            sample = cls.forcing_at_seconds((index + 0.5) * cls.BASE_SECONDS_PER_TIMESTEP)
            for name, value in sample.items():
                series[name].append(value)
        return series

    @classmethod
    def resample(cls, base_series: Dict[str, List[float]], seconds_per_timestep: int) -> Dict[str, List[float]]:
        """Average the shared base series into blocks of the chosen step length."""
        if seconds_per_timestep % cls.BASE_SECONDS_PER_TIMESTEP != 0:
            raise ValueError(
                f"The hot-week step length {seconds_per_timestep} s is not a whole multiple of "
                f"{cls.BASE_SECONDS_PER_TIMESTEP} s."
            )
        block_size = seconds_per_timestep // cls.BASE_SECONDS_PER_TIMESTEP
        resampled: Dict[str, List[float]] = {}
        for name, values in base_series.items():
            if len(values) % block_size != 0:
                raise ValueError(f"The {name} base series does not divide into blocks of {block_size} samples.")
            resampled[name] = [
                sum(values[start : start + block_size]) / block_size
                for start in range(0, len(values), block_size)
            ]
        return resampled

    @staticmethod
    def seconds_above_threshold_in_step(
        *,
        start_temperature_in_celsius: float,
        end_temperature_in_celsius: float,
        threshold_in_celsius: float,
        step_seconds: float,
    ) -> float:
        """Integrate the share of one step a linearly interpolated air temperature stays above a threshold."""
        hottest = max(start_temperature_in_celsius, end_temperature_in_celsius)
        coldest = min(start_temperature_in_celsius, end_temperature_in_celsius)
        if hottest <= threshold_in_celsius:
            return 0.0
        if coldest >= threshold_in_celsius:
            return step_seconds
        return step_seconds * (hottest - threshold_in_celsius) / (hottest - coldest)

    @classmethod
    def run(cls, seconds_per_timestep: int) -> HotWeekResult:
        """Simulate the shared hot July week at a step length and return its airing and overheating totals."""
        simulation_parameters = SimulationParameters.one_week_july(
            year=2021, seconds_per_timestep=seconds_per_timestep
        )
        forcing = cls.resample(cls.base_forcing_60s(), seconds_per_timestep)
        timestep_count = simulation_parameters.timesteps
        if any(len(values) != timestep_count for values in forcing.values()):
            raise ValueError(
                f"The hot-week forcing has {len(next(iter(forcing.values())))} samples, "
                f"but the {seconds_per_timestep} s July week has {timestep_count} timesteps."
            )
        config = SingleAiringStep.config(
            initial_internal_temperature_in_celsius=22.0,
            window_closing_temperature_in_celsius=22.0,
        )
        building = Building(config=config, my_simulation_parameters=simulation_parameters)
        repository = cp.SimRepository()
        repository.set_entry(
            Weather.SERIES_ARTIFACT_KEY, f"{cls.ARTIFACT_KEY_PREFIX}-{seconds_per_timestep}s"
        )
        repository.set_entry(Weather.RUN_WINDOW_AZIMUTH, forcing["azimuth"])
        repository.set_entry(Weather.RUN_WINDOW_APPARENT_ZENITH, forcing["apparent_zenith"])
        repository.set_entry(
            Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE, forcing["direct_normal_irradiance"]
        )
        repository.set_entry(
            Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE_EXTRA, forcing["direct_normal_irradiance_extra"]
        )
        repository.set_entry(
            Weather.RUN_WINDOW_DIFFUSE_HORIZONTAL_IRRADIANCE, forcing["diffuse_horizontal_irradiance"]
        )
        repository.set_entry(
            Weather.RUN_WINDOW_GLOBAL_HORIZONTAL_IRRADIANCE, forcing["global_horizontal_irradiance"]
        )
        building.set_sim_repo(repository)
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, OneDaySnapshot.DEFAULT_VARIANT_NAME)
        fft.add_global_index_of_components([*source_outputs.values(), building])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))
        building.i_prepare_simulation()
        heating_set_temperature_in_celsius = SyntheticDayProfiles.SET_HEATING_TEMPERATURE_IN_CELSIUS
        set_heating_vector = [heating_set_temperature_in_celsius] * timestep_count
        set_cooling_vector = [SyntheticDayProfiles.SET_COOLING_TEMPERATURE_IN_CELSIUS] * timestep_count
        vectors: Dict[str, List[float]] = {
            "temperature_outside_channel": forcing["temperature_outside"],
            "altitude_channel": forcing["altitude"],
            "azimuth_channel": forcing["azimuth"],
            "apparent_zenith_channel": forcing["apparent_zenith"],
            "direct_normal_irradiance_channel": forcing["direct_normal_irradiance"],
            "direct_normal_irradiance_extra_channel": forcing["direct_normal_irradiance_extra"],
            "direct_horizontal_irradiance_channel": forcing["diffuse_horizontal_irradiance"],
            "global_horizontal_irradiance_channel": forcing["global_horizontal_irradiance"],
            "occupancy_heat_gain_channel": forcing["occupancy_heat_gain"],
            "device_heat_gain_channel": forcing["device_heat_gain"],
            "thermal_power_delivered_channel": [0.0] * timestep_count,
            "thermal_power_chp_channel": [0.0] * timestep_count,
            "heating_season_channel": [0.0] * timestep_count,
            "set_heating_temperature_channel": set_heating_vector,
            "set_cooling_temperature_channel": set_cooling_vector,
            "effective_set_heating_temperature_channel": set_heating_vector,
            "effective_set_cooling_temperature_channel": set_cooling_vector,
        }
        if set(vectors) != set(source_outputs):
            raise ValueError(
                f"The hot-week forcing channels {sorted(vectors)} do not match the building's wired inputs "
                f"{sorted(source_outputs)}."
            )
        airing_heat_in_kwh = 0.0
        overheating_seconds = 0.0
        airing_open_seconds = 0.0
        indoor_air_temperatures: List[float] = []
        partially_open_steps = 0
        fully_open_steps = 0
        for timestep in range(timestep_count):
            for channel_name, source_output in source_outputs.items():
                stsv.values[source_output.global_index] = vectors[channel_name][timestep]
            building.i_save_state()
            building.i_restore_state()
            building.i_simulate(timestep, stsv, False)
            outputs = OneDaySnapshot.read_outputs(building, stsv)
            open_share = outputs[Building.WindowOpenShareOfStep]
            if 0.0 < open_share < 1.0:
                partially_open_steps += 1
            elif open_share == 1.0:
                fully_open_steps += 1
            airing_heat_in_kwh += outputs[Building.AiringLossInWatt] * seconds_per_timestep / 3.6e6
            airing_open_seconds += open_share * seconds_per_timestep
            overheating_seconds += cls.seconds_above_threshold_in_step(
                start_temperature_in_celsius=outputs[Building.TemperatureIndoorAirAtStartOfStepInCelsius],
                end_temperature_in_celsius=outputs[Building.TemperatureIndoorAir],
                threshold_in_celsius=cls.OVERHEATING_THRESHOLD_IN_CELSIUS,
                step_seconds=seconds_per_timestep,
            )
            indoor_air_temperatures.append(outputs[Building.TemperatureIndoorAir])
        return HotWeekResult(
            airing_heat_in_kwh=airing_heat_in_kwh,
            overheating_hours=overheating_seconds / 3600.0,
            airing_open_hours=airing_open_seconds / 3600.0,
            minimum_indoor_air_in_celsius=min(indoor_air_temperatures),
            maximum_indoor_air_in_celsius=max(indoor_air_temperatures),
            partially_open_steps=partially_open_steps,
            fully_open_steps=fully_open_steps,
        )


@pytest.mark.base
def test_airing_heat_and_overheating_hours_agree_between_60s_and_900s(redirected_solar_gain_cache) -> None:
    """The same physical hot July week at 60 s and 900 s agrees on airing heat and overheating hours within 5 %."""
    del redirected_solar_gain_cache
    result_60s = HotWeekResolution.run(60)
    result_900s = HotWeekResolution.run(900)
    for result in (result_60s, result_900s):
        assert result.airing_heat_in_kwh > 0.0
        assert result.overheating_hours > 0.0
        assert result.airing_open_hours > 0.0
        assert result.maximum_indoor_air_in_celsius > HotWeekResolution.OVERHEATING_THRESHOLD_IN_CELSIUS
        assert result.minimum_indoor_air_in_celsius < HotWeekResolution.OVERHEATING_THRESHOLD_IN_CELSIUS
        assert result.fully_open_steps > 0
    assert result_900s.airing_heat_in_kwh == pytest.approx(
        result_60s.airing_heat_in_kwh, rel=HotWeekResolution.RELATIVE_TOLERANCE
    ), f"airing heat 60 s {result_60s.airing_heat_in_kwh:.4f} kWh, 900 s {result_900s.airing_heat_in_kwh:.4f} kWh"
    assert result_900s.overheating_hours == pytest.approx(
        result_60s.overheating_hours, rel=HotWeekResolution.RELATIVE_TOLERANCE
    ), f"overheating 60 s {result_60s.overheating_hours:.4f} h, 900 s {result_900s.overheating_hours:.4f} h"
    assert result_900s.airing_open_hours == pytest.approx(
        result_60s.airing_open_hours, rel=HotWeekResolution.RELATIVE_TOLERANCE
    ), f"airing open 60 s {result_60s.airing_open_hours:.4f} h, 900 s {result_900s.airing_open_hours:.4f} h"
