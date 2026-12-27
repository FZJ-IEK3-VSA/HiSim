"""Builds a mixed or a layered hot-water cylinder without a house around it, and drives single passes of it."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

from hisim import loadtypes as lt
from hisim.component import ComponentOutput, SingleTimeStepValues
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig, SimpleWaterStorage
from hisim.components.stratified_dhw_storage import StratifiedDHWStorage, StratifiedDHWStorageConfig
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


def build_layered_cylinder(
    seconds_per_timestep: int = 900,
    volume_in_liter: float = 250.0,
    number_of_layers: int = 10,
    **overrides: Any,
) -> StratifiedDHWStorage:
    """Build a standalone :class:`StratifiedDHWStorage` for unit-level component tests."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    config = StratifiedDHWStorageConfig(
        component_id=ComponentID(name="DHWStorage"),
        volume_heating_water_storage_in_liter=volume_in_liter,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        number_of_layers=number_of_layers,
        **overrides,
    )
    storage: StratifiedDHWStorage = StratifiedDHWStorage(my_simulation_parameters=parameters, config=config)
    return storage


def build_mixed_cylinder(seconds_per_timestep: int = 900) -> SimpleDHWStorage:
    """Build a standalone 250 l :class:`SimpleDHWStorage`."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    config = SimpleDHWStorageConfig(
        component_id=ComponentID(name="DHWStorage"),
        volume_heating_water_storage_in_liter=250.0,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
    )
    mixed: SimpleDHWStorage = SimpleDHWStorage(my_simulation_parameters=parameters, config=config)
    return mixed


def wire_inputs(storage: SimpleWaterStorage) -> Tuple[SingleTimeStepValues, Dict[str, ComponentOutput]]:
    """Attach fake outputs to every input of a DHW storage and return ``(stsv, fake_outputs_by_field)``."""
    fakes: Dict[str, ComponentOutput] = {}
    for idx, inp in enumerate(storage.inputs):
        fake = ComponentOutput(
            f"Fake{idx}",
            inp.field_name,
            inp.loadtype,
            inp.unit,
            component_id=ComponentID(f"Fake{idx}"),
        )
        inp.source_output = fake
        inp.src_object_name = fake.component_name
        inp.src_field_name = fake.field_name
        fakes[inp.field_name] = fake
    items: List[Any] = [*fakes.values(), storage]
    stsv = SingleTimeStepValues(fft.get_number_of_outputs(items))
    fft.add_global_index_of_components(items)
    return stsv, fakes


def set_inputs(
    stsv: SingleTimeStepValues,
    fakes: Mapping[str, ComponentOutput],
    *,
    primary_flow_kg_per_s: float = 0.0,
    primary_temp_c: float = 65.0,
    secondary_flow_kg_per_s: float = 0.0,
    secondary_temp_c: float = 60.0,
    water_consumption_liter: float = 0.0,
    ambient_temp_c: float = 15.0,
) -> None:
    """Populate all inputs of a wired DHW storage on ``stsv``."""
    values = {
        StratifiedDHWStorage.WaterMassFlowRateFromHeatGenerator: primary_flow_kg_per_s,
        StratifiedDHWStorage.WaterTemperatureFromHeatGenerator: primary_temp_c,
        StratifiedDHWStorage.WaterMassFlowRateFromSecondaryHeatGenerator: secondary_flow_kg_per_s,
        StratifiedDHWStorage.WaterTemperatureFromSecondaryHeatGenerator: secondary_temp_c,
        StratifiedDHWStorage.WaterConsumption: water_consumption_liter,
        StratifiedDHWStorage.IndoorAirTemperatureInCelsius: ambient_temp_c,
        StratifiedDHWStorage.UnheatedCellarTemperatureInCelsius: ambient_temp_c,
        StratifiedDHWStorage.OutsideAirTemperatureInCelsius: ambient_temp_c,
    }
    for field_name, value in values.items():
        stsv.set_output_value(fakes[field_name], value)


def output_value(stsv: SingleTimeStepValues, channel: ComponentOutput) -> float:
    """Return the scalar value written to ``channel`` in ``stsv``."""
    return float(stsv.values[channel.global_index])
