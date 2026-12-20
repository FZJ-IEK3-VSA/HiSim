"""T-CTX: what the translator tells the lifecycle cost engine about the dwelling.

The economic context is half of the money's inputs and none of it comes from the simulation: what
stood in the cellar, how old it is, which measure replaces what, how many square metres a layer
covers, what it cost and who is applying. Each of those is asserted here on the vendored mockup,
because a wrong entry does not fail a run — it produces a plausible number for a different
building.

The builder is driven directly rather than through a run: it reads a validated request, an applied
package and the ``Building`` config the translator wrote, all three of which a test can produce in
milliseconds, and nothing else.
"""

import copy
import dataclasses
import json
import os
import types
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

from hisim.economics import bridge
from hisim.economics.bridge import CostlessPart
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.adapter import FactsExtractors
from hisim.economics.facts import ComponentCostFacts, ExistingAssetRegister, InstallationYearOrigin
from hisim.economics.serialization import (
    asset_from_json,
    asset_to_json,
    subsidy_context_from_json,
    subsidy_context_to_json,
)
from hisim.economics.timeline import CostCategory
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units
from hisim.simulationparameters import SimulationParameters
from hisim.renovisor.apply import MeasureRegistry, apply
from hisim.renovisor.constants import AnywayShareByPlacement, Placement
from hisim.renovisor.contract import ContractFiles
from hisim.economics.subsidies import (
    ApplicantActor,
    ApplicantProfile,
    DwellingType,
    EligibilityStatus,
    MeasureForSubsidy,
    SchemeAssessment,
    SubsidyCatalog,
    SubsidyContext,
    SubsidyPackageContext,
    assess_schemes,
)
from hisim.renovisor.economics import (
    DeviceAssets,
    DwellingTypes,
    EconomicContextBuilder,
    EconomicsStageRecords,
    EnvelopeAssets,
    GeneratorAssets,
    MeasureSubjects,
    RealizedTwin,
    TwinEquipment,
    UnknownAge,
)
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.layers import ElementAreas, EnvelopeLayers, SimulatedEnvelope
from hisim.renovisor.request import House, Material, Request, RequestError, SemanticChecks
from hisim.renovisor.simulation import EconomicSetup, SubsidyCatalogue
from hisim.renovisor.vocabulary import HeatGenerator, TabulaBuildingType, ThermalElement
from hisim.renovisor.translate import BaseFiles, Targets, Translator
from hisim.renovisor.whitelist import TranslatorError, Whitelist

# No module-level mark: every class carries ``base`` itself, except the one test that translates
# the whole catalogue, which is ``extendedbase`` (a test carries exactly one of the shard marks,
# and a module-level mark cannot be taken back for one test).


def _mockup() -> Dict[str, Any]:
    """The vendored mockup request, as a fresh document."""
    return copy.deepcopy(ContractFiles.request_mockup())


#: The TABULA archetype and the design temperature the mockup translates to. They are not free
#: choices here: the builder computes the existing generator's size from the building's design
#: heat load, so a configuration without them cannot be priced at all, and these are the values
#: ``tests/renovisor/test_translate.py`` pins the translated mockup to. The mockup's 1975 house
#: lands on its exact band since the Building guards zero envelope areas (hisim-component-physics-4g9.1); before,
#: the unusable-row workaround substituted band 06 here.
MOCKUP_BUILDING_CODE = "IE.N.SFH.05.Gen.ReEx.001.001"
MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS = -3.0


def _building(**overrides: Any) -> Dict[str, Any]:
    """A ``Building`` configuration as the translator writes one, with its archetype.

    Args:
        overrides: Extra or replacement config fields, e.g. one element's area.

    Returns:
        The mapping ``translate._building_config`` would produce: the ``for_tabula_code``
        constructor arguments merged with the component's own config block.
    """
    config: Dict[str, Any] = {
        "building_code": MOCKUP_BUILDING_CODE,
        "absolute_conditioned_floor_area_in_m2": 140.0,
        "number_of_apartments": 1,
    }
    config.update(overrides)
    return config


def _built(document: Dict[str, Any], building_config: Optional[Dict[str, Any]] = None) -> Any:
    """Run the builder over one request document.

    Args:
        document: The request, which is validated here exactly as a run validates it.
        building_config: The ``Building`` config the translator would have written; the mockup's
            own archetype, conditioned floor area and one facade area when omitted, which is
            enough to size the facade measure and to leave the other elements unsized.

    Returns:
        The :class:`~hisim.renovisor.economics.EconomicContextResult`.
    """
    request = Request.parse(document)
    applied = apply(request, request.measures, Whitelist.load())
    config = building_config if building_config is not None else _building(facade_area_in_m2=173.0)
    return EconomicContextBuilder(
        request,
        applied,
        config,
        heating_reference_temperature_in_celsius=MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS,
    ).build()


def _builder(document: Dict[str, Any], with_cost_block: bool = False) -> EconomicContextBuilder:
    """The builder over one request, optionally with a ``cost`` block on the facade measure.

    The builder is returned unbuilt, so a test can ask one of its readers directly.

    Args:
        document: The request.
        with_cost_block: Whether to replace the ``external_insulation`` measure's price band with
            one of 100 to 200 euro per square metre.

    Returns:
        The builder.
    """
    if with_cost_block:
        for measure in document["package"]["measures"]:
            if measure.get("id") == "external_insulation":
                measure["cost"] = {"min_in_euro_per_m2": 100.0, "max_in_euro_per_m2": 200.0, "source": "materials.yaml measure_costs IE, a test / a band"}
    request = Request.parse(document)
    applied = apply(request, request.measures, Whitelist.load())
    return EconomicContextBuilder(
        request,
        applied,
        _building(facade_area_in_m2=173.0),
        heating_reference_temperature_in_celsius=MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS,
    )


@pytest.mark.base
class TestTheRegister:
    """What was already in the building, how old it is, and what supersedes it."""

    def test_the_gas_boiler_is_in_the_register_with_its_carrier(self) -> None:
        """The mockup's dwelling heats with conventional gas, which is what the register says.

        The carrier is not decoration: the subsidy conditions of a heat-pump grant ask whether the
        building has a functioning *fossil* heating system, and this entry is the only thing that
        can answer them.
        """
        register = _built(_mockup()).context.existing_assets
        assert isinstance(register, ExistingAssetRegister)
        boiler = register.find(ComponentType.GAS_HEATER)
        assert boiler is not None
        assert boiler.energy_carrier is EnergyCarrier.NATURAL_GAS
        assert boiler.is_functional is True

    def test_the_boilers_age_is_the_year_the_request_states(self) -> None:
        """The mockup dates its boiler, so the register says that year, not the building's."""
        document = _mockup()
        register = _built(document).context.existing_assets
        boiler = register.find(ComponentType.GAS_HEATER)
        assert boiler.installation_year == document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"]

    def test_an_undated_device_is_at_mid_life(self) -> None:
        """Owner decision 2026-09-26: the price basis year less half the service life.

        The expected year is typed in, from the shipped IE data, so a change to the rule or to the
        data it reads fails here rather than moving both sides of the comparison at once; the
        mapping report says why the year is what it is.
        """
        document = _mockup()
        del document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"]
        built = _built(document)
        boiler = built.context.existing_assets.find(ComponentType.GAS_HEATER)

        # IE's price basis year is 2026 and a gas boiler lives 18 years: 2026 - round(18 / 2) = 2017.
        assert boiler.installation_year == 2017
        lines = {path: (value, note) for path, value, note in built.approximations}
        assert lines["home_inventory.already_performed_measures.heating_system.installation_year"][0] == boiler.installation_year
        assert "mid-life" in lines["home_inventory.already_performed_measures.heating_system.installation_year"][1]
        assert all(path != "home_inventory.already_performed_measures.heating_system.installation_year" for path, _value, _note in built.defaults)

    def test_an_undated_array_is_at_its_own_mid_life(self) -> None:
        """The devices of ``DeviceAssets`` follow the same rule, with their own service life."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["photovoltaic_system"] = {"faces": [{"power_in_watt": 4000}]}
        built = _built(document)
        array = built.context.existing_assets.find(ComponentType.PV)
        # An IE array lives 25 years: 2026 - round(25 / 2) = 2026 - 12 = 2014 (half to even).
        assert array.installation_year == 2014
        lines = {path: (value, note) for path, value, note in built.approximations}
        assert lines["home_inventory.already_performed_measures.photovoltaic_system.faces[].installation_year"][0] == 2014
        assert "25-year service life" in lines["home_inventory.already_performed_measures.photovoltaic_system.faces[].installation_year"][1]

    def test_a_mid_life_year_is_never_before_the_house_was_built(self) -> None:
        """A device of a house built last year is as old as the house, not older."""
        document = _mockup()
        del document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"]
        document["home_inventory"]["building_config"]["general"]["construction_year"] = 2024
        boiler = _built(document).context.existing_assets.find(ComponentType.GAS_HEATER)
        assert boiler.installation_year == 2024

    def test_a_class_the_database_does_not_price_is_at_the_fallback_mid_life_and_says_so(self) -> None:
        """AT has no ELECTRIC_HEATER entry: 20 years, the engine's fallback, named in the note."""
        year, note = UnknownAge.installation_year(ComponentType.ELECTRIC_HEATER, "AT", 1975)
        # AT's price basis year is 2025: 2025 - round(20 / 2) = 2015.
        assert year == 2015
        assert "20 years, the engine's fallback: the cost database has no entry for ELECTRIC_HEATER" in note

    def test_a_priced_class_reads_its_service_life_from_the_database(self) -> None:
        """An IE gas boiler: 18 years, from the data rather than the fallback."""
        assert UnknownAge.service_life(ComponentType.GAS_HEATER, 2026, "IE") == (18.0, False)

    def test_a_class_priced_only_from_a_later_year_is_an_error(self) -> None:
        """A country that has data but no entry valid yet is a fault of the data, not a fallback."""
        from hisim.economics.catalog_entries import CostDataError

        with pytest.raises(CostDataError, match="valid at 1990"):
            UnknownAge.service_life(ComponentType.GAS_HEATER, 1990, "IE")

    def test_a_country_without_device_data_is_at_the_fallback_mid_life_and_says_so(self) -> None:
        """NL has no ``devices_NL.json``: every class takes the fallback, and the note names the country.

        The price basis year is the engine's for such a country, the simulation year, since
        ``effective_price_basis_year`` has no earliest covered year to move to.
        """
        assert UnknownAge.service_life(ComponentType.GAS_HEATER, 2019, "NL") == (20.0, True)
        assert UnknownAge.price_basis_year("NL") == 2019
        year, note = UnknownAge.installation_year(ComponentType.GAS_HEATER, "NL", 1975)
        # 2019 - round(20 / 2) = 2009.
        assert year == 2009
        assert "20 years, the engine's fallback: the cost database has no device data for NL" in note
        assert "the simulation year, as the engine takes it for a country without device data" in note

    def test_a_dutch_request_translates_and_its_register_says_why_it_is_dated_as_it_is(self) -> None:
        """A regression of #832: an NL request failed to translate on the missing cost data."""
        document = _mockup()
        document["home_inventory"]["location"]["country_code"] = "NL"
        del document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"]
        translated = _translated(document)

        register = translated.economic_context.existing_assets
        fabric = {EnvelopeAssets.of_element(element) for element in ThermalElement}
        devices = [asset for asset in register.assets if asset.asset_class not in fabric]
        assert devices and all(asset.installation_year == 2009 for asset in devices)
        paths = ("economic_context.existing_assets.", "home_inventory.already_performed_measures.heating_system.installation_year")
        dated = [line for line in translated.report.lines() if line.path.startswith(paths)]
        assert dated and all("the cost database has no device data for NL" in (line.note or "") for line in dated)

    def test_an_undated_envelope_element_is_at_mid_life(self) -> None:
        """hisim-ryw1: like an undated device, half its service life left, reported approximated.

        Until 2026-09-27 it took the construction year, which put all of an old house's fabric in
        year 1 of the reference once the reference renews it.
        """
        document = _mockup()
        built = _built(document)
        facade = built.context.existing_assets.find(ComponentType.WALL_EXTERNAL_INSULATION)
        year, note = UnknownAge.installation_year(
            ComponentType.WALL_EXTERNAL_INSULATION, "IE", document["home_inventory"]["building_config"]["general"]["construction_year"]
        )
        assert facade.installation_year == year > document["home_inventory"]["building_config"]["general"]["construction_year"]
        assert facade.installation_year_origin is InstallationYearOrigin.MID_LIFE_DEFAULT
        assert ("home_inventory.building_config.envelope_details.facade.installation_year", year, note) in built.approximations
        assert "home_inventory.building_config.envelope_details.facade.installation_year" not in [path for path, _value, _note in built.defaults]

    def test_a_stated_installation_year_wins_over_the_mid_life_default(self) -> None:
        """E-spec §7's additive field: read when present, defaulted to the mid-life year.

        Asked of the reader directly, so a block the mockup does not date is covered too.
        """
        builder = _builder(_mockup())
        facade = ComponentType.WALL_EXTERNAL_INSULATION
        # pylint: disable=protected-access
        assert builder._installation_year("building.facade", facade, block={"installation_year": 2008}) == 2008
        assert builder._installation_year("building.facade", facade, block={}) == (
            UnknownAge.installation_year(facade, "IE", _mockup()["home_inventory"]["building_config"]["general"]["construction_year"])[0]
        )

    def test_an_integral_float_year_is_the_same_year(self) -> None:
        """The request refuses ``2008.0`` since contract a2dc2f4; the reader of the years still takes it as the year it is."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"] = 2008.0
        with pytest.raises(RequestError):
            Request.parse(document)

        leaves = {path: value for path, value, _note in EconomicContextBuilder.stated_leaves(document)}
        assert leaves["home_inventory.already_performed_measures.heating_system.installation_year"] == 2008
        assert isinstance(leaves["home_inventory.already_performed_measures.heating_system.installation_year"], int)

    @pytest.mark.parametrize("value", [2008.5, True, "2008", None])
    def test_a_value_that_is_no_year_states_none(self, value: Any) -> None:
        """A fraction, a boolean or a string is not a year, whatever Python thinks of ``True``."""
        # pylint: disable=protected-access
        assert EconomicContextBuilder._stated_year({"installation_year": value}) is None

    def test_the_heating_measure_declares_what_replaces_the_boiler(self) -> None:
        """Without it the engine would keep the boiler and install the heat pump beside it."""
        register = _built(_mockup()).context.existing_assets
        boiler = register.find(ComponentType.GAS_HEATER)
        assert ComponentType.HEAT_PUMP in boiler.replaced_by_asset_classes

    def test_the_five_envelope_elements_are_registered_where_an_area_is_known(self) -> None:
        """An element with no area anywhere is not in the register rather than in it at a guess."""
        config = _building(**{f"{element.value}_area_in_m2": 100.0 for element in ThermalElement})
        register = _built(_mockup(), config).context.existing_assets
        classes = {asset.asset_class for asset in register.assets}
        for element in ThermalElement:
            assert EnvelopeAssets.of_element(element) in classes

    def test_an_insulated_element_carries_the_anyway_share_of_its_placement(self) -> None:
        """First-time external insulation is credited with the render-and-scaffolding share only."""
        register = _built(_mockup()).context.existing_assets
        facade = register.find(EnvelopeAssets.of_element(ThermalElement.FACADE))
        assert facade is not None
        assert facade.anyway_share == AnywayShareByPlacement.EXTERNAL_FIRST_TIME
        assert facade.size_unit is Units.SQUARE_METER

    def test_a_device_the_request_does_not_carry_is_not_in_the_register(self) -> None:
        """The mockup's dwelling has no array, which is a different statement from one of unknown size."""
        register = _built(_mockup()).context.existing_assets
        assert register.find(ComponentType.PV) is None

    def test_an_existing_photovoltaic_array_is_in_the_register_and_is_replaced(self) -> None:
        """A device that is there must not be bought again, and the measure that renews it says so."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["photovoltaic_system"] = {"faces": [{"power_in_watt": 4000}]}
        document["package"]["measures"] = [{"id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 6000}]}}]
        register = _built(document).context.existing_assets
        array = register.find(ComponentType.PV)
        assert array is not None
        assert array.replaced_by_asset_classes == [ComponentType.PV]


@pytest.mark.base
class TestTheEnvelopeCostSubjects:
    """One cost subject per envelope measure, priced from the request or flagged unpriced."""

    def test_every_envelope_measure_becomes_a_cost_subject(self) -> None:
        """A measure the plan carries out has to appear in the economics, priced or not."""
        built = _built(_mockup())
        subjects = {facts.subject for facts in built.context.extra_cost_facts}
        assert "external_insulation" in subjects

    def test_a_measure_without_a_cost_block_is_unpriced_rather_than_free(self) -> None:
        """Step 10 §1: the document says what it does not know instead of hiding the measure."""
        document = _mockup()
        del document["package"]["measures"][2]["cost"]
        built = _built(document)
        assert "external_insulation" in built.unpriced_subjects
        facts = {entry.subject: entry.facts for entry in built.context.extra_cost_facts}
        assert facts["external_insulation"].investment_cost_override_in_euro.best_estimate == 0.0

    def test_a_cost_block_on_the_measure_prices_the_subject_per_square_metre(self) -> None:
        """The frontend copies the price out of the contract; the translator reads no catalogue."""
        builder = _builder(_mockup(), with_cost_block=True)
        # pylint: disable=protected-access
        assert builder._measure_price("external_insulation") == (100.0, 200.0)
        assert builder._measure_price("windows") is None

    def test_the_request_cost_block_prices_the_envelope_subject(self) -> None:
        """The mockup's facade band times the facade's area is the subject's investment."""
        document = _mockup()
        band = next(measure for measure in document["package"]["measures"] if measure["id"] == "external_insulation")["cost"]
        built = _builder(document).build()

        assert "external_insulation" not in built.unpriced_subjects
        facts = {entry.subject: entry.facts for entry in built.context.extra_cost_facts}
        investment = facts["external_insulation"].investment_cost_override_in_euro
        assert investment is not None
        assert investment.best_estimate > 0.0
        assert investment.minimum == pytest.approx(band["min_in_euro_per_m2"] * 173.0)
        assert investment.maximum == pytest.approx(band["max_in_euro_per_m2"] * 173.0)

    def test_only_envelope_measures_are_priced_from_the_request(self) -> None:
        """A block on any other measure is reported unread, not priced (not_implemented_yet.yaml)."""
        assert set(EconomicContextBuilder.PRICED_FROM_REQUEST) == set(MeasureRegistry.INSULATION) | set(
            EnvelopeAssets.UNIT_REPLACEMENTS
        )
        document = _mockup()
        for measure in document["package"]["measures"]:
            measure.setdefault("cost", {"min_in_euro_per_m2": 1, "max_in_euro_per_m2": 2, "source": "materials.yaml measure_costs IE, a test / a band"})

        read = {path: flag for path, _block, flag in EconomicContextBuilder.cost_blocks(document)}

        assert read == {
            f"package.measures[{index}].cost": measure["id"] == "external_insulation"
            for index, measure in enumerate(document["package"]["measures"])
        }

    def test_the_subject_is_sized_in_square_metres_of_its_element(self) -> None:
        """A price per square metre without a square metre is a wrong answer, not a smaller one."""
        built = _built(_mockup(), _building(facade_area_in_m2=173.0))
        facts = {entry.subject: entry.facts for entry in built.context.extra_cost_facts}
        assert facts["external_insulation"].size == 173.0
        assert facts["external_insulation"].size_unit is Units.SQUARE_METER

    @pytest.mark.parametrize(
        "measure_id, material, element_area, asset_class",
        [
            ("internal_thermal_plaster_insulation", "lime_cork_clay_based_insulating_plaster", "facade_area_in_m2",
             ComponentType.WALL_INTERNAL_INSULATION),
            ("room_in_roof_insulation", "eps_rigid_board", "roof_area_in_m2", ComponentType.ROOF_INSULATION_BETWEEN_JOISTS),
        ],
    )
    def test_the_new_insulation_measures_are_priced_from_their_band_over_their_element(
        self, measure_id: str, material: str, element_area: str, asset_class: ComponentType
    ) -> None:
        """Step 4g: the thermal plaster and the room in the roof are layer measures, priced as the others are.

        The mockup's facade measure is swapped for the new one with the same band: its subject is the
        measure id, its asset class the one its build-up position names (the room in the roof the
        nearest the cost database has), and its investment the band times the element's area.
        """
        document = _mockup()
        entry = next(measure for measure in document["package"]["measures"] if measure["id"] == "external_insulation")
        band = entry["cost"]
        entry.update(id=measure_id, options={"material": material})

        built = _built(document, _building(**{element_area: 90.0}))

        assert measure_id not in built.unpriced_subjects
        facts = {entry.subject: entry.facts for entry in built.context.extra_cost_facts}
        assert facts[measure_id].asset_class is asset_class
        assert facts[measure_id].size == 90.0
        investment = facts[measure_id].investment_cost_override_in_euro
        assert investment is not None
        assert (investment.minimum, investment.maximum) == pytest.approx(
            (band["min_in_euro_per_m2"] * 90.0, band["max_in_euro_per_m2"] * 90.0)
        )


def _without_element_areas(document: Dict[str, Any]) -> Dict[str, Any]:
    """The request with every envelope element's area removed and a priced floor insulation added, both of XPS board.

    calculation-request §3.4 allows the absent area: the Building then keeps the TABULA row's area
    scaled to the conditioned floor area.
    """
    for block in document["home_inventory"]["building_config"]["envelope_details"].values():
        block.pop("area_in_m2", None)
    facade = next(measure for measure in document["package"]["measures"] if measure["id"] == "external_insulation")
    facade["options"]["material"] = "xps_rigid_board"  # a board materials.yaml lists for the floor as well
    document["package"]["measures"].append(
        {
            "id": "solid_ground_floor_insulation",
            "options": copy.deepcopy(facade["options"]),
            "cost": {"min_in_euro_per_m2": 30, "max_in_euro_per_m2": 50, "source": "materials.yaml measure_costs IE, a test / a band"},
        }
    )
    return document


def _building_areas(translated: Any) -> Any:
    """The ``BuildingInformation`` of the translated twin's realized ``Building``, as the run builds it."""
    from hisim.components.building import BuildingInformation  # pylint: disable=import-outside-toplevel

    return BuildingInformation(_realized(translated.model, "Building"))


@pytest.mark.base
class TestTheEnvelopeSubjectsAreSizedAsTheBuildingSimulates:
    """renovisorissues #61: a priced envelope measure is priced whether or not its area is stated."""

    def test_an_unstated_area_prices_the_subject_with_the_buildings_own_area(self) -> None:
        """Facade and floor carry a band and no area: both are priced over the Building's areas."""
        translated = _translated(_without_element_areas(_mockup()))
        context = translated.economic_context
        facts = {entry.subject: entry.facts for entry in context.extra_cost_facts}
        building = _building_areas(translated)

        for measure_id, area, band in (
            ("external_insulation", building.facade_area_in_m2, (50.0, 70.0)),
            ("solid_ground_floor_insulation", building.floor_area_in_m2, (30.0, 50.0)),
        ):
            assert measure_id not in translated.report.unpriced_subjects()
            assert area > 0.0
            assert facts[measure_id].size == pytest.approx(area)
            investment = facts[measure_id].investment_cost_override_in_euro
            assert investment.minimum == pytest.approx(band[0] * area)
            assert investment.maximum == pytest.approx(band[1] * area)
            assert "TABULA row's area scaled" in facts[measure_id].override_source

    def test_a_stated_area_prices_the_subject_with_that_area(self) -> None:
        """The mockup states its facade's 140 m²; that area, and not the archetype's, is priced."""
        translated = _translated(_mockup())
        facts = {entry.subject: entry.facts for entry in translated.economic_context.extra_cost_facts}
        facade = facts["external_insulation"]

        assert facade.size == 140.0
        assert facade.investment_cost_override_in_euro.minimum == pytest.approx(50.0 * 140.0)
        assert "home_inventory.building_config.envelope_details.facade.area_in_m2" in facade.override_source
        assert "as the request states it" in facade.override_source

    def test_a_measure_without_a_band_stays_unpriced_with_its_area_unstated(self) -> None:
        """No price is still no price: the area does not invent one (#60's path, unchanged)."""
        document = _without_element_areas(_mockup())
        del next(measure for measure in document["package"]["measures"] if measure["id"] == "external_insulation")["cost"]
        built = _built(document, _building())
        facts = {entry.subject: entry.facts for entry in built.context.extra_cost_facts}

        assert "external_insulation" in built.unpriced_subjects
        assert facts["external_insulation"].investment_cost_override_in_euro.best_estimate == 0.0
        assert facts["external_insulation"].override_source == EconomicContextBuilder.UNPRICED_NOTE
        assert "solid_ground_floor_insulation" not in built.unpriced_subjects

    def test_the_embodied_carbon_uses_the_buildings_own_area_too(self) -> None:
        """hisim-2pw8: result.json's layers resolve their areas with the same rule, so the figure exists.

        The realized ``Building`` config is what ``realized.energy_system.yaml`` records: every field,
        the unstated areas ``None``.
        """
        document = _without_element_areas(_mockup())
        translated = _translated(document)
        realized = _realized(translated.model, "Building")
        record = {entry.name: getattr(realized, entry.name) for entry in dataclasses.fields(realized)}
        assert record["facade_area_in_m2"] is None and record["floor_area_in_m2"] is None
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())

        areas = ElementAreas.resolve(record, House.from_dict(applied.house))
        layers = EnvelopeLayers.of(applied.layers, areas)
        building = _building_areas(translated)

        assert not layers.unresolved()
        assert areas.area_of(ThermalElement.FACADE) == pytest.approx(building.facade_area_in_m2)
        assert areas.area_of(ThermalElement.FLOOR) == pytest.approx(building.floor_area_in_m2)
        assert "TABULA row" in areas.source_of(ThermalElement.FACADE)
        footprint = Material.of(document["package"]["measures"][2]["options"]["material"]).co2_footprint_a1_a3_c3_c4_kg_m2
        assert layers.total_embodied_co2_in_kg() == pytest.approx(
            footprint * (building.facade_area_in_m2 + building.floor_area_in_m2)
        )

    def test_a_zero_area_element_leaves_its_layer_without_an_area(self, monkeypatch) -> None:
        """A Building area of zero is still no area: the layer is unresolved and the figure missing."""
        document = _without_element_areas(_mockup())
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())
        building = types.SimpleNamespace(
            **{SimulatedEnvelope.config_field(element): 100.0 for element in ThermalElement}
        )
        building.floor_area_in_m2 = 0.0
        monkeypatch.setattr(SimulatedEnvelope, "information", lambda self: building)

        areas = ElementAreas.resolve(_building(), House.from_dict(applied.house))
        layers = EnvelopeLayers.of(applied.layers, areas)

        assert areas.area_of(ThermalElement.FACADE) == 100.0
        assert areas.area_of(ThermalElement.FLOOR) is None
        assert [layer.measure_id for layer in layers.unresolved()] == ["solid_ground_floor_insulation"]
        assert layers.total_embodied_co2_in_kg() is None

    @pytest.mark.parametrize("priced", [True, False], ids=["priced", "unpriced"])
    def test_a_measure_over_an_element_of_no_area_fails_the_translation(self, priced: bool) -> None:
        """hisim-nrg3: a measure on an element the house does not have is refused, priced or not.

        The floor insulation acts on a floor whose area is neither stated nor in the Building (zero).
        Without its cost block it used to be booked over a surrogate 1 m²; now both fail alike.
        """
        document = _without_element_areas(_mockup())
        if not priced:
            del next(
                measure for measure in document["package"]["measures"] if measure["id"] == "solid_ground_floor_insulation"
            )["cost"]
        request = Request.parse(document)
        builder = EconomicContextBuilder(
            request,
            apply(request, request.measures, Whitelist.load()),
            _building(),
            heating_reference_temperature_in_celsius=MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS,
        )
        builder._envelope.information().floor_area_in_m2 = 0.0  # pylint: disable=protected-access

        with pytest.raises(TranslatorError) as raised:
            builder.build()
        assert raised.value.message == EconomicContextBuilder.ELEMENT_AREA_MESSAGE.format(
            measure_id="solid_ground_floor_insulation", element=ThermalElement.FLOOR.value
        )
        assert "the house has none of it" in raised.value.message


@pytest.mark.base
class TestTheMappingReportHalf:
    """The two maps the staged evaluator reads back out of ``mapping_report.json``."""

    def test_every_envelope_subject_names_its_measure(self) -> None:
        """``economics_result.json`` stamps ``measure_id`` on ``by_subject`` from this map."""
        built = _built(_mockup())
        assert built.subjects["external_insulation"] == "external_insulation"

    def test_a_simulated_device_names_the_measure_that_installed_it(self) -> None:
        """The engine names the cost subject; only the translator knows which measure put it there."""
        built = _built(_mockup())
        assert built.subjects.get("PVSystem") == "photovoltaic_system"

    def test_the_defaults_carry_the_value_they_applied(self) -> None:
        """A default without its value is a sentence nobody can check (the report's own rule)."""
        built = _built(_mockup())
        for path, value, note in built.defaults:
            assert path and note
            assert value is not None

    def test_the_living_area_is_the_conditioned_floor_area(self) -> None:
        """The contract has no living area (calculation-request.md §5): the cost lines scale with the floor area, with no line of their own."""
        built = _built(_mockup())

        assert built.context.living_area_in_m2 == 140.0
        assert all("living_area" not in path for path, _value, _note in built.defaults)

    def test_the_stated_leaves_carry_the_dated_boiler_and_the_applicant_the_mockup_states(self) -> None:
        """Covered before the fail-loud stage: the mockup's dated boiler and its main_residence answer."""
        leaves = EconomicContextBuilder.stated_leaves(_mockup())

        assert leaves == [
            (
                "home_inventory.already_performed_measures.heating_system.installation_year",
                _mockup()["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"],
                EconomicContextBuilder.INSTALLATION_YEAR_USED_NOTE,
            ),
            ("applicant.main_residence", True, EconomicContextBuilder.APPLICANT_USED_NOTE),
        ]

    def test_a_stated_installation_year_on_a_device_and_an_element_is_picked_up(self) -> None:
        """Every block the schema lets carry a year reaches the translator's early accounting."""
        document = _mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["facade"]["installation_year"] = 1995
        document["home_inventory"]["already_performed_measures"]["photovoltaic_system"] = {"faces": [{"power_in_watt": 4000, "installation_year": 2015}]}

        paths = [path for path, _value, _note in EconomicContextBuilder.stated_leaves(document)]

        assert paths == [
            "home_inventory.already_performed_measures.heating_system.installation_year",
            "home_inventory.already_performed_measures.photovoltaic_system.faces[0].installation_year",
            "home_inventory.building_config.envelope_details.facade.installation_year",
            "applicant.main_residence",
        ]


@pytest.mark.base
class TestTheEnvelopeInstallationYears:
    """hisim-glv7, hisim-ryw1: an element's stated year counts wherever the element has a row.

    The engine reads a register row's age for the asset a measure replaces (the sunk cost and the
    anyway-cost credit) and for a kept asset a cost subject matches; since hisim-ryw1 a kept
    envelope element is a subject of its own (``envelope_<element>``), whose renewal is scheduled
    from that year. So the year is read exactly when the element has a row, and the builder says
    so otherwise.
    """

    #: A valid window replacement, as the catalogue requires its options.
    WINDOW_REPLACEMENT: Dict[str, Any] = {
        "id": "windows",
        "options": {"glazing_panes": 3, "frame_material": "wood", "low_emissivity_coating": True},
    }

    @staticmethod
    def _unread(built: Any) -> Dict[str, Any]:
        """The builder's unread leaves, path -> (value, sentence)."""
        return {path: (value, note) for path, value, note in built.unread}

    def test_a_year_on_an_insulated_element_is_read(self) -> None:
        """The mockup insulates its facade, whose row carries the stated year and is replaced."""
        document = _mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["facade"]["installation_year"] = 1995
        built = _built(document)

        facade = built.context.existing_assets.find(EnvelopeAssets.of_element(ThermalElement.FACADE))
        assert facade is not None and facade.replaced_by_asset_classes
        assert facade.installation_year == 1995
        assert "home_inventory.building_config.envelope_details.facade.installation_year" not in self._unread(built)

    def test_a_year_on_a_kept_element_dates_its_renewal(self) -> None:
        """Without the facade measure the row keeps the year, and the facade's own subject reads it.

        Before hisim-ryw1 this year was read by nothing (``ENVELOPE_YEAR_KEPT_NOTE``, retired):
        the kept facade had no subject. Now it is ``envelope_facade``, renewed from that year.
        """
        document = _mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["facade"]["installation_year"] = 1995
        document["package"]["measures"] = [m for m in document["package"]["measures"] if m["id"] != "external_insulation"]
        built = _built(document)

        facade = built.context.existing_assets.find(EnvelopeAssets.of_element(ThermalElement.FACADE))
        assert facade is not None and not facade.replaced_by_asset_classes
        assert facade.installation_year == 1995
        assert "envelope_facade" in {facts.subject for facts in built.context.extra_cost_facts}
        assert "home_inventory.building_config.envelope_details.facade.installation_year" not in self._unread(built)

    def test_a_year_on_an_element_without_a_stated_area_dates_its_tabula_sized_row(self) -> None:
        """The mockup's window states no area, so its row carries the Building's own, and the year."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["windows"]["installation_year"] = 1990
        document["package"]["measures"].append(self.WINDOW_REPLACEMENT)
        built = _built(document)

        window = built.context.existing_assets.find(EnvelopeAssets.of_element(ThermalElement.WINDOW))
        assert window is not None and window.size > 0.0
        assert window.installation_year == 1990
        assert "home_inventory.already_performed_measures.windows.installation_year" not in self._unread(built)

    def test_a_year_on_an_element_without_an_area_lands_nowhere(self) -> None:
        """An element whose Building area is zero has no row, so the year has nothing to date."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["windows"]["installation_year"] = 1990
        request = Request.parse(document)
        builder = EconomicContextBuilder(
            request,
            apply(request, request.measures, Whitelist.load()),
            _building(facade_area_in_m2=173.0),
            heating_reference_temperature_in_celsius=MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS,
        )
        # A TABULA row without windows, as some rows are (hisim-component-physics-4g9.1).
        builder._envelope.information().window_area_in_m2 = 0.0  # pylint: disable=protected-access
        built = builder.build()

        register = built.context.existing_assets
        assert register is not None
        assert register.find(EnvelopeAssets.of_element(ThermalElement.WINDOW)) is None
        assert self._unread(built)["home_inventory.already_performed_measures.windows.installation_year"] == (
            1990,
            EconomicContextBuilder.ENVELOPE_YEAR_UNREGISTERED_NOTE,
        )

    def test_a_year_on_a_replaced_element_with_an_area_is_read(self) -> None:
        """A window replacement over a window with an area replaces the row that carries the year."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["windows"]["installation_year"] = 1990
        document["package"]["measures"].append(self.WINDOW_REPLACEMENT)
        built = _built(document, _building(facade_area_in_m2=173.0, window_area_in_m2=29.0))

        window = built.context.existing_assets.find(EnvelopeAssets.of_element(ThermalElement.WINDOW))
        assert window is not None and window.replaced_by_asset_classes
        assert window.installation_year == 1990
        assert "home_inventory.already_performed_measures.windows.installation_year" not in self._unread(built)

    def test_an_unstated_year_is_never_unread(self) -> None:
        """An omitted year is no request leaf, so there is nothing to call used or unread."""
        document = _mockup()
        document["package"]["measures"] = []
        assert not _built(document).unread


@pytest.mark.base
class TestTheSubsidyContext:
    """Who is applying, and what stays unanswered rather than false."""

    def test_the_building_half_comes_from_the_request(self) -> None:
        """Construction year and floor area are facts the request already states."""
        document = _mockup()
        context = _built(document).context.subsidy_context
        assert context.building.construction_year == document["home_inventory"]["building_config"]["general"]["construction_year"]
        assert context.building.heated_floor_area_in_m2 == 140.0

    def test_an_unanswered_applicant_field_stays_none(self) -> None:
        """§5.7: a question nobody answered is undetermined, never a denial."""
        context = _built(_mockup()).context.subsidy_context
        assert context.applicant.taxable_household_income_in_euro is None
        assert context.applicant.household_size is None

    def test_the_three_irish_applicant_answers_stay_none_when_the_block_leaves_them_out(self) -> None:
        """The mockup's block states only main_residence, so nothing else may be inferred."""
        context = _built(_mockup()).context.subsidy_context
        assert context.applicant.receives_means_tested_benefit is None
        assert context.applicant.first_time_buyer is None
        assert context.applicant.managed_full_retrofit is None

    def test_an_applicant_block_is_read_when_the_request_carries_one(self) -> None:
        """Step 11 §3.2/§3.3: read when present, never guessed, never defaulted to false."""
        document = _mockup()
        document["applicant"] = {
            "main_residence": True,
            "receives_means_tested_benefit": True,
            "first_time_buyer": False,
            "managed_full_retrofit": True,
        }
        context = _built(document).context.subsidy_context

        assert context is not None
        assert context.applicant.receives_means_tested_benefit is True
        assert context.applicant.first_time_buyer is False
        assert context.applicant.managed_full_retrofit is True

    @pytest.mark.parametrize(
        "role, actor",
        [
            ("owner_occupier", ApplicantActor.OWNER_OCCUPIER),
            ("landlord", ApplicantActor.LANDLORD),
            ("tenant", ApplicantActor.TENANT),
            ("condominium_association", ApplicantActor.CONDOMINIUM_ASSOCIATION),
        ],
    )
    def test_the_applicant_role_becomes_the_profiles_actor(self, role: str, actor: ApplicantActor) -> None:
        """hisim-renovisor-translator-epc.14: a landlord applies to landlord programmes, not to owner-occupier ones."""
        document = _mockup()
        document["applicant"] = {"role": role, "main_residence": True}
        context = _built(document).context.subsidy_context

        assert context.applicant.actor is actor

    @pytest.mark.parametrize("main_residence", [True, False])
    def test_main_residence_is_read_from_the_request_and_not_from_the_profiles_default(
        self, main_residence: bool
    ) -> None:
        """hisim-snt9: the schema requires the answer, so a 'no' reaches the eligibility conditions as a 'no'."""
        document = _mockup()
        document["applicant"] = {"main_residence": main_residence}
        context = _built(document).context.subsidy_context

        assert context.applicant.main_residence is main_residence

    def test_every_role_of_the_schema_is_one_of_the_four_above(self) -> None:
        """A fifth role in the shared schema has to be given an actor here, not a KeyError at run time."""
        roles = ContractFiles.request_schema()["$defs"]["applicant"]["properties"][
            EconomicContextBuilder.APPLICANT_ROLE_KEY
        ]["enum"]

        assert sorted(roles) == sorted(["owner_occupier", "landlord", "tenant", "condominium_association"])
        assert {ApplicantActor(role.upper()) for role in roles} == set(ApplicantActor)

    def test_the_reader_copies_exactly_the_schemas_applicant_fields(self) -> None:
        """Every property of the block besides the role reaches the profile, and nothing else is read."""
        properties = ContractFiles.request_schema()["$defs"]["applicant"]["properties"]

        assert set(EconomicContextBuilder.APPLICANT_FIELDS) == set(properties) - {
            EconomicContextBuilder.APPLICANT_ROLE_KEY
        }
        for name in EconomicContextBuilder.APPLICANT_FIELDS:
            assert hasattr(ApplicantProfile(), name), name

    def test_every_stated_applicant_leaf_is_an_economics_leaf(self) -> None:
        """The translator records these before its fail-loud stage, which now walks the block too."""
        document = _mockup()
        document["applicant"] = {"role": "tenant", "household_size": 3, "main_residence": False}

        leaves = {path: value for path, value, _note in EconomicContextBuilder.stated_leaves(document)}

        assert {path: value for path, value in leaves.items() if path.startswith("applicant.")} == {
            "applicant.role": "tenant",
            "applicant.household_size": 3,
            "applicant.main_residence": False,
        }

    def test_an_applicant_block_without_a_role_keeps_the_default_actor(self) -> None:
        """The profile's own assertion stands: the archetype is an owner-occupied dwelling."""
        document = _mockup()
        document["applicant"] = {"household_size": 4, "main_residence": True}
        context = _built(document).context.subsidy_context

        assert context.applicant.actor is ApplicantActor.OWNER_OCCUPIER
        assert context.applicant.household_size == 4

    def test_an_omitted_role_is_a_defaulted_line_and_no_other_omitted_key_is(self) -> None:
        """hisim-p6uq: the schema defaults the role; every other omitted key stays a question."""
        built = _built(_mockup())
        applicant = [(path, value, note) for path, value, note in built.defaults if path.startswith("applicant.")]

        assert applicant == [
            ("applicant.role", "owner_occupier", EconomicContextBuilder.APPLICANT_ROLE_DEFAULTED_NOTE)
        ]
        assert ApplicantActor(applicant[0][1].upper()) is built.context.subsidy_context.applicant.actor

    def test_a_stated_role_is_no_default(self) -> None:
        """A stated role is the translator's early used line, never a default beside it."""
        document = _mockup()
        document["applicant"] = {"role": "owner_occupier", "main_residence": True}
        built = _built(document)

        assert all(not path.startswith("applicant.") for path, _value, _note in built.defaults)

    def test_the_dwelling_type_comes_from_the_building_type(self) -> None:
        """The mockup is a detached house, which is the band nearly every SEAI grant pays most for."""
        context = _built(_mockup()).context.subsidy_context
        assert context.building.dwelling_type is DwellingType.DETACHED

    @pytest.mark.parametrize(
        "typology, expected",
        [
            (TabulaBuildingType.SFH, DwellingType.DETACHED),
            (TabulaBuildingType.TH, None),
            (TabulaBuildingType.MFH, DwellingType.APARTMENT),
            (TabulaBuildingType.AB, DwellingType.APARTMENT),
            (None, None),
        ],
    )
    def test_every_typology_maps_to_its_band(self, typology: Optional[TabulaBuildingType], expected: Optional[DwellingType]) -> None:
        """A terraced house and an unstated typology give ``None``, which the engine reads as a question rather than a denial."""
        assert DwellingTypes.of(typology) is expected

    def test_a_terraced_house_leaves_the_band_unanswered(self) -> None:
        """Mid- and end-of-terrace pay differently and the inventory cannot tell them apart, so nothing guesses."""
        document = _mockup()
        document["home_inventory"]["building_config"]["general"]["tabula_building_type"] = TabulaBuildingType.TH.value
        built = _built(document)

        assert built.context.subsidy_context.building.dwelling_type is None


#: The starting generators the existing-heating cases run over: what each one is in the register
#: and in the subsidy context, and whether Ireland's two heat-pump schemes that ask about it pay.
STARTING_GENERATORS = [
    (HeatGenerator.CONVENTIONAL_OIL_HEATING, ComponentType.OIL_HEATER, EnergyCarrier.HEATING_OIL, True),
    (HeatGenerator.CONVENTIONAL_GAS_HEATING, ComponentType.GAS_HEATER, EnergyCarrier.NATURAL_GAS, True),
    (HeatGenerator.AIR_SOURCE_HEAT_PUMP, ComponentType.HEAT_PUMP, EnergyCarrier.ELECTRICITY, False),
]

#: Ireland's heat-pump schemes that condition on the heating being replaced (renovisorissues #50).
EXISTING_HEATING_SCHEMES = ("IE_SEAI_HEAT_PUMP_CENTRAL_HEATING_HOUSE", "IE_SEAI_RENEWABLE_HEAT_BONUS")


def _with_generator(generator: HeatGenerator) -> Dict[str, Any]:
    """The mockup, heated by ``generator`` before its package installs an air-source heat pump."""
    document = _mockup()
    document["home_inventory"]["already_performed_measures"]["heating_system"]["type_of_system"] = generator.value
    return document


def _heat_pump_assessments(context: SubsidyContext) -> Dict[str, SchemeAssessment]:
    """Ireland's verdicts on the mockup's heat pump and its low-temperature radiators, by scheme.

    The two measures are the candidates the two schemes of :data:`EXISTING_HEATING_SCHEMES` apply
    to: the renewable heat bonus to a replacing heat pump, the central-heating grant to the heat
    distribution system installed beside it. The costs are round numbers, since only the
    eligibility half of the assessment is under test.

    The evaluator states what the evaluation installs (``package.*``) and the central-heating
    grant needs the heat pump among it; this assessment runs outside an evaluation, so the package
    is stated here as the evaluator would state it for the two measures.
    """
    catalog = SubsidyCatalog.load("IE")
    context = dataclasses.replace(
        context,
        package=SubsidyPackageContext(
            installed_asset_classes=tuple(
                sorted(
                    (
                        ComponentType.HEAT_PUMP.value,
                        ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR.value,
                    )
                )
            )
        ),
    )
    measures = [
        (ComponentType.HEAT_PUMP, Units.KILOWATT, "REPLACE"),
        (ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR, Units.SQUARE_METER, "INSTALL"),
    ]
    assessments: Dict[str, SchemeAssessment] = {}
    for asset_class, size_unit, kind in measures:
        measure = MeasureForSubsidy(
            subject=asset_class.value,
            facts=ComponentCostFacts(asset_class=asset_class, size=10.0, size_unit=size_unit),
            measure_kind=kind,
            cost_by_category={CostCategory.INVESTMENT: UncertainValue.exact(10000.0)},
        )
        for assessment in assess_schemes(catalog, measure, context, year=2026):
            assessments[assessment.scheme.id] = assessment
    return assessments


@pytest.mark.base
class TestTheExistingHeating:
    """The generator the package replaces answers the subsidy questions about it (renovisorissues #50).

    The request states what heats the house in ``home_inventory.already_performed_measures.heating_system.type_of_system``; the register
    already knew it, and the subsidy context now carries the same entry, so the heat-pump grants
    that ask what is being replaced no longer come back undetermined.
    """

    @pytest.mark.parametrize("generator, asset_class, carrier, _pays", STARTING_GENERATORS)
    def test_the_context_carries_the_original_generator(
        self, generator: HeatGenerator, asset_class: ComponentType, carrier: EnergyCarrier, _pays: bool
    ) -> None:
        """The heating the house has before the package, not the heat pump the package installs."""
        context = _built(_with_generator(generator)).context
        existing = context.subsidy_context.building.existing_heating

        assert existing is not None
        assert existing.asset_class is asset_class
        assert existing.energy_carrier is carrier
        assert existing.replaced_by_asset_classes == [ComponentType.HEAT_PUMP]

    def test_it_is_the_registers_own_entry_built_once(self) -> None:
        """One entry, so one approximation line for its size rather than two that could disagree."""
        built = _built(_with_generator(HeatGenerator.CONVENTIONAL_OIL_HEATING))
        existing = built.context.subsidy_context.building.existing_heating

        assert existing is built.context.existing_assets.find(ComponentType.OIL_HEATER)
        paths = [path for path, _value, _note in built.approximations]
        assert paths.count(EconomicContextBuilder.GENERATOR_SIZE_PATH) == 1

    def test_it_survives_the_economic_inputs_round_trip(self) -> None:
        """The staged evaluator reads the context back out of ``economic_inputs.json``."""
        context = _built(_with_generator(HeatGenerator.CONVENTIONAL_OIL_HEATING)).context.subsidy_context

        reloaded = subsidy_context_from_json(json.loads(json.dumps(subsidy_context_to_json(context))))

        assert reloaded.building.existing_heating is not None
        assert reloaded.building.existing_heating == context.building.existing_heating

    @pytest.mark.parametrize("generator, _asset_class, _carrier, pays", STARTING_GENERATORS)
    def test_the_irish_heat_pump_schemes_no_longer_ask_about_it(
        self, generator: HeatGenerator, _asset_class: ComponentType, _carrier: EnergyCarrier, pays: bool
    ) -> None:
        """A fossil boiler makes both schemes eligible, a heat pump rules both out; neither is a question."""
        context = _built(_with_generator(generator)).context.subsidy_context
        assessments = _heat_pump_assessments(context)

        expected = EligibilityStatus.ELIGIBLE if pays else EligibilityStatus.INELIGIBLE
        for scheme_id in EXISTING_HEATING_SCHEMES:
            assert assessments[scheme_id].status is expected, scheme_id
        asked = {name for assessment in assessments.values() for name in assessment.missing_fields}
        assert not {name for name in asked if name.startswith("building.existing_heating.")}


@pytest.mark.base
class TestTheTechnicalAttributes:
    """What a subsidy condition may ask about a subject that its asset class does not say."""

    def test_an_envelope_subject_carries_the_placement_of_its_layer(self) -> None:
        """Ireland's cavity and dry-lining grants share an asset class and differ only in this."""
        attributes = _built(_mockup()).context.technical_attributes_by_subject
        assert attributes["external_insulation"]["placement"] == "external_wall_external"

    def test_an_envelope_subject_carries_its_achieved_u_value(self) -> None:
        """Unchanged by step 11: the U-value the run simulates with, not an assumed one."""
        attributes = _built(
            _mockup(),
            _building(facade_area_in_m2=173.0, facade_u_value_in_watt_per_m2_per_kelvin=0.19),
        ).context.technical_attributes_by_subject
        assert attributes["external_insulation"][
            EconomicContextBuilder.U_VALUE_ATTRIBUTE
        ] == pytest.approx(0.19)

    def test_a_house_without_pv_publishes_no_peak_power(self) -> None:
        """No array states no kilowatt-peak: a condition on array size stays undetermined rather than denied on a zero."""
        document = _mockup()
        document["package"]["measures"] = [measure for measure in document["package"]["measures"] if measure["id"] != "photovoltaic_system"]
        attributes = _built(document).context.technical_attributes_by_subject
        assert EconomicContextBuilder.PHOTOVOLTAIC_COMPONENT not in attributes

    def test_the_mockups_planned_pv_publishes_its_peak_power(self) -> None:
        """The mockup's PV record states 12 030 W since contract a2dc2f4, so its peak power is known before the run."""
        attributes = _built(_mockup()).context.technical_attributes_by_subject
        assert attributes[EconomicContextBuilder.PHOTOVOLTAIC_COMPONENT] == {EconomicContextBuilder.PEAK_POWER_ATTRIBUTE: pytest.approx(12.03)}

    def test_a_pinned_array_publishes_its_peak_power_in_kilowatt_peak(self) -> None:
        """The attribute a condition on array size could read; no shipped scheme reads it.

        Ireland's solar PV grant is tiered on the cost facts' own size since hisim-economics-engine-cyc.3, not on
        this attribute; it stays published as information for condition authors.
        """
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["photovoltaic_system"] = {"faces": [{"power_in_watt": 3500}]}
        document["package"]["measures"] = [
            measure for measure in document["package"]["measures"] if measure["id"] != "photovoltaic_system"
        ]
        attributes = _built(document).context.technical_attributes_by_subject
        assert attributes[EconomicContextBuilder.PHOTOVOLTAIC_COMPONENT] == {
            EconomicContextBuilder.PEAK_POWER_ATTRIBUTE: pytest.approx(3.5)
        }

    def test_a_stated_scop_pair_is_published_for_no_subject(self) -> None:
        """The rated SCOP rates the pump in the house, and no grant is for it (renovisorissues #8).

        A subsidy is only decided for a pump the plan buys, whose SCOP nobody states, so the pair
        is physics only and a scheme keyed on SCOP stays undetermined.
        """
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["heating_system"]["type_of_system"] = "air_source_heat_pump"
        document["home_inventory"]["already_performed_measures"]["heating_system"]["scop_en14825_w35"] = 4.6
        document["home_inventory"]["already_performed_measures"]["heating_system"]["scop_en14825_w55"] = 3.4
        # One envelope measure is kept, so the attributes below have a subject to be empty of SCOP.
        document["package"]["measures"] = [measure for measure in document["package"]["measures"] if measure["id"] == "external_insulation"]
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())
        attributes = EconomicContextBuilder(
            request,
            applied,
            _building(),
            generator_component="MoreAdvancedHeatPumpHPLib",
            heating_reference_temperature_in_celsius=MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS,
        ).build().context.technical_attributes_by_subject
        leaves = EconomicContextBuilder.stated_leaves(document)

        assert attributes["external_insulation"] and leaves
        assert all("scop" not in key for entry in attributes.values() for key in entry)
        assert all("scop" not in path for path, _value, _note in leaves)


@pytest.mark.base
class TestTheCatalogueTheRunIsPointedAt:
    """Step 11 §3.12: a country whose catalogue ships is evaluated against it, not at NONE.

    The wiring is one line of :mod:`hisim.renovisor.simulation`, but it decides whether a whole
    run books grants or publishes "this country has no catalogue", so it gets a test of its own
    that needs no simulation. The path has to be absolute as well as right: the catalogue loader
    refuses a relative path that could name two different directories.
    """

    def test_ireland_now_has_a_shipped_catalogue(self) -> None:
        """``IE.json`` exists, so an Irish run evaluates the SEAI schemes."""
        assert SubsidyCatalogue.path_for("IE") is not None

    def test_a_country_without_one_still_gets_none(self) -> None:
        """The other branch is what keeps a country with no catalogue from being priced wrongly."""
        assert SubsidyCatalogue.path_for("ZZ") is None

    def test_the_parameters_name_the_shipped_directory_absolutely(self) -> None:
        """``resolve_base_path`` refuses an ambiguous relative path, so this one is absolute."""
        parameters = SimulationParameters.one_day_only(year=2019, seconds_per_timestep=900)
        catalogue = EconomicSetup.attach(parameters, "IE")

        assert catalogue is not None
        economic = parameters.economic_parameters
        assert economic is not None
        configured = economic.subsidy_catalog_path
        assert configured is not None
        assert os.path.isabs(configured)
        assert SubsidyCatalog.load("IE", configured).schemes

    def test_a_country_without_a_catalogue_names_no_path(self) -> None:
        """Naming a catalogue that does not exist is a hard error, so none is named."""
        parameters = SimulationParameters.one_day_only(year=2019, seconds_per_timestep=900)

        assert EconomicSetup.attach(parameters, "ZZ") is None
        economic = parameters.economic_parameters
        assert economic is not None
        assert economic.subsidy_catalog_path is None


@pytest.mark.base
class TestTheTables:
    """The two naming tables, which are the translation and not a calculation."""

    def test_every_generator_of_the_vocabulary_has_an_asset_class(self) -> None:
        """A generator with no row would fail a request rather than a test, so it is a test.

        A generator the request validation refuses (solid fuel, renovisorissues #76) has no row, so
        that nothing prices it as something it is not.
        """
        for generator in HeatGenerator:
            if generator in SemanticChecks.UNSUPPORTED_GENERATORS:
                assert generator not in GeneratorAssets.BY_GENERATOR
                continue
            asset_class, carrier = GeneratorAssets.of(generator)
            assert isinstance(asset_class, ComponentType)
            assert carrier is not None

    def test_every_generator_is_refused_or_has_a_twin_and_an_asset_class(self) -> None:
        """One of two, never both: refused by the request validation, or in both per-generator tables.

        The twin table and the asset table name the same generators, so a generator added to one
        and forgotten in the other fails here and not in a production request.
        """
        twins, assets = set(BaseFiles.BY_GENERATOR), set(GeneratorAssets.BY_GENERATOR)

        assert twins == assets == set(HeatGenerator)
        assert not set(SemanticChecks.UNSUPPORTED_GENERATORS) & {member.value for member in HeatGenerator}

    def test_a_generator_a_table_lacks_is_a_named_translator_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Not a bare ``KeyError``: the message names the generator and says the table lacks its row."""
        generator = HeatGenerator.CONVENTIONAL_GAS_HEATING
        for table in (BaseFiles, GeneratorAssets):
            monkeypatch.setattr(table, "BY_GENERATOR", {key: value for key, value in table.BY_GENERATOR.items() if key is not generator})
        for lookup in (GeneratorAssets.of, lambda member: BaseFiles.select(member, with_solar_thermal=False)):
            with pytest.raises(TranslatorError) as caught:
                lookup(generator)
            assert f"'{generator.value}'" in caught.value.message
            assert "the table lacks a row" in caught.value.message

    def test_every_thermal_element_has_an_asset_class(self) -> None:
        """The register has an entry per element, so each needs a class the database knows."""
        for element in ThermalElement:
            assert isinstance(EnvelopeAssets.of_element(element), ComponentType)

    def test_every_placement_of_the_vocabulary_has_an_asset_class(self) -> None:
        """The three tables keyed by a build-up position cover the same ten placements.

        ``apply`` decides where a measure's layer goes, ``AnywayShareByPlacement`` says what share
        of it the building would have paid anyway and ``EnvelopeAssets`` says which cost-database
        row prices it. A placement in one table and missing from another used to fall back --
        silently, and to a different default in each -- so the three are pinned to
        :class:`~hisim.renovisor.constants.Placement` here instead.
        """
        assert set(EnvelopeAssets.BY_PLACEMENT) == set(Placement.values())
        assert set(AnywayShareByPlacement.BY_PLACEMENT) == set(Placement.values())
        assert {spec.placement for spec in MeasureRegistry.INSULATION.values()} <= set(Placement.values())
        for placement in Placement.values():
            assert isinstance(EnvelopeAssets.of_placement(placement), ComponentType)

    def test_an_unlisted_placement_is_refused_rather_than_priced(self) -> None:
        """A build-up nobody listed is a translator bug, not a conservative guess.

        The table used to answer with the external-wall class -- the most expensive wall row --
        for any string it did not know, so a placement the catalogue added and nobody mapped was
        published as a plausible price for a different build-up, with nothing in the mapping
        report to say so. It is now the same kind of failure as an unmapped generator: exit 3.
        """
        with pytest.raises(TranslatorError, match="a placement nobody wrote down"):
            EnvelopeAssets.of_placement("a placement nobody wrote down")

    def test_the_device_table_spells_the_translators_own_identifiers(self) -> None:
        """The register's component and field names are the ones the energy-system file carries.

        ``translate`` imports ``economics`` and not the other way round, so the device table
        cannot read ``Targets`` and repeats the strings. The engine names a cost subject after the
        component name in the energy-system file, so a rename applied to ``Targets`` alone would
        leave the subjects map pointing at names the engine never produces -- which this pins.
        """
        by_component = {device.component: device for device in DeviceAssets.ALL}
        assert set(by_component) == {Targets.PV, Targets.BATTERY, Targets.SOLAR_THERMAL}
        assert by_component[Targets.PV].size_key == Targets.POWER_IN_WATT
        assert by_component[Targets.BATTERY].size_key == Targets.BATTERY_CAPACITY
        assert by_component[Targets.SOLAR_THERMAL].size_key == Targets.COLLECTOR_AREA

    def test_the_array_is_registered_in_kilowatts_not_in_watts(self) -> None:
        """``power_in_watt`` is watts and the cost database prices photovoltaics per kilowatt.

        The register used to store the request's watts under a kilowatt unit, so a 4 kWp array was
        priced as a 4 000 kW one -- a thousandfold error in the sunk cost and the anyway credit of
        every request with an existing array.
        """
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["photovoltaic_system"] = {"faces": [{"power_in_watt": 4000}]}
        register = _built(document).context.existing_assets
        array = next(asset for asset in register.assets if asset.asset_class is ComponentType.PV)

        assert array.size == pytest.approx(4.0)
        assert array.size_unit is Units.KILOWATT

    def test_the_existing_generator_is_sized_from_the_design_heat_load(self) -> None:
        """The boiler's register size is the building's heat load, and the report says so.

        It used to be a nominal one kilowatt, which priced a whole-house boiler at a fifteenth of
        its cost wherever a ``heating_system`` measure replaced it. The figure asserted here is
        not typed in: it is what the ``Building`` component itself computes for the translated
        archetype and the country's design temperature, which is the definition the mapping report
        publishes.
        """
        from hisim.components.building import BuildingConfig, BuildingInformation

        built = _built(_mockup(), _building())
        register = built.context.existing_assets
        boiler = next(
            asset for asset in register.assets if asset.asset_class is ComponentType.GAS_HEATER
        )
        config = BuildingConfig.for_tabula_code(
            name="Building",
            building_code=MOCKUP_BUILDING_CODE,
            number_of_apartments=1,
            absolute_conditioned_floor_area_in_m2=140.0,
        )
        config.heating_reference_temperature_in_celsius = MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS
        expected_in_kw = BuildingInformation(config).max_thermal_building_demand_in_watt / 1000.0

        assert boiler.size == pytest.approx(expected_in_kw)
        assert boiler.size > 1.0, "a whole house is not heated by one kilowatt"
        assert boiler.size_unit is Units.KILOWATT
        paths = {path: (value, note) for path, value, note in built.approximations}
        assert "house.heating.nominal_power_in_kw" in paths
        assert paths["house.heating.nominal_power_in_kw"][0] == pytest.approx(expected_in_kw)
        assert "design heat load" in paths["house.heating.nominal_power_in_kw"][1]

    def test_a_configuration_without_an_archetype_is_refused(self) -> None:
        """No archetype, no heat load, no generator size -- and no nominal value in its place."""
        with pytest.raises(TranslatorError, match="building_code"):
            _built(_mockup(), building_config={"facade_area_in_m2": 173.0})

    def test_a_configuration_without_a_design_temperature_is_refused(self) -> None:
        """The design temperature belongs to the weather, and the load cannot be had without it."""
        request = Request.parse(_mockup())
        applied = apply(request, request.measures, Whitelist.load())
        with pytest.raises(TranslatorError, match="heating_reference_temperature_in_celsius"):
            EconomicContextBuilder(request, applied, _building()).build()

    def test_an_unlisted_placement_still_gets_the_cautious_anyway_share(self) -> None:
        """The anyway share is the one table that keeps a default, and it is the cautious one.

        A share decides how much of a measure the building is *credited* for having to pay anyway,
        so the cautious answer is the small one: an unlisted build-up is credited the internal
        first-time share, which flatters the retrofit least. It is not a price and cannot name a
        wrong cost-database row, which is why this table defaults where the other two refuse.
        """
        assert AnywayShareByPlacement.of("a placement nobody wrote down") == (
            AnywayShareByPlacement.INTERNAL_FIRST_TIME
        )


#: Where the recorded twins the translator writes into live.
BASE_FILES = Path(__file__).resolve().parents[2] / "energy_systems"


def _translated(document: Dict[str, Any]) -> Any:
    """Translate one request the way a run does, twin and economic context included.

    The equipment rows of the register are sized from the twin of the unrenovated house, which only
    exists once the translator has written it, so these tests go through the translator rather
    than through the builder alone.

    Returns:
        The :class:`~hisim.renovisor.translate.TranslatedSystem`.
    """
    whitelist = Whitelist.load()
    request = Request.parse(document)
    applied = apply(request, request.measures, whitelist)
    return Translator(BASE_FILES, whitelist).translate(request, applied)


def _oil_house(*measure_ids: str) -> Dict[str, Any]:
    """The mockup as the #48 frontend case: an undated oil boiler and a subset of the package.

    Args:
        measure_ids: The mockup measures to keep, in catalogue order; none is the baseline.

    Returns:
        The request document.
    """
    document = _mockup()
    document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": "conventional_oil_heating"}
    document["package"]["measures"] = [measure for measure in document["package"]["measures"] if measure["id"] in measure_ids]
    return document


def _registered(translated: Any, asset_class: ComponentType) -> Any:
    """The one register entry of a class; two would make the class ambiguous to the engine."""
    register = translated.economic_context.existing_assets
    entries = [asset for asset in register.assets if asset.asset_class is asset_class]
    assert len(entries) == 1, (asset_class, entries)
    return entries[0]


def _realized(model: Any, component: str) -> Any:
    """The realized configuration of one component of a translated twin."""
    for name, _class_name, config in RealizedTwin.of(model).components:
        if name == component:
            return config
    raise KeyError(component)


@pytest.mark.base
class TestTheEquipmentTheHouseAlreadyHas:
    """renovisorissues #48 and hisim-fig7: the buffer, the cylinder, the emitters and the meters.

    Every twin carries them and the request describes none of them, so before they were in the
    register the do-nothing reference bought them in year 0, and the baseline was awarded the
    Irish central-heating grant for radiators it already had.
    """

    def test_the_baseline_registers_the_buffer_the_cylinder_the_emitters_and_the_meter(self) -> None:
        """Each at the size the house's own twin realizes, and none of them replaced."""
        translated = _translated(_oil_house())

        buffer = _registered(translated, ComponentType.SPACE_HEATING_STORAGE)
        cylinder = _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE)
        emitters = _registered(translated, ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR)
        meter = _registered(translated, ComponentType.ELECTRICITY_METER)

        # The oil twin sizes its boiler at 18,459.08 W (1.1 x the house's 16,781 W load at Ireland's -3 °C) and its
        # buffer at 20 l/kW of it: round(18.45908 * 20, 2) = 369.18 l.
        assert buffer.size == pytest.approx(369.18)
        assert buffer.size_unit is Units.LITER
        # The cylinder of a one-apartment twin is 250 l.
        assert cylinder.size == pytest.approx(250.0)
        # The emitters are sized by the mockup's 140 m2 of conditioned floor area.
        assert emitters.size == pytest.approx(140.0)
        assert emitters.size_unit is Units.SQUARE_METER
        assert meter.size == 1.0 and meter.size_unit is Units.ANY
        for asset in (buffer, cylinder, emitters, meter):
            assert asset.replaced_by_asset_classes == [], asset

    def test_the_oil_twins_buffer_is_twenty_litres_per_kilowatt_of_its_boiler(self) -> None:
        """The size is the twin's own law on the twin's own boiler, not a figure of this module."""
        translated = _translated(_oil_house())
        boiler = _realized(translated.model, "ConventionalOilBoiler")

        buffer = _registered(translated, ComponentType.SPACE_HEATING_STORAGE)
        # The design heat load of the mockup's IE.N.SFH.05 house at Ireland's -3 °C sizes the boiler at
        # 18,459.08 W.
        assert boiler.maximal_thermal_power_in_watt == pytest.approx(18459.08, abs=0.01)
        # 18.45908 kW * 20 l/kW, rounded to 0.01 l.
        assert buffer.size == pytest.approx(369.18)

    def test_the_vessels_and_the_emitters_share_the_heatings_stated_year(self) -> None:
        """Owner decision 2026-09-26: the heating's stated year dates the parts that go with it."""
        dated = _mockup()
        dated["package"]["measures"] = []
        translated = _translated(dated)
        stated = dated["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"]
        for asset_class in (
            ComponentType.SPACE_HEATING_STORAGE,
            ComponentType.DOMESTIC_HOT_WATER_STORAGE,
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR,
        ):
            assert _registered(translated, asset_class).installation_year == stated, asset_class

    def test_undated_equipment_is_at_the_mid_life_of_its_own_class(self) -> None:
        """No year stated: each part is half-way through its own service life (``UnknownAge``).

        The meters are never dated by the request, so they always are; the vessels and emitters
        are when the heating states no year. Each line of the mapping report says so.
        """
        translated = _translated(_oil_house())
        lines = {line["path"]: line for line in translated.report.to_json()["fields"]}
        # IE's price basis year is 2026; each year is 2026 - round(service life / 2), never before 1975.
        for component, asset_class, expected in (
            ("SimpleHotWaterStorage", ComponentType.SPACE_HEATING_STORAGE, 2016),  # 20 years: 2026 - 10
            ("DHWStorage", ComponentType.DOMESTIC_HOT_WATER_STORAGE, 2016),  # 20 years: 2026 - 10
            ("HeatDistributionSystem", ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR, 2011),  # 30: 2026 - 15
            ("ElectricityMeter", ComponentType.ELECTRICITY_METER, 2018),  # 16 years: 2026 - 8
        ):
            assert _registered(translated, asset_class).installation_year == expected, asset_class
            line = lines[f"economic_context.existing_assets.{component}"]
            assert line["value"]["installation_year"] == expected
            assert "mid-life" in line["note"], component

    def test_a_gas_house_has_its_gas_meter_and_an_electric_one_no_buffer_and_no_emitters(self) -> None:
        """The register holds what the house's twin carries, and nothing a twin does not."""
        gas = _mockup()
        gas["package"]["measures"] = []
        assert _registered(_translated(gas), ComponentType.GAS_METER).size == 1.0

        electric = _oil_house()
        electric["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": "electric_heating"}
        classes = {asset.asset_class for asset in _translated(electric).economic_context.existing_assets.assets}
        assert ComponentType.SPACE_HEATING_STORAGE not in classes
        assert ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR not in classes
        assert ComponentType.DOMESTIC_HOT_WATER_STORAGE in classes

    def test_a_heating_system_measure_replaces_the_buffer_like_for_like_and_keeps_the_rest(self) -> None:
        """The new vessel comes with the new heating; the cylinder, radiators and meter stay."""
        translated = _translated(_oil_house("heating_system", "photovoltaic_system"))

        assert _registered(translated, ComponentType.SPACE_HEATING_STORAGE).replaced_by_asset_classes == [
            ComponentType.SPACE_HEATING_STORAGE
        ]
        for kept in (
            ComponentType.DOMESTIC_HOT_WATER_STORAGE,
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR,
            ComponentType.ELECTRICITY_METER,
        ):
            assert _registered(translated, kept).replaced_by_asset_classes == [], kept

    def test_the_replaced_buffer_is_the_old_vessel_not_the_heat_pumps(self) -> None:
        """The register is sized from the oil twin: 20 l/kW, not the heat pump twin's 50 l/kW."""
        baseline = _translated(_oil_house())
        package = _translated(_oil_house("heating_system", "photovoltaic_system"))

        old = _registered(package, ComponentType.SPACE_HEATING_STORAGE)
        assert old.size == pytest.approx(_registered(baseline, ComponentType.SPACE_HEATING_STORAGE).size)
        new = _realized(package.model, "SimpleHotWaterStorage").volume_heating_water_storage_in_liter
        assert new > 2.0 * old.size, "the heat pump's vessel is the larger one"

    def test_the_buffer_subject_carries_the_heating_system_measure_and_the_kept_ones_none(self) -> None:
        """``measure_id`` null means a baseline subject (E-spec §3), so only the buffer is stamped."""
        subjects = _translated(_oil_house("heating_system", "photovoltaic_system")).report.to_json()["subjects"]

        assert subjects["SimpleHotWaterStorage"] == "heating_system"
        assert subjects["MoreAdvancedHeatPumpHPLib"] == "heating_system"
        for kept in ("DHWStorage", "HeatDistributionSystem", "ElectricityMeter"):
            assert subjects.get(kept) is None, kept

    def test_a_heating_installation_replaces_the_emitters_with_the_class_it_installs(self) -> None:
        """Radiators replaced by the emitter the run simulates, and stamped with the measure.

        The mockup asks for low-temperature radiators, which the translator writes as surface
        heating (``EmitterSubstitution``); the register says what the engine will price.
        """
        translated = _translated(_oil_house("heating_system", "heat_distribution_system"))

        emitters = _registered(translated, ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR)
        assert emitters.replaced_by_asset_classes == [ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING]
        assert translated.report.to_json()["subjects"]["HeatDistributionSystem"] == "heat_distribution_system"

    def test_a_hot_water_system_measure_replaces_the_cylinder(self) -> None:
        """A new hot-water supply is a new cylinder, like-for-like."""
        document = _oil_house()
        document["package"]["measures"] = [{"id": "hot_water_system", "options": {"type_of_system": "from_space_heating_cylinder"}}]
        translated = _translated(document)

        cylinder = _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE)
        assert cylinder.replaced_by_asset_classes == [ComponentType.DOMESTIC_HOT_WATER_STORAGE]
        assert _registered(translated, ComponentType.SPACE_HEATING_STORAGE).replaced_by_asset_classes == []
        assert translated.report.to_json()["subjects"]["DHWStorage"] == "hot_water_system"

    def test_a_part_the_package_removes_is_not_replaced_by_its_own_class(self) -> None:
        """Electric heating has no buffer: the old one is removed, not replaced by a buffer.

        Declaring it replaced by its own class would claim a purchase nothing makes. The engine has
        no booking for a removal without a successor, and the mapping report says so.
        """
        document = _oil_house()
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "electric_heating"}}]
        translated = _translated(document)

        assert _registered(translated, ComponentType.SPACE_HEATING_STORAGE).replaced_by_asset_classes == []
        lines = {line["path"]: line for line in translated.report.to_json()["fields"]}
        note = lines["economic_context.existing_assets.SimpleHotWaterStorage"]["note"]
        assert "removed by heating_system without a successor" in note
        assert "SimpleHotWaterStorage" not in translated.report.to_json()["subjects"]

    def test_the_buffer_and_the_cylinder_are_two_asset_classes(self) -> None:
        """One class for both made a kept cylinder look like a kept buffer (first match wins)."""
        register = _translated(_oil_house("heating_system")).economic_context.existing_assets

        assert register.find(ComponentType.SPACE_HEATING_STORAGE).replaced_by_asset_classes
        assert not register.find(ComponentType.DOMESTIC_HOT_WATER_STORAGE).replaced_by_asset_classes
        assert register.find(ComponentType.THERMAL_ENERGY_STORAGE) is None

    def test_every_registered_part_is_in_the_mapping_report(self) -> None:
        """Nothing the builder does is silent: each entry is an approximated line with its figures."""
        translated = _translated(_oil_house("heating_system"))
        lines = {line["path"]: line for line in translated.report.to_json()["fields"]}

        line = lines["economic_context.existing_assets.SimpleHotWaterStorage"]
        assert line["status"] == "approximated"
        assert line["value"]["asset_class"] == "SPACE_HEATING_STORAGE"
        assert line["value"]["replaced_by_asset_classes"] == ["SPACE_HEATING_STORAGE"]
        assert "economic_context.existing_assets.ElectricityMeter" in lines

    def test_every_equipment_row_names_a_class_the_cost_adapter_extracts(self) -> None:
        """The register reads sizes through the adapter's own table, so every row must be in it."""
        for equipment in TwinEquipment.ALL:
            assert equipment.component_class in FactsExtractors.BY_CLASS_NAME, equipment
            if equipment.measure_id is not None:
                assert MeasureRegistry.function_for(equipment.measure_id) is not None, equipment
            if equipment.part_of is not None:
                assert MeasureRegistry.function_for(equipment.part_of) is not None, equipment
                assert equipment.part_of in TwinEquipment.PART_OF_NOTES, equipment


@pytest.mark.base
class TestAListedMeasureIsNotActedOn:
    """A measure matched at measure level sits in the request but installs and replaces nothing."""

    def test_a_listed_solar_thermal_system_on_an_oil_house_names_no_subject(self) -> None:
        """The oil twin has no collector wiring: the measure is listed, reports no target and is no subject."""
        document = _oil_house()
        document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
        translated = _translated(document)
        report = translated.report.to_json()

        measure = next(row for row in report["measures"] if row["id"] == "solar_thermal_system")
        assert measure["status"] == "not_implemented_yet"
        assert measure["targets"] == []
        record = EconomicsStageRecords.of_report(report)
        assert not record.measures
        assert "SolarThermalSystem" not in record.subjects
        assert "solar_thermal_system" not in record.subjects.values()

    def test_a_listed_solar_thermal_system_does_not_replace_the_existing_collector(self) -> None:
        """The package switches the gas house to condensing oil, so the listed collector measure acts on nothing."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["solar_thermal_system"] = {"supplies": "dhw_only"}
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "condensing_oil_heating"}},
            {"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}},
        ]
        translated = _translated(document)
        report = translated.report.to_json()

        collector = _registered(translated, ComponentType.SOLAR_THERMAL_SYSTEM)
        assert collector.replaced_by_asset_classes == []
        measure = next(row for row in report["measures"] if row["id"] == "solar_thermal_system")
        assert measure["status"] == "not_implemented_yet"
        assert measure["targets"] == []
        assert "SolarThermalSystem" not in report["subjects"]

    def test_a_listed_solar_thermal_system_leaves_the_buildings_none_used(self) -> None:
        """The building's collector is none; a listed package measure must not replace that line or install one."""
        document = _oil_house()
        document["home_inventory"]["already_performed_measures"]["solar_thermal_system"] = "none"
        document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
        translated = _translated(document)
        report = translated.report.to_json()

        fields = {row["path"]: row for row in report["fields"]}
        line = fields["home_inventory.already_performed_measures.solar_thermal_system"]
        assert line["status"] == "used"
        assert line["value"] == "none"
        assert "the building has none" in line["note"]
        assert not any(
            name == "SolarThermalSystem" for name, _class_name, _config in RealizedTwin.of(translated.model).components
        )

    def test_a_listed_only_package_reads_as_a_house_with_no_measures(self) -> None:
        """The oil house plus a listed collector is its own base case, exactly as an empty package is."""
        listed = _oil_house()
        listed["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
        empty = _oil_house()
        empty["package"]["measures"] = []

        listed_report = _translated(listed).report.to_json()
        empty_report = _translated(empty).report.to_json()
        path = "house.heat_distribution.emitter_design_load_in_watt"
        line = {row["path"]: row for row in listed_report["fields"]}[path]
        empty_line = {row["path"]: row for row in empty_report["fields"]}[path]

        assert line["value"] == empty_line["value"]
        assert line["note"] == empty_line["note"]
        assert "house is its own base case" in line["note"]

    def test_a_listed_temperature_control_system_does_not_claim_the_package_installs_one(self) -> None:
        """The building has no heating control and the listed package measure installs nothing, so its none stands."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["temperature_control_system"] = "none"
        document["package"]["measures"] = [
            {"id": "temperature_control_system", "options": {"type_of_system": "smart_heating_control_system"}}
        ]
        translated = _translated(document)
        report = translated.report.to_json()

        fields = {row["path"]: row for row in report["fields"]}
        line = fields["home_inventory.already_performed_measures.temperature_control_system"]
        assert line["status"] == "approximated"
        assert "installs one" not in line.get("note", "")
        measure = next(row for row in report["measures"] if row["id"] == "temperature_control_system")
        assert measure["status"] == "not_implemented_yet"
        assert measure["targets"] == []


def _battery_house(existing: bool, measure: bool) -> Dict[str, Any]:
    """The mockup without its package: a battery the house keeps, one the package installs, or both."""
    document = _mockup()
    document["package"]["measures"] = []
    if existing:
        document["home_inventory"]["already_performed_measures"]["battery_system"] = {"capacity_in_kwh": 8}
    if measure:
        document["package"]["measures"] = [{"id": "battery_system", "options": {"capacity_in_kwh": 8}}]
    return document


def _controller(translated: Any) -> str:
    """The name of the twin's energy-management controller."""
    for name, class_name, _config in RealizedTwin.of(translated.model).components:
        if class_name == "L2GenericEnergyManagementSystem":
            return name
    raise KeyError("the twin has no energy-management controller")


@pytest.mark.base
class TestTheControllerIsPartOfTheBattery:
    """Owner decision 2026-09-28 (renovisorissues #77): the battery's controller costs nothing of its own."""

    @pytest.mark.parametrize("existing, measure", [(True, False), (False, True)])
    def test_the_controller_is_a_costless_subject_with_its_note(self, existing, measure) -> None:
        """Kept or installed, it is declared costless to the engine and to the mapping report."""
        translated = _translated(_battery_house(existing, measure))
        controller = _controller(translated)
        note = TwinEquipment.PART_OF_NOTES["battery_system"]
        assert translated.economic_context.costless_subjects == {
            controller: CostlessPart(reason=note, lifetime_of_asset_class=ComponentType.BATTERY)
        }
        report = translated.report.to_json()
        assert controller in report["costless_subjects"]
        assert report["subject_notes"][controller] == note

    def test_it_carries_the_battery_measure_where_the_package_installs_the_battery(self) -> None:
        """The controller the battery_system measure brings is stamped with that measure."""
        translated = _translated(_battery_house(existing=False, measure=True))
        assert translated.report.to_json()["subjects"][_controller(translated)] == "battery_system"

    def test_a_kept_batterys_controller_carries_no_measure(self) -> None:
        """Equipment of the house as it was: no measure put it there."""
        translated = _translated(_battery_house(existing=True, measure=False))
        assert translated.report.to_json()["subjects"].get(_controller(translated)) is None

    @pytest.mark.parametrize("stated", [None, 2019])
    def test_a_kept_controller_is_dated_as_the_battery_and_written_off_at_zero(self, stated) -> None:
        """Owner follow-up of 2026-09-28: it follows the battery's life, not a mid-life of its own."""
        document = _battery_house(existing=True, measure=False)
        if stated is not None:
            document["home_inventory"]["already_performed_measures"]["battery_system"]["installation_year"] = stated
        translated = _translated(document)
        battery = _registered(translated, ComponentType.BATTERY)
        controller = _registered(translated, ComponentType.ENERGY_MANAGEMENT_SYSTEM)
        assert controller.installation_year == battery.installation_year
        if stated is not None:
            assert controller.installation_year == stated
        assert controller.replacement_cost_override_in_euro == UncertainValue.exact(0.0) and controller.removal_cost_in_euro == UncertainValue.exact(0.0)
        assert controller.replaced_by_asset_classes == []

    def test_a_replaced_battery_takes_its_controller_with_it(self) -> None:
        """A battery_system measure over a kept battery replaces the controller too."""
        translated = _translated(_battery_house(existing=True, measure=True))
        controller = _registered(translated, ComponentType.ENERGY_MANAGEMENT_SYSTEM)
        assert controller.replaced_by_asset_classes == [ComponentType.ENERGY_MANAGEMENT_SYSTEM]

    def test_a_house_without_a_battery_declares_nothing(self) -> None:
        """No controller, nothing costless."""
        translated = _translated(_battery_house(existing=False, measure=False))
        assert translated.economic_context.costless_subjects == {}


@pytest.mark.base
class TestAFadedBatteryIsPricedAtItsRatedCapacity:
    """Owner decision 2026-12-10 (review of PR #1328): a battery is bought at its rated capacity, whatever its state of health.

    The simulation runs the usable capacity, rated capacity times the state of health, and the
    cost adapter reads the size from that configuration; the economic context declares the rated
    capacity, which the engine prices the investment and the embodied CO2 by.
    """

    @staticmethod
    def _priced_battery(translated: Any) -> ComponentCostFacts:
        """The battery's cost facts as the engine prices them: the adapter's, merged with the economic context."""
        found = RealizedTwin.of(translated.model).cost_facts("Battery")
        assert found is not None
        inputs = EvaluationInputs(simulation_year=2024, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts(*found)])
        bridge._merge_context(inputs, translated.economic_context)  # pylint: disable=protected-access
        return inputs.cost_facts[0].facts

    def test_a_planned_battery_is_simulated_at_its_usable_capacity_and_priced_at_its_rated_one(self) -> None:
        """10 kWh at 80 %: the twin holds 8 kWh, and the investment is priced for 10 kWh."""
        document = _battery_house(existing=False, measure=True)
        document["package"]["measures"][0]["options"] = {"capacity_in_kwh": 10, "state_of_health_in_percent": 80}
        translated = _translated(document)

        found = RealizedTwin.of(translated.model).cost_facts("Battery")
        assert found is not None and found[1].size == pytest.approx(8.0)
        assert translated.economic_context.purchased_sizes_by_subject == {found[0]: pytest.approx(10.0)}
        assert self._priced_battery(translated).size == pytest.approx(10.0)

    def test_the_buildings_faded_battery_is_priced_at_its_rated_capacity_too(self) -> None:
        """Its replacements are new batteries of its rated size: 8 kWh at 75 % runs 6 kWh and is priced as 8 kWh."""
        document = _battery_house(existing=True, measure=False)
        document["home_inventory"]["already_performed_measures"]["battery_system"]["state_of_health_in_percent"] = 75
        translated = _translated(document)

        found = RealizedTwin.of(translated.model).cost_facts("Battery")
        assert found is not None and found[1].size == pytest.approx(6.0)
        assert self._priced_battery(translated).size == pytest.approx(8.0)

    @pytest.mark.parametrize("existing, measure", [(True, False), (False, True), (False, False)])
    def test_a_battery_without_a_state_of_health_declares_no_size(self, existing: bool, measure: bool) -> None:
        """The simulated capacity is the rated one, so the engine prices the size the adapter extracts."""
        translated = _translated(_battery_house(existing, measure))

        assert translated.economic_context.purchased_sizes_by_subject == {}


class TestEveryMeasureHasASubject:
    """Every measure the translator acts on stands for a cost subject (renovisorissues #58).

    ``economics_result.json`` draws what the work costs from ``by_subject``, one row per cost
    subject, so a measure without a subject disappeared from it -- the hot-water lagging of the
    mockup package did. The walk below runs one probe per catalogue measure, as the capability
    document does, so the next measure that acts on something without a subject fails here, not in
    front of a reader.
    """

    @staticmethod
    def _probe(measure_id: str) -> Any:
        """Translate the capability probe of one measure: the anchor plus that measure alone."""
        from hisim.renovisor.capabilities import Probe, ProbeKind, ProbeSet  # pylint: disable=import-outside-toplevel

        probe = Probe(
            name=f"measure:{measure_id}",
            kind=ProbeKind.MEASURE,
            measures=[ProbeSet.package(measure_id)],
            subject=measure_id,
        )
        return _translated(probe.document(ProbeSet.anchor()))

    @staticmethod
    def _priced_subjects(translated: Any) -> Dict[str, str]:
        """Every subject the engine will price for this translation, and what prices it."""
        priced = {facts.subject: "envelope" for facts in translated.economic_context.extra_cost_facts}
        for name, class_name, config in RealizedTwin.of(translated.model).components:
            extractor = FactsExtractors.BY_CLASS_NAME.get(class_name)
            facts = extractor(config) if extractor is not None else None
            if facts is not None and not facts.is_not_installed():
                priced[name] = facts.asset_class.name
        return priced

    @pytest.mark.extendedbase  # one translation per catalogue measure, ~12 s: not unit-scale
    def test_every_measure_the_translator_acts_on_yields_a_row(self) -> None:
        """A priced subject, or a declared costless or unpriced one -- and the declarations are exact."""
        from hisim.renovisor.request import CatalogueTable  # pylint: disable=import-outside-toplevel

        acted_on = [status.value for status in MeasureSubjects.ACTED_ON]
        declared_only = set()
        for measure_id in CatalogueTable.ids():
            translated = self._probe(measure_id)
            report = translated.report.to_json()
            status = next(line["status"] for line in report["measures"] if line["id"] == measure_id)
            if status not in acted_on:
                continue
            subjects = [subject for subject, measure in report["subjects"].items() if measure == measure_id]
            assert subjects, f"{measure_id} is acted on and stands for no cost subject"
            priced = self._priced_subjects(translated)
            declared = set(report["costless_subjects"]) | set(report["unpriced_subjects"])
            for subject in subjects:
                assert subject in priced or subject in declared, (measure_id, subject)
            if not any(subject in priced for subject in subjects):
                declared_only.add(measure_id)
                assert all(subject in report["subject_notes"] for subject in subjects), measure_id
        assert declared_only == set(MeasureSubjects.COSTLESS) | set(MeasureSubjects.UNPRICED)

    @pytest.mark.base
    def test_the_setting_is_costless_and_the_lagging_unpriced(self) -> None:
        """The two declared measures, each with its own subject, flag and note."""
        setting = self._probe("temperature_setpoints").report.to_json()
        assert setting["subjects"]["temperature_setpoints"] == "temperature_setpoints"
        assert setting["costless_subjects"] == ["temperature_setpoints"]
        assert "temperature_setpoints" not in setting["unpriced_subjects"]
        assert setting["subject_notes"]["temperature_setpoints"].startswith("a setting, not a purchase")

        lagging = self._probe("hot_water_tank_and_pipe_insulation").report.to_json()
        subject = "hot_water_tank_and_pipe_insulation"
        assert lagging["subjects"][subject] == subject
        assert subject in lagging["unpriced_subjects"]
        assert not lagging["costless_subjects"]
        assert "hisim-5j3h" in lagging["subject_notes"][subject]
        assert "renovisorissues #39" in lagging["subject_notes"][subject]

    @pytest.mark.base
    def test_an_undeclared_measure_without_a_subject_fails_the_translation(self, monkeypatch) -> None:
        """Fail loudly: the translation is refused rather than a row silently missing."""
        monkeypatch.setattr(MeasureSubjects, "COSTLESS", {})
        with pytest.raises(TranslatorError, match="temperature_setpoints"):
            self._probe("temperature_setpoints")


@pytest.mark.base
class TestAnUnpricedEnvelopeRowSaysWhy:
    """The translator's note on an unpriced envelope subject reaches its ``by_subject`` row."""

    def test_the_documents_row_carries_the_translators_note(self, tmp_path) -> None:
        """A real translation's report, read as the staged command reads it, into a written document.

        The envelope measure carries no cost block, so the translator flags its subject unpriced
        and notes why; the stage prices the translator's own subject facts beside the synthetic
        boiler, so the row's subject is the one the translator named. The same report's
        ``economics_stage.measures`` is checked too: it must list the measures the translation acted
        on, in catalogue order, or the staged document's stage timeline is labelled wrongly. This is
        the base-tier check of that list for a real translation.
        """
        # pylint: disable=import-outside-toplevel
        from hisim.economics.parameters import EconomicParameters
        from hisim.renovisor.request import CatalogueTable
        from hisim.economics.staged_cli import StagedCli
        from hisim.economics.staged import StagedEvaluator
        from hisim.economics.staged_document import StagedDocument
        from tests.economics.synthetic_stages import (
            SyntheticPlan,
            baseline_stage,
            brownfield_perspective,
            envelope_stage,
            write_database,
        )

        document = _mockup()
        del next(measure for measure in document["package"]["measures"] if measure["id"] == "external_insulation")["cost"]
        translated = _translated(document)
        envelope = next(
            facts for facts in translated.economic_context.extra_cost_facts if facts.subject == "external_insulation"
        )
        # The synthetic database prices no device, so what the translator leaves to the real one
        # is stated as the synthetic subjects state it; subject, class, size and the unpriced zero
        # investment stay the translator's.
        envelope = dataclasses.replace(
            envelope,
            facts=dataclasses.replace(
                envelope.facts,
                lifetime_override_in_years=SyntheticPlan.LIFETIME_IN_YEARS,
                maintenance_rate_override=UncertainValue.exact(SyntheticPlan.MAINTENANCE_RATE),
                fixed_operation_cost_override_in_euro_per_year=UncertainValue.exact(0.0),
                embodied_co2_override_in_kg=0.0,
            ),
        )
        stage_directory = tmp_path / "stage"
        stage_directory.mkdir()
        (stage_directory / StagedCli.MAPPING_REPORT_FILE_NAME).write_text(
            json.dumps(EconomicsStageRecords.completed(translated.report.to_json())), encoding="utf-8"
        )
        mapping = StagedCli.read_mapping([str(stage_directory)])
        assert "external_insulation" in mapping.unpriced
        order = list(CatalogueTable.ids())
        assert StagedCli.read_stage_measures(str(stage_directory), 1, "the mockup stage") == tuple(
            sorted(
                [
                    "heating_system",
                    "heat_distribution_system",
                    "external_insulation",
                    "photovoltaic_system",
                    "hot_water_tank_and_pipe_insulation",
                ],
                key=order.index,
            )
        )

        baseline = baseline_stage()
        stage = dataclasses.replace(
            envelope_stage(0),
            inputs=dataclasses.replace(baseline.inputs, cost_facts=[*baseline.inputs.cost_facts, envelope]),
            measures=("external_insulation",),
        )
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
        )
        perspective = brownfield_perspective()
        database = write_database(str(tmp_path / "database"))
        result = StagedEvaluator(database).evaluate([baseline, stage], parameters, perspective)
        written = StagedDocument(
            result,
            parameters,
            perspective,
            measure_ids=mapping.measure_ids,
            unpriced_subjects=mapping.unpriced,
            costless_subjects=mapping.costless,
            subject_notes=mapping.notes,
        ).write(tmp_path / StagedDocument.FILE_NAME)

        row = {row["subject"]: row for row in written["plan"]["by_subject"]}["external_insulation"]
        assert (row["measure_id"], row["unpriced"]) == ("external_insulation", True)
        assert row["note"] == EconomicContextBuilder.UNPRICED_NOTE


@pytest.mark.base
class TestTheRegisterSaysWhereEachYearCameFrom:
    """Every register entry says whether its year was stated or assumed (renovisorissues #58)."""

    def test_the_mockups_years_are_stated_or_assumed_mid_life(self) -> None:
        """Its boiler's year is stated; its meters and, since hisim-ryw1, its facade are at mid-life."""
        translated = _translated(_mockup())

        assert _registered(translated, ComponentType.GAS_HEATER).installation_year_origin is (
            InstallationYearOrigin.REQUEST
        )
        assert _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE).installation_year_origin is (
            InstallationYearOrigin.REQUEST
        )
        assert _registered(translated, ComponentType.ELECTRICITY_METER).installation_year_origin is (
            InstallationYearOrigin.MID_LIFE_DEFAULT
        )
        assert _registered(translated, ComponentType.WALL_EXTERNAL_INSULATION).installation_year_origin is (
            InstallationYearOrigin.MID_LIFE_DEFAULT
        )

    def test_an_undated_generator_is_at_mid_life(self) -> None:
        """The #48 oil boiler states no year, and its entry says the year is assumed."""
        translated = _translated(_oil_house())
        assert _registered(translated, ComponentType.OIL_HEATER).installation_year_origin is (
            InstallationYearOrigin.MID_LIFE_DEFAULT
        )

    def test_the_origin_survives_the_stored_inputs_and_an_older_file_reads_as_unsaid(self) -> None:
        """``economic_inputs.json`` carries the origin; a register written before it reads as ``None``."""

        meter = _registered(_translated(_mockup()), ComponentType.ELECTRICITY_METER)
        stored = asset_to_json(meter)
        assert stored["installation_year_origin"] == "mid_life_default"
        assert asset_from_json(stored).installation_year_origin is InstallationYearOrigin.MID_LIFE_DEFAULT
        del stored["installation_year_origin"]
        assert asset_from_json(stored).installation_year_origin is None


class FabricPlan:
    """The mockup with an area for each of its five elements, priced as a two-stage plan.

    Stage 0 is the house as it is, stage 1 the house after the measures a test class chooses, and
    both are priced against the shipped Irish cost database. The test classes that price such a
    plan inherit from this class: :class:`TestTheReferenceRenewsTheFabric` insulates the facade
    (hisim-ryw1), :class:`TestTheDoorIsPricedPerSquareMetre` replaces the door (renovisorissues
    #74). It holds what they share: the areas, the stated installation years, the price basis
    year, the request document, the stages, the parameters and the priced document. So each test
    class states only its own measure.
    """

    #: One area per element, so each has a register row (the mockup itself states only the facade's).
    AREAS: Dict[str, float] = {
        "facade_area_in_m2": 140.0,
        "roof_area_in_m2": 90.0,
        "floor_area_in_m2": 80.0,
        "window_area_in_m2": 29.0,
        "door_area_in_m2": 2.7,
    }

    #: Stated installation years for two elements; the other three are at mid-life.
    YEARS: Dict[str, int] = {"window": 2010, "door": 2000}

    #: The price basis year the plan is priced at; the shipped Irish device data starts there.
    BASIS_YEAR: int = 2026

    @classmethod
    def _document(cls, with_insulation: bool) -> Dict[str, Any]:
        document = _mockup()
        for element, year in cls.YEARS.items():
            document["home_inventory"]["already_performed_measures"][InventoryPaths.OPENING_OCCURRENCES[ThermalElement(element)]]["installation_year"] = year
        document["package"]["measures"] = [
            measure for measure in document["package"]["measures"] if with_insulation and measure["id"] == "external_insulation"
        ]
        return document

    @classmethod
    def _stage(cls, built: Any, index: int, measures: Tuple[str, ...]) -> Any:
        # pylint: disable=import-outside-toplevel
        from hisim.economics.facts import BillingDeterminants
        from hisim.economics.staged import Stage

        inputs = EvaluationInputs(
            simulation_year=cls.BASIS_YEAR,
            simulated_period_fraction=1.0,
            cost_facts=list(built.context.extra_cost_facts),
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=3000.0)],
            existing_assets=built.context.existing_assets,
            annual_heat_demand_in_kwh=11000.0,
        )
        return Stage(inputs=inputs, from_year=0, label=f"stage {index}", measures=measures)

    @classmethod
    def _parameters(cls) -> Any:
        """Irish parameters at :attr:`BASIS_YEAR`, with no CO2 price and no subsidies."""
        # pylint: disable=import-outside-toplevel
        from hisim.economics.parameters import EconomicParameters

        return EconomicParameters(
            country="IE", price_basis_year=cls.BASIS_YEAR, co2_price_scenario="none", apply_subsidies=False
        )

    @classmethod
    def _priced_document(
        cls, database: Any, stages: Any, reference: Any, changed: Any, investment_overrides: Any = ()
    ) -> Dict[str, Any]:
        """The two stages priced end to end from the brownfield perspective, as a validated document.

        Args:
            database: The cost database the plan is priced against.
            stages: The reference stage and the changed stage (see :meth:`_stage`).
            reference: The reference stage's built context.
            changed: The changed stage's built context; its subjects and replacements are the
                plan's.
            investment_overrides: The reader's quotes the plan is priced with; none by default.

        Returns:
            The staged document as JSON, after :meth:`StagedDocument.validate` accepted it.
        """
        # pylint: disable=import-outside-toplevel
        from hisim.economics.staged import StagedEvaluator
        from hisim.economics.staged_document import StagedDocument
        from tests.economics.synthetic_stages import brownfield_perspective

        parameters = cls._parameters()
        perspective = brownfield_perspective()
        result = StagedEvaluator(database).evaluate(
            list(stages), parameters, perspective, investment_overrides=investment_overrides
        )
        document = StagedDocument(
            result,
            parameters,
            perspective,
            measure_ids=changed.subjects,
            # Merged over both stages' reports, as ``StagedCli.read_mapping`` merges them.
            unpriced_subjects=[*reference.unpriced_subjects, *changed.unpriced_subjects],
            subject_notes={**reference.subject_notes, **changed.subject_notes},
            replaces_subjects=changed.replaces_subjects,
        ).to_json()
        StagedDocument.validate(document)
        return document


@pytest.mark.base
class TestTheReferenceRenewsTheFabric(FabricPlan):
    """hisim-ryw1 (renovisorissues #59): every kept envelope element is renewed at the end of its life.

    Owner decision of 2026-09-27. The plan of :class:`FabricPlan` with the facade insulated in
    stage 1: the reference keeps and renews all five elements from their installation years, and
    the plan's insulation names the facade it takes over.
    """

    @pytest.fixture(name="plan", scope="class")
    def fixture_plan(self) -> Any:
        """The two built contexts, the stages made of them and the priced plan's document."""
        # pylint: disable=import-outside-toplevel
        from hisim.economics.database import CostDatabase

        config = _building(**self.AREAS)
        reference = _built(self._document(with_insulation=False), config)
        insulated = _built(self._document(with_insulation=True), config)
        stages = [self._stage(reference, 0, ()), self._stage(insulated, 1, ("external_insulation",))]
        database = CostDatabase(None)
        document = self._priced_document(database, stages, reference, insulated)
        return {"stages": stages, "insulated": insulated, "document": document, "database": database}

    def test_every_kept_element_is_a_subject_of_its_register_class(self) -> None:
        """Five subjects, each of its element's register class, sized in m² of the element, the door too."""
        built = _built(self._document(with_insulation=False), _building(**self.AREAS))
        facts = {entry.subject: entry.facts for entry in built.context.extra_cost_facts}

        assert set(facts) == {EnvelopeAssets.subject_of(element) for element in ThermalElement}
        for element in ThermalElement:
            subject = facts[EnvelopeAssets.subject_of(element)]
            assert subject.asset_class is EnvelopeAssets.of_element(element)
            # Unpriced (HiSim prices no envelope work, no band reaches a kept element); the life
            # is the database's, so no lifetime override.
            assert subject.investment_cost_override_in_euro == UncertainValue.exact(0.0)
            assert subject.lifetime_override_in_years is None
        assert set(built.unpriced_subjects) == set(facts)
        assert built.subject_notes["envelope_roof"] == EconomicContextBuilder.KEPT_ELEMENT_UNPRICED_NOTE
        assert facts["envelope_facade"].size == 140.0
        assert facts["envelope_facade"].size_unit is Units.SQUARE_METER
        assert (facts["envelope_door"].size, facts["envelope_door"].size_unit) == (2.7, Units.SQUARE_METER)

    def test_an_element_a_measure_replaces_has_no_subject_of_its_own(self, plan) -> None:
        """The insulated facade is the measure's subject now, not a renewal of the old one."""
        subjects = {entry.subject for entry in plan["insulated"].context.extra_cost_facts}
        assert "envelope_facade" not in subjects
        assert "external_insulation" in subjects

    def test_the_reference_has_five_envelope_rows_due_at_the_end_of_their_lives(self, plan) -> None:
        """Due year = installation year + the database's life, as a plan year; unpriced, so no money."""
        rows = {row["subject"]: row for row in plan["document"]["reference"]["by_subject"]}
        horizon = plan["document"]["parameters"]["horizon_years"]
        for element in ThermalElement:
            row = rows[EnvelopeAssets.subject_of(element)]
            life = plan["database"].get_device_entry(EnvelopeAssets.of_element(element), self.BASIS_YEAR, "IE")
            installed = self.YEARS.get(
                element.value, UnknownAge.installation_year(EnvelopeAssets.of_element(element), "IE", 1975)[0]
            )
            first = max(1, installed + int(life.service_life_in_years) - self.BASIS_YEAR)
            assert row["service_life_years"] == life.service_life_in_years
            assert (row["installation_year"], row["service_life_origin"]) == (installed, "cost_database")
            assert row["installation_year_origin"] == ("request" if element.value in self.YEARS else (
                "mid_life_default"
            ))
            # The engine renews strictly inside the horizon; a renewal due in year T or later is
            # stated by the row's installation year and life alone (facade, roof and floor here).
            assert row["replacement_years"] == list(range(first, horizon, int(life.service_life_in_years)))
            assert row["replacements_in_euro"]["best"] == 0.0
            assert (row["measure_id"], row["replaces_subjects"], row["unpriced"]) == (None, [], True)

    def test_a_renewal_inside_the_horizon_adds_no_embodied_co2(self, plan) -> None:
        """The window (2010, 35 years) is renewed in year 19, and its carbon is unknown, not estimated.

        The reference holds nothing but the five kept elements and the meter, so its embodied CO2
        is exactly zero although a renewal falls inside the horizon.
        """
        reference = plan["document"]["reference"]
        window = {row["subject"]: row for row in reference["by_subject"]}["envelope_window"]
        assert window["replacement_years"] == [19]
        assert window["unpriced"] and "embodied CO2" in window["note"]
        assert reference["co2"]["embodied_in_kg"] == {"min": 0.0, "best": 0.0, "max": 0.0}
        facts = {entry.subject: entry.facts for entry in plan["stages"][0].inputs.cost_facts}
        assert all(
            facts[EnvelopeAssets.subject_of(element)].embodied_co2_override_in_kg == 0.0 for element in ThermalElement
        )

    def test_the_insulation_names_the_facade_it_replaces(self, plan) -> None:
        """The plan row of the measure states the reference subject it takes over."""
        assert plan["insulated"].replaces_subjects == {"external_insulation": ["envelope_facade"]}
        rows = {row["subject"]: row for row in plan["document"]["plan"]["by_subject"]}
        assert rows["external_insulation"]["replaces_subjects"] == ["envelope_facade"]
        assert rows["envelope_roof"]["replaces_subjects"] == []
        # A kept element is a subject of the house as it was: named in the map, stamped with no measure.
        assert plan["insulated"].subjects["envelope_roof"] is None
        assert rows["envelope_roof"]["measure_id"] is None
        assert rows["external_insulation"]["measure_id"] == "external_insulation"

    def test_an_element_the_database_has_no_life_for_takes_the_engines_fallback(self, monkeypatch) -> None:
        """No entry for the class: the engine's fallback life, marked as such, and the note says so."""
        # pylint: disable=import-outside-toplevel
        from hisim.economics.calculators.context_resolution import ContextResolutionConstants
        from hisim.economics.database import CostDatabase

        original = CostDatabase.has_device_entry

        def without_doors(database: CostDatabase, component_type: ComponentType, country: str) -> bool:
            return component_type is not ComponentType.EXTERIOR_DOOR and original(database, component_type, country)

        monkeypatch.setattr(CostDatabase, "has_device_entry", without_doors)
        built = _built(self._document(with_insulation=False), _building(**self.AREAS))
        door = {entry.subject: entry.facts for entry in built.context.extra_cost_facts}["envelope_door"]

        assert "envelope_door" in built.unpriced_subjects
        assert door.investment_cost_override_in_euro == UncertainValue.exact(0.0)
        assert door.lifetime_override_in_years == ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS
        assert door.lifetime_is_engine_fallback
        assert "EXTERIOR_DOOR" in built.subject_notes["envelope_door"]
        # pylint: disable=import-outside-toplevel,protected-access
        from hisim.economics.parameters import EconomicParameters
        from hisim.economics.staged import LifeOrigin, StagedEvaluator

        _life, origin = StagedEvaluator(CostDatabase(None))._service_life(
            door, self.BASIS_YEAR, EconomicParameters(country="IE")
        )
        assert origin is LifeOrigin.ENGINE_FALLBACK


@pytest.mark.base
class TestTheDoorIsPricedPerSquareMetre(FabricPlan):
    """renovisorissues #74: a ``external_doors`` measure passes the cost check and is priced per m².

    The measure's subject, the existing door's register row and the kept door's renewal subject
    are all sized in square metres of door, so the cost database's door entries must price per
    square metre too. Before the fix they priced per door, and the engine's pre-run check refused
    every plan with a door, with or without a cost block on the measure. The plan is the one of
    :class:`FabricPlan` with the door replaced in stage 1.
    """

    #: A request's price band for the door, in euro per square metre of door. It differs from the
    #: database's Irish band (500-1500 EUR/m2 in 2026), so the priced case shows that the request's
    #: block prices the door, not the database entry.
    DOOR_COST_BLOCK: Dict[str, Any] = {
        "min_in_euro_per_m2": 600.0,
        "max_in_euro_per_m2": 1000.0,
        "source": "materials.yaml measure_costs IE, a test band / unlike the cost database's",
    }

    #: The database's embodied CO2 of a door: 120 kg per door over IWU's mean front-door area of
    #: 2.79 m2, in kilograms per square metre of door.
    DOOR_EMBODIED_CO2_IN_KG_PER_M2: float = 43.0

    #: The countries the cost database ships device data for, and the years its entries start.
    COUNTRIES: Tuple[str, ...] = ("IE", "DE")
    ENTRY_YEARS: Tuple[int, ...] = (2026, 2035)

    @classmethod
    def _door_document(cls, with_cost_block: bool) -> Dict[str, Any]:
        """The mockup with the door replaced as its only measure, optionally priced by a band.

        Args:
            with_cost_block: Whether the measure carries :attr:`DOOR_COST_BLOCK`.

        Returns:
            The request document.
        """
        document = _mockup()
        door: Dict[str, Any] = {
            "id": "external_doors",
            "options": {"glazing_panes": 0, "frame_material": "composite"},
        }
        if with_cost_block:
            door["cost"] = dict(cls.DOOR_COST_BLOCK)
        document["package"]["measures"] = [door]
        return document

    @classmethod
    def _stages(cls, with_cost_block: bool) -> Any:
        """The house as it is, then the door replaced, as the two stages the engine evaluates.

        Args:
            with_cost_block: Whether the door measure carries a price band.

        Returns:
            ``(reference stage, door stage, the reference's built context, the door stage's
            built context)``.
        """
        config = _building(**cls.AREAS)
        reference = _built(cls._document(with_insulation=False), config)
        replaced = _built(cls._door_document(with_cost_block), config)
        return (
            cls._stage(reference, 0, ()),
            cls._stage(replaced, 1, ("external_doors",)),
            reference,
            replaced,
        )

    def test_every_envelope_class_is_priced_per_square_metre_in_both_countries(self) -> None:
        """Every class an element or a layer is filed under prices and emits per m², in IE and DE, 2026 and 2035.

        The translator declares every envelope subject and register row in square metres, so an
        entry in any other unit is a run the pre-run check refuses.
        """
        # pylint: disable=import-outside-toplevel
        from hisim.economics.database import CostDatabase

        database = CostDatabase(None)
        classes = sorted(
            {*EnvelopeAssets.BY_ELEMENT.values(), *EnvelopeAssets.BY_PLACEMENT.values()}, key=lambda item: item.name
        )
        for asset_class in classes:
            for country in self.COUNTRIES:
                for year in self.ENTRY_YEARS:
                    entry = database.get_device_entry(asset_class, year, country)
                    where = f"{asset_class.name} {country} {year}"
                    assert entry.size_unit is Units.SQUARE_METER, where
                    assert entry.embodied_co2_per_unit == "m2", where

    @pytest.mark.parametrize("with_cost_block", [False, True], ids=["no_cost_block", "cost_block"])
    def test_both_stages_pass_the_cost_check(self, with_cost_block: bool) -> None:
        """The reference (the door kept) and the door stage resolve without a problem.

        This is the check that failed the production runs with "declared size_unit 'm2' does not
        match the database entry's per_unit (None)".
        """
        # pylint: disable=import-outside-toplevel
        from hisim.economics.database import CostDatabase
        from hisim.economics.evaluator import EconomicEvaluator

        reference, door_stage, _reference_context, replaced = self._stages(with_cost_block)
        facts = {entry.subject: entry.facts for entry in replaced.context.extra_cost_facts}["external_doors"]
        assert (facts.size, facts.size_unit) == (self.AREAS["door_area_in_m2"], Units.SQUARE_METER)
        evaluator = EconomicEvaluator(CostDatabase(None), self._parameters())
        assert not evaluator.resolve_check(reference.inputs)
        assert not evaluator.resolve_check(door_stage.inputs)

    @pytest.mark.parametrize("with_cost_block", [False, True], ids=["no_cost_block", "cost_block"])
    def test_the_door_is_priced_by_its_band_over_its_area(self, with_cost_block: bool) -> None:
        """With a band the door costs band x its area in year 0; without one it is unpriced at zero.

        Either way the plan prices end to end, the document validates, the replaced door's
        service life is the cost database's, and the priced door's embodied CO2 is the database's
        per-m² figure times the area. The kept elements carry no embodied CO2 (see
        :meth:`TestTheReferenceRenewsTheFabric.test_a_renewal_inside_the_horizon_adds_no_embodied_co2`),
        so the plan's embodied CO2 is the door's alone. The unpriced door books none: its carbon
        is as unknown as its price and booked as zero (hisim-hq4z, owner decision of 2026-10-15;
        before it, the unpriced door booked the database's 116.1 kg too).
        """
        # pylint: disable=import-outside-toplevel
        from hisim.economics.database import CostDatabase

        reference, door_stage, reference_context, replaced = self._stages(with_cost_block)
        database = CostDatabase(None)
        document = self._priced_document(database, [reference, door_stage], reference_context, replaced)
        row = {item["subject"]: item for item in document["plan"]["by_subject"]}["external_doors"]
        area_in_m2 = self.AREAS["door_area_in_m2"]
        if with_cost_block:
            minimum = self.DOOR_COST_BLOCK["min_in_euro_per_m2"] * area_in_m2
            maximum = self.DOOR_COST_BLOCK["max_in_euro_per_m2"] * area_in_m2
            expected = {"min": minimum, "best": (minimum + maximum) / 2.0, "max": maximum}
        else:
            expected = {"min": 0.0, "best": 0.0, "max": 0.0}
        assert row["investment_in_euro"] == pytest.approx(expected)
        assert row["unpriced"] is not with_cost_block
        assert (row["service_life_years"], row["service_life_origin"]) == (35.0, "cost_database")
        assert replaced.replaces_subjects["external_doors"] == ["envelope_door"]
        entry = database.get_device_entry(ComponentType.EXTERIOR_DOOR, self.BASIS_YEAR, "IE")
        assert entry.embodied_co2_value == self.DOOR_EMBODIED_CO2_IN_KG_PER_M2
        # An unpriced door's carbon is unknown and booked as zero (hisim-hq4z).
        door_co2_in_kg = self.DOOR_EMBODIED_CO2_IN_KG_PER_M2 * area_in_m2 if with_cost_block else 0.0
        assert document["plan"]["co2"]["embodied_in_kg"] == pytest.approx(
            {"min": door_co2_in_kg, "best": door_co2_in_kg, "max": door_co2_in_kg}
        )


@pytest.mark.base
class TestAnUnpricedMeasuresCarbonIsUnknown(FabricPlan):
    """hisim-hq4z: an envelope measure without a price books no embodied CO2, as a kept element does.

    Owner decision of 2026-10-15. An envelope measure without a ``cost`` block is in the plan with
    an investment of zero, flagged unpriced; its embodied CO2 is treated the same way: unknown,
    booked as zero, and named in the row's note. Before the decision the engine booked the cost
    database's figure over the area: 43.0 kg/m² x 2.7 m² = 116.1 kg for the door below. The plan
    is the one of :class:`TestTheDoorIsPricedPerSquareMetre`, whose
    ``test_the_door_is_priced_by_its_band_over_its_area`` pins the carbon of the priced and the
    unpriced door; the cases here pin the flag and the note, the kept elements and a quote.
    """

    #: A reader's quote for the unpriced door, in euro.
    DOOR_QUOTE_IN_EURO: float = 2500.0

    @classmethod
    def _plan(cls, with_cost_block: bool, quoted: bool = False) -> Dict[str, Any]:
        """Price the two-stage door plan and write its document.

        Args:
            with_cost_block: Whether the door measure carries a price band.
            quoted: Whether a reader's quote prices the door's purchase in stage 1.

        Returns:
            The door stage's built context (``replaced``), the evaluated stages (``stages``) and
            the validated document (``document``).
        """
        # pylint: disable=import-outside-toplevel,protected-access
        from hisim.economics.database import CostDatabase
        from hisim.economics.staged import InvestmentOverride

        reference, door_stage, reference_context, replaced = TestTheDoorIsPricedPerSquareMetre._stages(
            with_cost_block
        )
        overrides = (
            [
                InvestmentOverride(
                    stage=1,
                    measure_id="external_doors",
                    amount_in_euro=cls.DOOR_QUOTE_IN_EURO,
                    source="a test quote",
                    main_subject="external_doors",
                )
            ]
            if quoted
            else []
        )
        document = cls._priced_document(
            CostDatabase(None), [reference, door_stage], reference_context, replaced, investment_overrides=overrides
        )
        return {"replaced": replaced, "stages": [reference, door_stage], "document": document}

    @staticmethod
    def _door_row(plan: Dict[str, Any]) -> Any:
        """The door measure's ``by_subject`` row on the plan."""
        return {row["subject"]: row for row in plan["document"]["plan"]["by_subject"]}["external_doors"]

    @staticmethod
    def _band(value: float) -> Any:
        """An exact band of one value, approximately, as the document states it."""
        return pytest.approx({"min": value, "best": value, "max": value})

    def test_an_unpriced_door_books_no_embodied_co2_and_says_so(self) -> None:
        """No cost block: 0 EUR and 0 kg, flagged unpriced, and the note names the carbon.

        Under the old rule the plan's embodied CO2 was the database's 116.1 kg; this test fails
        on it.
        """
        plan = self._plan(with_cost_block=False)
        facts = {entry.subject: entry.facts for entry in plan["replaced"].context.extra_cost_facts}
        door = facts["external_doors"]
        assert door.embodied_co2_override_in_kg == 0.0
        assert door.price_is_unknown
        assert "external_doors" in plan["replaced"].unpriced_subjects
        assert plan["replaced"].subject_notes["external_doors"] == EconomicContextBuilder.UNPRICED_NOTE
        assert "embodied CO2 are unknown, not zero" in EconomicContextBuilder.UNPRICED_NOTE

        row = self._door_row(plan)
        assert (row["unpriced"], row["note"]) == (True, EconomicContextBuilder.UNPRICED_NOTE)
        assert row["investment_in_euro"] == self._band(0.0)
        assert plan["document"]["plan"]["co2"]["embodied_in_kg"] == self._band(0.0)

    def test_a_priced_door_sets_no_carbon_override(self) -> None:
        """With a cost block the engine takes the database's carbon: the translator overrides nothing."""
        plan = self._plan(with_cost_block=True)
        door = {entry.subject: entry.facts for entry in plan["replaced"].context.extra_cost_facts}["external_doors"]
        assert door.embodied_co2_override_in_kg is None
        assert not door.price_is_unknown
        assert self._door_row(plan)["unpriced"] is False

    @pytest.mark.parametrize("with_cost_block", [False, True], ids=["no_cost_block", "cost_block"])
    def test_the_kept_elements_book_no_co2_either_way(self, with_cost_block: bool) -> None:
        """The four kept elements of the door stage and the reference's five carry a zero carbon override."""
        plan = self._plan(with_cost_block)
        kept = [element for element in ThermalElement if element is not ThermalElement.DOOR]
        door_stage = {entry.subject: entry.facts for entry in plan["stages"][1].inputs.cost_facts}
        assert "envelope_door" not in door_stage
        for element in kept:
            assert door_stage[EnvelopeAssets.subject_of(element)].embodied_co2_override_in_kg == 0.0
        assert plan["document"]["reference"]["co2"]["embodied_in_kg"] == self._band(0.0)

    def test_a_quote_prices_the_money_but_not_the_carbon(self) -> None:
        """A reader's quote for the unpriced door prices its purchase; its carbon stays unknown, as the note says."""
        # pylint: disable=import-outside-toplevel
        from hisim.economics.staged_document import StagedDocument

        plan = self._plan(with_cost_block=False, quoted=True)
        row = self._door_row(plan)
        assert row["unpriced"] is False
        assert row["investment_in_euro"]["best"] == pytest.approx(self.DOOR_QUOTE_IN_EURO)
        assert row["note"] == StagedDocument.QUOTED_UNPRICED_NOTE + StagedDocument.QUOTED_UNKNOWN_CARBON_NOTE
        assert plan["document"]["plan"]["co2"]["embodied_in_kg"] == self._band(0.0)
