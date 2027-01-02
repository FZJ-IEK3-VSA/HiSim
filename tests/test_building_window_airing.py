"""Airing is a ventilation heat flow the building books, modulated toward the closing temperature from physical room and outside states.

Open windows add an air-change rate to the ventilation of the indoor air for a share of the step. The window controller
modulates that share toward ``WindowControllerConfig.aired_temperature_in_celsius``, the closing temperature or in the
heating season a higher one, or opens fully when outside air cannot reach it.
The removed heat leaves on its own loss port and the published air temperature is the solve's. Once open, the windows
stay open from step to step until the room no longer needs them. The window controller decides, the building computes the
air exchange; here the two run together. The controller alone is tested in ``tests/test_window_controller.py``.
"""

import dataclasses
import math
from pathlib import Path
from typing import Dict, List, NamedTuple

import numpy as np
import pandas as pd
import pytest
import yaml
from dataclasses_json.undefined import UndefinedParameterError

from hisim import component as cp
from hisim.caching import CacheSettings
from hisim.components.building import Building, BuildingConfig, BuildingModelParameters
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.components.window_controller import WindowController, WindowControllerConfig
from hisim.energy_system.errors import EnergySystemWiringError
from hisim.energy_system.executor import build_energy_system
from hisim.preparation.step import PreparedResult
from hisim.setup_rules.components import MandatoryInputConnected
from hisim.setup_rules.rule import BuiltSystem
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.aired_house import AiredHouse
from tests.room_air_device import RoomAirDevice
from tests.test_building_one_day_snapshot import OneDaySnapshot, SyntheticDayProfiles


@pytest.fixture(name="redirected_solar_gain_cache")
def fixture_redirected_solar_gain_cache(tmp_path, monkeypatch) -> None:
    """Send the building's solar-gain cache into a temporary directory, so the test writes nothing into the tree."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))


class AiredBuilding:
    """The snapshot's building and its window controller, wired to the synthetic day's inputs of one step and driven step by step.

    The step is 18:00 without sun. Only the outside temperature, the delivered heat and the heating season differ
    between the tests, so each states what matters to it. For example, ``AiredBuilding(config, 26.0, 26.0)`` starts
    with the room air and the thermal mass at 26 °C and shut windows.
    """

    #: The step of the synthetic day whose inputs the building reads: 18:00, without sun.
    TIMESTEP: int = 72

    def __init__(
        self,
        config: BuildingConfig,
        indoor_air_temperature_in_celsius: float,
        thermal_mass_temperature_in_celsius: float,
        *,
        variant_name: str = OneDaySnapshot.DEFAULT_VARIANT_NAME,
        windows_are_open: bool = False,
        has_room_air_device: bool = False,
        window_closing_temperature_in_celsius: float = 22.0,
    ) -> None:
        """Build and wire the house, with a device for the room air on request, and save the temperatures, in °C, and windows as its start-of-step state."""
        self.building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())
        OneDaySnapshot.hand_over_the_synthetic_day(self.building)
        self.source_outputs = OneDaySnapshot.wire_synthetic_inputs(self.building, variant_name)
        if has_room_air_device:
            device = RoomAirDevice("Device")
            RoomAirDevice.wire(self.building, device)
            self.source_outputs.update({output.field_name: output for output in device.outputs})
        self.house = AiredHouse(self.building, window_closing_temperature_in_celsius)
        fft.add_global_index_of_components([*self.source_outputs.values(), *self.house.components])
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*self.source_outputs.values(), *self.house.components]))
        self.building.i_prepare_simulation()
        for channel_name, vector in OneDaySnapshot.input_vectors_for(variant_name).items():
            self.set_input(channel_name, vector[self.TIMESTEP])
        self.set_input("heating_season_channel", 0.0)
        self.set_input("thermal_power_delivered_channel", 0.0)
        self.building.state.indoor_air_temperature_in_celsius = indoor_air_temperature_in_celsius
        self.building.state.thermal_mass_temperature_in_celsius = thermal_mass_temperature_in_celsius
        self.building.i_save_state()
        if windows_are_open:
            self.house.start_with_windows(0.5)

    def set_input(self, channel_name: str, value: float) -> None:
        """Write the value the building reads on one input channel, or from an output of the device in its room, in its unit."""
        self.stsv.values[self.source_outputs[channel_name].global_index] = value

    def simulate_step(self, *, force_convergence: bool = False) -> Dict[str, float]:
        """Solve the step from its start for the heat on the inputs and return every output of the building and the controller."""
        self.house.simulate(self.TIMESTEP, self.stsv, force_convergence)
        return self.house.outputs(self.stsv)

    def simulate_steps(self, count: int) -> List[Dict[str, float]]:
        """Simulate that many steps, each starting where the one before ended, and return their outputs."""
        steps = []
        for _ in range(count):
            steps.append(self.simulate_step())
            self.house.save()
        return steps

    @staticmethod
    def config(
        *,
        variant_name: str = OneDaySnapshot.DEFAULT_VARIANT_NAME,
        initial_internal_temperature_in_celsius: float = 19.0,
        enable_opening_windows: bool = True,
        heating_device_also_cools: bool = False,
    ) -> BuildingConfig:
        """Return the snapshot config with the initial temperature, opening and cooling fields set."""
        return dataclasses.replace(
            OneDaySnapshot.config_for(variant_name),
            initial_internal_temperature_in_celsius=initial_internal_temperature_in_celsius,
            enable_opening_windows=enable_opening_windows,
            heating_device_also_cools=heating_device_also_cools,
        )

    def residual_in_watt(self, outputs: Dict[str, float]) -> float:
        """Return the heat entering the building minus its six losses and the heat its thermal mass stores in one step, in W.

        The power to the residence is net of all the heat the envelope radiates to the sky, which is added back here.
        """
        entering_in_watt: float = outputs[Building.TotalThermalPowerToResidence] + self.building.model_parameters.sky_radiation_loss_in_watt
        losses_in_watt = sum(
            outputs[name]
            for name in (
                Building.VentilationLossInWatt,
                Building.AiringLossInWatt,
                Building.TransmissionLossWindowsAndDoorsInWatt,
                Building.TransmissionLossOpaqueInWatt,
                Building.GainsLostThroughWindowsInWatt,
                Building.SkyRadiationLossInWatt,
            )
        )
        stored_in_watt = outputs[Building.ThermalMassStoredEnergyIncreaseInWattHour] * 3600.0 / SyntheticDayProfiles.SECONDS_PER_TIMESTEP
        return entering_in_watt - losses_in_watt - stored_in_watt

    def expected_airing_conductance_in_watt_per_kelvin(self) -> float:
        """Compute the airing conductance independently from the TABULA row's room height, floor area and air-change rate."""
        information = self.building.model_parameters
        assert information.tabula_facts is not None
        row = TabulaBuildingDerivation.lookup_row(information.tabula_facts.buildingcode)
        air_volume_in_m3 = float(row["h_room"].values[0]) * information.scaled_conditioned_floor_area_in_m2
        return float(0.34 * Building.AIRING_AIR_CHANGE_RATE_PER_HOUR * air_volume_in_m3)


@pytest.mark.base
def test_the_airing_conductance_is_the_air_change_rate_times_the_air_volume() -> None:
    """The base ventilation and airing are the same conductance at their own air-change rates, 0.34 Wh/(m3 K) each m3 and 1/h.

    Catches: airing on another air volume or heat capacity than the building's own ventilation.
    """
    building = Building(
        config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
    )
    information = building.model_parameters
    assert information.tabula_facts is not None
    row = TabulaBuildingDerivation.lookup_row(information.tabula_facts.buildingcode)
    air_volume_in_m3 = float(row["h_room"].values[0]) * information.scaled_conditioned_floor_area_in_m2
    assert information.ventilation_conductance_in_watt_per_kelvin(1.0) == pytest.approx(0.34 * air_volume_in_m3)
    assert information.ventilation_conductance_in_watt_per_kelvin(0.0) == 0.0
    assert building.airing_conductance_in_watt_per_kelvin == pytest.approx(0.34 * 8.0 * air_volume_in_m3)
    assert building.thermal_conductance_by_ventilation_in_watt_per_kelvin == pytest.approx(
        0.34 * float(row["n_air_use"].values[0] + row["n_air_infiltration"].values[0]) * air_volume_in_m3
    )


@pytest.mark.base
def test_the_initial_temperature_no_longer_sizes_the_building_heating_load() -> None:
    """Changing the startup temperature for a mid-year run leaves the design heating load unchanged."""
    config = OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    information = config.model_parameters()
    baseline = information.max_thermal_building_demand_in_watt
    midyear = dataclasses.replace(
        config, initial_internal_temperature_in_celsius=19.0
    ).model_parameters().max_thermal_building_demand_in_watt
    assert BuildingModelParameters.INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS == 22.0
    assert midyear == pytest.approx(baseline)
    assert baseline == pytest.approx(
        (
            information.total_heat_conductance_transmission
            + information.total_heat_conductance_ventilation
        )
        * (
            BuildingModelParameters.INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS
            - information.heating_reference_temperature_in_celsius
        )
    )


@pytest.mark.base
def test_the_opening_decision_reads_the_start_of_step_air_temperature_not_the_pass_solved_air(
    redirected_solar_gain_cache,
) -> None:
    """A 20.0 C start below the 20.01 C threshold never opens, even when 20 kW drives the pass's solved air far above it."""
    del redirected_solar_gain_cache
    config = AiredBuilding.config(
        variant_name=OneDaySnapshot.SCALED_VARIANT_NAME,
        initial_internal_temperature_in_celsius=20.0,
    )
    aired = AiredBuilding(config, 20.0, 20.0, variant_name=OneDaySnapshot.SCALED_VARIANT_NAME, window_closing_temperature_in_celsius=19.0)
    unheated = aired.simulate_step()
    aired.set_input("thermal_power_delivered_channel", 20000.0)
    heated = aired.simulate_step()
    assert heated[Building.TemperatureIndoorAir] > OneDaySnapshot.SCALED_VARIANT_SET_COOLING_TEMPERATURE_IN_CELSIUS + WindowController.WINDOW_OPENING_MARGIN_IN_KELVIN
    assert heated[WindowController.OpenWindow] == 0.0
    assert unheated[WindowController.OpenWindow] == 0.0


@pytest.mark.base
@pytest.mark.parametrize("outside_in_celsius", [-5.0, 5.0, 15.0, 21.0])
@pytest.mark.parametrize("thermal_mass_in_celsius", [23.0, 25.0, 30.0])
@pytest.mark.parametrize("delivered_heat_in_watt", [0.0, 1500.0])
def test_the_physical_state_controller_converges_and_cools_toward_the_closing_temperature(
    outside_in_celsius: float, thermal_mass_in_celsius: float, delivered_heat_in_watt: float, redirected_solar_gain_cache
) -> None:
    """Over repeated steps against warm walls, the PI controller settles the room near 22 °C or opens fully when out of reach."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), max(26.0, thermal_mass_in_celsius), thermal_mass_in_celsius)
    aired.set_input("temperature_outside_channel", outside_in_celsius)
    aired.set_input("thermal_power_delivered_channel", delivered_heat_in_watt)
    steps = aired.simulate_steps(10)
    assert all(abs(aired.residual_in_watt(step)) < 1e-6 for step in steps)
    settled = steps[-1]
    if settled[WindowController.WindowOpenShareOfStep] == 1.0:
        assert settled[Building.TemperatureIndoorAir] >= 22.0 - 0.7
    elif settled[WindowController.WindowOpenShareOfStep] == 0.0:
        assert settled[Building.TemperatureIndoorAir] <= 22.0 + 0.7
    else:
        assert settled[Building.TemperatureIndoorAir] == pytest.approx(22.0, abs=0.7)


@pytest.mark.base
def test_a_partly_open_step_cools_toward_the_closing_temperature_and_books_its_heat(redirected_solar_gain_cache) -> None:
    """A 26 °C room with 10.8 °C outside airs partway, cools toward 22 °C, and closes its balance with the airing heat."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    outside_in_celsius = SyntheticDayProfiles.outdoor_temperature_in_celsius(AiredBuilding.TIMESTEP)
    steps = aired.simulate_steps(6)
    first = steps[0]
    share = first[WindowController.WindowOpenShareOfStep]
    first_air = first[Building.TemperatureIndoorAir]
    assert first[WindowController.OpenWindow] == 1.0
    assert 0.0 < share < 1.0
    assert first_air < 26.0
    assert share == pytest.approx(0.25 * (first_air - 22.0) / (first_air - outside_in_celsius), rel=1e-9)
    assert first[Building.AiringLossInWatt] == pytest.approx(
        share * aired.expected_airing_conductance_in_watt_per_kelvin() * (first_air - outside_in_celsius),
        rel=1e-9,
    )
    assert first[Building.VentilationLossInWatt] > 0.0
    assert aired.residual_in_watt(first) == pytest.approx(0.0, abs=1e-6)
    assert steps[-1][Building.TemperatureIndoorAir] == pytest.approx(22.0, abs=0.3)


@pytest.mark.base
def test_a_heated_room_is_aired_to_one_kelvin_above_its_heating_set_temperature(redirected_solar_gain_cache) -> None:
    """In the season, heated to the 22 °C closing temperature, the room is aired toward 23 °C so airing never makes a device heat."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    outside_in_celsius = SyntheticDayProfiles.outdoor_temperature_in_celsius(AiredBuilding.TIMESTEP)
    aired.set_input("heating_season_channel", 1.0)
    aired.set_input("effective_set_heating_temperature_channel", 22.0)
    steps = aired.simulate_steps(6)
    first = steps[0]
    first_air = first[Building.TemperatureIndoorAir]
    assert first[WindowController.OpenWindow] == 1.0
    assert first[WindowController.WindowOpenShareOfStep] == pytest.approx(0.25 * (first_air - 23.0) / (first_air - outside_in_celsius), rel=1e-9)
    assert all(step[Building.TemperatureIndoorAir] > 22.0 for step in steps)
    assert all(step[Building.TheoreticalHeatingDemand] == 0.0 for step in steps)
    assert steps[-1][Building.TemperatureIndoorAir] == pytest.approx(23.0, abs=0.3)


@pytest.mark.base
def test_the_windows_are_open_the_whole_step_when_the_closing_temperature_is_out_of_reach(redirected_solar_gain_cache) -> None:
    """With 24 °C outside, between the 22 °C closing temperature and the 26 °C room, the windows are open the whole step."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    aired.set_input("temperature_outside_channel", 24.0)
    outputs = aired.simulate_step()
    assert outputs[WindowController.OpenWindow] == 1.0
    assert outputs[WindowController.WindowOpenShareOfStep] == 1.0
    assert 24.0 < outputs[Building.TemperatureIndoorAir] < 26.0
    assert outputs[Building.AiringLossInWatt] > 0.0


@pytest.mark.base
def test_hot_outside_step_does_not_latch_integral_into_overshoot_when_outside_cools(redirected_solar_gain_cache) -> None:
    """A fully open step with outside >= closing target holds the integral bias so a subsequent cold step does not overshoot below 22 °C."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    aired.set_input("temperature_outside_channel", 23.0)
    hot_step = aired.simulate_step()
    assert hot_step[WindowController.WindowOpenShareOfStep] == 1.0 and aired.house.state_of_the_windows.integral_bias == 0.0
    aired.house.save()
    aired.set_input("temperature_outside_channel", 10.0)
    cool_steps = aired.simulate_steps(6)
    assert cool_steps[0][Building.TemperatureIndoorAir] > 22.0
    assert all(step[Building.TemperatureIndoorAir] >= 21.5 for step in cool_steps)


@pytest.mark.base
def test_aired_house_raises_when_convergence_passes_are_exhausted(
    redirected_solar_gain_cache, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AiredHouse.simulate fails loudly instead of returning an unconverged pass when MAXIMUM_PASSES is reached."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    monkeypatch.setattr(AiredHouse, "MAXIMUM_PASSES", 1)
    with pytest.raises(RuntimeError, match="failed to converge"):
        aired.simulate_step()


@pytest.mark.base
def test_the_theoretical_cooling_demand_uses_the_airing_conductance_of_the_step(redirected_solar_gain_cache) -> None:
    """Once airing holds the room near 22 °C, below the 25 °C cooling set temperature, it asks for no cooling.

    Catches: a demand computed with shut windows, which removes the heat a second time.
    """
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    steps = aired.simulate_steps(6)
    settled = steps[-1]
    assert settled[WindowController.OpenWindow] == 1.0
    assert settled[Building.TheoreticalCoolingDemand] == 0.0
    assert settled[Building.TheoreticalHeatingDemand] == 0.0


@pytest.mark.base
def test_the_windows_stay_open_until_the_room_no_longer_needs_them(redirected_solar_gain_cache) -> None:
    """A room with 26 °C walls and 15 °C outside is aired without a break and shut once, when its walls have cooled.

    The balance closes in every step. Catches: windows that shut because airing itself has cooled the air, so that
    the warm walls heat it up again and the windows open and shut in turn.
    """
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    aired.set_input("temperature_outside_channel", 15.0)
    steps = aired.simulate_steps(200)
    windows = [step[WindowController.OpenWindow] for step in steps]
    open_count = int(sum(windows))
    assert 10 < open_count < len(steps)
    assert windows == [1.0] * open_count + [0.0] * (len(steps) - open_count)
    for step in steps[:open_count]:
        assert 0.0 < step[WindowController.WindowOpenShareOfStep] < 1.0
    for earlier, later in zip(steps[:4], steps[1:5], strict=False):
        assert later[Building.TemperatureIndoorAir] < earlier[Building.TemperatureIndoorAir]
    for step in steps[5:open_count]:
        assert step[Building.TemperatureIndoorAir] == pytest.approx(22.0, abs=0.28)
    assert steps[open_count - 1][Building.TemperatureIndoorAir] == pytest.approx(22.0, abs=0.1)
    assert steps[open_count - 1][WindowController.WindowOpenShareOfStep] < 0.01
    assert all(step[WindowController.WindowOpenShareOfStep] == 0.0 for step in steps[open_count:])
    assert all(step[Building.TemperatureIndoorAir] <= 22.0 for step in steps[open_count:])
    assert all(abs(aired.residual_in_watt(step)) < 1e-6 for step in steps)


@pytest.mark.base
@pytest.mark.parametrize(
    ("channel_name", "value", "opens"),
    [
        ("temperature_outside_channel", 15.0, 1.0),
        ("temperature_outside_channel", 22.0, 0.0),
        ("heating_season_channel", 1.0, 1.0),
        ("effective_set_cooling_temperature_channel", 22.0, 1.0),
    ],
)
def test_open_windows_shut_when_airing_is_no_longer_allowed(
    channel_name: str, value: float, opens: float, redirected_solar_gain_cache
) -> None:
    """Windows left open over warm walls shut when the outside is as warm as the room, but not in the heating season or for a low cooling set temperature.

    Catches: windows that stay open under a condition that forbids opening them.
    """
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 22.0, 25.0, windows_are_open=True)
    aired.set_input(channel_name, value)
    outputs = aired.simulate_step()
    assert outputs[WindowController.OpenWindow] == opens
    assert (outputs[Building.AiringLossInWatt] > 0.0) is (opens == 1.0)


@pytest.mark.base
def test_a_building_that_does_not_open_windows_keeps_them_shut(redirected_solar_gain_cache) -> None:
    """With ``enable_opening_windows`` off, a 26 °C room is not aired and needs no window controller."""
    del redirected_solar_gain_cache
    outputs = AiredBuilding(AiredBuilding.config(enable_opening_windows=False), 26.0, 26.0).simulate_step()
    assert WindowController.OpenWindow not in outputs
    assert outputs[Building.AiringLossInWatt] == 0.0


@pytest.mark.base
@pytest.mark.parametrize("enable_opening_windows", [True, False])
def test_a_building_whose_occupants_open_windows_must_have_a_window_controller(enable_opening_windows: bool, tmp_path: Path) -> None:
    """The share is a mandatory input of a building that opens windows, so EF-31 and CB-06 refuse one without a controller, and of no other."""
    building = Building(
        config=AiredBuilding.config(enable_opening_windows=enable_opening_windows), my_simulation_parameters=OneDaySnapshot.simulation_parameters()
    )
    assert building.window_open_share_of_step_channel.is_mandatory is enable_opening_windows
    (connection,) = Building.get_default_connections_from_window_controller()
    assert (connection.target_input_name, connection.source_class_name, connection.source_output_name) == (
        Building.WindowOpenShareOfStep, WindowController.get_classname(), WindowController.WindowOpenShareOfStep
    )
    built_system = BuiltSystem(components=(building,), outputs=tuple(building.outputs))
    cb06_ports = {fault.port for fault in MandatoryInputConnected().check(built_system)}
    assert (Building.WindowOpenShareOfStep in cb06_ports) is enable_opening_windows
    if enable_opening_windows:
        root = Path(__file__).resolve().parents[1]
        source = root / "energy_systems" / "household_gas_building_sizer.composed.energy_system.yaml"
        doc = yaml.safe_load(source.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"))
        del doc["components"]["WindowController"]
        doc["components"]["Building"]["inputs"] = [item for item in doc["components"]["Building"]["inputs"] if item != "WindowController"]
        es_path = tmp_path / "no_window_controller.composed.energy_system.yaml"
        es_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
        with pytest.raises(EnergySystemWiringError) as failure:
            build_energy_system(es_path, SimulationParameters.one_day_only(2021, 900))
        assert failure.value.error_id.value == "EF-31"
        assert Building.WindowOpenShareOfStep in str(failure.value)


@pytest.mark.base
@pytest.mark.parametrize(("enable_opening_windows", "share"), [(True, 1.1), (True, -0.1), (True, math.nan), (False, 0.5)])
def test_the_building_refuses_a_share_it_cannot_open_its_windows_for(
    enable_opening_windows: bool, share: float, redirected_solar_gain_cache
) -> None:
    """A share outside 0 to 1 stops the run, and so does any opening in a building whose occupants open no windows."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(enable_opening_windows=enable_opening_windows), 26.0, 26.0)
    channel = aired.building.window_open_share_of_step_channel
    channel.source_output = aired.source_outputs["thermal_power_chp_channel"]
    aired.set_input("thermal_power_chp_channel", share)
    with pytest.raises(ValueError, match="are to be open for a share of"):
        aired.building.i_simulate(AiredBuilding.TIMESTEP, aired.stsv, False)


@pytest.mark.base
def test_a_building_with_opening_windows_disabled_refuses_a_wired_window_controller(redirected_solar_gain_cache) -> None:
    """A real WindowController wired to a building with enable_opening_windows=False is refused even when its share is 0."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(enable_opening_windows=False), 26.0, 26.0)
    controller = WindowController(aired.building.my_simulation_parameters, WindowControllerConfig.preset_standard("WindowController"))
    aired.building.window_open_share_of_step_channel.source_output = controller.window_open_share_of_step_channel
    with pytest.raises(ValueError, match="enable_opening_windows is False"):
        aired.building.i_simulate(AiredBuilding.TIMESTEP, aired.stsv, False)


@pytest.mark.base
def test_building_config_refuses_non_bool_opening_flag_and_moved_closing_temperature_key() -> None:
    """Non-bool flags (via replace, assignment, or from_dict) and the moved closing-temperature key/attribute are refused."""
    base_payload = {"component_id": {"name": "Building"}, "building_code": "DE.N.SFH.09.Gen.ReEx.001.002", "building_heat_capacity_class": "medium"}
    for flag_name in ("enable_opening_windows", "heating_device_also_cools", "both_set_points_every_step"):
        with pytest.raises(ValueError, match=f"{flag_name}.*must be a bool"):
            dataclasses.replace(AiredBuilding.config(), **{flag_name: "false"})  # type: ignore[arg-type]
        config = AiredBuilding.config()
        with pytest.raises(ValueError, match=f"{flag_name}.*must be a bool"):
            setattr(config, flag_name, "false")
        for bad_raw in ("false", 1):
            with pytest.raises(ValueError, match=f"{flag_name}.*must be a bool"):
                BuildingConfig.from_dict({**base_payload, flag_name: bad_raw})
    with pytest.raises(AttributeError, match="WindowControllerConfig"):
        AiredBuilding.config().window_closing_temperature_in_celsius = 24.0  # type: ignore[attr-defined]
    with pytest.raises(UndefinedParameterError):
        BuildingConfig.from_dict({**base_payload, "window_closing_temperature_in_celsius": 24.0})


@pytest.mark.base
@pytest.mark.parametrize("share", [0.0, 0.25, 1.0])
def test_the_building_opens_its_windows_as_far_as_it_is_told(share: float, redirected_solar_gain_cache) -> None:
    """The airing loss is the share of the airing conductance times the room above the outside; air temperature lies between shut and fully open."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    share_source = aired.building.window_open_share_of_step_channel.source_output
    assert share_source is not None

    def run_with_share(value: float) -> Dict[str, float]:
        aired.building.i_restore_state()
        aired.stsv.values[share_source.global_index] = value
        aired.building.i_simulate(AiredBuilding.TIMESTEP, aired.stsv, False)
        return OneDaySnapshot.read_outputs(aired.building, aired.stsv)

    shut = run_with_share(0.0)[Building.TemperatureIndoorAir]
    fully_open = run_with_share(1.0)[Building.TemperatureIndoorAir]
    outputs = run_with_share(share)
    air_in_celsius = outputs[Building.TemperatureIndoorAir]
    outside_in_celsius = SyntheticDayProfiles.outdoor_temperature_in_celsius(AiredBuilding.TIMESTEP)
    assert outputs[Building.AiringLossInWatt] == pytest.approx(
        share * aired.expected_airing_conductance_in_watt_per_kelvin() * (air_in_celsius - outside_in_celsius)
    )
    assert fully_open <= air_in_celsius <= shut
    assert (air_in_celsius == shut, air_in_celsius == fully_open) == (share == 0.0, share == 1.0)
    assert aired.residual_in_watt(outputs) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.base
@pytest.mark.parametrize("enable_opening_windows", [True, False])
@pytest.mark.parametrize("heating_device_also_cools", [True, False])
def test_a_heating_device_that_cools_beside_opening_windows_must_be_stated(
    enable_opening_windows: bool, heating_device_also_cools: bool, redirected_solar_gain_cache
) -> None:
    """A distribution system that takes 200 W out of the room stops the run when the occupants may open the windows and the config does not say that it cools.

    The CHP heats the room with more than that in the same step. Catches: a cooling hidden by the heat of the CHP.
    """
    del redirected_solar_gain_cache
    config = AiredBuilding.config(enable_opening_windows=enable_opening_windows, heating_device_also_cools=heating_device_also_cools)
    aired = AiredBuilding(config, 22.0, 26.0)
    aired.set_input("thermal_power_delivered_channel", -200.0)
    if enable_opening_windows and not heating_device_also_cools:
        with pytest.raises(ValueError, match="set heating_device_also_cools to true"):
            aired.simulate_step()
    else:
        assert aired.simulate_step()[Building.TotalThermalPowerToResidence] > 0.0


@pytest.mark.base
def test_the_heat_a_device_takes_from_the_room_air_leaves_the_room(redirected_solar_gain_cache) -> None:
    """A unit that draws 200 W from a 26 °C room beside occupants who may open the windows runs, and the room gets 200 W less.

    Catches: a building that refuses the unit in a house whose windows open, or that leaves its cooling out of the room's heat.
    """
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0, has_room_air_device=True)
    at_rest = aired.simulate_step()
    aired.set_input(RoomAirDevice.HeatTakenInWatt, 200.0)
    cooled = aired.simulate_step()
    assert cooled[WindowController.OpenWindow] == 0.0
    assert cooled[Building.TotalThermalPowerToResidence] == pytest.approx(at_rest[Building.TotalThermalPowerToResidence] - 200.0)
    assert cooled[Building.TemperatureIndoorAir] < at_rest[Building.TemperatureIndoorAir]
    assert aired.residual_in_watt(cooled) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.base
@pytest.mark.parametrize("is_heating_season", [True, False])
@pytest.mark.parametrize(
    ("has_room_air_device", "heating_device_also_cools"),
    [(False, False), (True, False), (False, True)],
    ids=["no cooling device", "a device that cools the room air", "a heating device that also cools"],
)
def test_beside_a_cooling_device_the_occupants_air_only_in_the_heating_season(
    has_room_air_device: bool, heating_device_also_cools: bool, is_heating_season: bool, redirected_solar_gain_cache
) -> None:
    """A 26 °C room with 10.8 °C outside is aired toward 22 °C, except where a cooling device may run; the balance closes."""
    del redirected_solar_gain_cache
    config = AiredBuilding.config(heating_device_also_cools=heating_device_also_cools)
    aired = AiredBuilding(config, 26.0, 26.0, has_room_air_device=has_room_air_device)
    aired.set_input("heating_season_channel", float(is_heating_season))
    outputs = aired.simulate_step()
    is_aired = is_heating_season or not (has_room_air_device or heating_device_also_cools)
    assert outputs[WindowController.OpenWindow] == float(is_aired)
    assert (outputs[Building.AiringLossInWatt] > 0.0) is is_aired
    if is_aired:
        outside_in_celsius = SyntheticDayProfiles.outdoor_temperature_in_celsius(AiredBuilding.TIMESTEP)
        air_in_celsius = outputs[Building.TemperatureIndoorAir]
        share = outputs[WindowController.WindowOpenShareOfStep]
        assert air_in_celsius < 26.0
        assert share == pytest.approx(0.25 * (air_in_celsius - 22.0) / (air_in_celsius - outside_in_celsius), rel=1e-9)
        assert outputs[Building.AiringLossInWatt] == pytest.approx(
            share * aired.expected_airing_conductance_in_watt_per_kelvin() * (air_in_celsius - outside_in_celsius),
            rel=1e-9,
        )
    assert aired.residual_in_watt(outputs) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.base
@pytest.mark.parametrize("is_heating_season", [True, False])
def test_a_room_that_is_not_too_warm_is_not_aired(is_heating_season: bool, redirected_solar_gain_cache) -> None:
    """A 24 °C room, below its 25 °C cooling set temperature, keeps its windows shut on every day."""
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 24.0, 24.0)
    aired.set_input("heating_season_channel", float(is_heating_season))
    assert aired.simulate_step()[WindowController.OpenWindow] == 0.0


@pytest.mark.base
def test_airing_in_the_heating_season_leaves_the_heating_nothing_to_do(redirected_solar_gain_cache) -> None:
    """A 28 °C room heated to 24 °C, as after a 4 K raise by the energy manager, is aired toward 25 °C and asks for no heat.

    A room at 24.5 °C, between the heating set temperature and the 25 °C, is not aired although it is cooled from 23 °C on.
    Catches: airing toward the 22 °C closing temperature, which makes the heating run against the open windows.
    """
    del redirected_solar_gain_cache
    for start_in_celsius, share_is_positive in ((28.0, True), (24.5, False)):
        aired = AiredBuilding(AiredBuilding.config(), start_in_celsius, start_in_celsius)
        aired.set_input("heating_season_channel", 1.0)
        aired.set_input("effective_set_heating_temperature_channel", 24.0)
        aired.set_input("effective_set_cooling_temperature_channel", 23.0)
        steps = aired.simulate_steps(6)
        outputs = steps[0]
        assert (outputs[WindowController.OpenWindow], outputs[WindowController.WindowOpenShareOfStep] > 0.0) == (float(share_is_positive), share_is_positive)
        if share_is_positive:
            outside_in_celsius = SyntheticDayProfiles.outdoor_temperature_in_celsius(AiredBuilding.TIMESTEP)
            first_air = outputs[Building.TemperatureIndoorAir]
            assert outputs[WindowController.WindowOpenShareOfStep] == pytest.approx(0.25 * (first_air - 25.0) / (first_air - outside_in_celsius), rel=1e-9)
            assert all(step[Building.TemperatureIndoorAir] > 24.0 for step in steps)
            assert all(step[Building.TheoreticalHeatingDemand] == 0.0 for step in steps)
            assert steps[-1][Building.TemperatureIndoorAir] == pytest.approx(25.0, abs=0.3)


@pytest.mark.base
def test_the_occupants_leave_the_heat_the_energy_manager_stored(redirected_solar_gain_cache) -> None:
    """A house heated to 24 °C during a raise and to 22 °C afterwards is still aired to 25 °C, in the heating season only.

    The room is at 24.5 °C when the raise ends, with a 23 °C cooling set temperature: above the 23 °C of a house that was
    never raised, so without the memory the occupants would let the stored heat out. Outside the season they do open.
    """
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 24.5, 24.5)
    aired.set_input("heating_season_channel", 1.0)
    aired.set_input("effective_set_cooling_temperature_channel", 23.0)
    aired.set_input("effective_set_heating_temperature_channel", 24.0)
    aired.simulate_step()
    aired.building.state.indoor_air_temperature_in_celsius = 24.5
    aired.house.save()
    aired.set_input("effective_set_heating_temperature_channel", 22.0)
    assert aired.simulate_step()[WindowController.OpenWindow] == 0.0
    aired.set_input("heating_season_channel", 0.0)
    assert aired.simulate_step()[WindowController.OpenWindow] == 1.0


@pytest.mark.base
def test_a_raise_does_not_outlast_the_heating_season(redirected_solar_gain_cache) -> None:
    """A house heated to 24 °C in one season and to 20 °C in the next is aired by the 20 °C again.

    The set temperature is still 24 °C in the step between the seasons. The room is at 24.5 °C with a 23 °C cooling set
    temperature, so the occupants open the windows unless they still air down to 25 °C. Catches: a controller that does not
    tell its state that the season ended, and a reset that keeps the set temperature of the step between the seasons.
    """
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 24.5, 24.5)
    aired.set_input("effective_set_cooling_temperature_channel", 23.0)
    windows = []
    for is_heating_season, set_heating_temperature_in_celsius in ((1.0, 24.0), (0.0, 24.0), (1.0, 20.0)):
        aired.set_input("heating_season_channel", is_heating_season)
        aired.set_input("effective_set_heating_temperature_channel", set_heating_temperature_in_celsius)
        windows.append(aired.simulate_step()[WindowController.OpenWindow])
        aired.building.state.indoor_air_temperature_in_celsius = 24.5
        aired.house.save()
        aired.house.start_with_windows(0.0)
    assert windows == [0.0, 1.0, 1.0]


@pytest.mark.base
def test_the_windows_do_not_change_with_the_heat_of_a_step(redirected_solar_gain_cache) -> None:
    """Solved with other delivered heats, a step repeats the first solution after restore and holds its decision when forced.

    A heater delivers 5 kW in the first and third unforced passes. The unheated pass needs less or no airing; restoring
    before the third reproduces the 5 kW solution within convergence precision. A forced pass after the 5 kW pass with
    0 W delivered holds the controller's last free decision instead of deciding anew.
    """
    del redirected_solar_gain_cache
    aired = AiredBuilding(AiredBuilding.config(), 22.0, 21.0, windows_are_open=True)
    aired.house.start_with_windows(0.01)
    aired.set_input("thermal_power_delivered_channel", 5000.0)
    first = aired.simulate_step(force_convergence=False)
    mass_in_celsius = aired.building.state.thermal_mass_temperature_in_celsius
    assert 0.0 < first[WindowController.WindowOpenShareOfStep] < 1.0
    assert aired.house.state_of_the_windows.open_share_of_step > 0.0
    aired.set_input("thermal_power_delivered_channel", 0.0)
    unheated = aired.simulate_step(force_convergence=False)
    assert unheated[WindowController.OpenWindow] == 0.0
    assert unheated[WindowController.WindowOpenShareOfStep] == 0.0
    assert aired.house.state_of_the_windows.open_share_of_step == 0.0
    aired.set_input("thermal_power_delivered_channel", 5000.0)
    third = aired.simulate_step(force_convergence=False)
    assert third == first
    assert aired.building.state.thermal_mass_temperature_in_celsius == mass_in_celsius
    assert aired.house.state_of_the_windows.open_share_of_step > 0.0
    aired.set_input("thermal_power_delivered_channel", 0.0)
    forced = aired.simulate_step(force_convergence=True)
    assert forced[WindowController.OpenWindow] == third[WindowController.OpenWindow]
    assert forced[WindowController.WindowOpenShareOfStep] == third[WindowController.WindowOpenShareOfStep]
    assert aired.house.state_of_the_windows.open_share_of_step == third[WindowController.WindowOpenShareOfStep]


class HotWeekResult(NamedTuple):
    """The hot-week totals and trajectory a run produced at one step length."""

    airing_heat_in_kwh: float
    overheating_hours: float
    airing_open_hours: float
    minimum_indoor_air_in_celsius: float
    maximum_indoor_air_in_celsius: float
    partially_open_steps: int
    fully_open_steps: int
    window_changes: int


class HotWeekResolution:
    """Simulates one physical hot-July week at a chosen step length with the same weather and gains.

    The forcing is one continuous seven-day series sampled at 60 s; a coarser run averages blocks of those
    60 s values, so the 60 s and 900 s runs see the same outdoor temperature, solar irradiance and internal gains.
    Overheating hours integrate the temperature trajectory linearly over each step from the start-of-step to the
    published end-of-step air, and airing-open hours integrate :attr:`WindowController.WindowOpenShareOfStep`, so neither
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
    #: Outdoor temperature mean and diurnal amplitude, in °C: a summer week, 15 to 27 °C, with nights cool enough to
    #: air the room down to its closing temperature.
    OUTDOOR_TEMPERATURE_MEAN_IN_CELSIUS: float = 21.0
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
        config = AiredBuilding.config(
            initial_internal_temperature_in_celsius=22.0,
        )
        building = Building(config=config, my_simulation_parameters=simulation_parameters)
        weather = dataclasses.replace(
            fft.synthetic_weather_year(timestep_count, seconds_per_timestep),
            standard_time_labels=pd.date_range(simulation_parameters.start_date, periods=timestep_count, freq=f"{seconds_per_timestep}s"),
            azimuth_in_degrees=np.array(forcing["azimuth"]),
            apparent_zenith_in_degrees=np.array(forcing["apparent_zenith"]),
            direct_normal_irradiance_in_watt_per_square_meter=np.array(forcing["direct_normal_irradiance"]),
            direct_normal_irradiance_extra_in_watt_per_square_meter=np.array(forcing["direct_normal_irradiance_extra"]),
            diffuse_horizontal_irradiance_in_watt_per_square_meter=np.array(forcing["diffuse_horizontal_irradiance"]),
            global_horizontal_irradiance_in_watt_per_square_meter=np.array(forcing["global_horizontal_irradiance"]),
        )
        OneDaySnapshot.hand_over_weather(building, PreparedResult(key=f"{cls.ARTIFACT_KEY_PREFIX}-{seconds_per_timestep}s", result=weather))
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, OneDaySnapshot.DEFAULT_VARIANT_NAME)
        house = AiredHouse(building)
        fft.add_global_index_of_components([*source_outputs.values(), *house.components])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), *house.components]))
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
        windows: List[float] = []
        for timestep in range(timestep_count):
            for channel_name, source_output in source_outputs.items():
                stsv.values[source_output.global_index] = vectors[channel_name][timestep]
            house.save()
            house.simulate(timestep, stsv)
            outputs = house.outputs(stsv)
            open_share = outputs[WindowController.WindowOpenShareOfStep]
            windows.append(outputs[WindowController.OpenWindow])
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
            window_changes=sum(before != after for before, after in zip(windows, windows[1:], strict=False)),
        )


@pytest.mark.base
def test_airing_heat_and_overheating_hours_agree_between_60s_and_900s(redirected_solar_gain_cache) -> None:
    """The same summer week at 60 s and 900 s agrees on airing heat and overheating hours within 5 %, and airs once a night.

    Around 13:45 the room and the outside air cross at 25 °C, so at 60 s the windows also open for a few minutes then.
    Catches: windows that open and shut in turn, over 100 changes in this week at 900 s and over 1000 at 60 s.
    """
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
        assert result.partially_open_steps > 0
        assert result.window_changes <= 5 * HotWeekResolution.WEEK_DAYS
    assert result_900s.airing_heat_in_kwh == pytest.approx(
        result_60s.airing_heat_in_kwh, rel=HotWeekResolution.RELATIVE_TOLERANCE
    ), f"airing heat 60 s {result_60s.airing_heat_in_kwh:.4f} kWh, 900 s {result_900s.airing_heat_in_kwh:.4f} kWh"
    assert result_900s.overheating_hours == pytest.approx(
        result_60s.overheating_hours, rel=HotWeekResolution.RELATIVE_TOLERANCE
    ), f"overheating 60 s {result_60s.overheating_hours:.4f} h, 900 s {result_900s.overheating_hours:.4f} h"
    assert result_900s.airing_open_hours == pytest.approx(
        result_60s.airing_open_hours, rel=HotWeekResolution.RELATIVE_TOLERANCE
    ), f"airing open 60 s {result_60s.airing_open_hours:.4f} h, 900 s {result_900s.airing_open_hours:.4f} h"
