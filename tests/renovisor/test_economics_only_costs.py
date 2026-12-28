"""Tests for the cost subjects of the economics-only measures (``hisim/renovisor/economics_only_costs.py``).

Every economics-only measure states what it buys, its size basis and its renewal rule. The tests take the measure-level
entries out of ``not_implemented_yet.yaml`` to see the subjects of the listed ones too, as the handler's tests do. The
parts the house has are tested in ``test_economics_only_house_parts.py``.
"""

import copy
import math
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

import pytest

from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLibConfig
from hisim.config import SizingContext
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin
from hisim.economics.bridge import EconomicContext
from hisim.economics.calculators.context_resolution import ContextResolutionConstants, resolve_device
from hisim.economics.database import CostDatabase
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister, InstallationYearOrigin
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext
from hisim.economics.provenance import ProvenanceLedger
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.apply import apply
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.cooling import AirConditioning
from hisim.renovisor.economics import EconomicContextBuilder, EconomicContextResult, RealizedTwin
from hisim.renovisor.economics_only import EconomicsOnly
from hisim.renovisor.economics_only_costs import ClassChoice, CostPart, EconomicsOnlyCosts, Renewal, SizeBasis
from hisim.renovisor.layers import SimulatedEnvelope
from hisim.renovisor.request import CatalogueTable, Measure, ProblemCode, Request, RequestError
from hisim.renovisor.vocabulary import ThermalElement
from hisim.renovisor.whitelist import ItemKind, TranslatorError, Whitelist, WhitelistEntry

pytestmark = pytest.mark.base


class House:
    """The mockup house the subjects are sized on: its Building and the areas the Building simulates."""

    #: The Building config the translator writes for the mockup, with the facade area it states.
    BUILDING: ClassVar[Dict[str, Any]] = {
        "building_code": "IE.N.SFH.05.Gen.ReEx.001.001",
        "absolute_conditioned_floor_area_in_m2": 140.0,
        "number_of_apartments": 1,
        "facade_area_in_m2": 173.0,
    }
    DESIGN_TEMPERATURE_IN_CELSIUS = -3.0
    FLOOR_AREA_IN_M2 = 140.0
    #: A cost band of the request, in euro per m2.
    BAND: ClassVar = {"min_in_euro_per_m2": 20.0, "max_in_euro_per_m2": 40.0, "source": "materials.yaml measure_costs IE, a test / a band"}

    @classmethod
    def envelope(cls) -> SimulatedEnvelope:
        """The areas of the mockup's Building."""
        return SimulatedEnvelope(dict(cls.BUILDING), cls.DESIGN_TEMPERATURE_IN_CELSIUS)


class RowsFor(CostDatabase):
    """A cost database that holds a row for the given classes only, and nothing else a test reads."""

    def __init__(self, *classes: ComponentType) -> None:  # pylint: disable=super-init-not-called  # nothing is loaded
        """Hold a row for each of the given component classes."""
        self._classes: FrozenSet[ComponentType] = frozenset(classes)

    def has_device_entry(self, component_type: ComponentType, country: str) -> bool:
        """Return whether the class is one of the given ones, in any country."""
        return component_type in self._classes


def request_with(
    *entries: Mapping[str, Any], stage_zero: Optional[Mapping[str, Any]] = None, general: Optional[Mapping[str, Any]] = None
) -> Request:
    """Return the mockup with *entries* added to its package and the inventory changed as given.

    The mockup's own insulation of the hot-water tank is left out, so that the subjects are those of *entries* alone.

    Args:
        entries: Package measures to add.
        stage_zero: ``already_performed_measures`` keys to set.
        general: ``building_config.general`` keys to set.
    """
    document = copy.deepcopy(ContractFiles.request_mockup())
    others = [measure for measure in document["package"]["measures"] if measure["id"] != "hot_water_tank_and_pipe_insulation"]
    document["package"]["measures"] = [*others, *copy.deepcopy(list(entries))]
    document["home_inventory"]["already_performed_measures"].update(stage_zero or {})
    document["home_inventory"]["building_config"]["general"].update(general or {})
    return Request.parse(document)


def heat_pump_twin() -> RealizedTwin:
    """A stand-in for the baseline twin of a house with a heat pump: a 12 kW machine, sized at 7 °C, where it has no defrost margin."""
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
        SizingContext(heating_load_in_watt=12000.0, heating_reference_temperature_in_celsius=7.0)
    )
    return RealizedTwin((("heating-HeatPump", EconomicContextBuilder.HEAT_PUMP_CLASS, config),))


def acting_on(*measure_ids: str) -> Whitelist:
    """Return the committed list as it would be with only *measure_ids* implemented among the measures it names or that renew a part every house has.

    The comparison renews a part every house has, such as the household appliances, in every calculation. Listing those
    measures here leaves a test with the subjects of its own measure.
    """
    committed = Whitelist.load()
    entries = [entry for entry in committed.entries() if not (entry.kind is ItemKind.MEASURE and entry.item in measure_ids)]
    others = [
        measure_id for measure_id, cost in EconomicsOnlyCosts.COSTS.items()
        if measure_id not in measure_ids and any(part.renewal is Renewal.REGISTER for part in cost.parts)
        and not any(entry.kind is ItemKind.MEASURE and entry.item == measure_id for entry in entries)
    ]
    return Whitelist(entries + [WhitelistEntry(ItemKind.MEASURE, measure_id, "listed by the test") for measure_id in others])


def built(
    request: Request, database: Optional[CostDatabase] = None, also_implemented: Sequence[str] = ()
) -> Tuple[Dict[str, ComponentCostFacts], List[ExistingAsset], EconomicContextResult]:
    """Build the economics-only subjects of *request*, with the measures of its package implemented.

    Args:
        request: The request.
        database: The cost database, the shipped one when None.
        also_implemented: Further measures off the list, whose part of the house is then kept and renewed.

    Returns:
        ``(facts by subject, register entries, result)``.
    """
    whitelist = acting_on(*also_implemented, *(measure.id for measure in request.measures))
    applied = apply(request, request.measures, whitelist)
    result = EconomicContextResult(context=EconomicContext())
    subjects, assets = EconomicsOnlyCosts(request, applied, House.envelope(), House.FLOOR_AREA_IN_M2, database, whitelist).build(result)
    return {item.subject: item.facts for item in subjects}, assets, result


def facts_of(
    entry: Mapping[str, Any], subject: Optional[str] = None, database: Optional[CostDatabase] = None, **inventory: Mapping[str, Any]
) -> ComponentCostFacts:
    """Return the facts of one subject of one added measure; the measure's own subject by default.

    Args:
        entry: The package measure to add.
        subject: The subject to return, for an add-on.
        database: The cost database, the shipped one when None.
        inventory: ``stage_zero`` and ``general`` changes, as `request_with` takes them.
    """
    facts, _assets, _result = built(request_with(entry, **inventory), database)
    return facts[subject or entry["id"]]


class TestTheTable:
    """Every economics-only measure states what it buys, in terms of the catalogue."""

    def test_the_table_covers_exactly_the_measures_priced_from_the_request(self) -> None:
        """These are the economics-only measures and two that the simulation knows too: the insulation of the hot-water tank and the air conditioner."""
        assert set(EconomicsOnlyCosts.COSTS) == set(EconomicsOnly.SPECS) | {"hot_water_tank_and_pipe_insulation", "air_conditioners"}

    @pytest.mark.parametrize("measure_id", sorted(EconomicsOnly.SPECS))
    def test_the_spec_s_priced_options_are_exactly_the_ones_a_part_reads(self, measure_id: str) -> None:
        """The report calls every ``priced_by`` option ``used``; the foundation insulation's material sets no class and no size, only the CO2, so it is none."""
        read = {name for part in EconomicsOnlyCosts.COSTS[measure_id].parts for name in (part.choice.option, part.when, part.option) if name}

        assert read == set(EconomicsOnly.SPECS[measure_id].priced_by)

    def test_an_air_conditioner_that_is_not_simulated_is_priced_by_the_options_its_part_reads(self) -> None:
        """Its type and its cooling points: the report calls both ``used``."""
        part, = EconomicsOnlyCosts.COSTS["air_conditioners"].parts
        assert (part.choice.option, part.option) == AirConditioning.PRICED_ONLY.priced_by

    @pytest.mark.parametrize(
        "measure_id, part",
        [(measure_id, part) for measure_id, cost in sorted(EconomicsOnlyCosts.COSTS.items()) for part in cost.parts if part.choice.option],
    )
    def test_every_value_of_a_choosing_option_has_its_class(self, measure_id: str, part: CostPart) -> None:
        """Each catalogue value names a class, and no class is named for a value the catalogue lacks; the simulated air conditioners have none."""
        option = CatalogueTable.option(measure_id, str(part.choice.option))

        assert option is not None and option.values is not None
        simulated = {"split", "multi_split", "vrf"} if measure_id == "air_conditioners" else set()
        assert set(part.choice.by_value) == set(option.values) - simulated

    def test_a_measure_is_acted_on_only_when_ireland_has_a_row_for_every_class_it_can_buy(self) -> None:
        """A measure off the list with one class unpriced would leave some Irish plans without their totals."""
        listed = {entry.item for entry in Whitelist.load().entries() if entry.kind is ItemKind.MEASURE and entry.when is None}
        database = CostDatabase()
        without_a_row = {
            measure_id: [asset_class.name for part in cost.parts for asset_class in part.choice.classes() if not database.has_device_entry(asset_class, "IE")]
            for measure_id, cost in EconomicsOnlyCosts.COSTS.items()
            if measure_id not in listed
        }

        assert without_a_row
        assert not {measure_id: classes for measure_id, classes in without_a_row.items() if classes}

    @pytest.mark.parametrize("measure_id", sorted(EconomicsOnlyCosts.COSTS))
    def test_every_area_basis_names_its_element_and_every_option_basis_its_option(self, measure_id: str) -> None:
        """An area basis without an element, or a stated size without an option, could not be read."""
        for part in EconomicsOnlyCosts.COSTS[measure_id].parts:
            if part.size in (SizeBasis.ELEMENT_AREA, SizeBasis.STATED_AREA, SizeBasis.ROOF_COVERING_AREA, SizeBasis.PERIMETER_AREA):
                assert part.element is not None
            if part.size in (SizeBasis.STATED_AREA, SizeBasis.CAPACITY, SizeBasis.COOLING_CAPACITY, SizeBasis.CARS_CHARGED_AT_HOME):
                assert part.option is not None

    def test_a_measure_that_buys_nothing_says_why(self) -> None:
        """A measure with no parts is costless, and its row's note says so."""
        assert [measure_id for measure_id, cost in EconomicsOnlyCosts.COSTS.items() if not cost.parts and cost.nothing_bought is None] == []

    def test_a_band_priced_measure_is_listed_until_the_request_band_is_reported_used(self) -> None:
        """The band of an area-sized measure is read here, but the report calls it read only for PRICED_FROM_REQUEST.

        While the list names the measure at measure level nothing reads the band, so the report's ``not_implemented_yet``
        line is true. The change that takes a measure off the list must add it to PRICED_FROM_REQUEST; this test fails
        until it does.
        """
        listed = {entry.item for entry in Whitelist.load().entries() if entry.kind is ItemKind.MEASURE}
        band_priced = {
            measure_id for measure_id, cost in EconomicsOnlyCosts.COSTS.items()
            if cost.parts and cost.parts[0].size in EconomicsOnlyCosts.AREA_BASES
        }

        assert band_priced - listed - EconomicContextBuilder.PRICED_FROM_REQUEST == set()


class TestWhatEachMeasureBuys:
    """Every measure, with typical options, against what it buys written out by hand."""

    #: The areas of the mockup's Building in m2: its windows, and a 1 m strip along the four sides of its 152.04 m2 floor.
    WINDOW_AREA_IN_M2 = 35.29
    FOUNDATION_STRIP_AREA_IN_M2 = 59.34
    ROOF_AREA_IN_M2 = 152.04

    #: Measure -> its options and what they buy: (subject, asset class, size, unit, count, bought once only).
    PURCHASES: ClassVar[Dict[str, Tuple[Dict[str, Any], List[Tuple[str, ComponentType, float, Units, int, bool]]]]] = {
        "facade_surface": (
            {"finish": "ventilated_facade", "hydrophobic_coating": True},
            [("facade_surface", ComponentType.VENTILATED_FACADE, 173.0, Units.SQUARE_METER, 1, False),
             ("facade_surface.hydrophobic_coating", ComponentType.FACADE_HYDROPHOBIC_COATING, 173.0, Units.SQUARE_METER, 1, False)],
        ),
        "roof_covering": (
            {"type_of_system": "metal", "reflective_paint": True},
            [("roof_covering", ComponentType.ROOF_COVERING_METAL, ROOF_AREA_IN_M2, Units.SQUARE_METER, 1, False),
             ("roof_covering.reflective_paint", ComponentType.ROOF_REFLECTIVE_PAINT, ROOF_AREA_IN_M2, Units.SQUARE_METER, 1, False)],
        ),
        "consumer_unit": ({}, [("consumer_unit", ComponentType.CONSUMER_UNIT, 1.0, Units.ANY, 1, False)]),
        "hygrothermal_assessment": (
            {"includes_mould_growth": True},
            [("hygrothermal_assessment", ComponentType.HYGROTHERMAL_ASSESSMENT, 1.0, Units.ANY, 1, True),
             ("hygrothermal_assessment.includes_mould_growth", ComponentType.MOULD_GROWTH_ASSESSMENT, 1.0, Units.ANY, 1, True)],
        ),
        "ventilation_concept": ({}, [("ventilation_concept", ComponentType.VENTILATION_CONCEPT, 1.0, Units.ANY, 1, True)]),
        "wooden_beam_end_survey": ({}, [("wooden_beam_end_survey", ComponentType.WOODEN_BEAM_END_SURVEY, 1.0, Units.ANY, 1, True)]),
        "airtightness_test": ({}, [("airtightness_test", ComponentType.AIRTIGHTNESS_TEST, 1.0, Units.ANY, 1, True)]),
        "overheating_risk_assessment": ({}, [("overheating_risk_assessment", ComponentType.OVERHEATING_RISK_ASSESSMENT, 1.0, Units.ANY, 1, True)]),
        "electrical_grid_capacity_check": (
            {}, [("electrical_grid_capacity_check", ComponentType.ELECTRICAL_GRID_CAPACITY_CHECK, 1.0, Units.ANY, 1, True)]
        ),
        "window_shading": (
            {"type_of_system": "inside_automatic", "area_in_m2": 12.5},
            [("window_shading", ComponentType.SHADING_INSIDE_AUTOMATIC, 12.5, Units.SQUARE_METER, 1, False)],
        ),
        "window_thermal_covers": (
            {}, [("window_thermal_covers", ComponentType.WINDOW_THERMAL_COVERS, WINDOW_AREA_IN_M2, Units.SQUARE_METER, 1, False)]
        ),
        "ventilation_system": (
            {"type_of_system": "mechanical_extract"},
            [("ventilation_system", ComponentType.MECHANICAL_EXTRACT_VENTILATION, 1.0, Units.ANY, 1, False)],
        ),
        "shallow_air_tightness_measures": (
            {}, [("shallow_air_tightness_measures", ComponentType.AIR_SEALING, 140.0, Units.SQUARE_METER, 1, False)]
        ),
        "diy_sealing_of_air_leaks": ({}, [("diy_sealing_of_air_leaks", ComponentType.DIY_AIR_LEAK_SEALING, 1.0, Units.ANY, 1, True)]),
        "chimney_removal": ({"extent": "internal"}, [("chimney_removal", ComponentType.CHIMNEY_REMOVAL_INTERNAL, 1.0, Units.ANY, 1, True)]),
        "dehumidifier": (
            {"type_of_system": "ventilating_dehumidifier"}, [("dehumidifier", ComponentType.DEHUMIDIFIER_VENTILATING, 1.0, Units.ANY, 1, False)]
        ),
        "hot_water_tank_and_pipe_insulation": (
            {}, [("hot_water_tank_and_pipe_insulation", ComponentType.HOT_WATER_TANK_AND_PIPE_INSULATION, 1.0, Units.ANY, 1, False)]
        ),
        "hydraulic_balancing": ({}, [("hydraulic_balancing", ComponentType.HYDRAULIC_BALANCING, 1.0, Units.ANY, 1, True)]),
        "radiator_reflector_panels": ({}, [("radiator_reflector_panels", ComponentType.RADIATOR_REFLECTOR_PANELS, 1.0, Units.ANY, 1, False)]),
        "low_energy_lighting": ({}, [("low_energy_lighting", ComponentType.LOW_ENERGY_LIGHTING, 1.0, Units.ANY, 1, False)]),
        "white_appliances": ({}, [("white_appliances", ComponentType.WHITE_APPLIANCES, 1.0, Units.ANY, 1, False)]),
        "air_conditioners": (
            {
                "type_of_system": "evaporative_cooling",
                "cooling_rating_points": [{"outdoor_temperature_in_celsius": 35, "efficiency": 3.0, "capacity_in_watt": 7000}],
            },
            [("air_conditioners", ComponentType.EVAPORATIVE_COOLER, 7.0, Units.KILOWATT, 1, False)],
        ),
        "temperature_control_system": (
            {"type_of_system": "smart_heating_control_system"},
            [("temperature_control_system", ComponentType.SMART_HEATING_CONTROLS, 1.0, Units.ANY, 1, False)],
        ),
        "other_electricity_generation": (
            {"rated_power_wind_in_watt": 2500, "rated_power_hydro_in_watt": 4000},
            [("other_electricity_generation.wind", ComponentType.WINDTURBINE, 2.5, Units.KILOWATT, 1, False),
             ("other_electricity_generation.hydro", ComponentType.SMALL_HYDRO_TURBINE, 4.0, Units.KILOWATT, 1, False)],
        ),
        "external_foundation_insulation": (
            {}, [("external_foundation_insulation", ComponentType.GROUND_EXTERNAL_INSULATION, FOUNDATION_STRIP_AREA_IN_M2, Units.SQUARE_METER, 1, False)]
        ),
        "vehicles": (
            {"cars": [{"drivetrain": "electric", "charging_location": "home"}, {"drivetrain": "electric", "charging_location": "mixed"}]},
            [("vehicles", ComponentType.HOME_CHARGER, 1.0, Units.ANY, 2, False)],
        ),
    }

    @pytest.mark.parametrize("measure_id", sorted(EconomicsOnlyCosts.COSTS))
    def test_a_measure_buys_what_is_written_here(self, measure_id: str) -> None:
        """A wrong class, unit, area or number of units in the table is a wrong price of the measure."""
        options, purchases = self.PURCHASES[measure_id]
        facts, _assets, _result = built(request_with({"id": measure_id, "options": options}))
        bought = [
            (subject, item.asset_class, round(item.size, 2), item.size_unit, item.count, item.one_off)
            for subject, item in facts.items() if not subject.startswith(CostPart.EXISTING_PREFIX)
        ]

        assert bought == purchases


class TestTheSizeBases:
    """Each basis sizes its part, and states where the size came from."""

    def test_an_element_area_is_the_area_the_building_simulates(self) -> None:
        """A facade render is priced over the 173 m2 of facade the Building carries, as the request states it."""
        facts = facts_of({"id": "facade_surface", "options": {"finish": "render_full_height"}})

        assert (facts.size, facts.size_unit, facts.count) == (173.0, Units.SQUARE_METER, 1)
        assert facts.stated_provenance["size"].origin is ParameterOrigin.REQUEST

    def test_a_stated_area_is_read_from_its_option(self) -> None:
        """A shading area the occurrence states sizes the part, and points at the option."""
        facts = facts_of({"id": "window_shading", "options": {"type_of_system": "inside_manual", "area_in_m2": 12.5}})

        assert (facts.size, facts.size_unit) == (12.5, Units.SQUARE_METER)
        assert facts.stated_provenance["size"].request_pointer == "/package/measures/4/options/area_in_m2"

    def test_an_unstated_area_falls_back_to_the_element(self) -> None:
        """Without ``area_in_m2`` the shading covers every window the Building simulates."""
        facts = facts_of({"id": "window_shading", "options": {"type_of_system": "inside_manual"}})

        assert facts.size == pytest.approx(House.envelope().area_of(ThermalElement.WINDOW))

    def test_a_roof_covering_over_an_unheated_attic_is_the_ceiling_over_the_cosine_of_the_pitch(self) -> None:
        """The roof element is then the top-floor ceiling; the covering above it is larger by 1 / cos 30°."""
        entry = {"id": "roof_covering", "options": {"type_of_system": "slate"}}
        plain = facts_of(entry)
        over_attic = facts_of(entry, general={"attic": "unconditioned"})

        assert over_attic.size == pytest.approx(plain.size / math.cos(math.radians(30.0)))
        assert over_attic.stated_provenance["size"].origin is ParameterOrigin.CONFIG_OVERRIDE

    def test_a_planned_insulation_of_the_attic_floor_makes_the_unstated_attic_a_cold_one(self) -> None:
        """The covering is sized as over a stated unheated attic, since only such an attic has a floor to insulate."""
        covering = {"id": "roof_covering", "options": {"type_of_system": "slate"}}
        document = request_with(covering, general={"attic": None}).document
        plain, _assets, _result = built(Request.parse(document))
        document["package"]["measures"].append(ProbeSet.package("rolled_out_attic_insulation"))
        with_attic, _assets, _result = built(Request.parse(document))

        assert with_attic["roof_covering"].size == pytest.approx(plain["roof_covering"].size / math.cos(math.radians(30.0)))

    def test_a_floor_area_basis_is_the_conditioned_floor_area(self) -> None:
        """Air sealing is priced per m2 of conditioned floor area, the request's field."""
        facts = facts_of({"id": "shallow_air_tightness_measures"})

        assert (facts.size, facts.size_unit) == (House.FLOOR_AREA_IN_M2, Units.SQUARE_METER)
        assert facts.stated_provenance["size"].request_pointer == "/home_inventory/building_config/general/conditioned_floor_area_in_m2"

    @pytest.mark.parametrize(
        "faces, pitch_in_degree",
        [
            ([{"azimuth_in_degree": 0, "tilt_in_degree": 40, "area_in_m2": 20.0}, {"azimuth_in_degree": 180, "tilt_in_degree": 45, "area_in_m2": 30.0}], 45.0),
            ([{"azimuth_in_degree": 0, "tilt_in_degree": 40}, {"azimuth_in_degree": 180, "tilt_in_degree": 45}], 40.0),
            ([{"azimuth_in_degree": 180, "tilt_in_degree": 0, "area_in_m2": 50.0}, {"azimuth_in_degree": 180, "tilt_in_degree": 90, "area_in_m2": 40.0}], 30.0),
            ([], 30.0),
        ],
        ids=["the largest face", "the first of faces without areas", "a garage roof and a wall are no pitched roof", "no face"],
    )
    def test_the_pitch_is_that_of_the_largest_roof_face_the_inventory_lists(self, faces: List[Dict[str, Any]], pitch_in_degree: float) -> None:
        """100 m2 of ceiling are 141 m2 of roof at the stated 45 degrees, and 115 m2 at the assumed 30."""
        document = request_with({"id": "roof_covering", "options": {"type_of_system": "slate"}}, general={"attic": "unconditioned"}).document
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"] = faces
        # The mockup plans modules on a face this list no longer has.
        document["package"]["measures"] = [measure for measure in document["package"]["measures"] if measure["id"] != "photovoltaic_system"]
        facts, _assets, _result = built(Request.parse(document))

        ceiling = House.envelope().area_of(ThermalElement.ROOF)
        assert ceiling is not None
        assert facts["roof_covering"].size == pytest.approx(ceiling / math.cos(math.radians(pitch_in_degree)))

    def test_a_perimeter_area_is_the_exposed_edge_times_a_metre(self) -> None:
        """Foundation insulation covers the ground floor's edge along the outer walls, 1.0 m high."""
        facts = facts_of({"id": "external_foundation_insulation"}, general={"basement": "none", "number_of_storeys": 2})

        assert facts.size == pytest.approx(House.envelope().exposed_edge_length_in_m(2) * 1.0)

    def test_a_capacity_is_the_stated_power_in_kilowatts(self) -> None:
        """A 3000 W wind turbine is 3 kW."""
        facts = facts_of({"id": "other_electricity_generation", "options": {"rated_power_wind_in_watt": 3000}}, "other_electricity_generation.wind")

        assert (facts.size, facts.size_unit, facts.asset_class) == (3.0, Units.KILOWATT, ComponentType.WINDTURBINE)

    def test_an_evaporative_cooler_is_sized_by_its_cooling_capacity_at_35_degrees(self) -> None:
        """Of 3.5 kW at 35 °C and 4.1 kW at 20 °C the unit is one of 3.5 kW, which is the size it is sold by."""
        points = [
            {"outdoor_temperature_in_celsius": 35, "efficiency": 3.0, "capacity_in_watt": 3500},
            {"outdoor_temperature_in_celsius": 20, "efficiency": 4.5, "capacity_in_watt": 4100},
        ]
        facts = facts_of({"id": "air_conditioners", "options": {"type_of_system": "evaporative_cooling", "cooling_rating_points": points}})

        assert (facts.size, facts.size_unit) == (3.5, Units.KILOWATT)

    def test_a_split_unit_without_a_component_is_refused(self) -> None:
        """A split unit is priced as its component; without one its price would be a second reading of the request."""
        with pytest.raises(TranslatorError, match="'air_conditioners' states type_of_system 'split', which is neither simulated nor priced"):
            built(request_with({"id": "air_conditioners", "options": {"type_of_system": "split"}}))

    def test_an_evaporative_cooler_without_a_cooling_capacity_is_unpriced(self) -> None:
        """No size is assumed for a unit HiSim does not simulate: it is one unit without a price, and the note says why."""
        facts, _assets, result = built(request_with({"id": "air_conditioners", "options": {"type_of_system": "evaporative_cooling"}}))

        assert (facts["air_conditioners"].size, facts["air_conditioners"].size_unit) == (1.0, Units.KILOWATT)
        assert "states no cooling_rating_points" in result.subject_notes["air_conditioners"]
        assert facts["air_conditioners"].price_is_unknown
        # The cost engine stops when a size is not in the unit of the class's row.
        row = UnknownAge.database().get_device_entry(ComponentType.EVAPORATIVE_COOLER, 2026, "IE")
        assert facts["air_conditioners"].size_unit is row.size_unit

    def test_an_evaporative_cooler_is_priced_by_the_capacity_it_states(self) -> None:
        """It is not simulated, but its cooling point says how large it is."""
        points = [{"outdoor_temperature_in_celsius": 35, "efficiency": 12.0, "capacity_in_watt": 4000}]
        facts = facts_of({"id": "air_conditioners", "options": {"type_of_system": "evaporative_cooling", "cooling_rating_points": points}})

        assert (facts.asset_class, facts.size, facts.size_unit) == (ComponentType.EVAPORATIVE_COOLER, 4.0, Units.KILOWATT)

    def test_one_unit_is_one_unit(self) -> None:
        """A consumer unit is one unit, priced per unit."""
        facts = facts_of({"id": "consumer_unit"})

        assert (facts.size, facts.size_unit, facts.count) == (1.0, Units.ANY, 1)

    def test_a_home_charger_is_bought_per_electric_car_charged_at_home(self) -> None:
        """Two electric cars charged at home or mixed need two chargers; a car charged at work and a diesel need none."""
        cars = [
            {"drivetrain": "electric", "charging_location": "home"},
            {"drivetrain": "electric", "charging_location": "mixed"},
            {"drivetrain": "electric", "charging_location": "work"},
            {"drivetrain": "diesel", "charging_location": "home"},
        ]
        facts = facts_of({"id": "vehicles", "options": {"cars": cars}})

        assert (facts.asset_class, facts.count) == (ComponentType.HOME_CHARGER, 2)

    @pytest.mark.parametrize(
        "before, after, chargers",
        [
            pytest.param([], ["home"], 1, id="no car before"),
            pytest.param(["home"], ["home"], 0, id="the same car before"),
            pytest.param(["home"], ["home", "mixed"], 1, id="one more car than before"),
            pytest.param(["work"], ["home"], 1, id="the car before is not charged at home"),
            pytest.param(["home", "home"], ["home"], 0, id="fewer cars than before"),
        ],
    )
    def test_a_charger_is_bought_only_beyond_the_cars_already_charged_at_home(self, before: List[str], after: List[str], chargers: int) -> None:
        """A plan lists every car after the measure; a car charged at home before has its charger already. ``none`` is no car."""
        cars_before, cars_after = ([{"drivetrain": "electric", "charging_location": place} for place in places] for places in (before, after))
        request = request_with({"id": "vehicles", "options": {"cars": cars_after}}, stage_zero={"vehicles": {"cars": cars_before} if before else "none"})
        facts, _assets, result = built(request)

        assert [item.count for item in facts.values()] == ([chargers] if chargers else [])
        assert result.costless_subjects == ([] if chargers else ["vehicles"])
        assert EconomicsOnlyCosts.home_chargers_bought({"cars": cars_after}, {"cars": cars_before}, "cars") == chargers

    @pytest.mark.parametrize(
        "stage_zero, says_nothing",
        [
            pytest.param({}, True, id="no key"),
            pytest.param({"vehicles": None}, True, id="null"),
            pytest.param({"vehicles": {}}, True, id="an occurrence without cars"),
            pytest.param({"vehicles": "none"}, False, id="the household has no car"),
            pytest.param({"vehicles": {"cars": [{"drivetrain": "diesel"}]}}, False, id="a diesel car"),
        ],
    )
    def test_a_household_whose_cars_nobody_stated_has_none_and_the_note_says_so(self, stage_zero: Dict[str, Any], says_nothing: bool) -> None:
        """The charger is priced in every case; without the note a reader could not tell an assumption from a statement."""
        cars = {"cars": [{"drivetrain": "electric", "charging_location": "home"}]}
        facts, _assets, result = built(request_with({"id": "vehicles", "options": cars}, stage_zero=stage_zero), RowsFor(ComponentType.HOME_CHARGER))

        assert (facts["vehicles"].count, facts["vehicles"].price_is_unknown) == (1, False)
        assert ("the inventory states no cars and none were assumed" in result.subject_notes.get("vehicles", "")) is says_nothing

    @pytest.mark.parametrize("occurrence", [{}, {"options": {}}])
    def test_a_plan_that_carries_the_vehicles_measure_without_its_cars_is_refused(self, occurrence: Dict[str, Any]) -> None:
        """Such a plan was read as one without cars: no charger, and a note that it charges no more cars than before."""
        with pytest.raises(RequestError) as refusal:
            request_with({"id": "vehicles", **occurrence})

        assert [(problem.path, problem.code) for problem in refusal.value.problems] == [
            ("package.measures[4].options.cars", ProblemCode.MEASURE_OPTION_MISSING)
        ]

    def test_a_planned_car_without_a_drivetrain_is_refused(self) -> None:
        """Nobody could say whether it needs a home charger; a car the house already has may leave its drivetrain out."""
        cars = {"cars": [{"drivetrain": "electric"}, {"charging_location": "home"}]}
        with pytest.raises(RequestError) as refusal:
            request_with({"id": "vehicles", "options": cars}, stage_zero={"vehicles": cars})

        assert [(problem.path, problem.code) for problem in refusal.value.problems] == [
            ("package.measures[4].options.cars[1].drivetrain", ProblemCode.MEASURE_OPTION_MISSING)
        ]

    def test_no_electric_car_charged_at_home_buys_nothing(self) -> None:
        """The measure is then costless, with the note that HiSim does not price the car."""
        facts, _assets, result = built(request_with({"id": "vehicles", "options": {"cars": [{"drivetrain": "diesel", "charging_location": "home"}]}}))

        assert facts == {}
        assert result.costless_subjects == ["vehicles"]
        assert "does not price the car" in result.subject_notes["vehicles"]

    def test_a_flat_amount_is_one_job(self) -> None:
        """An assessment is one job, priced as a whole."""
        facts = facts_of({"id": "ventilation_concept"})

        assert (facts.size, facts.size_unit, facts.count) == (1.0, Units.ANY, 1)

    def test_a_measure_on_an_element_the_house_lacks_is_refused(self) -> None:
        """The envelope's rule: thermal covers for windows the house does not have are a wrong request."""
        request = request_with({"id": "window_thermal_covers"})
        applied = apply(request, request.measures, acting_on("window_thermal_covers"))
        without_windows = SimulatedEnvelope({**House.BUILDING, "window_area_in_m2": 0.0}, House.DESIGN_TEMPERATURE_IN_CELSIUS)
        with pytest.raises(TranslatorError, match="the house has none"):
            EconomicsOnlyCosts(request, applied, without_windows, House.FLOOR_AREA_IN_M2).build(EconomicContextResult(context=EconomicContext()))


class TestTheRenewalRules:
    """A part the house has enters the register; a new addition does not; a one-off purchase is never renewed."""

    def test_an_assessment_is_bought_once(self) -> None:
        """Every part of an assessment is one-off, its add-on too."""
        facts, _assets, _result = built(request_with({"id": "hygrothermal_assessment", "options": {"includes_mould_growth": True}}))

        assert {subject: item.one_off for subject, item in facts.items()} == {
            "hygrothermal_assessment": True, "hygrothermal_assessment.includes_mould_growth": True,
        }

    def test_a_renewed_part_is_not_one_off(self) -> None:
        """A facade render wears out and is bought again."""
        assert not facts_of({"id": "facade_surface", "options": {"finish": "render_full_height"}}).one_off

    def test_a_part_every_house_has_enters_the_register_at_mid_life(self) -> None:
        """The facade's finish is registered at mid-life, replaced by any new finish at the full like-for-like share."""
        _facts, assets, result = built(request_with({"id": "facade_surface", "options": {"finish": "render_full_height"}}), RowsFor(ComponentType.FACADE_RENDER))

        assert [(asset.asset_class, asset.size, asset.anyway_share, asset.installation_year_origin) for asset in assets] == [
            (ComponentType.FACADE_RENDER, 173.0, 1.0, InstallationYearOrigin.MID_LIFE_DEFAULT)
        ]
        assert set(assets[0].replaced_by_asset_classes) == set(EconomicsOnlyCosts.FACADE_FINISHES.values())
        assert any(path.endswith("facade_surface.installation_year") for path, _year, _note in result.approximations)

    def test_a_stated_installation_year_dates_the_registered_part_of_the_house_s_own_class(self) -> None:
        """A slate roof of 1990 replaced by clay tiles: the register holds the slate, dated 1990 from the request."""
        request = request_with(
            {"id": "roof_covering", "options": {"type_of_system": "clay_tiles"}},
            stage_zero={"roof_covering": {"type_of_system": "slate", "installation_year": 1990}},
        )
        facts, assets, _result = built(request, RowsFor(ComponentType.ROOF_COVERING_SLATE, ComponentType.ROOF_COVERING_CLAY_TILES))

        assert facts["roof_covering"].asset_class is ComponentType.ROOF_COVERING_CLAY_TILES
        assert [(asset.asset_class, asset.installation_year, asset.installation_year_origin) for asset in assets] == [
            (ComponentType.ROOF_COVERING_SLATE, 1990, InstallationYearOrigin.REQUEST)
        ]
        assert assets[0].installation_year_request_pointer == "/home_inventory/already_performed_measures/roof_covering/installation_year"

    def test_a_part_the_house_may_lack_is_registered_only_when_the_inventory_states_it(self) -> None:
        """A ventilation system replaces the house's extract fans; a house without one gets a new system."""
        entry = {"id": "ventilation_system", "options": {"type_of_system": "mechanical_ventilation_with_heat_recovery"}}
        rows = RowsFor(ComponentType.VENTILATION_SYSTEM, ComponentType.MECHANICAL_EXTRACT_VENTILATION)
        _facts, without, _result = built(request_with(entry), rows)
        _facts, present, _result = built(request_with(entry, stage_zero={"ventilation_system": {"type_of_system": "mechanical_extract"}}), rows)

        assert not without
        assert [asset.asset_class for asset in present] == [ComponentType.MECHANICAL_EXTRACT_VENTILATION]

    def test_a_new_addition_has_no_register_entry(self) -> None:
        """Air sealing is new to the house: no counterpart, renewed at the end of its life."""
        facts, assets, _result = built(request_with({"id": "shallow_air_tightness_measures"}))

        assert (assets, facts["shallow_air_tightness_measures"].one_off) == ([], False)

    def test_a_counterpart_without_a_row_stays_out_of_the_register_and_the_note_says_so(self) -> None:
        """The engine could price neither the removal nor the renewal of a ventilated facade it has no row for."""
        request = request_with(
            {"id": "facade_surface", "options": {"finish": "render_full_height"}}, stage_zero={"facade_surface": {"finish": "ventilated_facade"}}
        )
        _facts, assets, result = built(request, RowsFor(ComponentType.FACADE_RENDER))

        assert not assets
        assert "VENTILATED_FACADE" in result.subject_notes["facade_surface"]
        assert "without the anyway-cost credit" in result.subject_notes["facade_surface"]


class TestThePrice:
    """The request's band, else the cost database's row, else unpriced with the missing row named."""

    def test_an_area_measure_with_a_band_is_priced_over_its_area(self) -> None:
        """20 to 40 EUR/m2 over 173 m2 of facade, citing the band."""
        facts = facts_of({"id": "facade_surface", "options": {"finish": "render_full_height"}, "cost": House.BAND}, database=RowsFor(ComponentType.FACADE_RENDER))
        investment = facts.investment_cost_override_in_euro

        assert investment is not None
        assert (investment.minimum, investment.best_estimate, investment.maximum) == pytest.approx((3460.0, 5190.0, 6920.0))
        assert facts.stated_provenance["investment_cost_override_in_euro"].request_pointer == "/package/measures/4/cost"
        assert not facts.price_is_unknown

    def test_a_band_prices_a_class_without_a_row(self) -> None:
        """The missing row made the subject unpriced although the request states 20 to 40 EUR/m2; only its life and CO2 are missing."""
        facts, _assets, result = built(request_with({"id": "facade_surface", "options": {"finish": "render_full_height"}, "cost": House.BAND}), RowsFor())
        render, note = facts["facade_surface"], result.subject_notes["facade_surface"]

        assert render.investment_cost_override_in_euro is not None
        assert render.investment_cost_override_in_euro.best_estimate == pytest.approx(5190.0)
        assert not render.price_is_unknown and result.unpriced_subjects == []
        assert (render.lifetime_override_in_years, render.lifetime_is_engine_fallback, render.embodied_co2_override_in_kg) == (20.0, True, 0.0)
        assert "service life is the engine's fallback of 20 years" in note and "embodied CO2" in note
        assert "investment of zero" not in note

    def test_a_class_with_a_row_is_priced_by_the_row(self) -> None:
        """Air sealing has an Irish row: the facts carry no price of their own."""
        facts = facts_of({"id": "shallow_air_tightness_measures"})

        assert (facts.investment_cost_override_in_euro, facts.price_is_unknown) == (None, False)

    def test_the_tank_insulation_is_one_job_and_simulated(self) -> None:
        """Its price is a row of the cost database, and its savings are in the energy bill, so it is no economics-only measure."""
        facts = facts_of({"id": "hot_water_tank_and_pipe_insulation"})

        assert (facts.asset_class, facts.size, facts.one_off) == (ComponentType.HOT_WATER_TANK_AND_PIPE_INSULATION, 1.0, False)
        assert not facts.price_is_unknown
        assert "hot_water_tank_and_pipe_insulation" not in EconomicsOnly.SPECS

    def test_a_class_without_a_row_is_unpriced_and_names_the_missing_row(self) -> None:
        """A database without a chimney row: zero investment flagged unknown, the engine's fallback life, the row named."""
        facts, _assets, result = built(request_with({"id": "chimney_removal", "options": {"extent": "internal"}}), RowsFor())
        chimney = facts["chimney_removal"]

        assert chimney.asset_class is ComponentType.CHIMNEY_REMOVAL_INTERNAL
        assert chimney.price_is_unknown and chimney.lifetime_is_engine_fallback
        assert chimney.lifetime_override_in_years == ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS
        assert result.unpriced_subjects == ["chimney_removal"]
        assert "no row for CHIMNEY_REMOVAL_INTERNAL in IE" in result.subject_notes["chimney_removal"]

    def test_the_consumer_unit_is_priced_as_the_whole_electrical_job(self) -> None:
        """Its note says the price covers the box and the installation behind it, not the box alone."""
        _facts, _assets, result = built(request_with({"id": "consumer_unit"}))

        assert "the consumer unit (fuse box) and the electrical installation behind it" in result.subject_notes["consumer_unit"]

    def test_a_class_nothing_chooses_is_the_default_and_approximated(self) -> None:
        """A dehumidifier of no stated type is a stand-alone one, and the report says it chose."""
        facts, _assets, result = built(request_with({"id": "dehumidifier"}))

        assert facts["dehumidifier"].asset_class is ComponentType.DEHUMIDIFIER_STAND_ALONE
        assert [(path, value) for path, value, _note in result.approximations] == [("package.measures[4].options.type_of_system", "DEHUMIDIFIER_STAND_ALONE")]

    def test_the_house_s_own_value_chooses_the_class_of_a_like_for_like_renewal(self) -> None:
        """A roof covering that states no type renews the house's slate as slate."""
        facts = facts_of({"id": "roof_covering"}, stage_zero={"roof_covering": {"type_of_system": "slate"}})

        assert facts.asset_class is ComponentType.ROOF_COVERING_SLATE


class TestTheEngine:
    """The engine prices every subject the step builds, from the shipped Irish data."""

    PARAMETERS = EconomicParameters(country="IE", price_basis_year=2026)

    def resolve(self, subject: str, facts: ComponentCostFacts, register: Optional[ExistingAssetRegister] = None, brownfield: bool = False) -> Any:
        """Resolve one subject at 2026 against the shipped database."""
        context = InstallationContext.BROWNFIELD if brownfield else InstallationContext.GREENFIELD
        return resolve_device(subject, facts, context, register, ProvenanceLedger(), CostDatabase(), self.PARAMETERS, 2026, 2026)

    def test_air_sealing_costs_the_row_s_price_over_the_floor_area(self) -> None:
        """140 m2 at the row's 4 to 45 EUR/m2."""
        costing = self.resolve("shallow_air_tightness_measures", facts_of({"id": "shallow_air_tightness_measures"}))

        assert (costing.device_cost.minimum, costing.device_cost.maximum) == pytest.approx((140.0 * 4.0, 140.0 * 45.0))

    @pytest.mark.parametrize(
        "measure_id, area_in_m2",
        [("shallow_air_tightness_measures", 140.0), ("external_foundation_insulation", TestWhatEachMeasureBuys.FOUNDATION_STRIP_AREA_IN_M2)],
    )
    def test_a_band_of_the_request_wins_over_the_row_of_a_measure_priced_per_m2(self, measure_id: str, area_in_m2: float) -> None:
        """Both classes have an Irish row; a request's 20 to 40 EUR/m2 would be ignored if the row were read first."""
        request = request_with({"id": measure_id, "cost": House.BAND})
        facts = built(request)[0][measure_id]
        costing = self.resolve(measure_id, facts)

        assert CostDatabase().has_device_entry(facts.asset_class, "IE")
        assert (costing.device_cost.minimum, costing.device_cost.maximum) == pytest.approx((20.0 * area_in_m2, 40.0 * area_in_m2), abs=0.5)
        assert facts.stated_provenance["investment_cost_override_in_euro"].request_pointer == "/package/measures/4/cost"
        assert ("package.measures[4].cost", House.BAND, True) in EconomicContextBuilder.cost_blocks(request.document)

    def test_an_unpriced_subject_without_a_row_resolves_at_zero(self) -> None:
        """The overrides a rowless class needs are all there, so the engine books it rather than failing."""
        facts, _assets, _result = built(request_with({"id": "wooden_beam_end_survey"}), RowsFor())

        assert facts
        for subject, item in facts.items():
            assert self.resolve(subject, item).device_cost.maximum == 0.0

    def test_the_engine_books_a_band_without_a_row(self) -> None:
        """No row for window covers in the shipped data: the engine books the band over the 35.29 m2 of windows and no maintenance."""
        facts = facts_of({"id": "window_thermal_covers", "cost": House.BAND})
        costing = self.resolve("window_thermal_covers", facts)

        assert (costing.device_cost.minimum, costing.device_cost.maximum) == pytest.approx((20.0 * 35.29, 40.0 * 35.29), abs=0.5)
        assert costing.maintenance_rate.maximum == 0.0

    def test_a_registered_ventilation_system_is_replaced_and_its_removal_priced(self) -> None:
        """A heat-recovery system of 2010 the house has is the asset the new one replaces."""
        entry = {"id": "ventilation_system", "options": {"type_of_system": "mechanical_ventilation_with_heat_recovery"}}
        stated = {"ventilation_system": {"type_of_system": "mechanical_ventilation_with_heat_recovery", "installation_year": 2010}}
        facts, assets, _result = built(request_with(entry, stage_zero=stated))
        costing = self.resolve("ventilation_system", facts["ventilation_system"], ExistingAssetRegister(assets=assets), brownfield=True)

        assert (assets[0].installation_year, costing.is_new_investment, costing.replaced_asset) == (2010, True, assets[0])


class TestTheBuilder:
    """The builder puts the subjects into the economic context, and only for measures a stage acts on."""

    ENTRIES = ({"id": "consumer_unit"}, {"id": "diy_sealing_of_air_leaks"})

    @staticmethod
    def listing(*measure_ids: str) -> Whitelist:
        """Return the committed list with a measure-level entry for each of *measure_ids*."""
        entries = [WhitelistEntry(kind=ItemKind.MEASURE, item=measure_id, note="Listed by this test.", deliberate="A test.") for measure_id in measure_ids]
        return Whitelist([*acting_on(*measure_ids).entries(), *entries])

    @staticmethod
    def build(request: Request, whitelist: Whitelist) -> EconomicContextResult:
        """Build the whole context of *request* under *whitelist*."""
        applied = apply(request, request.measures, whitelist)
        return EconomicContextBuilder(
            request, applied, dict(House.BUILDING), heating_reference_temperature_in_celsius=House.DESIGN_TEMPERATURE_IN_CELSIUS, whitelist=whitelist
        ).build()

    def test_a_listed_measure_has_no_subject_so_no_calculation_changes(self) -> None:
        """With both measures on the list they are ``not_implemented_yet``: no subject, no fact, no register entry."""
        result = self.build(request_with(*self.ENTRIES), self.listing("consumer_unit", "diy_sealing_of_air_leaks"))

        assert {"consumer_unit", "diy_sealing_of_air_leaks"} & set(result.subjects) == set()

    def test_an_acted_on_measure_s_subject_is_in_the_context(self) -> None:
        """Without the entries both subjects are cost facts of the context, each named by its measure."""
        result = self.build(request_with(*self.ENTRIES), acting_on("consumer_unit", "diy_sealing_of_air_leaks"))
        subjects = {item.subject for item in result.context.extra_cost_facts}

        assert {"consumer_unit", "diy_sealing_of_air_leaks"} <= subjects
        assert result.subjects["consumer_unit"] == "consumer_unit"


class TestTheExposedEdge:
    """The length of the outer walls along the ground, which sizes a foundation insulation."""

    @staticmethod
    def envelope(archetype: str, floor_area_in_m2: float, **areas: float) -> SimulatedEnvelope:
        """Return the envelope of one Irish archetype with a floor area and, where given, stated element areas."""
        config = {"building_code": f"IE.N.{archetype}.Gen.ReEx.001.001", "absolute_conditioned_floor_area_in_m2": floor_area_in_m2, "number_of_apartments": 1, **areas}
        return SimulatedEnvelope(config, House.DESIGN_TEMPERATURE_IN_CELSIUS)

    def test_a_terraced_house_has_only_its_two_exposed_sides(self) -> None:
        """(39.28 + 10.40 + 1.81) m2 of facade, windows and door on 2 storeys of 2.5 m are 10.3 m, not the 25.7 m around a square of 41 m2."""
        assert self.envelope("TH.08", 69.7).exposed_edge_length_in_m(None) == pytest.approx(10.298)

    def test_a_bungalow_is_exposed_all_around(self) -> None:
        """(82.06 + 11.11 + 3.68) m2 on one storey of 2.5 m are 38.7 m."""
        assert self.envelope("SFH.08", 75.0).exposed_edge_length_in_m(None) == pytest.approx(38.74)

    def test_a_stated_facade_and_stated_storeys_are_the_house_s_own_shape(self) -> None:
        """Two storeys of 10 m x 7 m have 34 m of edge; 140 m2 of facade beside the archetype's windows give 35.7 m."""
        assert self.envelope("SFH.05", 140.0, facade_area_in_m2=140.0).exposed_edge_length_in_m(2) == pytest.approx(35.71, abs=0.01)

    def test_one_of_the_two_alone_leaves_the_archetype_s_shape(self) -> None:
        """140 m2 of facade on the archetype's single storey would be no house; nor would its walls on two storeys."""
        archetype = self.envelope("SFH.05", 140.0).exposed_edge_length_in_m(None)

        assert self.envelope("SFH.05", 140.0, facade_area_in_m2=140.0).exposed_edge_length_in_m(None) == archetype
        assert self.envelope("SFH.05", 140.0).exposed_edge_length_in_m(2) == archetype


class TestTheStaticParts:
    """The table's building blocks and the two readers of the occurrence's options."""

    def test_a_choice_lists_its_default_first_and_every_class_once(self) -> None:
        """The register's ``replaced_by_asset_classes`` is this list."""
        choice = ClassChoice("extent", {"complete": ComponentType.CHIMNEY_REMOVAL_COMPLETE, "internal": ComponentType.CHIMNEY_REMOVAL_INTERNAL},
                             ComponentType.CHIMNEY_REMOVAL_COMPLETE)

        assert choice.classes() == [ComponentType.CHIMNEY_REMOVAL_COMPLETE, ComponentType.CHIMNEY_REMOVAL_INTERNAL]

    def test_a_main_part_is_named_by_the_measure_and_an_add_on_beside_it(self) -> None:
        """``roof_covering`` and ``roof_covering.reflective_paint``."""
        main, paint = EconomicsOnlyCosts.COSTS["roof_covering"].parts

        assert (main.subject("roof_covering"), paint.subject("roof_covering")) == ("roof_covering", "roof_covering.reflective_paint")

    @pytest.mark.parametrize(
        "options, expected",
        [({}, [True, False]), ({"reflective_paint": False}, [True, False]), ({"reflective_paint": True}, [True, True])],
    )
    def test_an_add_on_is_bought_when_its_option_is_true(self, options: Dict[str, Any], expected: List[bool]) -> None:
        """The covering always, the paint only with ``reflective_paint: true``."""
        measure = Measure.of_occurrence("roof_covering", options, stage_zero=False)

        assert [EconomicsOnlyCosts.applies(measure, part, None) for part in EconomicsOnlyCosts.COSTS["roof_covering"].parts] == expected

    def test_a_power_switches_its_generator_on(self) -> None:
        """A stated wind power buys the turbine; an unstated hydro power buys no hydro turbine."""
        measure = Measure.of_occurrence("other_electricity_generation", {"rated_power_wind_in_watt": 2500}, stage_zero=False)

        assert [EconomicsOnlyCosts.applies(measure, part, None) for part in EconomicsOnlyCosts.COSTS["other_electricity_generation"].parts] == [True, False]

    @pytest.mark.parametrize(
        "cars, expected",
        [
            (None, 0),
            ([], 0),
            ([{"drivetrain": "electric", "charging_location": "home"}, {"drivetrain": "electric", "charging_location": "work"}], 1),
            ([{"drivetrain": "gasoline", "charging_location": "home"}, "not a car"], 0),
        ],
    )
    def test_the_cars_charged_at_home_are_counted(self, cars: Any, expected: int) -> None:
        """Only electric cars charged at home or mixed count."""
        assert EconomicsOnlyCosts.cars_charged_at_home(cars) == expected

    def test_the_renewal_rules_and_size_bases_are_closed_sets(self) -> None:
        """A new rule or basis needs its handling here and a test; the sets are the documented ones."""
        assert [rule.value for rule in Renewal] == ["register", "register_when_present", "new", "one_off"]
        assert len(SizeBasis) == 10

    @pytest.mark.parametrize(
        "block, expected",
        [({"installation_year": 2008}, 2008), ({"installation_year": 2008.0}, 2008), ({"installation_year": True}, None),
         ({"installation_year": 2008.5}, None), ({}, None), ("none", None), (None, None)],
    )
    def test_a_stated_year_is_an_integral_number_that_is_no_boolean(self, block: Any, expected: Optional[int]) -> None:
        """`UnknownAge.stated_year`, which dates the register's parts and the economics-only counterparts alike."""
        assert UnknownAge.stated_year(block) == expected
