"""The translator states where the values it hands the cost engine come from, the request's price band source included.

Cost provenance spec §4.5 and D13: a price band the request carries is recorded as a REQUEST value citing the band's
own `source`, which the translator used to drop; an element's area is the request's when the request states it and
the Building's simulated TABULA area otherwise; the floor area that stands in for the living area is the request's.
"""

from typing import Any, Dict

import pytest

from hisim.economics.calculators.context_resolution import RegisterStatement
from hisim.economics.facts import InstallationYearOrigin
from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.economics.subsidies import SubsidyContext
from hisim.economics.uncertainty import UncertainValue
from hisim.renovisor.cost_origins import RequestCostBand, RequestCostOrigins
from hisim.renovisor.economics import EconomicContextBuilder
from hisim.renovisor.envelope import LayerAttributes
from hisim.renovisor.envelope_cost_overlay import PricedLayer
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.vocabulary import ThermalElement

from tests.renovisor.test_economics_context import _builder, _mockup

pytestmark = pytest.mark.base


class TestRequestCostBand:
    """`RequestCostBand.of_block`: one measure's band in euro per square metre, with its source."""

    def test_a_block_with_both_ends_and_a_source_is_read(self):
        """The two ends become floats; the source is kept as stated."""
        band = RequestCostBand.of_block({"min_in_euro_per_m2": 100, "max_in_euro_per_m2": 200.5, "source": "materials.yaml"})
        assert band == RequestCostBand(minimum_in_euro_per_m2=100.0, maximum_in_euro_per_m2=200.5, source="materials.yaml")

    @pytest.mark.parametrize(
        "block",
        [
            None,
            "a price",
            {},
            {"min_in_euro_per_kwp": 900, "max_in_euro_per_kwp": 1200, "source": "x"},
            {"min_in_euro_per_m2": 100, "source": "x"},
            {"min_in_euro_per_m2": True, "max_in_euro_per_m2": 200, "source": "x"},
        ],
    )
    def test_a_block_without_a_band_per_square_metre_prices_nothing(self, block):
        """No block, a per-kWp block or half a band leaves the measure unpriced."""
        assert RequestCostBand.of_block(block) is None

    @pytest.mark.parametrize("source", [None, "", "   ", 7])
    def test_a_band_without_its_source_is_refused(self, source):
        """The schema requires the source; a band without one would be recorded with nothing behind it."""
        block = {"min_in_euro_per_m2": 100, "max_in_euro_per_m2": 200, "source": source}
        with pytest.raises(ValueError, match="source"):
            RequestCostBand.of_block(block)

    def test_the_investment_it_prices_is_a_request_value_citing_its_source(self):
        """Origin REQUEST, the band's source as source text, pointing at the band; the override source stays the detail."""
        statement = RequestCostBand(100.0, 200.0, "materials.yaml measure_costs").investment_provenance("package.measures[2]")
        assert statement == StatedProvenance(ParameterOrigin.REQUEST, source_text="materials.yaml measure_costs", request_pointer="/package/measures/2/cost")

    def test_the_builder_reads_the_keys_the_request_checks(self):
        """The translator and the request's semantic checks read the same two keys."""
        assert (EconomicContextBuilder.COST_MINIMUM_KEY, EconomicContextBuilder.COST_MAXIMUM_KEY) == (RequestCostBand.MINIMUM_KEY, RequestCostBand.MAXIMUM_KEY)
        assert EconomicContextBuilder.COST_SOURCE_KEY == RequestCostBand.SOURCE_KEY == "source"


class TestRequestCostOrigins:
    """`RequestCostOrigins`: the origins of the areas and of the economic context's facts."""

    def test_a_stated_area_is_the_requests(self):
        """The source text names the request field; the detail is what the override source says."""
        statement = RequestCostOrigins.element_area(ThermalElement.FACADE, True)
        path = InventoryPaths.element_field(ThermalElement.FACADE, RequestCostOrigins.ELEMENT_AREA_KEY)
        assert (statement.origin, statement.source_text, statement.detail) == (
            ParameterOrigin.REQUEST, f"the calculation request ({path})", f"the element's area as the request states it ({path})",
        )
        assert statement.request_pointer == "/home_inventory/building_config/envelope_details/facade/area_in_m2"

    def test_an_area_the_request_leaves_out_is_the_buildings(self):
        """The Building scales its TABULA row, which is a simulation output, not a request value."""
        statement = RequestCostOrigins.element_area(ThermalElement.FACADE, False)
        assert (statement.origin, statement.source_text) == (ParameterOrigin.SIMULATION_OUTPUT, None)
        assert statement.detail == RequestCostOrigins.area_origin(ThermalElement.FACADE, False)

    def test_the_area_origin_names_the_requests_area_field_either_way(self):
        """A stated and a TABULA area both name the leaf, in the words of their own template."""
        path = InventoryPaths.element_field(ThermalElement.ROOF, RequestCostOrigins.ELEMENT_AREA_KEY)
        assert RequestCostOrigins.area_origin(ThermalElement.ROOF, True) == RequestCostOrigins.AREA_STATED_ORIGIN.format(path=path)
        assert RequestCostOrigins.area_origin(ThermalElement.ROOF, False) == RequestCostOrigins.AREA_TABULA_ORIGIN.format(path=path)

    def test_the_floor_areas_are_the_requests_and_a_purchased_size_only_when_declared(self):
        """Both areas name the conditioned floor area field; the living area says it stands in."""
        origins = RequestCostOrigins.context(False)
        assert set(origins) == {"heated_floor_area_in_m2", "living_area_in_m2"}
        assert origins["living_area_in_m2"].source_text == f"the calculation request ({InventoryPaths.CONDITIONED_FLOOR_AREA})"
        assert origins["living_area_in_m2"].detail == RequestCostOrigins.LIVING_AREA_DETAIL
        assert {origins[name].request_pointer for name in ("heated_floor_area_in_m2", "living_area_in_m2")} == {
            "/home_inventory/building_config/general/conditioned_floor_area_in_m2"
        }
        assert "purchased_sizes_by_subject" in RequestCostOrigins.context(True)

    def test_a_battery_capacity_is_the_translators_computation(self):
        """The rated capacity is computed from two request fields: the translator's CONFIG_OVERRIDE, with no pointer."""
        capacity = RequestCostOrigins.context(True)["purchased_sizes_by_subject"]
        assert (capacity.origin, capacity.request_pointer) == (ParameterOrigin.CONFIG_OVERRIDE, None)
        assert capacity.source_text == RequestCostOrigins.TRANSLATOR_COMPUTATION.format(what=RequestCostOrigins.BATTERY_CAPACITY)

    def test_the_translator_computation_says_what_it_computed(self):
        """A computed value is the translator's CONFIG_OVERRIDE whose source text names the computation."""
        statement = RequestCostOrigins.translator_computation("the sum of two fields")
        assert (statement.origin, statement.request_pointer, statement.detail) == (ParameterOrigin.CONFIG_OVERRIDE, None, None)
        assert statement.source_text == "the translator's computation from the calculation request: the sum of two fields"

    @pytest.mark.parametrize("stated", [0.9, 0.9000004])
    def test_a_u_value_the_package_states_points_at_its_option_and_the_rest_are_computations(self, stated: float):
        """The windows' stated U-value is a REQUEST pointing at its option, also where it is published with six decimals.

        A placement and a facade's U-value are not.
        """
        document = {"package": {"measures": [{"id": "external_insulation"}, {"id": "windows", "options": {"u_value_in_watt_per_m2_per_kelvin": stated}}]}}
        attributes: Dict[str, Dict[str, Any]] = {
            "windows": {"achieved_u_value_in_watt_per_m2_per_kelvin": 0.9},
            "external_insulation": {"placement": "external_wall", "achieved_u_value_in_watt_per_m2_per_kelvin": 0.25},
        }
        origins = RequestCostOrigins.technical_attributes(document, attributes)
        window = origins["windows"]["achieved_u_value_in_watt_per_m2_per_kelvin"]
        assert (window.origin, window.request_pointer) == (ParameterOrigin.REQUEST, "/package/measures/1/options/u_value_in_watt_per_m2_per_kelvin")
        for name in ("placement", "achieved_u_value_in_watt_per_m2_per_kelvin"):
            computed = origins["external_insulation"][name]
            assert (computed.origin, computed.request_pointer) == (ParameterOrigin.CONFIG_OVERRIDE, None)
            assert computed.source_text == RequestCostOrigins.translator_computation(RequestCostOrigins.TECHNICAL_ATTRIBUTE_COMPUTATIONS[name]).source_text

    def test_a_u_value_other_than_the_stated_option_is_the_translators(self):
        """A window whose achieved U-value is not the stated option's, or which states none, is computed."""
        document = {"package": {"measures": [{"id": "windows", "options": {"u_value_in_watt_per_m2_per_kelvin": 0.9}}, {"id": "external_doors"}]}}
        attributes = {"windows": {"achieved_u_value_in_watt_per_m2_per_kelvin": 1.1}, "external_doors": {"achieved_u_value_in_watt_per_m2_per_kelvin": 1.3}}
        origins = RequestCostOrigins.technical_attributes(document, attributes)
        assert {origins[subject]["achieved_u_value_in_watt_per_m2_per_kelvin"].origin for subject in attributes} == {ParameterOrigin.CONFIG_OVERRIDE}

    def test_an_attribute_the_translator_does_not_publish_is_refused(self):
        """Nothing says how an unknown attribute was made, so it fails loudly."""
        with pytest.raises(ValueError, match="scop"):
            RequestCostOrigins.technical_attributes({}, {"HeatPump": {"scop": 4.2}})

    def test_the_computations_name_every_attribute_the_builder_publishes(self):
        """The table covers exactly the builder's attribute names."""
        published = {
            EconomicContextBuilder.U_VALUE_ATTRIBUTE,
            LayerAttributes.RESISTANCE,
            EconomicContextBuilder.PLACEMENT_ATTRIBUTE,
            EconomicContextBuilder.PEAK_POWER_ATTRIBUTE,
        }
        assert set(RequestCostOrigins.TECHNICAL_ATTRIBUTE_COMPUTATIONS) == published

    def test_the_applicants_stated_keys_and_the_building_facts_are_request_answers(self):
        """The role answers ``applicant.actor``; every statement names its request field; the context accepts them all."""
        origins = RequestCostOrigins.subsidy_context(["role", "main_residence"])
        expected = {"applicant.actor", "applicant.main_residence", *RequestCostOrigins.BUILDING_ANSWERS, *RequestCostOrigins.EXISTING_HEATING_ANSWERS}
        assert set(origins) == expected
        assert {statement.origin for statement in origins.values()} == {ParameterOrigin.REQUEST}
        assert origins["applicant.actor"].source_text == "the calculation request (applicant.role)"
        assert origins["applicant.actor"].request_pointer == "/applicant/role"
        assert origins["building.construction_year"].source_text == f"the calculation request ({InventoryPaths.CONSTRUCTION_YEAR})"
        assert origins["building.construction_year"].request_pointer == "/home_inventory/building_config/general/construction_year"
        assert SubsidyContext(stated_origins=origins).stated_origin("building.existing_heating.asset_class") is origins["building.existing_heating.asset_class"]

    def test_the_existing_generators_answers_point_at_its_type_and_nothing_else_inherits_the_pointer(self):
        """Its class and carrier are read from ``type_of_system`` and point there, with the parent's words.

        A field below the parent that no statement names, such as a stated installation year, shares the parent's
        statement without the pointer.
        """
        origins = RequestCostOrigins.subsidy_context([])
        parent = origins["building.existing_heating"]
        type_pointer = "/home_inventory/already_performed_measures/heating_system/type_of_system"
        for name in RequestCostOrigins.EXISTING_HEATING_ANSWERS:
            assert (origins[name].source_text, origins[name].detail, origins[name].request_pointer) == (parent.source_text, parent.detail, type_pointer)
        assert parent.request_pointer is None
        inherited = SubsidyContext(stated_origins=origins).stated_origin("building.existing_heating.installation_year")
        assert inherited is not None and (inherited.source_text, inherited.request_pointer) == (parent.source_text, None)

    def test_a_stated_installation_year_of_the_existing_generator_points_at_its_own_field(self):
        """The year the request states is a REQUEST answer of its own, naming and pointing at ``installation_year``."""
        origins = RequestCostOrigins.subsidy_context([], InstallationYearOrigin.REQUEST)
        year = SubsidyContext(stated_origins=origins).stated_origin("building.existing_heating.installation_year")
        assert year is origins["building.existing_heating.installation_year"]
        assert (year.origin, year.request_pointer) == (ParameterOrigin.REQUEST, "/home_inventory/already_performed_measures/heating_system/installation_year")
        assert year.source_text == f"the calculation request ({RequestCostOrigins.EXISTING_HEATING_YEAR_PATH})"

    def test_an_assumed_installation_year_of_the_existing_generator_is_the_registers_statement(self):
        """A year the translator assumed is the register's CONFIG_OVERRIDE, with no pointer."""
        year = RequestCostOrigins.subsidy_context([], InstallationYearOrigin.MID_LIFE_DEFAULT)["building.existing_heating.installation_year"]
        assert (year.origin, year.source_text, year.request_pointer) == (ParameterOrigin.CONFIG_OVERRIDE, RegisterStatement.SOURCE_TEXT, None)

    def test_an_applicant_key_the_request_omits_has_no_statement(self):
        """An omitted key stays unanswered, or for the role the context's default, which the engine records itself."""
        assert not any(name.startswith("applicant.") for name in RequestCostOrigins.subsidy_context([]))


class TestTheBuiltContext:
    """The economic context the builder hands the engine states the origins."""

    def test_a_cost_block_on_the_measure_prices_the_subject_per_square_metre(self) -> None:
        """The frontend copies the price and its source out of the contract; the translator reads no catalogue."""
        builder = _builder(_mockup(), with_cost_block=True)
        # pylint: disable=protected-access
        price = builder._measure_price("external_insulation", PricedLayer("eps_rigid_board", 100))
        assert price is not None
        assert price.band_in_euro_per_m2 == UncertainValue(best_estimate=150.0, minimum=100.0, maximum=200.0)
        assert price.statement.source_text == "materials.yaml measure_costs IE, a test / a band"
        assert builder._measure_price("windows", None) is None

    def test_a_priced_measure_cites_the_bands_source_and_its_area(self):
        """The investment is the request's band with its source; the size is the area with its origin."""
        built = _builder(_mockup(), with_cost_block=True).build()
        facts = {item.subject: item.facts for item in built.context.extra_cost_facts}["external_insulation"]
        investment = facts.stated_provenance["investment_cost_override_in_euro"]
        assert (investment.origin, investment.source_text) == (ParameterOrigin.REQUEST, "materials.yaml measure_costs IE, a test / a band")
        assert facts.investment_cost_override_in_euro is not None
        record = facts.override_record("external_insulation", "investment_cost_override_in_euro", facts.investment_cost_override_in_euro)
        assert (record.origin, record.source_text, record.detail) == (ParameterOrigin.REQUEST, investment.source_text, facts.override_source)
        assert facts.stated_provenance["size"].origin in (ParameterOrigin.REQUEST, ParameterOrigin.SIMULATION_OUTPUT)

    def test_an_unpriced_measure_and_a_kept_element_state_only_their_area(self):
        """Without a band there is no request price to cite; the setup's zero placeholder stays an override."""
        built = _builder(_mockup()).build()
        unpriced = [item for item in built.context.extra_cost_facts if item.subject in built.unpriced_subjects]
        assert unpriced
        for item in unpriced:
            assert set(item.facts.stated_provenance) == {"size"}, item.subject
        assert all("size" in item.facts.stated_provenance for item in built.context.extra_cost_facts)

    def test_the_context_states_the_origin_of_the_floor_areas(self):
        """The living area and the heated floor area are the request's conditioned floor area."""
        context = _builder(_mockup()).build().context
        assert context.living_area_in_m2 is not None
        assert context.stated_origins["living_area_in_m2"].origin is ParameterOrigin.REQUEST
        assert context.stated_origins["heated_floor_area_in_m2"].origin is ParameterOrigin.REQUEST

    def test_the_subsidy_context_states_the_answers_the_request_gives(self):
        """The applicant block's keys and the building facts carry REQUEST statements; an omitted key carries none."""
        context = _builder(_mockup()).build().context
        assert context.subsidy_context is not None
        stated = context.subsidy_context.stated_origins
        assert stated["applicant.main_residence"].origin is ParameterOrigin.REQUEST
        assert set(RequestCostOrigins.BUILDING_ANSWERS) <= set(stated)
        raw = _mockup()["applicant"]
        assert ("applicant.actor" in stated) == ("role" in raw)

    def test_the_technical_attributes_are_stated_one_by_one(self):
        """The context publishes attributes and states each one, and no statement covers them all."""
        built = _builder(_mockup()).build()
        attributes = built.context.technical_attributes_by_subject
        assert attributes
        assert "technical_attributes_by_subject" not in built.context.stated_origins
        origins = built.context.technical_attribute_origins
        assert {subject: set(entry) for subject, entry in origins.items()} == {subject: set(entry) for subject, entry in attributes.items()}
