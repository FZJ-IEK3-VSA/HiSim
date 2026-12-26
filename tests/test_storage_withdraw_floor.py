"""The hydrogen tank and the example storage stop withdrawing at their floor.

Each withdraw returns only the amount it actually releases, leaves the fill at or above its
documented floor, and accepts a request equal to the fill or to the usable fill without falling through to an
unknown case.
"""

import pytest

from hisim import component as cp
from hisim.components import example_storage
from hisim.components import generic_electrolyzer_and_h2_storage
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


def make_hydrogen_tank(
    *,
    fill_in_kg: float,
    min_capacity_in_kg: float,
    max_discharging_rate_in_kg_per_second: float = 10.0,
    energy_to_discharge_in_kwh_per_kg: float = 1.0,
    loss_factor_in_percent_per_day: float = 0.0,
) -> generic_electrolyzer_and_h2_storage.HydrogenStorageSimulation:
    """Build a test tank with a 500 kg capacity and the requested fill, floor and withdrawal limits."""
    return generic_electrolyzer_and_h2_storage.HydrogenStorageSimulation(
        fill=fill_in_kg,
        max_capacity=500.0,
        min_capacity=min_capacity_in_kg,
        max_charging_rate=10.0,
        max_discharging_rate=max_discharging_rate_in_kg_per_second,
        energy_to_charge=0.0,
        energy_to_discharge=energy_to_discharge_in_kwh_per_kg,
        loss_factor=loss_factor_in_percent_per_day,
    )


class HydrogenTankStep:
    """One 60 s step of a hydrogen tank component with fake source outputs for its two inputs."""

    SECONDS_PER_TIMESTEP = 60

    def __init__(
        self,
        *,
        fill_in_kg: float,
        min_capacity_in_kg: float,
        energy_for_discharge_in_kwh_per_kg: float = 1.0,
        loss_factor_per_day_in_percent: float = 0.0,
    ) -> None:
        """Build the tank component and wire a fake source to each of its inputs."""
        config = generic_electrolyzer_and_h2_storage.ElectrolyzerWithHydrogenStorageConfig(
            component_id=ComponentID(name="HydrogenStorage"),
            min_capacity=min_capacity_in_kg,
            max_capacity=500.0,
            max_charging_rate_hour=7_200.0,
            max_discharging_rate_hour=7_200.0,
            energy_for_charge=0.0,
            energy_for_discharge=energy_for_discharge_in_kwh_per_kg,
            loss_factor_per_day=loss_factor_per_day_in_percent,
        )
        parameters = SimulationParameters.one_day_only(2021, self.SECONDS_PER_TIMESTEP)
        self.component = generic_electrolyzer_and_h2_storage.HydrogenStorage(parameters, config)
        self.component.hydrogenstorage.fill = fill_in_kg
        self.sources: dict[str, cp.ComponentOutput] = {}
        for component_input in self.component.inputs:
            source = cp.ComponentOutput(
                "FakeSource",
                component_input.field_name,
                component_input.loadtype,
                component_input.unit,
                component_id=ComponentID("FakeSource"),
            )
            component_input.source_output = source
            self.sources[component_input.field_name] = source
        fft.add_global_index_of_components([self.component, *self.sources.values()])

    def run(self, *, discharging_in_kg: float = 0.0, charging_in_kg: float = 0.0) -> dict[str, float]:
        """Run one step with the given hydrogen amounts over the step and return the component's outputs."""
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([self.component, *self.sources.values()]))
        storage = generic_electrolyzer_and_h2_storage.HydrogenStorage
        stsv.values[self.sources[storage.ChargingHydrogenAmount].global_index] = (
            charging_in_kg / self.SECONDS_PER_TIMESTEP
        )
        stsv.values[self.sources[storage.DischargingHydrogenAmountTarget].global_index] = (
            discharging_in_kg / self.SECONDS_PER_TIMESTEP
        )
        self.component.i_simulate(0, stsv, False)
        return {output.field_name: stsv.values[output.global_index] for output in self.component.outputs}


def energy_in_watt_for(
    amount_in_kg: float, energy_to_discharge_in_kwh_per_kg: float
) -> float:
    """Return the electricity demand of releasing an amount of hydrogen over one test timestep, in W."""
    return amount_in_kg * energy_to_discharge_in_kwh_per_kg * 3600 * 1000 / HydrogenTankStep.SECONDS_PER_TIMESTEP


@pytest.mark.base
def test_both_storages_withdraw_only_down_to_their_floor() -> None:
    """A storage with a floor stops at it and leaves that floor in place on an oversized request."""
    tank = make_hydrogen_tank(fill_in_kg=300.0, min_capacity_in_kg=100.0)
    released_in_kg, energy_in_watt, not_released_in_kg = tank.withdraw(
        hydrogen_output=400.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(200.0)
    assert energy_in_watt == pytest.approx(energy_in_watt_for(200.0, 1.0))
    assert not_released_in_kg == pytest.approx(200.0)
    assert tank.fill == pytest.approx(100.0)
    assert tank.withdraw(hydrogen_output=0.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP) == pytest.approx(
        (0.0, 0.0, 0.0)
    )
    assert tank.fill == pytest.approx(100.0)
    released_in_kg, energy_in_watt, not_released_in_kg = tank.withdraw(
        hydrogen_output=400.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(0.0)
    assert energy_in_watt == pytest.approx(0.0)
    assert not_released_in_kg == pytest.approx(400.0)
    assert tank.fill == pytest.approx(100.0)

    storage = example_storage.ExampleStorageState(min_val_in_kwh=10.0, max_val_in_kwh=50.0, fill_in_kwh=30.0)
    assert storage.withdraw(0.0) == pytest.approx(0.0)
    assert storage.fill_in_kwh == pytest.approx(30.0)
    assert storage.withdraw(100.0) == pytest.approx(20.0)
    assert storage.fill_in_kwh == pytest.approx(10.0)
    assert storage.withdraw(100.0) == pytest.approx(0.0)
    assert storage.fill_in_kwh == pytest.approx(10.0)


@pytest.mark.base
def test_hydrogen_withdraw_reports_both_the_rate_limit_and_the_floor_as_not_released() -> None:
    """A request over the rate and over the usable fill keeps the floor and reports the full shortfall."""
    tank = make_hydrogen_tank(fill_in_kg=300.0, min_capacity_in_kg=100.0, max_discharging_rate_in_kg_per_second=5.0)
    released_in_kg, energy_in_watt, not_released_in_kg = tank.withdraw(
        hydrogen_output=500.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(200.0)
    assert energy_in_watt == pytest.approx(energy_in_watt_for(200.0, 1.0))
    assert not_released_in_kg == pytest.approx(300.0)
    assert tank.fill == pytest.approx(100.0)


@pytest.mark.base
def test_both_storages_accept_a_withdrawal_equal_to_the_fill_or_the_usable_fill() -> None:
    """A request equal to the fill or to the fill above the floor withdraws it exactly instead of raising."""
    storage = example_storage.ExampleStorageState(min_val_in_kwh=0.0, max_val_in_kwh=50.0, fill_in_kwh=25.0)
    assert storage.withdraw(25.0) == pytest.approx(25.0)
    assert storage.fill_in_kwh == pytest.approx(0.0)
    floored_storage = example_storage.ExampleStorageState(min_val_in_kwh=10.0, max_val_in_kwh=50.0, fill_in_kwh=25.0)
    assert floored_storage.withdraw(25.0) == pytest.approx(15.0)
    assert floored_storage.fill_in_kwh == pytest.approx(10.0)
    exact_storage = example_storage.ExampleStorageState(min_val_in_kwh=10.0, max_val_in_kwh=50.0, fill_in_kwh=25.0)
    assert exact_storage.withdraw(15.0) == pytest.approx(15.0)
    assert exact_storage.fill_in_kwh == pytest.approx(10.0)

    tank = make_hydrogen_tank(fill_in_kg=250.0, min_capacity_in_kg=0.0)
    released_in_kg, energy_in_watt, not_released_in_kg = tank.withdraw(
        hydrogen_output=250.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(250.0)
    assert energy_in_watt == pytest.approx(energy_in_watt_for(250.0, 1.0))
    assert not_released_in_kg == pytest.approx(0.0)
    assert tank.fill == pytest.approx(0.0)
    floored_tank = make_hydrogen_tank(fill_in_kg=250.0, min_capacity_in_kg=100.0)
    released_in_kg, energy_in_watt, not_released_in_kg = floored_tank.withdraw(
        hydrogen_output=250.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(150.0)
    assert energy_in_watt == pytest.approx(energy_in_watt_for(150.0, 1.0))
    assert not_released_in_kg == pytest.approx(100.0)
    assert floored_tank.fill == pytest.approx(100.0)
    exact_tank = make_hydrogen_tank(fill_in_kg=250.0, min_capacity_in_kg=100.0)
    released_in_kg, energy_in_watt, not_released_in_kg = exact_tank.withdraw(
        hydrogen_output=150.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(150.0)
    assert energy_in_watt == pytest.approx(energy_in_watt_for(150.0, 1.0))
    assert not_released_in_kg == pytest.approx(0.0)
    assert exact_tank.fill == pytest.approx(100.0)


@pytest.mark.base
def test_both_storages_withdraw_below_the_available_fill_and_a_partial_floor_limited_request() -> None:
    """A request below the usable fill releases only what was asked; one above it releases down to the floor."""
    storage = example_storage.ExampleStorageState(min_val_in_kwh=10.0, max_val_in_kwh=50.0, fill_in_kwh=25.0)
    assert storage.withdraw(5.0) == pytest.approx(5.0)
    assert storage.fill_in_kwh == pytest.approx(20.0)
    partial_storage = example_storage.ExampleStorageState(min_val_in_kwh=10.0, max_val_in_kwh=50.0, fill_in_kwh=25.0)
    assert partial_storage.withdraw(20.0) == pytest.approx(15.0)
    assert partial_storage.fill_in_kwh == pytest.approx(10.0)

    tank = make_hydrogen_tank(fill_in_kg=250.0, min_capacity_in_kg=100.0)
    released_in_kg, energy_in_watt, not_released_in_kg = tank.withdraw(
        hydrogen_output=200.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(150.0)
    assert energy_in_watt == pytest.approx(energy_in_watt_for(150.0, 1.0))
    assert not_released_in_kg == pytest.approx(50.0)
    assert tank.fill == pytest.approx(100.0)

    below_available_tank = make_hydrogen_tank(fill_in_kg=300.0, min_capacity_in_kg=100.0)
    released_in_kg, energy_in_watt, not_released_in_kg = below_available_tank.withdraw(
        hydrogen_output=50.0, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP
    )
    assert released_in_kg == pytest.approx(50.0)
    assert energy_in_watt == pytest.approx(energy_in_watt_for(50.0, 1.0))
    assert not_released_in_kg == pytest.approx(0.0)
    assert below_available_tank.fill == pytest.approx(250.0)


@pytest.mark.base
def test_both_storages_refuse_negative_withdrawals() -> None:
    """A negative withdrawal is rejected without changing the fill."""
    for invalid_in_kwh in (-1.0, -0.001):
        storage = example_storage.ExampleStorageState(min_val_in_kwh=10.0, max_val_in_kwh=50.0, fill_in_kwh=25.0)
        with pytest.raises(ValueError):
            storage.withdraw(invalid_in_kwh)
        assert storage.fill_in_kwh == pytest.approx(25.0)

        tank = make_hydrogen_tank(fill_in_kg=250.0, min_capacity_in_kg=100.0)
        with pytest.raises(ValueError):
            tank.withdraw(hydrogen_output=invalid_in_kwh, seconds_per_timestep=HydrogenTankStep.SECONDS_PER_TIMESTEP)
        assert tank.fill == pytest.approx(250.0)


@pytest.mark.base
def test_a_floor_limited_withdrawal_is_refused_atomically_in_the_tank_component() -> None:
    """A request the floor cannot serve leaves the fill and every release output unchanged, reporting the shortfall."""
    step = HydrogenTankStep(fill_in_kg=300.0, min_capacity_in_kg=100.0)
    values = step.run(discharging_in_kg=250.0)
    storage = generic_electrolyzer_and_h2_storage.HydrogenStorage
    assert values[storage.HydrogenNotReleased] == pytest.approx(250.0)
    assert values[storage.HydrogenReleasedInWatt] == pytest.approx(0.0)
    assert values[storage.HydrogenStorageEnergyDemand] == pytest.approx(0.0)
    assert values[storage.CurrentHydrogenFillLevel] == pytest.approx(300.0)
    assert values[storage.StoredEnergyIncreaseInWattHour] == pytest.approx(0.0)

    partial_step = HydrogenTankStep(fill_in_kg=300.0, min_capacity_in_kg=100.0)
    partial_values = partial_step.run(discharging_in_kg=50.0)
    assert partial_values[storage.HydrogenNotReleased] == pytest.approx(0.0)
    assert partial_values[storage.CurrentHydrogenFillLevel] == pytest.approx(250.0)
    assert partial_values[storage.HydrogenStorageEnergyDemand] == pytest.approx(energy_in_watt_for(50.0, 1.0))


@pytest.mark.base
def test_a_tank_withdrawal_equal_to_the_usable_fill_is_not_refused_by_rounding_residue() -> None:
    """A request that differs from the usable fill only by float residue releases fully instead of being refused."""
    step = HydrogenTankStep(fill_in_kg=0.3, min_capacity_in_kg=0.1)
    values = step.run(discharging_in_kg=0.2)
    storage = generic_electrolyzer_and_h2_storage.HydrogenStorage
    assert values[storage.HydrogenNotReleased] == pytest.approx(0.0, abs=1e-12)
    assert values[storage.CurrentHydrogenFillLevel] == pytest.approx(0.1)
    assert values[storage.HydrogenStorageEnergyDemand] == pytest.approx(
        energy_in_watt_for(0.2, 1.0), rel=1e-9
    )
    assert values[storage.HydrogenReleasedInWatt] == pytest.approx(
        0.2 * storage.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG / HydrogenTankStep.SECONDS_PER_TIMESTEP, rel=1e-9
    )


@pytest.mark.base
def test_hydrogen_losses_stop_at_the_tank_floor_and_publish_only_what_left() -> None:
    """Losses cannot take the fill below min_capacity; a tank at its floor loses and publishes nothing."""
    at_floor = make_hydrogen_tank(
        fill_in_kg=100.0,
        min_capacity_in_kg=100.0,
        loss_factor_in_percent_per_day=240.0,
    )
    assert at_floor.storage_losses(3600) == pytest.approx(0.0)
    assert at_floor.fill == pytest.approx(100.0)

    just_above_floor = make_hydrogen_tank(
        fill_in_kg=101.0,
        min_capacity_in_kg=100.0,
        loss_factor_in_percent_per_day=240.0,
    )
    assert just_above_floor.storage_losses(3600) == pytest.approx(1.0)
    assert just_above_floor.fill == pytest.approx(100.0)

    step = HydrogenTankStep(
        fill_in_kg=100.0,
        min_capacity_in_kg=100.0,
        energy_for_discharge_in_kwh_per_kg=0.0,
        loss_factor_per_day_in_percent=24.0,
    )
    values = step.run()
    storage = generic_electrolyzer_and_h2_storage.HydrogenStorage
    assert values[storage.HydrogenLosses] == pytest.approx(0.0)
    assert values[storage.HydrogenLossInWatt] == pytest.approx(0.0)
    assert values[storage.CurrentHydrogenFillLevel] == pytest.approx(100.0)
    assert values[storage.StoredEnergyIncreaseInWattHour] == pytest.approx(0.0)
