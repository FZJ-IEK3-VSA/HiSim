"""The different energy systems RenoVisor's composer can put together, for the tests that look at every one of them."""

from pathlib import Path
from types import MappingProxyType
from typing import ClassVar, Dict, Mapping, Tuple

from hisim.renovisor.composer import GeneratorBlueprint, GeneratorBlueprints
from hisim.renovisor.vocabulary import HeatGenerator


class ComposedHouses:
    """The houses by heat generator and solar collector; generators that share a blueprint are one house."""

    #: Where the committed files of energy_systems/ live.
    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"

    #: The committed file of a house, from which its golden references are computed.
    COMMITTED: ClassVar[Mapping[Tuple[HeatGenerator, bool], str]] = MappingProxyType(
        {
            (HeatGenerator.CONDENSING_GAS_HEATING, False): "household_gas_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.CONDENSING_GAS_HEATING, True): "household_gas_solar_thermal_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.CONVENTIONAL_OIL_HEATING, False): "household_oil_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.PELLET_HEATING, False): "household_pellets_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.WOODCHIP_HEATING, False): "household_wood_chips_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.HYDROGEN_HEATING, False): "household_hydrogen_boiler_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.AIR_SOURCE_HEAT_PUMP, False): "household_heatpump_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.AIR_SOURCE_HEAT_PUMP, True): "household_heatpump_solar_thermal_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.ELECTRIC_HEATING, False): "household_electric_heating_building_sizer.composed.energy_system.yaml",
            (HeatGenerator.DISTRICT_HEATING, False): "household_district_heating_building_sizer.composed.energy_system.yaml",
        }
    )

    @staticmethod
    def every_house() -> Tuple[Tuple[HeatGenerator, bool], ...]:
        """Return one generator per blueprint, without and, where it can have one, with a solar collector.

        Example: a condensing and a conventional gas boiler start from the same house, so one of the two is listed.
        """
        one_of_each: Dict[GeneratorBlueprint, HeatGenerator] = {}
        for generator, blueprint in GeneratorBlueprints.BY_GENERATOR.items():
            one_of_each.setdefault(blueprint, generator)
        return tuple(
            (generator, with_solar_thermal)
            for blueprint, generator in one_of_each.items()
            for with_solar_thermal in ((False, True) if blueprint.supports_solar_thermal else (False,))
        )
