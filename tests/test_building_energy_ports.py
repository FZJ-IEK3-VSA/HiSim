"""The building's energy ports close the 5R1C model of ISO 13790 in every step.

The building declares what enters its heated zone (the space heating its heating system delivers, the heat of a CHP,
the sun through the windows and the opaque elements, the internal gains), the heat a cooling device takes out, the
zone's losses to the outside (the radiation to the sky among them) and the change of the heat its thermal mass holds.
The 5R1C model has three nodes: the indoor air and the internal surface hold no heat, the thermal mass holds C_m.
Adding the three node equations of a step cancels every conductance between the nodes, so the heating, internal gains
and positive solar gains equal the ventilation loss H_ve (theta_air - theta_e), the transmission losses
H_tr_w (theta_s - theta_e) and H_tr_em (theta_m - theta_e), the share of the positive gains the gain split gives to
no node, s (0.5 Phi_int + Phi_windows + Phi_opaque) with s = H_tr_w / (h_ms A_t), the inside share of the envelope's
sky radiation (1 - s) Phi_sky, and C_m times the mass's temperature change. Splitting the gain-split remainder by sign
keeps both GainsLostThroughWindowsInWatt and SkyRadiationLossInWatt non-negative while keeping their sum identical to
s (0.5 Phi_int + Phi_sol) + Phi_sky, where Phi_sol = Phi_windows + Phi_opaque - Phi_sky.

These tests drive the ``Building`` through the synthetic day of the one-day snapshot
(``tests/test_building_one_day_snapshot.py``) and through a cooling day, and call its loss law directly. What enters
and what a cooling device removes are ports on the inputs that read them: the harness feeds the two port inputs the
two directions of the delivered heat, as a distribution system does.
"""

from typing import ClassVar, Dict, List, Tuple

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.caching import CacheSettings
from hisim.components.building import Building
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.window_controller import WindowController
from hisim.config import ComponentID
from hisim.contracts.kpi_structure import KpiEntry
from tests import functions_for_testing as fft
from tests.aired_house import AiredHouse
from tests.room_air_device import RoomAirDevice
from tests.test_building_one_day_snapshot import OneDaySnapshot, SyntheticDayProfiles


class BuildingDay:
    """Drives one snapshot variant of the building through a day of synthetic inputs and records its ports.

    The wiring and the inputs are the one-day snapshot's; a test may replace an input vector. The two port inputs of
    the delivered heat read its two directions, each >= 0, derived from the snapshot's signed delivered heat as a
    distribution system publishes them. The per-step protocol mirrors the simulator: save the state, restore it,
    simulate.
    """

    #: The channel names of the building's energy ports, input or output, by their role in its balance.
    INPUTS: ClassVar[List[str]] = [
        Building.HeatReceivedInWatt,
        Building.ThermalPowerCHP,
        Building.SolarGainThroughWindows,
        Building.SolarGainThroughOpaqueElementsInWatt,
        Building.HeatingByResidents,
        Building.HeatingByDevices,
    ]
    OUTPUTS: ClassVar[List[str]] = [Building.HeatRemovedByCoolingInWatt]
    #: The names of the devices in the room; each step holds what they give to the air and take from it.
    DEVICES: ClassVar[Tuple[str, str]] = ("Device1", "Device2")
    LOSSES: ClassVar[List[str]] = [
        Building.VentilationLossInWatt,
        Building.AiringLossInWatt,
        Building.TransmissionLossWindowsAndDoorsInWatt,
        Building.TransmissionLossOpaqueInWatt,
        Building.GainsLostThroughWindowsInWatt,
        Building.SkyRadiationLossInWatt,
    ]

    @staticmethod
    def directions_in_watt(delivered_in_watt: List[float]) -> Tuple[List[float], List[float]]:
        """Split a signed delivered heat into the heat received and the heat removed by cooling, each >= 0, in W.

        For example, [100.0, -40.0] gives [100.0, 0.0] received and [0.0, 40.0] removed.
        """
        return [max(0.0, value) for value in delivered_in_watt], [max(0.0, -value) for value in delivered_in_watt]

    @classmethod
    def run(cls, variant_name: str, replaced_inputs: Dict[str, List[float]]) -> List[Dict[str, float]]:
        """Simulate one variant through the synthetic day and return every output's and port input's value per step.

        Args:
            variant_name: One of :meth:`OneDaySnapshot.variant_names`.
            replaced_inputs: Input vectors that replace the synthetic day's, by input-channel attribute name.

        Returns:
            One mapping of channel name to value per step, in order: every output, and every input carrying an
            energy port.
        """
        building = Building(
            config=OneDaySnapshot.config_for(variant_name),
            my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
        )
        OneDaySnapshot.hand_over_the_synthetic_day(building)
        source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, variant_name)
        input_vectors = {
            **OneDaySnapshot.input_vectors_for(variant_name),
            **replaced_inputs,
        }
        received, removed = cls.directions_in_watt(input_vectors["thermal_power_delivered_channel"])
        input_vectors.update({"heat_received_channel": received, "heat_removed_by_cooling_channel": removed})
        for channel_name in ("heat_received_channel", "heat_removed_by_cooling_channel"):
            channel: cp.ComponentInput = getattr(building, channel_name)
            source_output = cp.ComponentOutput(
                OneDaySnapshot.SYNTHETIC_SOURCE_NAME,
                channel.field_name,
                channel.loadtype,
                channel.unit,
                component_id=ComponentID(name=OneDaySnapshot.SYNTHETIC_SOURCE_NAME),
            )
            channel.source_output = source_output
            source_outputs[channel_name] = source_output
        input_names = {item: item.field_name for item in building.inputs if item.energy_port is not None}
        for name in cls.DEVICES:
            device = RoomAirDevice(name)
            input_names.update({item: f"{name}.{item.src_field_name}" for item in RoomAirDevice.wire(building, device)})
            for output in device.outputs:
                source_outputs[f"{name}.{output.field_name}"] = output
                input_vectors.setdefault(f"{name}.{output.field_name}", [0.0] * SyntheticDayProfiles.TIMESTEPS)
        house = AiredHouse(building, OneDaySnapshot.SCALED_VARIANT_INITIAL_INTERNAL_TEMPERATURE_IN_CELSIUS)
        fft.add_global_index_of_components([*source_outputs.values(), *house.components])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), *house.components]))
        building.i_prepare_simulation()
        steps: List[Dict[str, float]] = []
        for timestep in range(SyntheticDayProfiles.TIMESTEPS):
            for channel_name, source_output in source_outputs.items():
                stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
            house.save()
            house.simulate(timestep, stsv)
            step = house.outputs(stsv)
            step.update({name: stsv.get_input_value(item) for item, name in input_names.items()})
            steps.append(step)
        return steps

    @classmethod
    def residual_in_watt(cls, step: Dict[str, float]) -> float:
        """Return what enters the building minus what leaves it, is lost and is stored over one step, in W."""
        stored_in_watt = step[Building.ThermalMassStoredEnergyIncreaseInWattHour] * 3600.0 / SyntheticDayProfiles.SECONDS_PER_TIMESTEP
        return (
            sum(step[name] for name in cls.INPUTS)
            + sum(step[f"{name}.{RoomAirDevice.HeatGivenInWatt}"] - step[f"{name}.{RoomAirDevice.HeatTakenInWatt}"] for name in cls.DEVICES)
            - sum(step[name] for name in cls.OUTPUTS)
            - sum(step[name] for name in cls.LOSSES)
            - stored_in_watt
        )

    @classmethod
    def throughput_in_watt(cls, step: Dict[str, float]) -> float:
        """Return the sum of the magnitudes of every port of one step, in W, the scale of its residual."""
        stored_in_watt = step[Building.ThermalMassStoredEnergyIncreaseInWattHour] * 3600.0 / SyntheticDayProfiles.SECONDS_PER_TIMESTEP
        return sum(abs(step[name]) for name in cls.INPUTS + cls.OUTPUTS + cls.LOSSES) + abs(stored_in_watt)


@pytest.fixture(name="redirected_solar_gain_cache")
def fixture_redirected_solar_gain_cache(tmp_path, monkeypatch) -> None:
    """Send the building's solar-gain cache into a temporary directory, so the test writes nothing into the tree."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))


@pytest.fixture(name="building")
def fixture_building(redirected_solar_gain_cache) -> Building:
    """The default single-family home of the one-day snapshot, built but not simulated."""
    del redirected_solar_gain_cache
    building: Building = Building(
        config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
    )
    return building


@pytest.mark.base
@pytest.mark.parametrize("variant_name", OneDaySnapshot.variant_names())
def test_the_building_s_ports_close_in_every_step_of_the_synthetic_day(variant_name: str, redirected_solar_gain_cache) -> None:
    """In minus loss minus stored change is zero in every step: heating, CHP, sun, internal gains and airing.

    The scaled variant opens its windows in the afternoon; airing raises the air node's ventilation conductance in the
    solve and books its heat on its own loss port. Catches: a loss against the wrong air temperature, a stored change
    of the step-average state (half the persistent change), a gain share that reaches no node and no port, and an
    airing loss that does not close the balance.
    """
    del redirected_solar_gain_cache
    steps = BuildingDay.run(variant_name, {})
    unbalanced = [
        (timestep, BuildingDay.residual_in_watt(step))
        for timestep, step in enumerate(steps)
        if abs(BuildingDay.residual_in_watt(step)) > 1e-9 * BuildingDay.throughput_in_watt(step)
    ]
    assert not unbalanced, f"the building does not close in {len(unbalanced)} steps, first {unbalanced[:3]}"
    assert sum(step[Building.ThermalPowerCHP] for step in steps) > 0.0
    assert sum(step[Building.SolarGainThroughWindows] for step in steps) > 0.0
    if variant_name != OneDaySnapshot.SWITCHED_OFF_VARIANT_NAME:
        assert sum(step[Building.SolarGainThroughOpaqueElementsInWatt] for step in steps) > 0.0
        assert all(step[Building.SkyRadiationLossInWatt] > 0.0 for step in steps)
    airing_steps = [step for step in steps if step.get(WindowController.OpenWindow, 0.0) > 0]
    closed_steps = [step for step in steps if step.get(WindowController.OpenWindow, 0.0) == 0]
    if variant_name == OneDaySnapshot.SCALED_VARIANT_NAME:
        assert airing_steps, "the scaled variant airs on the synthetic day"
        assert all(step[Building.AiringLossInWatt] > 0.0 for step in airing_steps)
        assert all(step[WindowController.WindowOpenShareOfStep] > 0.0 for step in airing_steps)
    else:
        assert not airing_steps
    assert all(step[Building.AiringLossInWatt] == 0.0 for step in closed_steps)
    assert all(step.get(WindowController.WindowOpenShareOfStep, 0.0) == 0.0 for step in closed_steps)


@pytest.mark.base
def test_the_power_to_the_residence_carries_the_net_solar_gain_and_the_sky_term_is_constant(
    building: Building, redirected_solar_gain_cache
) -> None:
    """The power to the residence is the internal gains, Phi_sol and the delivered heat; the sky loss is (1 - s) Phi_sky.

    Phi_sol = Phi_windows + Phi_opaque - Phi_sky, while SkyRadiationLossInWatt books (1 - share_of_gains_lost_through_windows)
    times Phi_sky, constant over the run. Catches: a total that still adds the window gain alone, and a sky term that varies
    with the step or includes the share that never reaches the inside.
    """
    del redirected_solar_gain_cache
    steps = BuildingDay.run(OneDaySnapshot.DEFAULT_VARIANT_NAME, {})
    envelope_sky_radiation_loss_in_watt = OneDaySnapshot.config_for(
        OneDaySnapshot.DEFAULT_VARIANT_NAME
    ).model_parameters().sky_radiation_loss_in_watt
    expected_sky_radiation_loss_in_watt = (1.0 - building.share_of_gains_lost_through_windows) * envelope_sky_radiation_loss_in_watt
    assert envelope_sky_radiation_loss_in_watt > 0.0
    assert all(step[Building.SkyRadiationLossInWatt] == expected_sky_radiation_loss_in_watt for step in steps)
    for step in steps:
        net_solar_gain_in_watt = (
            step[Building.SolarGainThroughWindows] + step[Building.SolarGainThroughOpaqueElementsInWatt] - envelope_sky_radiation_loss_in_watt
        )
        delivered_in_watt = step[Building.HeatReceivedInWatt] - step[Building.HeatRemovedByCoolingInWatt] + step[Building.ThermalPowerCHP]
        internal_in_watt = step[Building.InternalHeatGainsFromOccupancy] + step[Building.HeatReleasedByDevicesInWatt]
        assert step[Building.TotalThermalPowerToResidence] == pytest.approx(
            internal_in_watt + net_solar_gain_in_watt + delivered_in_watt, rel=1e-12, abs=1e-9
        )


@pytest.mark.base
def test_the_absorbed_radiation_and_the_sky_loss_each_get_an_annual_kpi(building: Building) -> None:
    """Each of the two outputs gets its energy over the run in kWh: 1000 W over four steps of 900 s are 1 kWh.

    Catches: a KPI that is missing, misnamed, or computed from another column.
    """
    outputs = [
        output
        for output in building.outputs
        if output.field_name in (Building.SolarGainThroughOpaqueElementsInWatt, Building.SkyRadiationLossInWatt)
    ]
    results = pd.DataFrame({output.field_name: [1000.0, 1000.0, 1000.0, 1000.0] for output in outputs})
    results[Building.SkyRadiationLossInWatt] *= 2.0
    entries: List[KpiEntry] = []
    for index, output in enumerate(outputs):
        entries = building.get_building_kpis_from_outputs(output=output, index=index, postprocessing_results=results, list_of_kpi_entries=entries)
    assert {entry.name: (entry.value, entry.unit) for entry in entries} == {
        "Solar energy gains through opaque elements": (pytest.approx(1.0), "kWh"),
        "Sky radiation losses": (pytest.approx(2.0), "kWh"),
    }


@pytest.mark.base
def test_heat_from_a_cooling_device_leaves_through_the_cooling_port(redirected_solar_gain_cache) -> None:
    """A cooling device's heat, read as the heat removed by cooling, positive, closes the building with its cooling.

    Catches: a building that computes with a cooling it does not book, or books it with the wrong sign.
    """
    del redirected_solar_gain_cache
    half_day = SyntheticDayProfiles.TIMESTEPS // 2
    cooling_in_watt = [0.0] * half_day + [-1500.0] * (SyntheticDayProfiles.TIMESTEPS - half_day)
    steps = BuildingDay.run(OneDaySnapshot.DEFAULT_VARIANT_NAME, {"thermal_power_delivered_channel": cooling_in_watt})
    assert [step[Building.HeatRemovedByCoolingInWatt] for step in steps] == [-value for value in cooling_in_watt]
    assert all(step[Building.HeatReceivedInWatt] == 0.0 for step in steps)
    assert all(abs(BuildingDay.residual_in_watt(step)) <= 1e-9 * BuildingDay.throughput_in_watt(step) for step in steps)


@pytest.mark.base
@pytest.mark.parametrize(
    ("heat_of_the_devices_in_watt", "all_heat_in_watt"),
    [
        ({"Device1.HeatTakenInWatt": 500.0}, 1500.0),
        ({"Device1.HeatGivenInWatt": 500.0}, 2500.0),
        ({"Device1.HeatTakenInWatt": 500.0, "Device2.HeatTakenInWatt": 300.0}, 1200.0),
        ({"Device1.HeatTakenInWatt": 500.0, "Device2.HeatGivenInWatt": 300.0}, 1800.0),
    ],
    ids=["one cools", "one heats", "both cool", "one cools, one heats"],
)
def test_the_heat_of_every_device_in_the_room_adds_to_that_of_the_heating(
    heat_of_the_devices_in_watt: Dict[str, float], all_heat_in_watt: float, redirected_solar_gain_cache
) -> None:
    """Heating of 2000 W and two devices for the room air are all booked, the building closes, and the room gets their sum.

    Its indoor temperature is that of a building whose heating alone gives the sum. Catches a building that reads only one device,
    or subtracts what it should add.
    """
    del redirected_solar_gain_cache
    steps = SyntheticDayProfiles.TIMESTEPS
    together = BuildingDay.run(
        OneDaySnapshot.DEFAULT_VARIANT_NAME,
        {"thermal_power_delivered_channel": [2000.0] * steps, **{name: [value] * steps for name, value in heat_of_the_devices_in_watt.items()}},
    )
    heating_alone = BuildingDay.run(OneDaySnapshot.DEFAULT_VARIANT_NAME, {"thermal_power_delivered_channel": [all_heat_in_watt] * steps})
    assert all(step[Building.HeatReceivedInWatt] == 2000.0 for step in together)
    assert all(step[name] == value for step in together for name, value in heat_of_the_devices_in_watt.items())
    assert all(abs(BuildingDay.residual_in_watt(step)) <= 1e-9 * BuildingDay.throughput_in_watt(step) for step in together)
    temperature = Building.TemperatureIndoorAir
    assert [step[temperature] for step in together] == pytest.approx([step[temperature] for step in heating_alone])


@pytest.mark.base
def test_the_losses_are_each_conductance_times_its_node_above_the_outside(building: Building) -> None:
    """Each conductance loss is its conductance times its node above the outside; window-gain and sky losses are >= 0.

    Catches: a loss against the wrong node (the opaque elements lose from the thermal mass, the windows from the
    internal surface), a turned sign, or sky radiation subtracted from the window-gain loss.
    """
    losses = building.heat_losses_to_outside_in_watt(
        indoor_air_temperature_in_celsius=21.0,
        internal_surface_temperature_in_celsius=19.0,
        thermal_mass_temperature_in_celsius=18.0,
        outside_temperature_in_celsius=-5.0,
        internal_heat_gains_in_watt=400.0,
        gross_solar_heat_gains_in_watt=1000.0,
        airing_conductance_in_watt_per_kelvin=0.0,
    )
    assert losses.ventilation_in_watt == pytest.approx(building.thermal_conductance_by_ventilation_in_watt_per_kelvin * 26.0)
    assert losses.airing_in_watt == 0.0
    assert losses.windows_and_doors_in_watt == pytest.approx(
        building.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin * 24.0
    )
    assert losses.opaque_in_watt == pytest.approx(
        building.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin * 23.0
    )
    assert losses.gains_lost_through_windows_in_watt == pytest.approx(building.share_of_gains_lost_through_windows * 1200.0)
    assert losses.sky_radiation_in_watt == pytest.approx(
        (1.0 - building.share_of_gains_lost_through_windows) * building.model_parameters.sky_radiation_loss_in_watt
    )
    warm_outside = building.heat_losses_to_outside_in_watt(
        indoor_air_temperature_in_celsius=21.0,
        internal_surface_temperature_in_celsius=21.0,
        thermal_mass_temperature_in_celsius=21.0,
        outside_temperature_in_celsius=31.0,
        internal_heat_gains_in_watt=0.0,
        gross_solar_heat_gains_in_watt=0.0,
        airing_conductance_in_watt_per_kelvin=0.0,
    )
    assert warm_outside.ventilation_in_watt < 0.0 and warm_outside.windows_and_doors_in_watt < 0.0
    assert warm_outside.opaque_in_watt < 0.0 and warm_outside.gains_lost_through_windows_in_watt == 0.0
    assert warm_outside.sky_radiation_in_watt == pytest.approx(losses.sky_radiation_in_watt)
    airing_conductance_in_watt_per_kelvin = 0.25 * building.airing_conductance_in_watt_per_kelvin
    aired = building.heat_losses_to_outside_in_watt(
        indoor_air_temperature_in_celsius=21.0,
        internal_surface_temperature_in_celsius=19.0,
        thermal_mass_temperature_in_celsius=18.0,
        outside_temperature_in_celsius=-5.0,
        internal_heat_gains_in_watt=400.0,
        gross_solar_heat_gains_in_watt=1000.0,
        airing_conductance_in_watt_per_kelvin=airing_conductance_in_watt_per_kelvin,
    )
    assert aired.ventilation_in_watt == pytest.approx(building.thermal_conductance_by_ventilation_in_watt_per_kelvin * 26.0)
    assert aired.airing_in_watt == pytest.approx(airing_conductance_in_watt_per_kelvin * 26.0)


@pytest.mark.base
def test_the_gain_split_and_the_share_lost_through_the_windows_add_up_to_the_gains(building: Building) -> None:
    """The air, surface and mass shares plus window-gain loss and booked sky loss equal internal plus positive solar gains.

    Catches: a share of the gains or sky radiation that reaches neither a node nor a loss port, so the building could not close.
    """
    internal_heat_gains_in_watt, gross_solar_heat_gains_in_watt = 400.0, 1000.0
    net_solar_heat_gains_in_watt = building.net_solar_heat_gains_in_watt(gross_solar_heat_gains_in_watt, 0.0)
    to_air, to_surface, to_mass = building.calc_internal_heat_flows_from_internal_gains_and_solar_gains(
        internal_heat_gains_in_watt, net_solar_heat_gains_in_watt
    )
    share = building.share_of_gains_lost_through_windows
    lost_gains = share * (0.5 * internal_heat_gains_in_watt + gross_solar_heat_gains_in_watt)
    booked_sky = (1.0 - share) * building.model_parameters.sky_radiation_loss_in_watt
    assert to_air + to_surface + to_mass + lost_gains + booked_sky == pytest.approx(
        internal_heat_gains_in_watt + gross_solar_heat_gains_in_watt, rel=1e-14
    )
    assert 0.0 < share < 0.05


@pytest.mark.base
@pytest.mark.parametrize(
    ("heating_in_watt", "outside_temperature_in_celsius", "previous_thermal_mass_temperature_in_celsius", "window_open_share_of_step"),
    [(6000.0, -10.0, 20.0, 0.0), (0.0, 5.0, 21.0, 0.3), (-2500.0, 32.0, 26.0, 0.0), (0.0, 30.0, 18.0, 1.0)],
)
def test_a_solved_step_puts_its_heating_and_gains_into_the_losses_and_the_thermal_mass(
    building: Building,
    heating_in_watt: float,
    outside_temperature_in_celsius: float,
    previous_thermal_mass_temperature_in_celsius: float,
    window_open_share_of_step: float,
) -> None:
    """Heating plus internal and positive solar gains equal the six losses plus C_m times the mass's temperature change per second.

    Catches: a loss formula that does not match the node equations the Crank-Nicolson solve uses (C.4 to C.11).
    """
    internal_heat_gains_in_watt, gross_solar_heat_gains_in_watt = 300.0, 800.0
    net_solar_heat_gains_in_watt = building.net_solar_heat_gains_in_watt(gross_solar_heat_gains_in_watt, 0.0)
    airing_conductance_in_watt_per_kelvin = window_open_share_of_step * building.airing_conductance_in_watt_per_kelvin
    (mean_mass, surface, air, _, _, next_mass, _, _) = building.calc_crank_nicolson(
        internal_heat_gains_in_watt=internal_heat_gains_in_watt,
        solar_heat_gains_in_watt=net_solar_heat_gains_in_watt,
        outside_temperature_in_celsius=outside_temperature_in_celsius,
        thermal_mass_temperature_prev_in_celsius=previous_thermal_mass_temperature_in_celsius,
        thermal_power_delivered_in_watt=heating_in_watt,
        ventilation_conductance_in_watt_per_kelvin=(
            building.thermal_conductance_by_ventilation_in_watt_per_kelvin + airing_conductance_in_watt_per_kelvin
        ),
    )
    losses = building.heat_losses_to_outside_in_watt(
        indoor_air_temperature_in_celsius=air,
        internal_surface_temperature_in_celsius=surface,
        thermal_mass_temperature_in_celsius=mean_mass,
        outside_temperature_in_celsius=outside_temperature_in_celsius,
        internal_heat_gains_in_watt=internal_heat_gains_in_watt,
        gross_solar_heat_gains_in_watt=gross_solar_heat_gains_in_watt,
        airing_conductance_in_watt_per_kelvin=airing_conductance_in_watt_per_kelvin,
    )
    stored_in_watt = (
        building.model_parameters.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
        * (next_mass - previous_thermal_mass_temperature_in_celsius)
        / building.seconds_per_timestep
    )
    entering_in_watt = heating_in_watt + internal_heat_gains_in_watt + gross_solar_heat_gains_in_watt
    assert entering_in_watt == pytest.approx(sum(losses) + stored_in_watt, rel=1e-12, abs=1e-9)


@pytest.mark.base
def test_the_building_tags_its_receiving_inputs_and_keeps_no_copy_outputs(building: Building) -> None:
    """What enters the building and what a cooling device removes are ports on the inputs that read them.

    The signed ``ThermalPowerDelivered``, which the building computes with, carries no port; the distribution
    system's two directions arrive on two tagged inputs through the default connections, and the internal gains on
    the occupancy's two inputs. Catches: a port left on the report column ``InternalHeatGainsFromOccupancy``, which
    would book the gains twice, and a copy-output of an input that came back.
    """
    ports = {item.field_name: item.energy_port for item in building.inputs if item.energy_port is not None}
    assert {name: (port.role, port.carrier) for name, port in ports.items()} == {
        Building.ThermalPowerCHP: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        Building.HeatReceivedInWatt: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        Building.HeatRemovedByCoolingInWatt: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.COOLING),
        Building.HeatingByResidents: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT),
        Building.HeatingByDevices: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT),
    }
    output_ports = {output.field_name for output in building.outputs if output.energy_port is not None}
    assert output_ports == {
        Building.SolarGainThroughWindows,
        Building.SolarGainThroughOpaqueElementsInWatt,
        Building.SkyRadiationLossInWatt,
        Building.VentilationLossInWatt,
        Building.AiringLossInWatt,
        Building.TransmissionLossWindowsAndDoorsInWatt,
        Building.TransmissionLossOpaqueInWatt,
        Building.GainsLostThroughWindowsInWatt,
        Building.ThermalMassStoredEnergyIncreaseInWattHour,
    }
    from_distribution = {
        connection.target_input_name: connection.source_output_name
        for connection in building.default_connections[HeatDistribution.get_classname()]
    }
    assert from_distribution == {
        Building.ThermalPowerDelivered: HeatDistribution.ThermalPowerDelivered,
        Building.HeatReceivedInWatt: HeatDistribution.HeatDeliveredInWatt,
        Building.HeatRemovedByCoolingInWatt: HeatDistribution.HeatDrawnForCoolingInWatt,
    }


@pytest.mark.base
@pytest.mark.parametrize(
    ("occupancy_in_watt", "devices_in_watt"),
    [(0.0, 0.0), (180.0, 95.0)],
    ids=["zero internal gains", "low internal gains"],
)
def test_night_steps_book_non_negative_window_gain_loss_and_close_with_unchanged_temperatures(
    occupancy_in_watt: float,
    devices_in_watt: float,
    redirected_solar_gain_cache,
) -> None:
    """At night with zero or low internal gains, GainsLostThroughWindowsInWatt is >= 0, no loss is negative, and temperatures stay unchanged.

    The window-loss share is taken of half the internal gains and the positive solar gains alone, while SkyRadiationLossInWatt
    books (1 - share) * Phi_sky. Catches: subtracting sky radiation before taking the window-loss share, which turns
    GainsLostThroughWindowsInWatt negative at night (about -0.4 W at 275 W internal gains on the default house), breaking the
    balance, or altering the 5R1C temperatures.
    """
    del redirected_solar_gain_cache
    config = OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    reference_building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())
    share = reference_building.share_of_gains_lost_through_windows
    envelope_sky_loss_in_watt = reference_building.model_parameters.sky_radiation_loss_in_watt
    expected_sky_loss_in_watt = (1.0 - share) * envelope_sky_loss_in_watt

    steps = BuildingDay.run(
        OneDaySnapshot.DEFAULT_VARIANT_NAME,
        {
            "occupancy_heat_gain_channel": [occupancy_in_watt] * SyntheticDayProfiles.TIMESTEPS,
            "device_heat_gain_channel": [devices_in_watt] * SyntheticDayProfiles.TIMESTEPS,
        },
    )
    night_steps = [step for timestep, step in enumerate(steps) if not SyntheticDayProfiles.is_daylight(timestep)]
    assert night_steps
    internal_in_watt = occupancy_in_watt + devices_in_watt
    expected_night_window_gain_loss_in_watt = share * 0.5 * internal_in_watt

    for step in night_steps:
        assert step[Building.GainsLostThroughWindowsInWatt] >= 0.0
        assert step[Building.GainsLostThroughWindowsInWatt] == pytest.approx(expected_night_window_gain_loss_in_watt, rel=1e-12, abs=1e-12)
        assert step[Building.SkyRadiationLossInWatt] == pytest.approx(expected_sky_loss_in_watt, rel=1e-12)
        assert all(step[loss_name] >= 0.0 for loss_name in BuildingDay.LOSSES)
        assert abs(BuildingDay.residual_in_watt(step)) <= 1e-9 * BuildingDay.throughput_in_watt(step)

    # Verify the first night step's temperatures match the 5R1C solve with net Phi_sol = -Phi_sky identically.
    first_step = steps[0]
    (mean_mass, surface, air, _, _, _, _, _) = reference_building.calc_crank_nicolson(
        internal_heat_gains_in_watt=internal_in_watt,
        solar_heat_gains_in_watt=-envelope_sky_loss_in_watt,
        outside_temperature_in_celsius=SyntheticDayProfiles.outdoor_temperature_in_celsius(0),
        thermal_mass_temperature_prev_in_celsius=config.initial_internal_temperature_in_celsius,
        thermal_power_delivered_in_watt=SyntheticDayProfiles.thermal_power_delivered_in_watt(0),
        ventilation_conductance_in_watt_per_kelvin=reference_building.thermal_conductance_by_ventilation_in_watt_per_kelvin,
    )
    assert first_step[Building.TemperatureIndoorAir] == air
    assert first_step[Building.TemperatureInternalSurface] == surface
    assert first_step[Building.TemperatureMeanThermalMass] == mean_mass
