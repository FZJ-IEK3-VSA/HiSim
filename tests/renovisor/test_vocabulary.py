"""The vocabularies carry exactly the strings the catalogue and the home inventory spell.

Decision D-B made the measure catalogue's lowercase ``snake_case`` the wire format and the
*value* of every enum in :mod:`hisim.renovisor.vocabulary`. That is only worth anything while
the two stay identical, so these tests read the vendored ``measures.yaml`` and the resolved
inventory document ``homeinventory.resolved.yaml`` and compare them member for member. A catalogue
value added tomorrow is a failing test today, which is what "invent none" means in practice.
"""

from typing import Any, Dict, List, Optional, Tuple

import pytest

from hisim.components.heat_distribution_system import HeatDistributionSystemType
from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.request import SemanticChecks
from hisim.renovisor.vocabulary import (
    FrameMaterial,
    HeatDistributionType,
    HeatGenerator,
    HotWaterSupply,
    ReportStatus,
    RetrofitStatus,
    RoofShape,
    ShadingSystem,
    SolarThermalSupplies,
    TabulaBuildingType,
    TemperatureControl,
    ThermalElement,
    VentilationType,
)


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
    (ShadingSystem, "window_shading", "type_of_system", ()),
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

    @pytest.mark.parametrize(
        "emitter, flow_in_celsius, mismatch",
        [
            (HeatDistributionType.SURFACE_HEATING, 30.0, None),
            (HeatDistributionType.SURFACE_HEATING, 45.5, "45.5 °C lies outside the 30-45 °C usual for surface_heating emitters; it is used as stated"),
            (HeatDistributionType.LOW_TEMPERATURE_RADIATOR, 55.0, None),
            (HeatDistributionType.LOW_TEMPERATURE_RADIATOR, 34.0, "34 °C lies outside the 35-55 °C usual for low_temperature_radiator emitters; it is used as stated"),
            (HeatDistributionType.CONVENTIONAL_RADIATOR, 75.0, None),
            (HeatDistributionType.CONVENTIONAL_RADIATOR, 45.0, "45 °C lies outside the 55-75 °C usual for conventional_radiator emitters; it is used as stated"),
        ],
    )
    def test_a_design_flow_temperature_outside_the_types_range_is_named(
        self, emitter: HeatDistributionType, flow_in_celsius: float, mismatch: Optional[str]
    ) -> None:
        """Both ends of each range are usual; a value beyond either is named, not refused."""
        assert emitter.design_flow_temperature_mismatch(flow_in_celsius) == mismatch

    def test_every_emitter_type_has_an_ordered_range(self) -> None:
        """The lowest usual design flow temperature lies below the highest, for every type."""
        for emitter in HeatDistributionType:
            lowest, highest = emitter.usual_design_flow_temperatures_in_celsius()
            assert lowest < highest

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
