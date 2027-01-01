"""The vocabularies carry exactly the strings the catalogue and the home inventory spell.

Decision D-B made the measure catalogue's lowercase ``snake_case`` the wire format and the
*value* of every enum in :mod:`hisim.renovisor.vocabulary`. That is only worth anything while
the two stay identical, so these tests read the vendored ``measures.yaml`` and the resolved
inventory document ``homeinventory.resolved.yaml`` and compare them member for member. A catalogue
value added tomorrow is a failing test today, which is what "invent none" means in practice.
"""

from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.energy_system.loader import load_energy_system
from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.request import SemanticChecks
from hisim.renovisor.translate import BaseFiles
from hisim.renovisor.vocabulary import (
    FrameMaterial,
    HeatDistributionType,
    HeatGenerator,
    HotWaterSupply,
    ReportStatus,
    RetrofitStatus,
    RoofShape,
    SolarThermalSupplies,
    TabulaBuildingType,
    TemperatureControl,
    ThermalElement,
    VentilationType,
)
from hisim.loadtypes import HeatDistributionSystemType
from hisim.simulationparameters import SimulationParameters


def catalogue_values(measure_id: str, option_name: str) -> List[Any]:
    """Return the accepted values of one catalogue option, from the vendored file."""
    for measure in ContractFiles.measures()["measures"]:
        if measure["id"] != measure_id:
            continue
        for option in measure["options"] or []:
            if option["name"] == option_name:
                return list(option["values"])
    raise AssertionError(f"measures.yaml has no {measure_id}.{option_name}")


def inventory_properties(*path: str) -> Dict[str, Any]:
    """Return the ``properties`` of one object of the resolved inventory document, by its property path.

    Example: ``inventory_properties("building_config", "general")`` holds ``tabula_building_type``.
    """
    node: Dict[str, Any] = ContractFiles.resolved_inventory()["components"]["schemas"]["HomeInventoryFields"]
    for part in path:
        node = node["properties"][part]
    return dict(node["properties"])


def inventory_enum(*path: str) -> List[Any]:
    """Return the stated values of one enum leaf of the resolved inventory document, without null."""
    return [value for value in inventory_properties(*path[:-1])[path[-1]]["enum"] if value is not None]


#: Every vocabulary that mirrors one catalogue option, with the option it mirrors and the values of
#: it the request's house block has no word for since contract 12da9bb (route E): the measure
#: writes the house's own emitters for ``warm_air_heating`` and nothing for ``energy_management_system``
#: (``MeasureRegistry``). ``HotWaterSupply`` mirrors no option any more: ``hot_water_system`` names
#: a type of system, which ``MeasureRegistry.HOT_WATER_SUPPLY_BY_TYPE`` maps onto it.
FROM_CATALOGUE: Tuple[Tuple[Any, str, str, Tuple[str, ...]], ...] = (
    (HeatDistributionType, "heat_distribution_system", "type_of_system", ("warm_air_heating",)),
    (TemperatureControl, "temperature_control_system", "type_of_system", ("energy_management_system",)),
    (SolarThermalSupplies, "solar_thermal_system", "supplies", ()),
    (FrameMaterial, "windows", "frame_material", ()),
)


@pytest.mark.base
class TestTheCatalogueIsTheVocabulary:
    """Every enum value is a string the catalogue or the request schema spells."""

    @pytest.mark.parametrize("vocabulary, measure_id, option_name, unstated", FROM_CATALOGUE)
    def test_a_vocabulary_equals_its_catalogue_option(
        self, vocabulary: Any, measure_id: str, option_name: str, unstated: Tuple[str, ...]
    ) -> None:
        """The enum's values are the option's values the house block can state, in the option's own order."""
        expected = [value for value in catalogue_values(measure_id, option_name) if value not in unstated]
        assert [member.value for member in vocabulary] == expected

    def test_the_heat_generators_are_the_catalogue_but_the_stood_in_and_the_refused(self) -> None:
        """Sixteen of the eighteen values; the two the catalogue added with contract 12da9bb are stood in for or refused."""
        catalogue = catalogue_values("heating_system", "type_of_system")
        handled = set(MeasureRegistry.GENERATOR_STAND_INS) | set(SemanticChecks.UNSUPPORTED_GENERATORS)
        assert [member.value for member in HeatGenerator] == [value for value in catalogue if value not in handled]
        assert set(MeasureRegistry.GENERATOR_STAND_INS.values()) <= {member.value for member in HeatGenerator}

    def test_the_ventilation_types_are_the_catalogue_plus_natural(self) -> None:
        """Only an existing system can be naturally ventilated, so no measure installs it.

        The two types of contract 12da9bb the house block has no word for are not written by the measure.
        """
        catalogue = catalogue_values("ventilation_system", "type_of_system")
        unstated = {"intermittent_extract_ventilation", "passive_stack_ventilation"}
        assert set(member.value for member in VentilationType) == set(catalogue) - unstated | {"natural"}

    def test_every_hot_water_type_with_a_supply_names_a_catalogue_value_and_a_supply(self) -> None:
        """The bridge from route E's hot-water types to the house block's supply names only real words."""
        catalogue = set(catalogue_values("hot_water_system", "type_of_system"))
        assert set(MeasureRegistry.HOT_WATER_SUPPLY_BY_TYPE) <= catalogue
        assert set(MeasureRegistry.HOT_WATER_SUPPLY_BY_TYPE.values()) == set(HotWaterSupply)

    @pytest.mark.parametrize(
        "vocabulary, path",
        [
            (TabulaBuildingType, ("building_config", "general", "tabula_building_type")),
            (RetrofitStatus, ("building_config", "general", "retrofit_status")),
            (RoofShape, ("building_config", "envelope_details", "roof", "shape")),
        ],
    )
    def test_a_vocabulary_equals_its_inventory_enum(self, vocabulary: Any, path: Any) -> None:
        """The enum's values are the resolved inventory document's, in its own order, null aside."""
        assert [member.value for member in vocabulary] == inventory_enum(*path)


@pytest.mark.base
class TestTheMappingsThatAreEnumDefinitions:
    """The one place a request value becomes a HiSim member is the member itself."""

    def test_every_heat_distribution_value_names_a_hisim_member(self) -> None:
        """§3.7 of the contract, held as a property rather than as a lookup table."""
        assert HeatDistributionType.SURFACE_HEATING.hisim_member is HeatDistributionSystemType.FLOORHEATING
        assert (
            HeatDistributionType.LOW_TEMPERATURE_RADIATOR.hisim_member
            is HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR
        )
        assert HeatDistributionType.CONVENTIONAL_RADIATOR.hisim_member is HeatDistributionSystemType.RADIATOR

    def test_every_member_name_is_hisims_own_spelling(self) -> None:
        """Decision D-B: the catalogue's case on the wire, HiSim's case in the code."""
        for vocabulary in (HeatGenerator, HeatDistributionType, HotWaterSupply, VentilationType):
            for member in vocabulary:
                assert member.name == member.name.upper()

    def test_the_five_elements_are_the_envelope_blocks_own_names(self) -> None:
        """An element is its own block of ``envelope_details``, so nothing has to translate between the two."""
        envelope = inventory_properties("building_config", "envelope_details")
        assert {element.value for element in ThermalElement} <= set(envelope)


@pytest.mark.base
class TestTheDesignSupplyClassOfAGenerator:
    """``HeatGenerator.design_supply_class`` agrees with the class each generator's twin publishes (spec §4.8.4).

    The translator states the emitters' design point before the run from the catalogue's generator; the run's
    heat-distribution controller resolves it from the sizing fact ``generator_design_supply_class`` of the twin's
    generator. Detect, not prevent: a generator whose twin publishes another class fails here.
    """

    REPOSITORY = Path(__file__).resolve().parents[2]

    @pytest.mark.parametrize("generator", list(HeatGenerator), ids=lambda member: member.value)
    def test_it_is_the_class_the_twins_controller_resolves(self, generator: HeatGenerator) -> None:
        """Realize the generator's recorded twin and read the class its heat-distribution controller sized."""
        model = load_energy_system(self.REPOSITORY / BaseFiles.DIRECTORY / BaseFiles.select(generator, False))
        configs = {name: config for name, _, config in RealizedTwin.of(model, simulation_parameters=SimulationParameters.one_day_only(year=2021)).components}
        controller = configs.get("HeatDistributionController")

        if controller is None:
            with pytest.raises(ValueError, match="no water circuit"):
                generator.design_supply_class()
            return
        assert generator.design_supply_class() is controller.emitter_design_supply_class

    @pytest.mark.parametrize(
        "generator, expected",
        [
            (HeatGenerator.AIR_SOURCE_HEAT_PUMP, lt.DesignSupplyClass.LOW_TEMPERATURE),
            (HeatGenerator.GROUND_SOURCE_HEAT_PUMP, lt.DesignSupplyClass.LOW_TEMPERATURE),
            (HeatGenerator.HYBRID_HEAT_PUMP, lt.DesignSupplyClass.LOW_TEMPERATURE),
            (HeatGenerator.BIOMASS_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.PELLET_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.WOODCHIP_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.DISTRICT_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.HVO_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.HYDROGEN_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.CONVENTIONAL_GAS_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.CONVENTIONAL_OIL_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.CONVENTIONAL_LPG_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.CONDENSING_GAS_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.CONDENSING_OIL_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
            (HeatGenerator.CONDENSING_LPG_HEATING, lt.DesignSupplyClass.CONVENTIONAL),
        ],
        ids=lambda value: value.value if isinstance(value, HeatGenerator) else value.name,
    )
    def test_a_heat_pump_is_low_temperature_and_every_other_water_circuit_conventional(
        self, generator: HeatGenerator, expected: lt.DesignSupplyClass
    ) -> None:
        """The two columns of D11, generator by generator: the three heat pumps against the boilers and district heating."""
        assert generator.design_supply_class() is expected

    def test_only_direct_electric_heating_has_no_water_circuit(self) -> None:
        """Direct electric heating heats the room air, so it is the one generator without a design-supply class."""
        assert HeatGenerator.without_water_circuit() == (HeatGenerator.ELECTRIC_HEATING,)
        with pytest.raises(ValueError, match="electric_heating has no water circuit"):
            HeatGenerator.ELECTRIC_HEATING.design_supply_class()


@pytest.mark.base
class TestReportStatus:
    """The four statuses, and the order the capability document aggregates them in."""

    def test_the_worst_of_several_statuses_is_the_one_that_kept_least_of_the_request(self) -> None:
        """``used`` < ``defaulted`` < ``approximated`` < ``not_implemented_yet``."""
        assert ReportStatus.worst_of(ReportStatus.USED, ReportStatus.DEFAULTED) is ReportStatus.DEFAULTED
        assert (
            ReportStatus.worst_of(ReportStatus.DEFAULTED, ReportStatus.APPROXIMATED)
            is ReportStatus.APPROXIMATED
        )
        assert (
            ReportStatus.worst_of(ReportStatus.APPROXIMATED, ReportStatus.NOT_IMPLEMENTED_YET)
            is ReportStatus.NOT_IMPLEMENTED_YET
        )
        assert ReportStatus.worst_of(ReportStatus.USED) is ReportStatus.USED

    def test_the_worst_of_nothing_is_a_question_with_no_answer(self) -> None:
        """There is no neutral status, so an empty aggregation is a bug rather than ``used``."""
        with pytest.raises(ValueError):
            ReportStatus.worst_of()
