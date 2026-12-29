"""Tests for the advanced EV battery (bslib) config and state helpers.

Covers three pure functions of ``hisim.components.advanced_ev_battery_bslib``
that previously had no unit tests:

* ``CarBatteryConfig.preset_standard``
* ``CarBatteryConfig.get_main_classname``
* ``EVBatteryState.clone``

These tests need no simulation parameters, no bslib calls and no I/O. The tests after them drive single steps of the
battery with bslib and check its energy ports: it charges from the electricity meter, discharges vehicle electricity
into its car past every meter, and closes its balance with its released heat and its stored change in every
installation location. The last ones run it for a synthetic day beside the real building and electricity meter, whose
solar cache goes into a temporary directory, and check where its charging losses end.
"""

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.caching import CacheSettings
from hisim.components.advanced_ev_battery_bslib import CarBattery, CarBatteryConfig, EVBatteryState
from hisim.components.building import Building
from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
from hisim.config import ComponentID
from hisim.contracts.energy_ports import EnergyPort
from hisim.energy_system.codec import ConfigValueCodec
from hisim.postprocessing.energy_balance import EnergyBalanceReport
from hisim.postprocessing.energy_balance.ports import Peer, PeerKind
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_building_one_day_snapshot import OneDaySnapshot, SyntheticDayProfiles


@pytest.mark.base
def test_preset_standard_returns_expected_defaults() -> None:
    """``preset_standard`` returns a deterministic config with the fleet's battery."""
    cfg = CarBatteryConfig.preset_standard("CarBattery")

    assert cfg.component_id.building is None
    assert cfg.component_id.name == "CarBattery"
    assert cfg.system_id == "SG1"
    assert cfg.p_inv_custom == 1e4
    assert cfg.e_bat_custom == 30
    assert cfg.source_weight == 1
    assert cfg.installation_location is lt.InstallationLocation.OUTDOORS


@pytest.mark.base
def test_an_assigned_component_id_overrides_building_and_name() -> None:
    """A ``component_id`` assigned after the preset overrides the identity, the rest stay."""
    cfg = CarBatteryConfig.preset_standard("CarBattery")
    cfg.component_id = ComponentID(name="Y", building="X")

    assert cfg.component_id.building == "X"
    assert cfg.component_id.name == "Y"
    # All other fields keep their defaults.
    assert cfg.system_id == "SG1"
    assert cfg.p_inv_custom == 1e4
    assert cfg.e_bat_custom == 30
    assert cfg.source_weight == 1
    assert cfg.installation_location is lt.InstallationLocation.OUTDOORS


@pytest.mark.base
def test_get_main_classname_matches_car_battery_full_classname() -> None:
    """``get_main_classname`` returns ``CarBattery.get_full_classname()``.

    The expected string is compared both literally and against the runtime value of
    ``CarBattery.get_full_classname()`` to avoid hardcoding mistakes.
    """
    expected = "hisim.components.advanced_ev_battery_bslib.CarBattery"

    assert CarBatteryConfig.get_main_classname() == expected
    assert CarBatteryConfig.get_main_classname() == CarBattery.get_full_classname()


@pytest.mark.base
def test_ev_battery_state_clone_copies_soc() -> None:
    """``clone`` returns a new ``EVBatteryState`` with the same ``soc``."""
    state = EVBatteryState(soc=0.5)
    cloned = state.clone()

    assert cloned.soc == 0.5
    assert cloned is not state


@pytest.mark.base
def test_ev_battery_state_clone_is_independent() -> None:
    """Mutating the original state does not affect the cloned state."""
    state = EVBatteryState(soc=0.5)
    cloned = state.clone()

    state.soc = 0.9

    assert cloned.soc == 0.5


@pytest.mark.base
def test_ev_battery_state_clone_edge_cases() -> None:
    """``clone`` preserves the boundary state-of-charge values 0.0 and 1.0."""
    assert EVBatteryState(soc=0.0).clone().soc == 0.0
    assert EVBatteryState(soc=1.0).clone().soc == 1.0


class OneStep:
    """One step of a standard car battery at the configured step length, 900 s by default, driven by a fake charge controller's command."""

    #: The default step's duration, in s.
    SECONDS_PER_TIMESTEP: int = 900

    def __init__(
        self,
        seconds_per_timestep: int = SECONDS_PER_TIMESTEP,
        installation_location: lt.InstallationLocation = lt.InstallationLocation.OUTDOORS,
    ) -> None:
        """Build the battery and the fake command output, and index both for one step's values."""
        self.seconds_per_timestep = seconds_per_timestep
        config = CarBatteryConfig.preset_standard("CarBattery")
        config.installation_location = installation_location
        self.battery = CarBattery(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep),
            config=config,
        )
        self.command = cp.ComponentOutput(
            "FakeController",
            "ElectricityTargetToOrFromCarBattery",
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            component_id=ComponentID("FakeController"),
        )
        self.battery.p_set.source_output = self.command
        fft.add_global_index_of_components([self.battery, self.command])

    def run(self, command_in_watt: float) -> Dict[str, float]:
        """Simulate one step with the given command and return every output of the battery by name.

        Args:
            command_in_watt: The power the controller commands, in W; positive to charge, negative to discharge.

        Returns:
            The battery's outputs, in their own units.
        """
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([self.battery, self.command]))
        stsv.values[self.command.global_index] = command_in_watt
        self.battery.i_simulate(0, stsv, False)
        return {output.field_name: stsv.values[output.global_index] for output in self.battery.outputs}

    @classmethod
    def residual_in_watt(cls, values: Dict[str, float]) -> float:
        """The battery's balance over the step from its published ports, in W: in minus out, released heat and stored change."""
        stored_in_watt = values[CarBattery.StoredEnergyIncreaseInWattHour] * 3600.0 / cls.SECONDS_PER_TIMESTEP
        return (
            values[CarBattery.AcBatteryChargingPower]
            - values[CarBattery.AcBatteryDischargingPower]
            - values[CarBattery.HeatToHeatedZoneInWatt]
            - values[CarBattery.HeatLossInWatt]
            - stored_in_watt
        )


@pytest.mark.base
@pytest.mark.parametrize("state_of_charge", [0.5, 0.999, 1.0])
def test_a_pass_does_not_depend_on_the_earlier_passes_of_its_step(state_of_charge: float) -> None:
    """Catches anything the car battery or its bslib model remembers from an earlier pass, such as having been filled."""

    def outputs_after(earlier_commands_in_watt: List[float]) -> Dict[str, float]:
        step = OneStep(seconds_per_timestep=60)
        step.battery.state = EVBatteryState(soc=state_of_charge)
        step.battery.i_save_state()
        for command_in_watt in earlier_commands_in_watt:
            step.battery.i_restore_state()
            step.run(command_in_watt)
        step.battery.i_restore_state()
        return step.run(1200.0)

    assert outputs_after([11000.0, -3000.0]) == outputs_after([])


@pytest.mark.base
def test_a_bslib_system_the_adapter_refuses_is_refused_when_the_car_battery_is_built() -> None:
    """Catches a car battery that takes its bslib system past the checks of the house battery's adapter."""
    config = CarBatteryConfig.preset_standard("CarBattery")
    config.system_id = "S3"
    with pytest.raises(ValueError, match="The bslib system 'S3' cannot be simulated as an AC-coupled battery"):
        CarBattery(my_simulation_parameters=SimulationParameters.one_day_only(2021, 900), config=config)


@pytest.mark.base
@pytest.mark.parametrize("location", list(lt.InstallationLocation))
def test_the_car_battery_charges_from_the_meter_and_discharges_into_its_car_past_every_meter(
    location: lt.InstallationLocation,
) -> None:
    """Charging is metered electricity, discharge is vehicle electricity, and released heat uses the two fixed ports.

    Catches the discharge declared as electricity, which the electricity meter would read (the car's driving would
    count as the house's production and consumption), ports changing with the installation location, or ports left
    on ``InverterLossInWatt`` / ``CellLossInWatt`` (which would double-count losses in the balance).
    """
    battery = OneStep(installation_location=location).battery
    ports = {output.field_name: output.energy_port for output in battery.outputs if output.energy_port is not None}
    roles = {name: (port.role, port.carrier, port.is_metered) for name, port in ports.items()}
    electricity = lt.EnergyBalanceCarrier.ELECTRICITY
    assert roles == {
        CarBattery.AcBatteryChargingPower: (lt.EnergyRole.CONSUMPTION, electricity, True),
        CarBattery.AcBatteryDischargingPower: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY, False),
        CarBattery.StoredEnergyIncreaseInWattHour: (lt.EnergyRole.STORED_CHANGE, electricity, False),
        CarBattery.HeatToHeatedZoneInWatt: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ROOM_HEAT, False),
        CarBattery.HeatLossInWatt: (lt.EnergyRole.LOSS, electricity, False),
    }
    assert battery.heat_to_heated_zone_channel.energy_port == EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE


@pytest.mark.base
@pytest.mark.parametrize(
    ("location", "filled", "idle"),
    [
        (lt.InstallationLocation.HEATED_ZONE, CarBattery.HeatToHeatedZoneInWatt, CarBattery.HeatLossInWatt),
        (lt.InstallationLocation.UNHEATED_SPACE, CarBattery.HeatLossInWatt, CarBattery.HeatToHeatedZoneInWatt),
        (lt.InstallationLocation.OUTDOORS, CarBattery.HeatLossInWatt, CarBattery.HeatToHeatedZoneInWatt),
    ],
)
def test_a_charging_step_closes_with_the_inverter_and_the_cells_losing(
    location: lt.InstallationLocation, filled: str, idle: str
) -> None:
    """4 kW for 900 s: inverter and cell losses route to the location's released-heat output and the step closes.

    Catches a stored change taken in kWh or per hour instead of per step, a loss with the wrong sign, or losses
    published on the wrong released-heat output for the configured installation location.
    """
    values = OneStep(installation_location=location).run(4000.0)
    assert values[CarBattery.AcBatteryChargingPower] == 4000.0 and values[CarBattery.AcBatteryDischargingPower] == 0.0
    assert values[CarBattery.InverterLossInWatt] == pytest.approx(4000.0 - values[CarBattery.DcBatteryChargingPower], abs=1e-9)
    assert 0.0 < values[CarBattery.InverterLossInWatt] < 400.0 and 0.0 < values[CarBattery.CellLossInWatt] < 400.0
    assert values[CarBattery.StoredEnergyIncreaseInWattHour] == pytest.approx(
        (values[CarBattery.StateOfCharge] - CarBattery.INITIAL_STATE_OF_CHARGE) * 30000.0, rel=1e-12
    )
    assert values[filled] == pytest.approx(
        values[CarBattery.InverterLossInWatt] + values[CarBattery.CellLossInWatt], abs=1e-12
    )
    assert values[idle] == 0.0
    assert OneStep.residual_in_watt(values) == pytest.approx(0.0, abs=1e-9)


@pytest.mark.base
@pytest.mark.parametrize("location", list(lt.InstallationLocation))
def test_a_discharging_step_loses_nothing_and_drains_the_store_by_what_the_car_takes(
    location: lt.InstallationLocation,
) -> None:
    """2 kW to the car for 900 s: 500 Wh leave the store, no loss on either released-heat output, and the step closes.

    Catches a discharge booked as a loss or, in one of the locations, as released heat, which would warm the building
    while the car drives, and a stored change that does not follow the state of charge.
    """
    values = OneStep(installation_location=location).run(-2000.0)
    assert values[CarBattery.AcBatteryDischargingPower] == 2000.0 and values[CarBattery.AcBatteryChargingPower] == 0.0
    assert values[CarBattery.StoredEnergyIncreaseInWattHour] == pytest.approx(-500.0, rel=1e-12)
    assert values[CarBattery.InverterLossInWatt] == 0.0
    assert values[CarBattery.CellLossInWatt] == pytest.approx(0.0, abs=1e-9)
    assert values[CarBattery.HeatToHeatedZoneInWatt] == pytest.approx(0.0, abs=1e-9)
    assert values[CarBattery.HeatLossInWatt] == pytest.approx(0.0, abs=1e-9)
    assert OneStep.residual_in_watt(values) == pytest.approx(0.0, abs=1e-9)


@pytest.mark.base
@pytest.mark.parametrize(
    ("seconds_per_timestep", "expected_charged_in_kwh", "expected_discharged_in_kwh", "expected_losses_in_kwh"),
    [(900, 6.0, 4.0, 2.0), (1800, 12.0, 8.0, 4.0)],
)
def test_post_processing_leaves_the_car_battery_configuration_as_it_was_built(
    seconds_per_timestep: int,
    expected_charged_in_kwh: float,
    expected_discharged_in_kwh: float,
    expected_losses_in_kwh: float,
) -> None:
    """Catches post-processing writing totals back onto the config, mis-wiring values, or using the wrong time base."""
    run = OneStep(seconds_per_timestep)
    config_before_run = copy.deepcopy(run.battery.battery_config)
    rows = []
    for command_in_watt in [1000.0] * 24 + [0.0] * 48 + [-1000.0] * 16:
        values = run.run(command_in_watt)
        rows.append([values[output.field_name] for output in run.battery.outputs])
    postprocessing_results = pd.DataFrame(rows)
    all_outputs = list(run.battery.outputs)

    kpi_entries = run.battery.get_component_kpi_entries(
        all_outputs=all_outputs, postprocessing_results=postprocessing_results
    )
    kpi_values_by_name = {entry.name: entry.value for entry in kpi_entries}

    assert kpi_values_by_name == {
        "Total charged electricity for electric car": expected_charged_in_kwh,
        "Total discharged electricity for electric car": expected_discharged_in_kwh,
        "Total losses of car battery": expected_losses_in_kwh,
    }
    assert run.battery.battery_config == config_before_run


@pytest.mark.base
def test_compute_energy_totals_in_kwh_sums_the_two_power_outputs_with_the_published_rounding() -> None:
    """Catches totals from the wrong output, wrong time base, or without the 0.1 kWh rounding."""
    battery = OneStep().battery
    all_outputs = list(battery.outputs)
    columns = {index: [0.0] * 4 for index in range(len(all_outputs))}
    columns[all_outputs.index(battery.p_bs)] = [1000.0] * 4  # 4 * 1000 W * 900 s = 1.0 kWh
    columns[all_outputs.index(battery.p_bs_discharge)] = [240.0] * 4  # 0.24 kWh rounds to 0.2 kWh
    frame = pd.DataFrame(columns)

    totals = CarBattery.compute_energy_totals_in_kwh(
        all_outputs=all_outputs,
        postprocessing_results=frame,
        component_name=battery.component_name,
        seconds_per_timestep=OneStep.SECONDS_PER_TIMESTEP,
    )

    assert totals.charged_energy_in_kwh == pytest.approx(1.0)
    assert totals.discharged_energy_in_kwh == pytest.approx(0.2)


@pytest.mark.base
def test_compute_energy_totals_in_kwh_ignores_other_components_and_reports_missing_outputs_as_none() -> None:
    """Catches a total read from another component's output or invented when an output is absent."""
    battery = OneStep().battery
    charging, discharging = battery.p_bs, battery.p_bs_discharge
    noise = cp.ComponentOutput(
        "OtherBattery",
        CarBattery.AcBatteryChargingPower,
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        postprocessing_flag=[lt.InandOutputType.CHARGE],
        component_id=ComponentID("OtherBattery"),
    )
    frame = pd.DataFrame({0: [5000.0], 1: [400.0], 2: [1200.0]})

    totals = CarBattery.compute_energy_totals_in_kwh(
        all_outputs=[noise, discharging, charging],
        postprocessing_results=frame,
        component_name=battery.component_name,
        seconds_per_timestep=OneStep.SECONDS_PER_TIMESTEP,
    )
    without_charging = CarBattery.compute_energy_totals_in_kwh(
        all_outputs=[noise, discharging],
        postprocessing_results=frame.loc[:, [0, 1]],
        component_name=battery.component_name,
        seconds_per_timestep=OneStep.SECONDS_PER_TIMESTEP,
    )
    without_discharging = CarBattery.compute_energy_totals_in_kwh(
        all_outputs=[noise, charging],
        postprocessing_results=frame.loc[:, [0, 2]],
        component_name=battery.component_name,
        seconds_per_timestep=OneStep.SECONDS_PER_TIMESTEP,
    )

    assert totals.charged_energy_in_kwh == pytest.approx(0.3)  # 1200 W * 900 s = 0.3 kWh
    assert totals.discharged_energy_in_kwh == pytest.approx(0.1)  # 400 W * 900 s = 0.1 kWh
    assert without_charging.charged_energy_in_kwh is None
    assert without_charging.discharged_energy_in_kwh == pytest.approx(0.1)
    assert without_discharging.charged_energy_in_kwh == pytest.approx(0.3)
    assert without_discharging.discharged_energy_in_kwh is None


class CarBatteryBuildingDay:
    """Drives the snapshot building beside a charging ``CarBattery`` for one synthetic day.

    The building wires to ``CarBattery.HeatToHeatedZoneInWatt`` through its dynamic default connection, just as a
    composed house does. The car battery charges for four steps in the morning (so its inverter and cell losses are
    non-zero) and sits idle for the rest of the day. The space heating delivers nothing, so the building's only heat
    beside the sun, the residents and the car battery is the snapshot's 600 W of CHP heat from midday on.
    """

    #: Charging command during the morning window, in W.
    CHARGING_POWER_IN_WATT: ClassVar[float] = 4000.0
    #: Steps during which the car battery charges (one hour at 900 s steps).
    CHARGING_STEPS: ClassVar[int] = 4

    def __init__(self, installation_location: lt.InstallationLocation | None = None) -> None:
        """Build the building and car battery, wiring the building's dynamic room-heat input to the car battery."""
        parameters = OneDaySnapshot.simulation_parameters()
        self.building = Building(
            config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
            my_simulation_parameters=parameters,
        )
        OneDaySnapshot.hand_over_the_synthetic_day(self.building)
        self.source_outputs = OneDaySnapshot.wire_synthetic_inputs(self.building)
        for channel_name, source_output in self.source_outputs.items():
            channel: cp.ComponentInput = getattr(self.building, channel_name)
            channel.src_object_name, channel.src_field_name = source_output.component_name, source_output.field_name
        self.input_vectors = {
            **OneDaySnapshot.input_vectors_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
            "thermal_power_delivered_channel": [0.0] * SyntheticDayProfiles.TIMESTEPS,
        }

        config = CarBatteryConfig.preset_standard("CarBattery")
        if installation_location is not None:
            config.installation_location = installation_location
        self.car_battery = CarBattery(my_simulation_parameters=parameters, config=config)

        self.command = cp.ComponentOutput(
            "FakeController",
            "ElectricityTargetToOrFromCarBattery",
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            component_id=ComponentID("FakeController"),
        )
        self.car_battery.p_set.source_output = self.command
        self.car_battery.p_set.src_object_name = self.command.component_name
        self.car_battery.p_set.src_field_name = self.command.field_name

        self.building.connect_with_dynamic_connections_list(
            self.building.get_dynamic_default_connections(self.car_battery)
        )
        for created_input in self.building.inputs:
            if created_input.src_object_name == self.car_battery.component_name:
                created_input.source_output = self.car_battery.heat_to_heated_zone_channel

        self.meter = ElectricityMeter(parameters, ElectricityMeterConfig.preset_standard("ElectricityMeter"))
        self.meter.connect_with_dynamic_connections_list(
            self.meter.get_dynamic_default_connections(self.car_battery)
        )
        for created_input in self.meter.inputs:
            if created_input.src_object_name == self.car_battery.component_name:
                created_input.source_output = self.car_battery.p_bs

        self.components: List[cp.Component] = [self.car_battery, self.building, self.meter]
        fft.add_global_index_of_components([*self.source_outputs.values(), self.command, *self.components])
        self.all_outputs = sorted(
            [
                *self.source_outputs.values(),
                self.command,
                *(output for component in self.components for output in component.outputs),
            ],
            key=lambda output: output.global_index,
        )

    def run(self) -> pd.DataFrame:
        """Simulate the synthetic day and return all output values in global-index order."""
        stsv = cp.SingleTimeStepValues(len(self.all_outputs))
        self.building.i_prepare_simulation()
        self.car_battery.i_prepare_simulation()
        self.meter.i_prepare_simulation()
        rows = []
        for timestep in range(SyntheticDayProfiles.TIMESTEPS):
            for channel_name, source_output in self.source_outputs.items():
                stsv.values[source_output.global_index] = self.input_vectors[channel_name][timestep]
            stsv.values[self.command.global_index] = (
                self.CHARGING_POWER_IN_WATT if timestep < self.CHARGING_STEPS else 0.0
            )
            for component in self.components:
                component.i_save_state()
                component.i_restore_state()
            self.car_battery.i_simulate(timestep, stsv, False)
            self.building.i_simulate(timestep, stsv, False)
            self.meter.i_simulate(timestep, stsv, False)
            rows.append(list(stsv.values))
        return pd.DataFrame(
            np.array(rows, dtype=float),
            index=pd.date_range("2021-01-01", periods=len(rows), freq=f"{SyntheticDayProfiles.SECONDS_PER_TIMESTEP}s"),
        )

    def column(self, table: pd.DataFrame, component_name: str, field_name: str) -> np.ndarray:
        """Return one output's time series over the day."""
        (position,) = [
            index
            for index, output in enumerate(self.all_outputs)
            if output.component_name == component_name and output.field_name == field_name
        ]
        values: np.ndarray = table.iloc[:, position].to_numpy()
        return values

    def balance_report(self, table: pd.DataFrame) -> EnergyBalanceReport:
        """Return the energy balance of the car battery and building alongside the synthetic source."""
        synthetic_source = SimpleNamespace(
            component_name=OneDaySnapshot.SYNTHETIC_SOURCE_NAME,
            inputs=[],
            outputs=[*self.source_outputs.values(), self.command],
            port_sets=tuple,
            metered_exchanges=tuple,
        )
        components: List[Any] = [synthetic_source, *self.components]
        return EnergyBalanceReport(table, self.all_outputs, components, SyntheticDayProfiles.SECONDS_PER_TIMESTEP)


@pytest.mark.base
def test_default_outdoors_car_battery_sends_losses_outdoors_and_leaves_building_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default ``OUTDOORS`` routes losses to ``heat loss to outdoors`` and delivers zero heat to the building.

    Catches a default location that accidentally follows the building or feeds charging losses into the heated zone.
    """
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    day = CarBatteryBuildingDay()
    assert day.car_battery.installation_location is lt.InstallationLocation.OUTDOORS

    table = day.run()
    losses_in_watt = day.column(table, "CarBattery", CarBattery.InverterLossInWatt) + day.column(
        table, "CarBattery", CarBattery.CellLossInWatt
    )
    assert losses_in_watt.sum() > 0.0
    np.testing.assert_allclose(day.column(table, "CarBattery", CarBattery.HeatLossInWatt), losses_in_watt, atol=1e-12)
    assert not day.column(table, "CarBattery", CarBattery.HeatToHeatedZoneInWatt).any()
    assert not day.column(table, "Building", Building.HeatReleasedByDevicesInWatt).any()

    report = day.balance_report(table)
    assert {balance.component: balance.closes for balance in report.balances} == {"Building": True, "CarBattery": True}
    assert not report.declared.unlinked()
    assert not [link for link in report.links if link.sender == "CarBattery" and link.receiver == "Building"]
    (loss_series,) = [
        series for series in report.declared.by_component["CarBattery"] if series.channel == CarBattery.HeatLossInWatt
    ]
    assert loss_series.peer == Peer(PeerKind.BOUNDARY, lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS.value)


@pytest.mark.base
def test_heated_zone_car_battery_routes_losses_into_building_and_closes_energy_balance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pinning ``HEATED_ZONE`` books the car battery's losses as a room-heat gain on the building and closes the balance.

    Catches a ``HEATED_ZONE`` car battery whose losses stay outdoors, fail to reach ``Building.HeatReleasedByDevicesInWatt``,
    or leave either component's energy balance open.
    """
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    outdoors_day = CarBatteryBuildingDay(installation_location=lt.InstallationLocation.OUTDOORS)
    outdoors_table = outdoors_day.run()

    heated_day = CarBatteryBuildingDay(installation_location=lt.InstallationLocation.HEATED_ZONE)
    heated_table = heated_day.run()

    losses_in_watt = heated_day.column(heated_table, "CarBattery", CarBattery.InverterLossInWatt) + heated_day.column(
        heated_table, "CarBattery", CarBattery.CellLossInWatt
    )
    assert losses_in_watt.sum() > 0.0
    np.testing.assert_allclose(
        heated_day.column(heated_table, "CarBattery", CarBattery.HeatToHeatedZoneInWatt), losses_in_watt, atol=1e-12
    )
    assert not heated_day.column(heated_table, "CarBattery", CarBattery.HeatLossInWatt).any()
    np.testing.assert_allclose(
        heated_day.column(heated_table, "Building", Building.HeatReleasedByDevicesInWatt), losses_in_watt, atol=1e-12
    )
    assert (
        heated_day.column(heated_table, "Building", Building.TemperatureIndoorAir).max()
        > outdoors_day.column(outdoors_table, "Building", Building.TemperatureIndoorAir).max()
    )

    report = heated_day.balance_report(heated_table)
    assert {balance.component: balance.closes for balance in report.balances} == {"Building": True, "CarBattery": True}
    assert not report.declared.unlinked()
    links = {(link.sender, link.receiver, link.carrier): link for link in report.links}
    room_heat = links[("CarBattery", "Building", lt.EnergyBalanceCarrier.ROOM_HEAT.value)]
    expected_kwh = float(losses_in_watt.sum()) * SyntheticDayProfiles.SECONDS_PER_TIMESTEP / 3.6e6
    assert room_heat.closes and room_heat.sent == room_heat.received == pytest.approx(expected_kwh, rel=1e-12)


@pytest.mark.base
def test_config_codec_decodes_car_battery_installation_location_by_name_and_value() -> None:
    """Declarative config decoding accepts ``HEATED_ZONE`` and ``heated_zone`` on ``CarBatteryConfig``.

    Catches a codec mismatch where an energy-system file pinning a car battery inside the envelope is rejected.
    """
    codec = ConfigValueCodec(CarBatteryConfig)
    by_name = codec.decode("installation_location", "HEATED_ZONE", "test", "CarBattery")
    by_value = codec.decode("installation_location", "heated_zone", "test", "CarBattery")
    assert by_name is lt.InstallationLocation.HEATED_ZONE
    assert by_value is lt.InstallationLocation.HEATED_ZONE
