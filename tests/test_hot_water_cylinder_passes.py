"""Single passes of the mixed and the layered hot-water cylinder: what they tell their controllers, and their KPIs."""

from __future__ import annotations

from typing import Callable, Union

import pandas as pd
import pytest

from hisim.components.simple_water_storage import SimpleDHWStorage
from hisim.components.stratified_dhw_storage import StratifiedDHWStorage, StratifiedTankState
from hisim.contracts.kpi_structure import KpiTagEnumClass
from tests.hot_water_cylinder_rig import build_layered_cylinder, build_mixed_cylinder, output_value, set_inputs, wire_inputs

pytestmark = pytest.mark.base


@pytest.mark.parametrize("build", [build_mixed_cylinder, build_layered_cylinder], ids=["mixed", "stratified"])
@pytest.mark.parametrize("without_primary", [True, False], ids=["without_primary", "without_secondary"])
def test_a_pass_without_a_coil_ends_where_the_pass_before_said(
    build: Callable[..., Union[SimpleDHWStorage, StratifiedDHWStorage]], without_primary: bool
) -> None:
    """Above the part-load threshold, switching a coil off lands on the end temperature published for it one pass before.

    The heat pump charges at 0.59 kg/s, so the stratified tank takes more sub-steps than the 15 of its 60 s floor, and
    the other coil and a draw keep water moving without it. Fails if the end temperature without a coil is computed for
    the wrong coil or pocket, or in sub-steps of another length than the step it is compared with.
    """
    storage = build(seconds_per_timestep=900)
    stsv, sources = wire_inputs(storage)
    storage.i_prepare_simulation()
    if isinstance(storage, StratifiedDHWStorage):
        storage.state = StratifiedTankState(layer_temperatures_in_celsius=tuple(15.0 + 4.0 * layer for layer in range(10)))
    storage.i_save_state()
    storage.i_restore_state()
    flows_in_kg_per_s = {"primary_flow_kg_per_s": 0.59, "secondary_flow_kg_per_s": 0.04}
    set_inputs(stsv, sources, secondary_temp_c=80.0, water_consumption_liter=20.0, **flows_in_kg_per_s)
    storage.i_simulate(0, stsv, False)
    if isinstance(storage, StratifiedDHWStorage):
        assert output_value(stsv, storage.number_of_substeps_channel) > 15.0
    announced_channel, end_channel = (
        (storage.water_temperature_at_end_of_step_without_heat_generator_channel, storage.water_temperature_at_end_of_step_in_celsius_channel)
        if without_primary
        else (
            storage.water_temperature_at_end_of_step_without_secondary_heat_generator_channel,
            storage.lower_sensor_water_temperature_at_end_of_step_channel,
        )
    )
    announced_c, end_with_both_c = output_value(stsv, announced_channel), output_value(stsv, end_channel)

    storage.i_restore_state()
    flows_in_kg_per_s["primary_flow_kg_per_s" if without_primary else "secondary_flow_kg_per_s"] = 0.0
    set_inputs(stsv, sources, secondary_temp_c=80.0, water_consumption_liter=20.0, **flows_in_kg_per_s)
    storage.i_simulate(0, stsv, False)
    assert output_value(stsv, end_channel) == announced_c
    assert abs(announced_c - end_with_both_c) > 0.1


@pytest.mark.parametrize("build", [build_mixed_cylinder, build_layered_cylinder], ids=["mixed", "stratified"])
def test_at_the_part_load_threshold_the_end_temperatures_without_a_coil_are_the_end_temperatures(
    build: Callable[..., Union[SimpleDHWStorage, StratifiedDHWStorage]],
) -> None:
    """At 600 s no controller runs part load, so nothing is computed twice and each pocket repeats its end temperature."""
    storage = build(seconds_per_timestep=600)
    stsv, sources = wire_inputs(storage)
    storage.i_save_state()
    set_inputs(stsv, sources, primary_flow_kg_per_s=0.2, secondary_flow_kg_per_s=0.04, water_consumption_liter=20.0)
    storage.i_simulate(0, stsv, False)
    assert output_value(stsv, storage.water_temperature_at_end_of_step_without_heat_generator_channel) == output_value(
        stsv, storage.water_temperature_at_end_of_step_in_celsius_channel
    )
    assert output_value(stsv, storage.water_temperature_at_end_of_step_without_secondary_heat_generator_channel) == output_value(
        stsv, storage.lower_sensor_water_temperature_at_end_of_step_channel
    )


def test_each_pocket_starts_a_step_at_the_end_temperature_of_the_step_before() -> None:
    """Fails if a pocket's end-of-step output reads another height than its start-of-step output."""
    storage = build_layered_cylinder()
    stsv, sources = wire_inputs(storage)
    pockets = (
        (storage.water_temperature_at_start_of_step_channel, storage.water_temperature_at_end_of_step_in_celsius_channel),
        (storage.lower_sensor_water_temperature_at_start_of_step_channel, storage.lower_sensor_water_temperature_at_end_of_step_channel),
    )
    set_inputs(stsv, sources, primary_flow_kg_per_s=0.1, water_consumption_liter=60.0)
    storage.i_save_state()
    storage.i_simulate(0, stsv, False)
    ends_c = [output_value(stsv, end_channel) for _, end_channel in pockets]
    storage.i_save_state()
    storage.i_simulate(1, stsv, False)
    assert [output_value(stsv, start_channel) for start_channel, _ in pockets] == ends_c
    assert ends_c[0] > ends_c[1] + 1.0


@pytest.mark.parametrize("build", [build_mixed_cylinder, build_layered_cylinder], ids=["mixed", "stratified"])
def test_the_cylinder_reports_its_unmet_hot_water_and_its_standby_loss(
    build: Callable[..., Union[SimpleDHWStorage, StratifiedDHWStorage]],
) -> None:
    """Two hours with 1.5 and 0.5 kWh unmet and 100 W of loss are 2.0 kWh and 0.2 kWh, under the same names for both classes."""
    storage = build(seconds_per_timestep=3600)
    values = {storage.ThermalEnergyUnmetDHWInWattHour: [1500.0, 500.0], storage.HeatLossInWatt: [100.0, 100.0]}
    results = pd.concat([pd.Series(values.get(output.field_name, [0.0, 0.0])) for output in storage.outputs], axis=1)
    entries = storage.get_component_kpi_entries(list(storage.outputs), results)
    assert {(entry.name, entry.unit, entry.value, entry.tag) for entry in entries} == {
        ("Unmet DHW heat demand", "kWh", 2.0, KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER),
        ("Standby heat loss of DHW storage", "kWh", 0.2, KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER),
    }
