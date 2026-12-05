"""The occupants open the windows only outside the heating season, and only when the room is clearly above the cooling set temperature.

A distribution system that cools the room in the same step leaves it exactly at the cooling set temperature. Without
a margin, float noise between the simulator's passes decided whether the windows opened, and the step had no
consistent state: the room flipped between the set temperature and the aired temperature until the simulator gave
up after 100 passes (measured with the space-heating buffer as a start-of-step node, the gas twin in June and August).

A room heated above the cooling set temperature flipped the same way (renovisorissues #126): RenoVisor requests with a
heating set point of 26 to 28 °C and a cooling set point of 25 °C opened the windows, the aired room published the
initial temperature, the emitters delivered more heat into the colder room, the room came out above the cooling set
point with the windows shut, and the windows opened again in the next pass. The occupants therefore air the room only
outside the heating season, a daily signal of the heating curve that cannot change within a step.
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
    """With a 22 °C initial and a 25 °C cooling set temperature outside the heating season: aired above 25.01 °C with a cooler outside only.

    The rows near 25 °C are absolute temperatures, not multiples of the margin, so a margin shrunk toward the
    simulator's convergence tolerance of 1e-4 K, which would let float noise flip the windows again, fails the test.
    """
    assert (
        Building.occupants_open_the_windows(
            is_heating_season=False,
            initial_temperature_in_celsius=22.0,
            set_cooling_temperature_in_celsius=25.0,
            indoor_air_temperature_in_celsius=indoor_in_celsius,
            outside_temperature_in_celsius=outside_in_celsius,
        )
        is expected
    )


@pytest.mark.base
@pytest.mark.parametrize("indoor_in_celsius", [25.5, 27.0, 35.0])
def test_the_windows_stay_shut_in_the_heating_season(indoor_in_celsius: float) -> None:
    """A room heated above a 25 °C cooling set temperature in the heating season, with 10 °C outside, is not aired.

    Catches: the decision ignoring the heating season, which lets a room heated above the cooling set temperature
    flip the windows between the passes of one step.
    """
    assert not Building.occupants_open_the_windows(
        is_heating_season=True,
        initial_temperature_in_celsius=22.0,
        set_cooling_temperature_in_celsius=25.0,
        indoor_air_temperature_in_celsius=indoor_in_celsius,
        outside_temperature_in_celsius=10.0,
    )


@pytest.mark.base
def test_a_cooling_set_temperature_below_the_initial_temperature_never_opens_the_windows() -> None:
    """An aired room falls back to the initial temperature, so a cooling set temperature below it never airs."""
    assert not Building.occupants_open_the_windows(
        is_heating_season=False,
        initial_temperature_in_celsius=22.0,
        set_cooling_temperature_in_celsius=21.0,
        indoor_air_temperature_in_celsius=30.0,
        outside_temperature_in_celsius=10.0,
    )


class AiredDay(NamedTuple):
    """What the building did on the synthetic day, per step: its windows (1 open, 0 shut), its air temperature in °C and its passes."""

    open_window_per_step: List[float]
    indoor_air_temperature_in_celsius_per_step: List[float]
    passes_per_step: List[int]


class EmitterDay:
    """Drives the snapshot's scaled building through the synthetic day, heated by emitters that read its published air temperature.

    The scaled variant enables opening windows, starts at 19 °C and cools from 20 °C, so heat on the synthetic winter
    day drives it above its cooling set temperature; its heating set temperature is lowered to 18 °C, below the
    cooling set temperature, as a building requires. The emitters deliver ``UA (T_supply - T_air)``, where ``T_air``
    is the indoor air temperature the building published in the pass before: the same feedback through which a heat
    distribution system answers an aired room with more heat. Each step is iterated, restoring the state before every
    pass as the simulator does, until the delivered heat stops changing.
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
    #: The heating set temperature of the driven building, in °C: below the scaled variant's 20 °C cooling set
    #: temperature, which a building refuses to reach or exceed. The emitters, not the set point, heat this room.
    SET_HEATING_TEMPERATURE_IN_CELSIUS: float = 18.0

    @classmethod
    def run(cls, *, is_heating_season: bool, uses_emitters: bool) -> AiredDay:
        """Simulate the scaled building through the synthetic day and record its windows, room temperature and passes.

        Args:
            is_heating_season: The heating season the building reads on every step.
            uses_emitters: True to heat with the emitters' feedback, False to heat with the snapshot's fixed profile.

        Returns:
            The windows, the air temperature in °C and the pass count of every step.
        """
        building = Building(
            config=dataclasses.replace(
                OneDaySnapshot.config_for(OneDaySnapshot.SCALED_VARIANT_NAME),
                set_heating_temperature_in_celsius=cls.SET_HEATING_TEMPERATURE_IN_CELSIUS,
            ),
            my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
        )
        building.set_sim_repo(OneDaySnapshot.repository_with_synthetic_weather())
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building)
        heating_season_source = source_outputs["heating_season_channel"]
        sources = list(source_outputs.values())
        fft.add_global_index_of_components([*sources, building])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*sources, building]))
        building.i_prepare_simulation()
        input_vectors = SyntheticDayProfiles.input_vectors()
        day = AiredDay([], [], [])
        for timestep in range(SyntheticDayProfiles.TIMESTEPS):
            for channel_name, source_output in source_outputs.items():
                stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
            stsv.values[heating_season_source.global_index] = 1.0 if is_heating_season else 0.0
            building.i_save_state()
            passes = cls.converge_step(building, stsv, timestep) if uses_emitters else cls.simulate_once(building, stsv, timestep)
            outputs: Dict[str, float] = OneDaySnapshot.read_outputs(building, stsv)
            day.open_window_per_step.append(outputs[Building.OpenWindow])
            day.indoor_air_temperature_in_celsius_per_step.append(outputs[Building.TemperatureIndoorAir])
            day.passes_per_step.append(passes)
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

    Catches: the windows opening in the heating season, which overwrites the published air temperature with the
    initial temperature, raises the emitters' heat, and flips the windows between passes until the step gives up.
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
@pytest.mark.parametrize("enable_opening_windows", [True, False])
def test_the_heating_season_is_mandatory_only_for_a_building_that_opens_its_windows(
    enable_opening_windows: bool, redirected_solar_gain_cache
) -> None:
    """A building that opens its windows refuses to be built without the heating season; one that keeps them shut needs none.

    The setup rules refuse an unconnected mandatory input when the system is built (``CB-06`` for a Python setup,
    ``EF-31`` for an energy-system file). Catches: a building that airs on a heating season of 0 read from no source,
    which reopens the window flip, and a building with shut windows refused for a signal it never reads.
    """
    del redirected_solar_gain_cache
    config = dataclasses.replace(
        OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME), enable_opening_windows=enable_opening_windows
    )
    building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())

    assert building.heating_season_channel.is_mandatory is enable_opening_windows


@pytest.mark.base
@pytest.mark.parametrize(("heating_in_celsius", "cooling_in_celsius"), [(25.0, 25.0), (28.0, 25.0), (float("nan"), 25.0)])
def test_a_heating_set_temperature_at_or_above_the_cooling_set_temperature_is_refused(
    heating_in_celsius: float, cooling_in_celsius: float
) -> None:
    """Heating at 25 or 28 °C with cooling at 25 °C, or a NaN heating set temperature, is refused with both values named.

    Catches: a building whose theoretical demand asks to be cooled in one pass and heated in the next, which never
    converges (renovisorissues #126).
    """
    with pytest.raises(ValueError, match=r"'House' has set_heating_temperature_in_celsius .* and set_cooling_temperature_in_celsius 25.0"):
        Building.require_heating_below_cooling(
            building_name="House",
            set_heating_temperature_in_celsius=heating_in_celsius,
            set_cooling_temperature_in_celsius=cooling_in_celsius,
        )


@pytest.mark.base
def test_a_heating_set_temperature_below_the_cooling_set_temperature_is_accepted() -> None:
    """Heating at 24.9 °C with cooling at 25 °C builds. Catches a refusal that also takes the boundary's neighbours."""
    Building.require_heating_below_cooling(
        building_name="House", set_heating_temperature_in_celsius=24.9, set_cooling_temperature_in_celsius=25.0
    )


@pytest.mark.base
def test_a_building_heating_at_its_cooling_set_temperature_is_refused_when_it_is_built(redirected_solar_gain_cache) -> None:
    """The building's constructor applies the refusal. Catches a check that exists but is never called."""
    del redirected_solar_gain_cache
    config = dataclasses.replace(
        OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        set_heating_temperature_in_celsius=25.0,
        set_cooling_temperature_in_celsius=25.0,
    )
    with pytest.raises(ValueError, match="heating must stay below cooling"):
        Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())


@pytest.mark.base
def test_the_building_reads_the_heating_season_from_the_heating_curve() -> None:
    """The building's default connection reads ``HeatingSeason`` of the ``HeatingCurveController``.

    Catches: a building whose automatic wiring leaves the heating season open, which a system with opening windows
    then refuses although it has a heating curve.
    """
    (connection,) = Building.get_default_connections_from_heating_curve()

    assert connection.target_input_name == Building.HeatingSeason
    assert connection.source_class_name == HeatingCurveController.get_classname()
    assert connection.source_output_name == HeatingCurveController.HeatingSeason


@pytest.mark.base
@pytest.mark.parametrize(
    ("heating_in_celsius", "modifier_in_kelvin", "expected_in_celsius"),
    [
        (20.0, 2.0, 22.0),
        (20.0, 0.0, 20.0),
        (23.3, 2.0, 24.99),
        (24.9, 2.0, 24.99),
        (24.995, 2.0, 24.995),
        (23.3, -1.0, 22.3),
    ],
)
def test_the_energy_manager_s_raise_ends_just_below_the_cooling_set_temperature(
    heating_in_celsius: float, modifier_in_kelvin: float, expected_in_celsius: float
) -> None:
    """With a 25 °C cooling set temperature: 20 °C plus 2 K is 22 °C, 23.3 °C plus 2 K ends at 24.99 °C, 24.995 °C stays.

    Catches: a raise that lifts the heating set temperature to or above the cooling one, which the configured value may
    not reach (rob-s00056: 23.3 °C plus 2 K against 25 °C did not converge), and a cap that lowers the configured value
    itself or swallows a negative modifier.
    """
    assert Building.heating_set_temperature_with_raise_in_celsius(
        set_heating_temperature_in_celsius=heating_in_celsius,
        building_temperature_modifier_in_kelvin=modifier_in_kelvin,
        set_cooling_temperature_in_celsius=25.0,
    ) == pytest.approx(expected_in_celsius, abs=1e-12)


class RaisedDay:
    """Drives the snapshot's scaled building through the synthetic day with the energy manager's raise on all day.

    The building heats to 19.5 °C and cools from 20 °C, so a 2 K raise asks for 21.5 °C. A heater delivers the
    theoretical heating demand the building published in the pass before, as a distribution system following the
    demand does. Each step is iterated, restoring the state before every pass, until the delivered heat stops changing.
    The devices release 2 kW into the room, which warms its thermal mass enough that, uncapped, the room heated to
    21.5 °C asks to be cooled to 20 °C in the next pass and heated again in the one after (steps 70 to 72).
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
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building)
        fft.add_global_index_of_components([*source_outputs.values(), building])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))
        building.i_prepare_simulation()
        input_vectors = SyntheticDayProfiles.input_vectors()
        passes_per_step: List[int] = []
        for timestep in range(SyntheticDayProfiles.TIMESTEPS):
            for channel_name, source_output in source_outputs.items():
                stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
            stsv.values[source_outputs["building_temperature_modifier_channel"].global_index] = cls.RAISE_IN_KELVIN
            stsv.values[source_outputs["thermal_power_chp_channel"].global_index] = 0.0
            stsv.values[source_outputs["device_heat_gain_channel"].global_index] = cls.DEVICE_HEAT_GAIN_IN_WATT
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
    """A 19.5 °C building raised by 2 K against 20 °C cooling converges in every step with a heater following its demand.

    Uncapped, steps 70 to 72 do not converge in 100 passes; capped at 19.99 °C, every step takes at most 6 passes.

    Catches: the building applying the raise uncapped, which asks for 21.5 °C against 20 °C cooling and cycles between
    heating and cooling demand for more than 100 passes (the mechanism behind rob-s00056).
    """
    del redirected_solar_gain_cache
    passes_per_step = RaisedDay.passes_per_step()

    assert max(passes_per_step) <= RaisedDay.MAXIMUM_PASSES, f"a step did not converge: {passes_per_step}"
