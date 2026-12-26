"""The heat pump has one minimum thermal output, for space heating and hot water alike.

Both circuits read the configured ``minimum_thermal_output_power_in_watt``, and space heating holds it before and
after a hot-water step. The heat pump once set its minimum to 0 W in its first hot-water step and never back, so
from then on every space-heating step modulated below the configured minimum as well; later, hot water had a
minimum of 0 W of its own.
"""

from typing import Callable, Dict, List
from unittest.mock import patch

import numpy as np
import pytest

from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpOperation, HeatPumpRunTimers, HeatPumpStepConditions
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pumps import ConstantFlowPump, PumpOperatingPoint

pytestmark = pytest.mark.base


class MinimumRecordingHeatPump(MoreAdvancedHeatPumpHPLib):
    """A heat pump that records the minimal thermal power actually passed to ``nominal_flow_operating_point``.

    The recording intercepts the operating-point call for each circuit, so a circuit that hardcodes 0 W or
    drops the configured minimum fails the test instead of passing by reading the attribute on ``self``.
    """

    def __init__(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        """Build the heat pump and an empty record of the minima, keyed by circuit."""
        super().__init__(*args, **kwargs)
        self.minimal_thermal_powers_in_watt: Dict[str, List[float]] = {}

    def _record_circuit_step(self, circuit: str, call_step: Callable[[], HeatPumpOperation]) -> HeatPumpOperation:
        """Run one circuit step while recording every minimal thermal power passed to ``nominal_flow_operating_point``."""
        original = MoreAdvancedHeatPumpHPLib.nominal_flow_operating_point

        def recording_operating_point(
            *,
            pump: ConstantFlowPump,
            return_temperature_in_celsius: float,
            lift_in_kelvin: float,
            minimal_thermal_power_in_watt: float,
            time_on_heating_in_seconds: float,
            seconds_per_timestep: float,
        ) -> PumpOperatingPoint:
            self.minimal_thermal_powers_in_watt.setdefault(circuit, []).append(float(minimal_thermal_power_in_watt))
            return original(
                pump=pump,
                return_temperature_in_celsius=return_temperature_in_celsius,
                lift_in_kelvin=lift_in_kelvin,
                minimal_thermal_power_in_watt=minimal_thermal_power_in_watt,
                time_on_heating_in_seconds=time_on_heating_in_seconds,
                seconds_per_timestep=seconds_per_timestep,
            )

        with patch.object(self, "nominal_flow_operating_point", side_effect=recording_operating_point):
            return call_step()

    def space_heating(
        self,
        conditions: HeatPumpStepConditions,
        timers: HeatPumpRunTimers,
        *,
        part_load_ratio: float,
        frost_capacity_and_cop_factor: float = 1.0,
    ) -> HeatPumpOperation:
        """Tag the active circuit as space heating, then answer the step."""
        parent = super().space_heating
        return self._record_circuit_step(
            "heating_building",
            lambda: parent(
                conditions,
                timers,
                part_load_ratio=part_load_ratio,
                frost_capacity_and_cop_factor=frost_capacity_and_cop_factor,
            ),
        )

    def hot_water(
        self,
        conditions: HeatPumpStepConditions,
        timers: HeatPumpRunTimers,
        *,
        part_load_ratio: float,
        frost_capacity_and_cop_factor: float = 1.0,
    ) -> HeatPumpOperation:
        """Tag the active circuit as hot water, then answer the step."""
        parent = super().hot_water
        return self._record_circuit_step(
            "heating_dhw",
            lambda: parent(
                conditions,
                timers,
                part_load_ratio=part_load_ratio,
                frost_capacity_and_cop_factor=frost_capacity_and_cop_factor,
            ),
        )


def heat_pump_with_hot_water(position: PositionHotWaterStorageInSystemSetup) -> MinimumRecordingHeatPump:
    """Build an 8 kW air-water heat pump with hot-water preparation and a 1800 W minimum, at 60 s steps.

    Args:
        position: Where its space-heating buffer sits.

    Returns:
        The heat pump, recording the minimum of every circuit step.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.set_thermal_output_power_in_watt = 8000.0
    config.heating_rod_rated_electrical_power_in_watt = 8000.0
    config.compressor_control = CompressorControl.INVERTER
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.heating_reference_temperature_in_celsius = -7.0
    config.maximal_space_heating_supply_temperature_in_celsius = 75.0
    config.with_domestic_hot_water_preparation = True
    config.minimum_thermal_output_power_in_watt = 1800.0
    config.position_hot_water_storage_in_system = position
    return MinimumRecordingHeatPump(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60), config=config
    )


def mild_day_conditions() -> HeatPumpStepConditions:
    """Return a mild day's step: 10 °C outside and at the source, a space-heating return 0.5 K below its set point.

    At the nominal flow of the 8 kW machine the 0.5 K lift carries about 700 W, well below the 1800 W minimum.
    """
    return HeatPumpStepConditions(
        source_temperature_in_celsius=10.0,
        ambient_temperature_in_celsius=10.0,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=45.0,
        space_heating_set_temperature_in_celsius=30.5,
        hot_water_supply_set_temperature_in_celsius=55.0,
        minimal_cooling_supply_temperature_in_celsius=19.0,  # a heating step: the cooling floor is unused
        space_heating_set_temperature_without_raise_in_celsius=30.5,
        hot_water_supply_set_temperature_without_raise_in_celsius=55.0,
    )


def running_for_an_hour() -> HeatPumpRunTimers:
    """Return the timers of a machine that has been heating for an hour, so its start-up has long settled."""
    return HeatPumpRunTimers(time_on_heating_in_seconds=3600, time_on_cooling_in_seconds=0, time_off_in_seconds=0)


@pytest.mark.parametrize("position", list(PositionHotWaterStorageInSystemSetup))
def test_every_circuit_uses_the_machine_s_one_minimum(
    position: PositionHotWaterStorageInSystemSetup,
) -> None:
    """Catches a circuit with a minimum of its own, or a hot-water step that changes the minimum of the steps after it.

    A space-heating step asks twice: for the compressor's outlet with the minimum, and with 0 W for the outlet the set
    point needs, which bounds the backup rod.
    """
    heat_pump = heat_pump_with_hot_water(position)
    conditions = mild_day_conditions()

    heat_pump.hot_water(conditions, running_for_an_hour(), part_load_ratio=1.0)
    heat_pump.space_heating(conditions, running_for_an_hour(), part_load_ratio=1.0)
    heat_pump.hot_water(conditions, running_for_an_hour(), part_load_ratio=1.0)

    recorded = heat_pump.minimal_thermal_powers_in_watt
    assert recorded["heating_building"] == [1800.0, 0.0]
    assert set(recorded["heating_dhw"]) == {1800.0}


@pytest.mark.parametrize("position", list(PositionHotWaterStorageInSystemSetup))
def test_space_heating_after_hot_water_delivers_the_configured_minimum(position: PositionHotWaterStorageInSystemSetup) -> None:
    """Catches space heating that modulates below its minimum once the machine has heated hot water.

    The space-heating power is the heat the nominal flow carries up to the set point, at least the minimum; the 0.5 K
    lift carries about 700 W, so a machine that has run for an hour delivers the 1800 W minimum times its started-up
    share of a 60 s step, ``1 - 2 e^(-30) (1 - e^(-0.5))``, before and after a hot-water step alike.
    """
    heat_pump = heat_pump_with_hot_water(position)
    conditions = mild_day_conditions()
    time_constant_in_seconds = MoreAdvancedHeatPumpHPLib.START_UP_TIME_CONSTANT_IN_SECONDS
    expected_thermal_power_in_watt = 1800.0 * (
        1 - (time_constant_in_seconds / 60) * np.exp(-3600 / time_constant_in_seconds) * (1 - np.exp(-60 / time_constant_in_seconds))
    )

    before_hot_water = heat_pump.space_heating(conditions, running_for_an_hour(), part_load_ratio=1.0)
    heat_pump.hot_water(conditions, running_for_an_hour(), part_load_ratio=1.0)
    after_hot_water = heat_pump.space_heating(conditions, running_for_an_hour(), part_load_ratio=1.0)

    assert before_hot_water.thermal_power_space_heating_in_watt == pytest.approx(expected_thermal_power_in_watt)
    assert after_hot_water.thermal_power_space_heating_in_watt == pytest.approx(expected_thermal_power_in_watt)
