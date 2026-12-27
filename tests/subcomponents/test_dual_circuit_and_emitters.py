"""Unit tests for the shared subcomponents moved into ``hisim/subcomponents/``.

Covers :class:`DiverterValve`, :class:`HotWaterPriorityLimit`, :class:`DualCircuitHotWater` and
:class:`EmitterDesign`: their keyword-only plain-value interfaces, invalid-input guards, and backward-compatible
re-exports from the component modules that previously defined them.
"""

import inspect
from typing import Optional

import pytest

from hisim import loadtypes as lt
from hisim.components import dual_circuit_system, heating_curve
from hisim.subcomponents.base import Subcomponent
from hisim.subcomponents.dual_circuit_hot_water import DualCircuitHotWater
from hisim.subcomponents.emitters import EmitterDesign
from hisim.subcomponents.priority import HotWaterPriorityLimit, HotWaterPriorityTimer
from hisim.subcomponents.valves import DiverterValve

pytestmark = pytest.mark.base


def test_moved_subcomponents_are_re_exported_from_legacy_modules() -> None:
    """Catches a broken compatibility re-export or a duplicated class left behind in the old component modules."""
    assert dual_circuit_system.DiverterValve is DiverterValve
    assert dual_circuit_system.HotWaterPriorityLimit is HotWaterPriorityLimit
    assert dual_circuit_system.HotWaterPriorityTimer is HotWaterPriorityTimer
    assert dual_circuit_system.DualCircuitHotWater is DualCircuitHotWater
    assert heating_curve.EmitterDesign is EmitterDesign
    for cls in (DiverterValve, HotWaterPriorityLimit, DualCircuitHotWater, EmitterDesign):
        assert issubclass(cls, Subcomponent)


def test_diverter_valve_determine_operating_mode_is_keyword_only() -> None:
    """Catches positional arguments being re-introduced to DiverterValve.determine_operating_mode."""
    parameters = inspect.signature(DiverterValve.determine_operating_mode).parameters
    assert parameters
    assert all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in parameters.values())


def test_diverter_valve_without_dhw_switches_space_heating_on_and_off() -> None:
    """Catches a dual-circuit valve ignoring the heating season or threshold when DHW preparation is disabled."""
    heating_mode = DiverterValve.determine_operating_mode(
        with_domestic_hot_water_preparation=False,
        current_controller_mode=lt.HeatingMode.OFF,
        is_heating_season=True,
        space_heating_water_temperature_in_celsius=30.0,
        space_heating_set_temperature_in_celsius=35.0,
        dhw_storage_temperature_in_celsius=None,
        dhw_set_temperature_in_celsius=None,
        hysteresis_in_kelvin=5.0,
    )
    assert heating_mode is lt.HeatingMode.SPACE_HEATING

    summer_mode = DiverterValve.determine_operating_mode(
        with_domestic_hot_water_preparation=False,
        current_controller_mode=lt.HeatingMode.SPACE_HEATING,
        is_heating_season=False,
        space_heating_water_temperature_in_celsius=30.0,
        space_heating_set_temperature_in_celsius=35.0,
        dhw_storage_temperature_in_celsius=None,
        dhw_set_temperature_in_celsius=None,
        hysteresis_in_kelvin=5.0,
    )
    assert summer_mode is lt.HeatingMode.OFF


@pytest.mark.parametrize(
    ("storage_temperature_in_celsius", "set_temperature_in_celsius"),
    [(None, 60.0), (50.0, None), (None, None)],
)
def test_diverter_valve_refuses_missing_dhw_temperatures_when_dhw_enabled(
    storage_temperature_in_celsius: Optional[float],
    set_temperature_in_celsius: Optional[float],
) -> None:
    """Catches DHW mode silently proceeding when DHW preparation is enabled without tank or set temperatures."""
    with pytest.raises(ValueError, match="dhw_storage_temperature_in_celsius"):
        DiverterValve.determine_operating_mode(
            with_domestic_hot_water_preparation=True,
            current_controller_mode=lt.HeatingMode.OFF,
            is_heating_season=True,
            space_heating_water_temperature_in_celsius=30.0,
            space_heating_set_temperature_in_celsius=35.0,
            dhw_storage_temperature_in_celsius=storage_temperature_in_celsius,
            dhw_set_temperature_in_celsius=set_temperature_in_celsius,
            hysteresis_in_kelvin=10.0,
        )


def test_dual_circuit_hot_water_return_temperature_is_keyword_only() -> None:
    """Catches positional arguments being re-introduced to DualCircuitHotWater.return_temperature_in_celsius."""
    parameters = inspect.signature(DualCircuitHotWater.return_temperature_in_celsius).parameters
    assert list(parameters) == ["storage_return_temperature_in_celsius"]
    assert all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in parameters.values())


@pytest.mark.parametrize(("reading_in_celsius", "expected_in_celsius"), [(None, 0.0), (48.5, 48.5)])
def test_dual_circuit_hot_water_return_temperature_handles_tank_and_no_tank(
    reading_in_celsius: Optional[float], expected_in_celsius: float
) -> None:
    """Catches a wrong idle marker without a tank or a mutated reading with a tank."""
    assert (
        DualCircuitHotWater.return_temperature_in_celsius(storage_return_temperature_in_celsius=reading_in_celsius)
        == expected_in_celsius
    )


@pytest.mark.parametrize("invalid_share", [-0.01, 1.01, float("nan"), float("inf")])
def test_hot_water_priority_limit_refuses_out_of_range_share(invalid_share: float) -> None:
    """Catches an out-of-range charged share bypassing validation after removing the hisim.part_load import."""
    with pytest.raises(ValueError, match="charged share"):
        HotWaterPriorityLimit.decide(
            timer=HotWaterPriorityTimer(),
            charge_requested=True,
            space_heating_requested=True,
            maximum_priority_time_in_seconds=900.0,
            space_heating_interval_in_seconds=900.0,
            seconds_per_timestep=900.0,
            charged_share_of_step=invalid_share,
        )


def test_emitter_design_subcomponent_computes_conventional_and_low_temperature_points() -> None:
    """Catches EmitterDesign losing its design-point table or room-rating conversion after moving to subcomponents."""
    radiator = EmitterDesign.for_type_and_class(lt.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE)
    assert radiator == EmitterDesign(
        maximal_supply_temperature_in_celsius=55.0,
        maximal_return_temperature_in_celsius=45.0,
        exponent=1.3,
    )
    assert radiator.rating_for_room_in_watt(
        rating_in_watt=8000.0,
        rated_room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
        room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
    ) == 8000.0
