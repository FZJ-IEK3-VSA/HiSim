"""The building heats only in the heating season and cools only outside it, and its occupants air only outside it.

A distribution system that cools the room in the same step leaves it exactly at the cooling set temperature. Without
a margin, float noise between the simulator's passes decided whether the windows opened, and the step had no
consistent state: the room flipped between the set temperature and the aired temperature until the simulator gave
up after 100 passes (measured with the space-heating buffer as a start-of-step node, the gas twin in June and August).

A room heated above the cooling set temperature flipped its windows too (renovisorissues #126), but the windows were
not the cause. RenoVisor requests heat to 26 to 28 °C against a 25 °C cooling set point, and the theoretical demand held
both set points: a free room between them asked for a little cooling in one pass and for full heating in the next
(rob-s00008, step 28: -0.14 W and 1139.76 W). The heat distribution, which reads the room's start-of-step temperature
and not the aired one, delivered what the building asked, the room crossed the opening threshold with each pass, and
OpenWindow flipped along until the simulator gave up. The owner's rules decide both: the occupants air the room only
outside the heating season (2026-12-02), and the demand heats only in the heating season and cools only outside it
(2026-12-05), so the two set points may overlap and every building reads the heating season, a daily signal of the
heating curve that cannot change within a step.

The opening rule reads what is fixed when the step starts, never the pass's solved air, so it cannot flip within a
step. What airing does to the room, and how long the windows stay open, is tested in
``tests/test_building_window_airing.py``.
"""

import dataclasses
from typing import Dict, List, NamedTuple

import pytest

from hisim import component as cp
from hisim.caching import CacheSettings
from hisim.components.building import Building
from hisim.components.heating_curve import HeatingCurveController
from tests import functions_for_testing as fft
from tests.test_building_one_day_snapshot import OneDaySnapshot, SyntheticDayProfiles


@pytest.mark.base
@pytest.mark.parametrize(
    ("indoor_in_celsius", "outside_in_celsius", "expected"),
    [
        (25.5, 18.0, True),
        (25.0, 18.0, False),
        (25.0 + 1e-12, 18.0, False),
        (25.005, 18.0, False),
        (25.02, 18.0, True),
        (25.5, 26.0, False),
        (24.0, 18.0, False),
    ],
)
def test_the_windows_open_only_clearly_above_the_cooling_set_temperature(
    indoor_in_celsius: float, outside_in_celsius: float, expected: bool
) -> None:
    """With a 22 °C closing temperature and a 25 °C cooling set temperature outside the heating season: aired above 25.01 °C with a cooler outside only.

    The rows near 25 °C are absolute temperatures, not multiples of the margin, so a margin shrunk toward the
    simulator's convergence tolerance of 1e-4 K, which would let float noise flip the windows again, fails the test.
    """
    assert (
        Building.occupants_have_the_windows_open(
            windows_were_open=False,
            is_heating_season=False,
            window_closing_temperature_in_celsius=22.0,
            set_cooling_temperature_in_celsius=25.0,
            indoor_air_temperature_in_celsius=indoor_in_celsius,
            outside_temperature_in_celsius=outside_in_celsius,
        )
        is expected
    )


@pytest.mark.base
@pytest.mark.parametrize("windows_were_open", [False, True])
@pytest.mark.parametrize("indoor_in_celsius", [25.5, 27.0, 35.0])
def test_the_windows_stay_shut_in_the_heating_season(indoor_in_celsius: float, windows_were_open: bool) -> None:
    """A room heated above a 25 °C cooling set temperature in the heating season, with 10 °C outside, is not aired.

    Catches: the decision ignoring the heating season, which lets a room heated above the cooling set temperature
    flip the windows between the passes of one step.
    """
    assert not Building.occupants_have_the_windows_open(
        windows_were_open=windows_were_open,
        is_heating_season=True,
        window_closing_temperature_in_celsius=22.0,
        set_cooling_temperature_in_celsius=25.0,
        indoor_air_temperature_in_celsius=indoor_in_celsius,
        outside_temperature_in_celsius=10.0,
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("indoor_in_celsius", "outside_in_celsius", "expected"),
    [(25.0, 18.0, True), (22.0, 18.0, True), (21.0, 18.0, True), (22.0, 22.0, False), (22.0, 23.0, False), (30.0, 31.0, False)],
)
def test_windows_left_open_stay_open_while_the_outside_is_cooler(
    indoor_in_celsius: float, outside_in_celsius: float, expected: bool
) -> None:
    """Windows the previous step left open stay open below the 25 °C cooling set temperature, with a cooler outside only.

    Catches: a rule that shuts the windows once airing has brought the air below the opening threshold.
    """
    assert (
        Building.occupants_have_the_windows_open(
            windows_were_open=True,
            is_heating_season=False,
            window_closing_temperature_in_celsius=22.0,
            set_cooling_temperature_in_celsius=25.0,
            indoor_air_temperature_in_celsius=indoor_in_celsius,
            outside_temperature_in_celsius=outside_in_celsius,
        )
        is expected
    )


@pytest.mark.base
@pytest.mark.parametrize("windows_were_open", [False, True])
def test_a_cooling_set_temperature_below_the_window_closing_temperature_never_opens_the_windows(windows_were_open: bool) -> None:
    """Airing cools toward the window closing temperature, so a cooling set temperature below it never airs."""
    assert not Building.occupants_have_the_windows_open(
        windows_were_open=windows_were_open,
        is_heating_season=False,
        window_closing_temperature_in_celsius=22.0,
        set_cooling_temperature_in_celsius=21.0,
        indoor_air_temperature_in_celsius=30.0,
        outside_temperature_in_celsius=10.0,
    )


class AiredDay(NamedTuple):
    """What the building did on the synthetic day, per step: windows (1 open, 0 shut), air temperature in °C, passes and demand in W."""

    open_window_per_step: List[float]
    indoor_air_temperature_in_celsius_per_step: List[float]
    passes_per_step: List[int]
    theoretical_heating_demand_in_watt_per_step: List[float]
    theoretical_cooling_demand_in_watt_per_step: List[float]


class EmitterDay:
    """Drives the snapshot's scaled building through the synthetic day, heated by emitters that read its published air temperature.

    The scaled variant enables opening windows, starts at 19 °C, closes its windows at 19 °C and cools from 20 °C, so
    heat on the synthetic winter day drives it above its cooling set temperature. Its heating set temperature is raised
    to 28 °C, 8 K above the cooling set temperature, as a RenoVisor request at 28 °C asks of a 25 °C building. The
    emitters deliver ``UA (T_supply - T_air)``, where ``T_air`` is the indoor air temperature the building published in
    the pass before, so an aired room gets less heat than an overheated one because airing cools toward the closing
    temperature above the heating set point: the strongest feedback a device reading the room within the step could
    close. Each step is iterated, restoring the state before every pass as the simulator does, until the delivered
    heat stops changing.
    """

    #: The emitters' heat transfer coefficient, in W/K, and their water temperature, in °C: 12 kW into a room at
    #: 20 °C, which heats the scaled building to about 28 °C on the synthetic winter day, far above its cooling set
    #: temperature, as a RenoVisor request with a 28 °C heating set point does.
    EMITTER_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_KELVIN: float = 300.0
    EMITTER_WATER_TEMPERATURE_IN_CELSIUS: float = 60.0
    #: The change of the delivered heat between two passes below which a step counts as converged, in W.
    CONVERGENCE_TOLERANCE_IN_WATT: float = 1e-6
    #: The passes a step may take before it counts as not converged; the simulator gives up at 100 for 60 s.
    MAXIMUM_PASSES: int = 100
    #: The heating set temperature of the driven building, in °C: 8 K above the scaled variant's 20 °C cooling set
    #: temperature, so that a free room between the two is too cold for one band and too warm for the other.
    SET_HEATING_TEMPERATURE_IN_CELSIUS: float = 28.0

    @classmethod
    def run(
        cls,
        *,
        is_heating_season: bool,
        uses_emitters: bool,
        building_temperature_modifier_in_kelvin: float = 0.0,
        enable_opening_windows: bool = True,
    ) -> AiredDay:
        """Simulate the scaled building through the synthetic day and record its windows, room temperature and passes.

        Args:
            is_heating_season: The heating season the building reads on every step.
            uses_emitters: True to heat with the emitters' feedback, False to heat with the snapshot's fixed profile.
            building_temperature_modifier_in_kelvin: The energy manager's raise of the heating set temperature, in K.
            enable_opening_windows: Whether the building may air through open windows.

        Returns:
            The windows, the air temperature in °C and the pass count of every step.
        """
        config = OneDaySnapshot.config_for(OneDaySnapshot.SCALED_VARIANT_NAME)
        if not enable_opening_windows:
            config = dataclasses.replace(config, enable_opening_windows=False)
        building = Building(
            config=config,
            my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
        )
        building.set_sim_repo(OneDaySnapshot.repository_with_synthetic_weather())
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, OneDaySnapshot.SCALED_VARIANT_NAME)
        heating_season_source = source_outputs["heating_season_channel"]
        sources = list(source_outputs.values())
        fft.add_global_index_of_components([*sources, building])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*sources, building]))
        building.i_prepare_simulation()
        input_vectors = OneDaySnapshot.input_vectors_for(
            OneDaySnapshot.SCALED_VARIANT_NAME, set_heating_temperature_in_celsius=cls.SET_HEATING_TEMPERATURE_IN_CELSIUS
        )
        day = AiredDay([], [], [], [], [])
        for timestep in range(SyntheticDayProfiles.TIMESTEPS):
            for channel_name, source_output in source_outputs.items():
                stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
            # The whole day in or outside the heating season, in place of the snapshot's switch late in the day.
            stsv.values[heating_season_source.global_index] = 1.0 if is_heating_season else 0.0
            if building_temperature_modifier_in_kelvin != 0.0:
                effective_source = source_outputs["effective_set_heating_temperature_channel"]
                stsv.values[effective_source.global_index] += building_temperature_modifier_in_kelvin
            building.i_save_state()
            passes = cls.converge_step(building, stsv, timestep) if uses_emitters else cls.simulate_once(building, stsv, timestep)
            outputs: Dict[str, float] = OneDaySnapshot.read_outputs(building, stsv)
            day.open_window_per_step.append(outputs[Building.OpenWindow])
            day.indoor_air_temperature_in_celsius_per_step.append(outputs[Building.TemperatureIndoorAir])
            day.passes_per_step.append(passes)
            day.theoretical_heating_demand_in_watt_per_step.append(outputs[Building.TheoreticalHeatingDemand])
            day.theoretical_cooling_demand_in_watt_per_step.append(outputs[Building.TheoreticalCoolingDemand])
        return day

    @staticmethod
    def simulate_once(building: Building, stsv: cp.SingleTimeStepValues, timestep: int) -> int:
        """Simulate one step in one pass, with the delivered heat the snapshot's profile wrote, and return 1, its pass count."""
        building.i_restore_state()
        building.i_simulate(timestep, stsv, False)
        return 1

    @classmethod
    def converge_step(cls, building: Building, stsv: cp.SingleTimeStepValues, timestep: int) -> int:
        """Iterate one step until the emitters' heat, computed from the published air temperature, stops changing.

        The first pass heats with the emitters' heat into the room the step starts from; every later pass with their
        heat into the room the pass before published.

        Returns:
            The passes the step took, or :attr:`MAXIMUM_PASSES` plus one when it did not converge.
        """
        delivered_source = building.thermal_power_delivered_channel.source_output
        assert delivered_source is not None, "the snapshot wires the delivered heat"
        delivered_in_watt = cls.emitter_heat_in_watt(building.state.indoor_air_temperature_in_celsius)
        for passes in range(1, cls.MAXIMUM_PASSES + 1):
            stsv.values[delivered_source.global_index] = delivered_in_watt
            building.i_restore_state()
            building.i_simulate(timestep, stsv, False)
            next_delivered_in_watt = cls.emitter_heat_in_watt(stsv.values[building.indoor_air_temperature_channel.global_index])
            if abs(next_delivered_in_watt - delivered_in_watt) < cls.CONVERGENCE_TOLERANCE_IN_WATT:
                return passes
            delivered_in_watt = next_delivered_in_watt
        return cls.MAXIMUM_PASSES + 1

    @classmethod
    def emitter_heat_in_watt(cls, indoor_air_temperature_in_celsius: float) -> float:
        """Return the emitters' heat into a room at the given air temperature in °C, in W: ``UA (T_supply - T_air)``.

        For example, a room at 20 °C receives 300 W/K times 40 K, 12000 W.
        """
        return cls.EMITTER_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_KELVIN * (
            cls.EMITTER_WATER_TEMPERATURE_IN_CELSIUS - indoor_air_temperature_in_celsius
        )


@pytest.fixture(name="redirected_solar_gain_cache")
def fixture_redirected_solar_gain_cache(tmp_path, monkeypatch) -> None:
    """Send the building's solar-gain cache into a temporary directory, so the test writes nothing into the tree."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))


@pytest.mark.base
def test_the_emitters_heat_is_their_coefficient_times_the_water_above_the_room() -> None:
    """A room at 20 °C receives 12000 W, one at the water temperature none. Catches a harness heating with the wrong sign."""
    assert EmitterDay.emitter_heat_in_watt(20.0) == pytest.approx(12000.0)
    assert EmitterDay.emitter_heat_in_watt(EmitterDay.EMITTER_WATER_TEMPERATURE_IN_CELSIUS) == 0.0


@pytest.mark.base
def test_a_building_heated_above_its_cooling_set_temperature_in_the_heating_season_keeps_its_windows_shut_and_converges(
    redirected_solar_gain_cache,
) -> None:
    """In the heating season, emitters heat the room above the cooling set temperature, and every step converges with the windows shut.

    Catches: the windows opening in the heating season, which would cool the air through the solve, raise the
    emitters' heat, and flip the windows between passes until the step gives up.
    """
    del redirected_solar_gain_cache
    day = EmitterDay.run(is_heating_season=True, uses_emitters=True)

    cooling_set_temperature_in_celsius = OneDaySnapshot.SCALED_VARIANT_SET_COOLING_TEMPERATURE_IN_CELSIUS
    assert max(day.indoor_air_temperature_in_celsius_per_step) > cooling_set_temperature_in_celsius + 5.0
    assert not any(day.open_window_per_step)
    assert max(day.passes_per_step) <= EmitterDay.MAXIMUM_PASSES, f"a step did not converge: {day.passes_per_step}"


@pytest.mark.base
def test_the_windows_still_open_above_the_cooling_set_temperature_outside_the_heating_season(redirected_solar_gain_cache) -> None:
    """Outside the heating season the scaled building airs on the snapshot's overheating afternoon; in it, the same day does not.

    Catches: a gate that shuts the windows for good, or one that reads the heating season the wrong way round.
    """
    del redirected_solar_gain_cache
    outside_season = EmitterDay.run(is_heating_season=False, uses_emitters=False)
    in_season = EmitterDay.run(is_heating_season=True, uses_emitters=False)

    assert sum(outside_season.open_window_per_step) > 0
    assert not any(in_season.open_window_per_step)
    assert max(in_season.indoor_air_temperature_in_celsius_per_step) > OneDaySnapshot.SCALED_VARIANT_SET_COOLING_TEMPERATURE_IN_CELSIUS


@pytest.mark.base
def test_in_the_heating_season_the_building_is_heated_and_never_cooled(redirected_solar_gain_cache) -> None:
    """Heated to 28 °C against 20 °C cooling in the heating season, the building asks for heating and never for cooling.

    The emitters drive the room above the cooling set temperature, so its free air lies above it in the afternoon too.
    Catches: a demand that still holds the cooling set temperature in the heating season, which asks for cooling in
    one pass and heating in the next when the set points overlap (renovisorissues #126).
    """
    del redirected_solar_gain_cache
    day = EmitterDay.run(is_heating_season=True, uses_emitters=True)

    assert all(value == 0.0 for value in day.theoretical_cooling_demand_in_watt_per_step)
    assert max(day.theoretical_heating_demand_in_watt_per_step) > 0.0


@pytest.mark.base
def test_outside_the_heating_season_the_building_is_cooled_and_never_heated(redirected_solar_gain_cache) -> None:
    """With 28 °C heating and 20 °C cooling outside the heating season, the building asks for cooling and never for heating.

    The building is tested with its windows shut: in an airing step cooling toward a closing temperature below the
    cooling set, the effective ventilation conductance already leaves the free room below the cooling set and no ideal
    cooling is asked for instead of removing the same heat twice.

    Catches: a demand that still holds the heating set temperature outside the heating season.
    """
    del redirected_solar_gain_cache
    day = EmitterDay.run(is_heating_season=False, uses_emitters=False, enable_opening_windows=False)

    assert all(value == 0.0 for value in day.theoretical_heating_demand_in_watt_per_step)
    assert min(day.theoretical_cooling_demand_in_watt_per_step) < 0.0


@pytest.mark.base
def test_no_energy_manager_raise_reaches_the_building_outside_the_heating_season(redirected_solar_gain_cache) -> None:
    """Catches the building following a raised heating set temperature on an off-season day.

    The building is the physics receiver of the manager's building raise. Outside the season it holds the cooling set
    temperature, so the raise may move neither the ideal demand nor the published room air. In the season the same
    raise still asks for more heat. The heating curve's and heat-pump controller's gates have their own tests.
    """
    del redirected_solar_gain_cache
    outside_unraised = EmitterDay.run(is_heating_season=False, uses_emitters=False)
    outside_raised = EmitterDay.run(
        is_heating_season=False, uses_emitters=False, building_temperature_modifier_in_kelvin=2.0
    )
    assert outside_raised.theoretical_heating_demand_in_watt_per_step == outside_unraised.theoretical_heating_demand_in_watt_per_step
    assert outside_raised.theoretical_cooling_demand_in_watt_per_step == outside_unraised.theoretical_cooling_demand_in_watt_per_step
    assert outside_raised.indoor_air_temperature_in_celsius_per_step == outside_unraised.indoor_air_temperature_in_celsius_per_step

    in_season_unraised = EmitterDay.run(is_heating_season=True, uses_emitters=False)
    in_season_raised = EmitterDay.run(
        is_heating_season=True, uses_emitters=False, building_temperature_modifier_in_kelvin=2.0
    )
    assert sum(in_season_raised.theoretical_heating_demand_in_watt_per_step) > sum(
        in_season_unraised.theoretical_heating_demand_in_watt_per_step
    )


@pytest.mark.base
@pytest.mark.parametrize("enable_opening_windows", [True, False])
def test_every_building_reads_the_heating_season(enable_opening_windows: bool, redirected_solar_gain_cache) -> None:
    """A building refuses to be built without the heating season, whether or not it opens its windows.

    The setup rules refuse an unconnected mandatory input when the system is built (``CB-06`` for a Python setup,
    ``EF-31`` for an energy-system file). Catches: a building whose demand reads a heating season of 0 from no source,
    which would never heat it.
    """
    del redirected_solar_gain_cache
    config = dataclasses.replace(
        OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME), enable_opening_windows=enable_opening_windows
    )
    building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())

    assert building.heating_season_channel.is_mandatory is True


@pytest.mark.base
def test_a_building_heated_above_its_cooling_set_temperature_builds(redirected_solar_gain_cache) -> None:
    """Heating at 28 °C with cooling at 25 °C builds: the season decides which of the two the demand holds.

    Catches: a refusal of overlapping set points, which the owner's rule of 2026-12-05 allows.
    """
    del redirected_solar_gain_cache
    building = Building(
        config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
    )
    building.set_sim_repo(OneDaySnapshot.repository_with_synthetic_weather())
    source_outputs = OneDaySnapshot.wire_synthetic_inputs(building)
    input_vectors = OneDaySnapshot.input_vectors_for(
        OneDaySnapshot.DEFAULT_VARIANT_NAME, set_heating_temperature_in_celsius=28.0
    )
    fft.add_global_index_of_components([*source_outputs.values(), building])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))
    building.i_prepare_simulation()
    for channel_name, source_output in source_outputs.items():
        stsv.values[source_output.global_index] = input_vectors[channel_name][0]
    building.i_simulate(0, stsv, False)

    assert building.set_heating_temperature_in_celsius > building.set_cooling_temperature_in_celsius


@pytest.mark.base
def test_the_building_reads_the_heating_season_from_the_heating_curve() -> None:
    """The building's default connection reads ``HeatingSeason`` of the ``HeatingCurveController``.

    Catches: a building whose automatic wiring leaves the heating season open, which the system then refuses although
    it has a heating curve.
    """
    (connection,) = Building.get_default_connections_from_heating_curve()

    assert connection.target_input_name == Building.HeatingSeason
    assert connection.source_class_name == HeatingCurveController.get_classname()
    assert connection.source_output_name == HeatingCurveController.HeatingSeason


class RaisedDay:
    """Drives the snapshot's scaled building through the synthetic day in the heating season, with the energy manager's raise on all day.

    The building heats to 20 °C and cools from 20 °C, so a 2 K raise asks for 22 °C. A heater delivers the theoretical
    heating demand the building published in the pass before, as a distribution system following the demand does.
    Each step is iterated, restoring the state before every pass, until the delivered heat stops changing. The devices
    release 2 kW into the room, which warms its thermal mass enough that the room heated to 22 °C has a free air
    temperature above the cooling set temperature in the next pass.
    """

    #: The energy manager's raise of the heating set temperature, in K: its default.
    RAISE_IN_KELVIN: float = 2.0
    #: The heat the devices release into the room all day, in W.
    DEVICE_HEAT_GAIN_IN_WATT: float = 2000.0
    #: The change of the delivered heat between two passes below which a step counts as converged, in W.
    CONVERGENCE_TOLERANCE_IN_WATT: float = 1e-4
    #: The passes a step may take before it counts as not converged; the simulator gives up at 100 for 60 s.
    MAXIMUM_PASSES: int = 100

    @classmethod
    def passes_per_step(cls) -> List[int]:
        """Simulate the raised day and return the passes each step took, :attr:`MAXIMUM_PASSES` plus one where it did not converge."""
        building = Building(
            config=dataclasses.replace(OneDaySnapshot.config_for(OneDaySnapshot.SCALED_VARIANT_NAME), enable_opening_windows=False),
            my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
        )
        building.set_sim_repo(OneDaySnapshot.repository_with_synthetic_weather())
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, OneDaySnapshot.SCALED_VARIANT_NAME)
        fft.add_global_index_of_components([*source_outputs.values(), building])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))
        building.i_prepare_simulation()
        input_vectors = OneDaySnapshot.input_vectors_for(OneDaySnapshot.SCALED_VARIANT_NAME)
        raised_set_point_in_celsius = SyntheticDayProfiles.SET_HEATING_TEMPERATURE_IN_CELSIUS + cls.RAISE_IN_KELVIN
        input_vectors["effective_set_heating_temperature_channel"] = [
            raised_set_point_in_celsius
        ] * SyntheticDayProfiles.TIMESTEPS
        passes_per_step: List[int] = []
        for timestep in range(SyntheticDayProfiles.TIMESTEPS):
            for channel_name, source_output in source_outputs.items():
                stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
            stsv.values[source_outputs["thermal_power_chp_channel"].global_index] = 0.0
            stsv.values[source_outputs["device_heat_gain_channel"].global_index] = cls.DEVICE_HEAT_GAIN_IN_WATT
            stsv.values[source_outputs["heating_season_channel"].global_index] = 1.0
            building.i_save_state()
            passes_per_step.append(cls.converge_step(building, stsv, timestep, source_outputs["thermal_power_delivered_channel"]))
        return passes_per_step

    @classmethod
    def converge_step(
        cls, building: Building, stsv: cp.SingleTimeStepValues, timestep: int, delivered_source: cp.ComponentOutput
    ) -> int:
        """Iterate one step, delivering the heating demand of the pass before, until the delivered heat stops changing.

        Returns:
            The passes the step took, or :attr:`MAXIMUM_PASSES` plus one when it did not converge.
        """
        delivered_in_watt = 0.0
        for passes in range(1, cls.MAXIMUM_PASSES + 1):
            stsv.values[delivered_source.global_index] = delivered_in_watt
            building.i_restore_state()
            building.i_simulate(timestep, stsv, False)
            next_delivered_in_watt = stsv.values[building.theoretical_heating_demand_channel.global_index]
            if abs(next_delivered_in_watt - delivered_in_watt) < cls.CONVERGENCE_TOLERANCE_IN_WATT:
                return passes
            delivered_in_watt = next_delivered_in_watt
        return cls.MAXIMUM_PASSES + 1


@pytest.mark.base
def test_a_building_raised_above_its_cooling_set_temperature_by_the_energy_manager_converges(redirected_solar_gain_cache) -> None:
    """A 20 °C building raised by 2 K against 20 °C cooling converges in every step of the heating season.

    Measured: with both set temperatures held every day (the demand before 2026-12-05), steps 50, 71, 74, 76 and 77
    do not converge in 100 passes; with the heating season deciding, no step takes more than 6.

    Catches: a demand that holds the cooling set temperature in the heating season, which asks for 22 °C heating and
    20 °C cooling at once and cycles between the two (the mechanism behind rob-s00056).
    """
    del redirected_solar_gain_cache
    passes_per_step = RaisedDay.passes_per_step()

    assert max(passes_per_step) <= RaisedDay.MAXIMUM_PASSES, f"a step did not converge: {passes_per_step}"
