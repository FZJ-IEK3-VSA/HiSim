"""Test for simple hot water storage."""

import math
from typing import Any, Dict

import pytest

from hisim import loadtypes as lt
from hisim.components import simple_water_storage
from hisim.components.shared.water_vessel import BufferHeatLoss, WaterVessel
from hisim.components.stratified_hot_water_storage import StratifiedHotWaterStorage, StratifiedHotWaterStorageConfig
from hisim.config import ComponentID, ConfigSizingError, SizingContext, auto_fields
from hisim.energy_system.codec import ConfigValueCodec
from hisim.energy_system.errors import EnergySystemBindingError
from hisim.hydronics import NonPositiveHeatCapacityError
from hisim.simulationparameters import SimulationParameters


def _buffer_sized_at(
    power_in_watt: float, sizing_option: "simple_water_storage.HotWaterStorageSizingEnum"
) -> "simple_water_storage.SimpleHotWaterStorageConfig":
    """Returns the buffer preset resolved against one generator power and one sizing option.

    Every buffer test below states a power and a kind of generator and reads the volume back,
    so the three lines that build the preset, set the option on it and resolve it live here
    once. The option is assigned on the preset instance rather than passed to
    ``dataclasses.replace``, which would drop the preset's provenance stamp.

    Args:
        power_in_watt: The generator's maximal thermal power.
        sizing_option: The kind of generator the vessel buffers.

    Returns:
        SimpleHotWaterStorageConfig: The resolved configuration.
    """
    config = simple_water_storage.SimpleHotWaterStorageConfig.preset_buffer(
        "SimpleHotWaterStorage"
    )
    config.sizing_option = sizing_option
    return config.resolve(
        SizingContext(
            maximal_thermal_power_in_watt=power_in_watt, technical_room_location=lt.InstallationLocation.UNHEATED_SPACE
        )
    )


@pytest.mark.base
def test_buffer_volume_follows_the_generator_not_the_building_load() -> None:
    """The buffer volume is litres per kilowatt of the generator, not of the building load.

    P4 decision D-9 (plan item C11): every setup used to hand the building's heating load
    to the sizing argument, although the litres-per-kilowatt figures are per kilowatt of
    installed generator power. A condensing gas boiler that also prepares domestic hot water
    is sized at 1.1x the load (``GenericBoilerConfig.scale_thermal_power``), so for the
    7780.75 W load of the standard building it is an 8558.83 W boiler, and its buffer is
    171.18 l -- ten percent more than the 155.62 l the load used to produce. This pins that
    arithmetic, now through the law rather than through the deleted factory.
    """

    heating_load_of_building_in_watt = 7780.75
    # 8558.825 W is what GenericBoilerConfig.scale_thermal_power returns for that load and one
    # apartment; tests/test_sizing.py pins the 1.1x law itself.
    maximal_thermal_power_of_the_boiler_in_watt = 8558.825
    gas_heater = simple_water_storage.HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER

    sized_from_the_generator = _buffer_sized_at(maximal_thermal_power_of_the_boiler_in_watt, gas_heater)
    assert sized_from_the_generator.volume_heating_water_storage_in_liter == 171.18

    # What the C11 defect produced, kept here as the measured size of the correction.
    sized_from_the_building_load = _buffer_sized_at(heating_load_of_building_in_watt, gas_heater)
    assert sized_from_the_building_load.volume_heating_water_storage_in_liter == 155.62


@pytest.mark.base
def test_the_buffer_law_reads_the_sizing_option_beside_it() -> None:
    """Test that each kind of generator gets its own litres-per-kilowatt figure.

    The five members of ``HotWaterStorageSizingEnum`` select 50, 20, 40, 50 and 20 l/kW, and
    the law reads the member off the configuration's own ``sizing_option`` field rather than
    off the context. A 7780.75 W heat pump gets 389.04 l; 342.35 l and 427.94 l are the volumes of
    the fleet's pellet and wood chip sizers on their 8558.83 W boilers.
    """
    heat_pump_power_in_watt = 7780.75
    boiler_power_in_watt = 8558.825
    options = simple_water_storage.HotWaterStorageSizingEnum

    assert (
        _buffer_sized_at(heat_pump_power_in_watt, options.SIZE_ACCORDING_TO_HEAT_PUMP)
        .volume_heating_water_storage_in_liter
        == 389.04
    )
    assert (
        _buffer_sized_at(boiler_power_in_watt, options.SIZE_ACCORDING_TO_PELLET_HEATING)
        .volume_heating_water_storage_in_liter
        == 342.35
    )
    assert (
        _buffer_sized_at(boiler_power_in_watt, options.SIZE_ACCORDING_TO_WOOD_CHIP_HEATING)
        .volume_heating_water_storage_in_liter
        == 427.94
    )
    assert (
        _buffer_sized_at(boiler_power_in_watt, options.SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM)
        .volume_heating_water_storage_in_liter
        == 171.18
    )
    assert (
        _buffer_sized_at(boiler_power_in_watt, options.SIZE_ACCORDING_TO_GAS_HEATER)
        .volume_heating_water_storage_in_liter
        == 171.18
    )


@pytest.mark.base
def test_the_buffer_preset_pins_the_vessel_and_leaves_the_volume_open() -> None:
    """Test that the buffer preset fixes only that the generator is of no particular kind.

    It does not state how large the vessel is, what it loses and where it stands.
    """
    config = simple_water_storage.SimpleHotWaterStorageConfig.preset_buffer(
        "SimpleHotWaterStorage"
    )

    assert config.component_id == ComponentID(name="SimpleHotWaterStorage")
    assert (
        config.sizing_option
        == simple_water_storage.HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM
    )
    assert set(auto_fields(config)) == {
        "heat_transfer_coefficient_in_watt_per_m2_per_kelvin",
        "volume_heating_water_storage_in_liter",
        "installation_location",
    }


@pytest.mark.base
def test_a_tank_is_a_cylinder_four_radii_high() -> None:
    """A radius of 0.5 m and a height of 2 m hold 1570.8 l, stand on 0.785 m² and have 7.854 m² of surface."""
    assert WaterVessel.cross_section_in_m2(500.0 * math.pi) == pytest.approx(0.25 * math.pi)
    assert WaterVessel.surface_in_m2(500.0 * math.pi) == pytest.approx(2.5 * math.pi)


@pytest.mark.base
@pytest.mark.parametrize("volume_in_liter", [0.0, -1.0, math.inf, math.nan])
def test_a_tank_without_a_finite_volume_is_refused(volume_in_liter: float) -> None:
    """Catches a tank that gets a surface or a heat loss though it holds no water, or endlessly much."""
    for function in (WaterVessel.cross_section_in_m2, BufferHeatLoss.heat_transfer_coefficient_in_watt_per_m2_per_kelvin):
        with pytest.raises(NonPositiveHeatCapacityError, match="finite and above 0 l"):
            function(volume_in_liter)


@pytest.mark.base
@pytest.mark.parametrize("volume_in_liter, standing_loss_in_watt", [(100.0, 69.22), (500.0, 116.71), (4997.0, 267.92)])
def test_the_largest_loss_of_a_new_tank_follows_its_volume(volume_in_liter: float, standing_loss_in_watt: float) -> None:
    """500 l may lose 116.7 W at 45 K; the formula goes on above 2000 l, where the regulation ends."""
    heat_transfer_coefficient = BufferHeatLoss.heat_transfer_coefficient_in_watt_per_m2_per_kelvin(volume_in_liter)
    assert heat_transfer_coefficient * 45.0 * WaterVessel.surface_in_m2(volume_in_liter) == pytest.approx(standing_loss_in_watt, abs=0.01)


@pytest.mark.base
@pytest.mark.parametrize("is_layered", [False, True])
@pytest.mark.parametrize("stated, standing_loss_in_watt", [({}, 109.29), ({"heat_transfer_coefficient_in_watt_per_m2_per_kelvin": 2.0}, 289.79)])
def test_both_buffers_lose_what_a_new_tank_may_lose_or_what_their_file_states(
    stated: Dict[str, float], standing_loss_in_watt: float, is_layered: bool
) -> None:
    """A buffer of 412.33 l loses 109 W at 45 K in either model, and one whose file states 2.0 W/(m² K) loses 290 W."""
    config_class: Any = StratifiedHotWaterStorageConfig if is_layered else simple_water_storage.SimpleHotWaterStorageConfig
    entries = {**config_class.preset_buffer("Buffer").to_dict(), "volume_heating_water_storage_in_liter": 412.33, **stated}
    config = config_class.from_dict(entries).resolve(SizingContext(technical_room_location=lt.InstallationLocation.UNHEATED_SPACE))
    parameters = SimulationParameters.one_day_only(2021, 900)
    if is_layered:
        loss_in_watt_per_kelvin = math.fsum(StratifiedHotWaterStorage(parameters, config).layers.layer_loss_coefficients_w_per_k)
    else:
        loss_in_watt_per_kelvin = simple_water_storage.SimpleHotWaterStorage(parameters, config).heat_loss_coefficient_in_watt_per_kelvin
    assert 45.0 * loss_in_watt_per_kelvin == pytest.approx(standing_loss_in_watt, abs=0.01)


@pytest.mark.base
@pytest.mark.parametrize("config_class", [simple_water_storage.SimpleHotWaterStorageConfig, StratifiedHotWaterStorageConfig])
def test_a_heat_loss_that_is_no_number_is_refused(config_class: Any) -> None:
    """Catches a word in a file that gets through to the calculation, where the message does not name the field."""
    codec = ConfigValueCodec(config_class)
    field = "heat_transfer_coefficient_in_watt_per_m2_per_kelvin"
    assert codec.decode(field, 2, "components.Buffer", "Buffer") == 2.0
    with pytest.raises(EnergySystemBindingError, match=field):
        codec.decode(field, "little", "components.Buffer", "Buffer")


@pytest.mark.base
def test_a_buffer_cannot_be_sized_without_a_generator_beside_it() -> None:
    """Test that a context carrying no generator power is refused, naming the missing fact.

    The vessel has no size of its own: its law reads ``maximal_thermal_power_in_watt``, which
    the heat generator contributes. Resolving against a context without it has to fail loudly
    rather than leave a buffer of unknown volume in the system.
    """
    with pytest.raises(ConfigSizingError, match="maximal_thermal_power_in_watt"):
        simple_water_storage.SimpleHotWaterStorageConfig.preset_buffer("SimpleHotWaterStorage").resolve(
            SizingContext()
        )


@pytest.mark.base
def test_the_dhw_preset_sizes_the_vessel_from_the_apartment_count() -> None:
    """Test that the DHW preset gives every apartment its 250 litres.

    The law is the arithmetic the deleted ``get_scaled_dhw_storage`` factory performed:
    ``SimpleDHWStorageConfig.VOLUME_PER_APARTMENT_IN_LITER`` per apartment. One apartment is the
    single-family house every recorded twin of the fleet stands in, and 250.0 l is the volume
    each of those twins carries; seventeen apartments is the multi-family archetype the building
    sizer and RenoVisor reach.
    """
    single_family_house = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(
        SizingContext(number_of_apartments=1, technical_room_location=lt.InstallationLocation.UNHEATED_SPACE)
    )
    assert single_family_house.volume_heating_water_storage_in_liter == 250.0

    multi_family_house = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(
        SizingContext(number_of_apartments=17, technical_room_location=lt.InstallationLocation.UNHEATED_SPACE)
    )
    assert multi_family_house.volume_heating_water_storage_in_liter == 4250.0


@pytest.mark.base
def test_the_dhw_volume_law_sizes_one_apartment_for_a_building_that_reports_none() -> None:
    """Test that the clamp of the DHW volume law survives an apartment count of zero.

    The deleted factory wrote the clamp as ``max(number_of_apartments, 1)``, and the law keeps it
    as ``.at_least(1)``. Without it a building reporting zero apartments would size a vessel of
    no volume, whose water mass is zero and whose temperature the storage would then divide by.
    """
    no_apartments = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(
        SizingContext(number_of_apartments=0, technical_room_location=lt.InstallationLocation.UNHEATED_SPACE)
    )
    assert no_apartments.volume_heating_water_storage_in_liter == 250.0


@pytest.mark.base
def test_the_dhw_preset_pins_the_losses_and_leaves_the_volume_open() -> None:
    """Test that the DHW preset fixes the vessel's constants and nothing else.

    What the preset states is how much heat the tank loses to its surroundings; what it deliberately does not state is how large the
    tank is. The volume stays unresolved until a sizing context supplies the apartment count.
    """
    config = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage")

    assert config.component_id == ComponentID(name="DHWStorage")
    assert config.heat_transfer_coefficient_in_watt_per_m2_per_kelvin == 0.36
    assert set(auto_fields(config)) == {"volume_heating_water_storage_in_liter", "installation_location"}


@pytest.mark.base
def test_a_dhw_vessel_cannot_be_sized_without_a_building_around_it() -> None:
    """Test that a context carrying no apartment count is refused, naming the missing fact.

    The vessel has no size of its own: its law reads ``number_of_apartments``, which the building
    configuration contributes. Resolving against a context without it has to fail loudly rather
    than leave a storage of unknown volume in the system.
    """
    with pytest.raises(ConfigSizingError, match="number_of_apartments"):
        simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(SizingContext())
